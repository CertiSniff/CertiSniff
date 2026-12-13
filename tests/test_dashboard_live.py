"""Regression checks for campaign publication and restart behavior."""

from datetime import datetime, timedelta, timezone
import gzip
import importlib.util
import json
from pathlib import Path
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from contextlib import closing

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dashboard"), str(ROOT / "processing")]
from feed import write_snapshot
from domain_findings import build_index, search_index
from live_campaigns import (
    available_tile_paths, batch_tile_limit, commit_batch, next_tile, open_state, process_batch, snapshot,
)
from pipeline import detector_telemetry, object_metadata, raw_prefixes, summarize_uploads
from server import Feed, build_dashboard
from triage import AnalystState

HOUR = "2026-11-22T02:00:00.000Z"
TIME = "2026-11-22T02:03:00.000Z"
HAS_SPARK = all(importlib.util.find_spec(package)
                for package in ("pyspark", "pandas", "pyarrow", "cryptography", "tldextract"))


class DashboardLiveTests(unittest.TestCase):
    def test_dashboard_includes_all_retained_candidates_outside_review_window(self):
        with TemporaryDirectory() as temp:
            with closing(open_state(Path(temp) / "progress.db", 30)) as db:
                observations = [
                    (HOUR, "PayPal", f"{{brand}}-{pattern:03}", f"example-{site}.net", "net", TIME)
                    for pattern in range(101) for site in range(5)
                ]
                commit_batch(db, 30, 30, observations, TIME, 48)
                live = snapshot(db, 5, 60)
            self.assertEqual(len(live["campaigns"]), 100)
            self.assertEqual(len(live["additional_campaigns"]), 1)
            self.assertEqual(live["campaign_count"], 101)
            result = build_dashboard({"run_id": None, "metrics": {}, "campaigns": []}, live, False, {})
            self.assertEqual(len(result["campaigns"]), 101)
            self.assertEqual(result["live"]["campaign_count"], 101)
            self.assertEqual(sum(row["in_review_window"] for row in result["campaigns"]), 100)

    @unittest.skipUnless(importlib.util.find_spec("pyarrow"), "requires PyArrow for the batch index")
    def test_batch_search_uses_original_finding_and_excludes_allowlisted_matches(self):
        from datetime import datetime
        import pyarrow as pa
        from pyarrow import parquet

        with TemporaryDirectory() as temp:
            source = Path(temp) / "spark-run"
            source.mkdir()
            index = Path(temp) / "findings.db"
            host = "amzaon.example"
            parquet.write_table(pa.Table.from_pylist([{
                "name": host, "brand": "Amazon", "alias": "amazon", "matched_token": "amzaon",
                "match_method": "transposition", "label_source": "site", "context_signal": False,
                "first_seen_in_window": datetime(2026, 11, 14, tzinfo=timezone.utc),
            }]), source / "part-00000.parquet")
            build_index(source, index)
            result = search_index(index, brands=("AMAZON",))
            self.assertEqual((result["run"], result["total"]), ("spark-run", 1))
            self.assertEqual(result["rows"][0]["match_method"], "transposition")
            self.assertEqual(search_index(index, hostname=host)["rows"], result["rows"])
            rules = [{"brand": "Amazon", "domain": host}]
            self.assertEqual(search_index(index, brands=("amazon",), rules=rules)["total"], 0)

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
            self.assertEqual(campaign["matched_sites"], [first[3], second[3]])
            live, error = feed.read()
            evidence = {"data_through": TIME, "campaigns": {campaign["campaign_id"]: [first[3]]}}
            legacy_campaign = {key: value for key, value in live["campaigns"][0].items() if key != "matched_sites"}
            legacy = build_dashboard(historical, {**live, "campaigns": [legacy_campaign]}, error, {},
                                     domain_evidence=evidence)["campaigns"][0]
            self.assertEqual(legacy["matched_sites"], [first[3], second[3]])
            self.assertEqual(legacy["matched_sites_through"], TIME)
            self.assertEqual(campaign["source"], "live")
            self.assertEqual(result["live"]["status"], "connected")
            verdict = {"verdict": "likely_coordinated", "model_calls": 1}
            updated = build_dashboard(historical, *feed.read(), {campaign["campaign_id"]: verdict})
            self.assertEqual(updated["campaigns"][0]["review"]["verdict"], "likely_coordinated")

    def test_individual_domain_publishes_until_its_campaign_is_visible(self):
        with TemporaryDirectory() as temp, closing(open_state(Path(temp) / "progress.db", 10)) as db:
            site = (HOUR, "Amazon", "{brand}-verify", "amazon-verify.example", "example", TIME)
            other_brand = (HOUR, "PayPal", "{brand}-verify", site[3], site[4], TIME)
            next_hour = "2026-11-22T03:00:00.000Z"
            repeat = (next_hour, *site[1:5], next_hour)
            commit_batch(db, 10, 10, [site, other_brand, repeat], next_hour, 48)
            first = snapshot(db, 2, 60)
            self.assertEqual(first["campaigns"], [])
            self.assertEqual(len(first["domains"]), 2)
            self.assertEqual(first["domains"][0]["first_seen"], TIME)
            self.assertEqual(first["domains"][0]["observed_hours"], 2)
            self.assertEqual(first["domains"][0]["brand"], "Amazon")

            second_site = (HOUR, "Amazon", "{brand}-verify", "amazon-verify.test", "test", TIME)
            commit_batch(db, 11, 11, [second_site], next_hour, 48)
            second = snapshot(db, 2, 60)
            self.assertEqual([row["brand"] for row in second["domains"]], ["PayPal"])
            self.assertEqual(second["campaigns"][0]["matched_sites"], [site[3], second_site[3]])
            historical = {"run_id": None, "metrics": {}, "campaigns": []}
            self.assertFalse(build_dashboard(historical, None, False, {})["domain_feed"]["published"])
            self.assertTrue(build_dashboard(historical, second, False, {})["domain_feed"]["published"])

    def test_allowlist_and_reviews_persist_and_can_be_reversed(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "analyst.db"
            analyst = AnalystState(path)
            rule = {"action": "add", "brand": "Amazon", "domain": "Amazon.Example.",
                    "reason": "Verified with the brand"}
            with self.assertRaises(ValueError):
                analyst.update_allowlist({**rule, "domain": "*.example"})
            with self.assertRaises(ValueError):
                analyst.update_allowlist({**rule, "reason": "  "})
            analyst.update_allowlist(rule)
            analyst.update_allowlist({**rule, "brand": "PayPal"})
            item = "domain:amazon|amazon.example"
            analyst.update_review({"item": item, "reviewed": True})
            reopened = AnalystState(path)
            self.assertEqual(reopened.read()["allowlist"][0]["domain"], "amazon.example")
            self.assertEqual(reopened.read()["reviewed"], [item])
            self.assertEqual([rule["brand"] for rule in
                              reopened.update_allowlist({**rule, "action": "remove"})["allowlist"]], ["paypal"])
            self.assertEqual(reopened.update_review({"item": item, "reviewed": False})["reviewed"], [])

    def test_case_keeps_evidence_and_resolution_history_after_reopen(self):
        with TemporaryDirectory() as temp:
            path = Path(temp) / "analyst.db"
            analyst = AnalystState(path)
            item = "domain:amazon|amaz0n-account.example"
            evidence = {"brand": "Amazon", "domain": "amaz0n-account.example", "first_seen": TIME}
            start = {"item": item, "state": "investigating", "evidence": evidence}
            analyst.update_case(start)
            analyst.update_case(start)
            self.assertEqual(len(analyst.read()["cases"][item]["events"]), 1)
            resolved = {**start, "state": "resolved", "outcome": "suspicious", "note": "Brand matched."}
            with self.assertRaises(ValueError):
                analyst.update_case({**resolved, "note": ""})
            analyst.update_case(resolved)
            restored = AnalystState(path)
            case = restored.read()["cases"][item]
            self.assertEqual(case["outcome"], "suspicious")
            self.assertEqual(case["evidence"]["domain"], evidence["domain"])
            restored.update_case(start)
            case = restored.read()["cases"][item]
            self.assertEqual(case["state"], "investigating")
            self.assertIsNone(case["outcome"])
            self.assertEqual([event["note"] for event in case["events"]], ["", "Brand matched.", ""])

    def test_pipeline_counts_only_new_rows_as_inserts(self):
        with TemporaryDirectory() as temp, closing(open_state(Path(temp) / "progress.db", 10)) as db:
            site = (HOUR, "Amazon", "{brand}-verify", "amazon-verify.example", "example", TIME)
            report = {"parsed_rows": 251, "cleaned_sites": 240, "started": time.monotonic()}
            commit_batch(db, 10, 10, [site], TIME, 48, report)
            earlier = "2026-11-22T02:01:00.000Z"
            commit_batch(db, 11, 11, [(*site[:-1], earlier), site], TIME, 48, report)
            feed = snapshot(db, 5, 60)
            newest, oldest = feed["pipeline_batches"]
            self.assertEqual((newest["matched_rows"], newest["inserted_rows"], newest["updated_rows"]), (2, 0, 1))
            self.assertEqual(oldest["inserted_rows"], 1)
            self.assertEqual(detector_telemetry(feed, False)["last_batch"]["parsed_rows"], 251)
            with self.assertRaises(RuntimeError):
                commit_batch(db, 11, 11, [site], TIME, 48, report)
            self.assertEqual(snapshot(db, 5, 60)["pipeline_batches"], feed["pipeline_batches"])

    def test_raw_upload_windows_use_object_names_and_creation_times(self):
        now = datetime.fromisoformat(TIME)
        def obj(name, minutes):
            return {"name": name, "timeCreated": (now - timedelta(minutes=minutes)).isoformat(), "size": "10"}
        raw = summarize_uploads([obj("a", 1), obj("a", 1), obj("b", 22), obj("c", 40), obj("future", -1)], now)
        self.assertEqual((raw["tiles_15m"], raw["entries_15m"], raw["compressed_bytes_15m"]), (1, 256, 10))
        self.assertEqual(sum(period["entries"] for period in raw["intervals"]), 512)
        self.assertEqual(next(raw_prefixes(6928067)), "x006/x925")
        self.assertEqual(next(raw_prefixes(0)), "")
        one = [{"type": "cloud_object", "metadata": obj("a", 1)}]
        two = [{"type": "cloud_object", "metadata": obj("b", 2)}]
        self.assertEqual([row["name"] for row in object_metadata(json.dumps(one) + "\n" + json.dumps(two))],
                         ["a", "b"])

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
