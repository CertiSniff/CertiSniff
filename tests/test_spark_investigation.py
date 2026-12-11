from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

try:
    from pyspark.sql import SparkSession
except ImportError:
    SparkSession = None

if SparkSession is not None:
    from processing.spark_investigation import investigate


@unittest.skipIf(SparkSession is None, "pyspark is not installed")
class SparkInvestigationTests(unittest.TestCase):
    def test_investigation_uses_coverage_and_returns_bounded_aggregates(self):
        spark = (SparkSession.builder.master("local[2]").appName("investigation-test")
                 .config("spark.sql.session.timeZone", "UTC")
                 .config("spark.sql.shuffle.partitions", "2").getOrCreate())
        self.addCleanup(spark.stop)
        spark.sparkContext.setLogLevel("ERROR")
        with TemporaryDirectory() as temp:
            source = Path(temp)
            spark.createDataFrame([
                (date(2026, 11, 20), 100, True),
                (date(2026, 11, 21), 33015014, False),
                (date(2026, 11, 22), 30447169, False),
            ], "date date, input_rows long, sampled boolean").write.parquet(str(source / "coverage"))
            pattern = "{brand}-numbered#"
            timestamp = datetime(2026, 11, 22, 2, tzinfo=timezone.utc)
            spark.createDataFrame([
                ("2026-11-20", timestamp, "Trezor", pattern, 100),
                ("2026-11-22", timestamp, "Trezor", pattern, 39),
                ("2026-11-22", timestamp + timedelta(hours=1), "Example", pattern, 12),
            ], "date string, hour_utc timestamp, brand string, pattern string, site_count long"
            ).write.partitionBy("date").parquet(str(source / "hourly"))

            common = {"brand": "Trezor", "pattern": pattern}
            result = investigate(spark, str(source), {
                **common, "job": "pattern_history", "start": "2026-11-15", "end": "2026-11-21",
            })
            self.assertEqual(result["covered_dates"], ["2026-11-21"])
            self.assertEqual(len(result["missing_dates"]), 6)
            self.assertEqual(result["rows"], [])
            query = {**common, "start": "2026-11-22", "end": "2026-11-22"}
            related = investigate(spark, str(source), {**query, "job": "related_bursts"})
            self.assertEqual([(row["brand"], row["peak_hourly_sites"]) for row in related["rows"]],
                             [("Trezor", 39), ("Example", 12)])
            overlap = investigate(spark, str(source), {
                **query, "job": "related_bursts", "campaign_hour": "2026-11-22T02:00:00Z",
            })
            self.assertEqual([row["same_utc_hour_sites"] for row in overlap["rows"]], [39, 0])
            backtest = investigate(spark, str(source), {
                **query, "job": "backtest_detector", "min_sites": 5, "min_brands": 2,
            })
            self.assertEqual(backtest["group_count"], 0)
