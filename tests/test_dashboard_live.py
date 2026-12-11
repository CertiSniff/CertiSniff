"""Regression checks for campaign publication and restart behavior."""

from datetime import datetime, timezone
import gzip
import importlib.util
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dashboard"), str(ROOT / "processing")]
from feed import write_snapshot
from live_campaigns import (
    available_tile_paths, batch_tile_limit, commit_batch, next_tile, open_state, process_batch, snapshot,
)
from server import Feed, build_dashboard

HOUR = "2026-11-22T02:00:00.000Z"
TIME = "2026-11-22T02:03:00.000Z"
HAS_SPARK = all(importlib.util.find_spec(package)
                for package in ("pyspark", "pandas", "pyarrow", "cryptography", "tldextract"))


class DashboardLiveTests(unittest.TestCase):
    def test_live_batch_shrinks_with_available_memory(self):
        observed = [None, 4096, 4095, 2048, 2047, 0]
        self.assertEqual([batch_tile_limit(128, 32, memory) for memory in observed],
                         [128, 128, 64, 64, 32, 32])
        self.assertEqual(batch_tile_limit(400, 400, 0), 400)

    def test_campaign_crosses_threshold_and_updates_without_duplicates(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            state_file = root / "progress.db"
            feed = Feed(root / "feed.json")
            historical = {"run_id": "historical-run", "metrics": {}, "campaigns": []}
            first = (HOUR, "PayPal", "{brand}-verify", "paypa1-verify.com", "com", TIME)
            second = (HOUR, "PayPal", "{brand}-verify", "paypal-verify.net", "net", TIME)
            with closing(open_state(state_file, 30)) as db:
                commit_batch(db, 30, 30, [first], TIME, 48)
                self.assertEqual(snapshot(db, 2, 60)["campaigns"], [])

            with closing(open_state(state_file, None)) as db:
                self.assertEqual(next_tile(db), 31)
                commit_batch(db, 31, 31, [first, second], TIME, 48)
                with self.assertRaisesRegex(RuntimeError, "Checkpoint changed"):
                    commit_batch(db, 31, 31, [first], TIME, 48)
                write_snapshot(feed.location, snapshot(db, 2, 60))

            result = build_dashboard(historical, *feed.read(), {})
            [campaign] = result["campaigns"]
            self.assertEqual((campaign["site_count"], campaign["suffix_count"]), (2, 2))
            self.assertEqual(campaign["source"], "live")
            self.assertEqual(result["live"]["status"], "connected")
            verdict = {"verdict": "likely_coordinated", "model_calls": 1}
            updated = build_dashboard(historical, *feed.read(), {campaign["campaign_id"]: verdict})
            self.assertEqual(updated["campaigns"][0]["review"]["verdict"], "likely_coordinated")

    @unittest.skipUnless(HAS_SPARK, "Spark parser dependencies are missing")
    def test_live_worker_reads_new_tiles_and_matches_brand_across_batches(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec
        from cryptography.x509.oid import NameOID
        from test_parser import final_certificate_entry
        from spark_common import create_spark_session
        from spark_parse import tile_path

        now = datetime.fromisoformat(TIME.replace("Z", "+00:00"))
        key = ec.generate_private_key(ec.SECP256R1())
        issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Dashboard Test CA")])

        def write_tile(root, number, site):
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, site)])
            certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
                           .public_key(key.public_key()).serial_number(number + 1)
                           .not_valid_before(now).not_valid_after(now.replace(year=2027))
                           .sign(key, hashes.SHA256()))
            data = final_certificate_entry(int(now.timestamp() * 1000),
                                           certificate.public_bytes(serialization.Encoding.DER))
            path = root / (tile_path(number) + ".bin.gz")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(gzip.compress(data))

        with TemporaryDirectory() as temp:
            root = Path(temp)
            spark = create_spark_session("certisniff-dashboard-test", master="local[2]")
            self.addCleanup(spark.stop)
            spark.conf.set("spark.sql.shuffle.partitions", "3")
            spark.sparkContext.setLogLevel("ERROR")
            watchlist = spark.read.option("header", True).csv(str(ROOT / "reference" / "brand_watchlist.csv"))
            # The missing 1000 must block 1001, even across the raw tile folder boundary.
            write_tile(root, 999, "paypa1-verify.com")
            write_tile(root, 1001, "paypal-verify.org")
            with closing(open_state(root / "state.db", 999)) as db:
                paths = available_tile_paths(spark, str(root), next_tile(db), 10)
                self.assertEqual(len(paths), 1)
                process_batch(spark, paths, watchlist, db, 999, 48)
                self.assertEqual(snapshot(db, 2, 60)["campaigns"], [])
                write_tile(root, 1000, "paypal-verify.net")
                paths = available_tile_paths(spark, str(root), next_tile(db), 10)
                self.assertEqual(len(paths), 2)
                process_batch(spark, paths, watchlist, db, 1000, 48)
                feed = snapshot(db, 2, 60)
                [row] = feed["campaigns"]
                self.assertEqual((row["brand"], row["site_count"]), ("PayPal", 3))
                self.assertEqual(next_tile(db), 1002)
                self.assertEqual(feed["processed_tiles"], 3)


if __name__ == "__main__":
    unittest.main()
