from datetime import date, datetime, timezone
import json
from pathlib import Path
from shutil import copyfile
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

try:
    import pyspark
except ImportError:
    pyspark = None

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "processing"))

if pyspark is not None:
    import spark_campaigns
    from spark_common import create_spark_session


def observation(day, label, suffix, minute):
    site = f"{label}.{suffix}"
    timestamp = datetime(2026, 11, day, 10, minute, tzinfo=timezone.utc)
    return date(2026, 11, day), timestamp, site, label, site, suffix


@unittest.skipIf(pyspark is None, "pyspark is not installed")
class SparkCampaignTests(unittest.TestCase):
    def test_job_counts_unique_sites_excludes_official_domains_and_exports_history(self):
        rows = [
            observation(20, "paypal-verify-4", "org", 1),
            observation(21, "paypal-verify-0", "org", 1),
            observation(22, "paypa1-verify-1", "com", 1),
            observation(22, "paypal-verify-2", "net", 12),
            observation(22, "paypal-verify-3", "org", 25),
            observation(22, "paypal-verify-2", "net", 27),
            observation(22, "paypal", "com", 3),
            observation(22, "amazon", "net", 2),
        ]
        schema = ("date date, log_time timestamp, site string, site_label string, "
                  "registered_domain string, suffix string")
        with TemporaryDirectory() as temp:
            root = Path(temp)
            spark = create_spark_session("certisniff-campaign-test", master="local[2]")
            spark.conf.set("spark.sql.shuffle.partitions", "4")
            spark.sparkContext.setLogLevel("ERROR")
            self.addCleanup(spark.stop)
            (spark.createDataFrame(rows, schema).coalesce(1).write.partitionBy("date")
             .parquet(str(root / "domains")))
            # A second file would double the row count if the smoke test read the whole day.
            for day in ("2026-11-21", "2026-11-22"):
                partition = root / "domains" / f"date={day}"
                [part] = partition.glob("part-*.parquet")
                copyfile(part, partition / "z-extra.parquet")
            args = [
                "spark_campaigns.py", "--input", str(root / "domains"), "--watchlist",
                str(ROOT / "reference" / "brand_watchlist.csv"), "--output", str(root / "out"),
                "--date", "2026-11-22", "--history-days", "1", "--min-sites", "3",
                "--files-per-day", "1", "--export-investigation-data",
            ]
            with patch.object(sys, "argv", args):
                spark_campaigns.main()

            [queue] = (root / "out" / "review_queue").glob("part-*.json")
            [campaign] = map(json.loads, queue.read_text().splitlines())
            self.assertEqual((campaign["brand"], campaign["pattern"]), ("PayPal", "{brand}-verify-#"))
            self.assertEqual((campaign["site_count"], campaign["suffix_count"]), (3, 3))
            self.assertEqual(campaign["files_per_day_limit"], 1)
            self.assertEqual(campaign["history"], [
                {"date": "2026-11-21", "daily_sites": 1, "peak_hourly_sites": 1},
            ])
            [metrics_file] = (root / "out" / "metrics").glob("part-*.json")
            metrics = json.loads(metrics_file.read_text())
            self.assertEqual(metrics["target_domain_rows"], 6)
            self.assertEqual(metrics["history_domain_rows"], 1)
            self.assertEqual(metrics["files_per_day_limit"], 1)
            self.assertEqual(metrics["target_unique_sites"], 5)
            self.assertEqual(metrics["target_suspicious_sites"], 4)
            self.assertEqual(metrics["selected_campaigns"], 1)
            verification = create_spark_session("certisniff-verify-investigation-export", master="local[2]")
            self.addCleanup(verification.stop)
            coverage = verification.read.parquet(str(root / "out" / "investigation" / "coverage"))
            self.assertEqual({row.date.isoformat(): row.sampled for row in coverage.collect()}, {
                "2026-11-21": True, "2026-11-22": True,
            })


if __name__ == "__main__":
    unittest.main()
