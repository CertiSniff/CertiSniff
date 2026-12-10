"""Deterministic candidate screening for CertiSniff."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "processing"))
from domain_detection import Brand, WatchlistMatcher, load_watchlist, match_method


class WatchlistTests(unittest.TestCase):
    def setUp(self):
        self.matcher = WatchlistMatcher((
            Brand("PayPal", "payments", ("paypal",), ("paypal.com",)),
            Brand("Apple", "work_accounts", ("apple",), ("apple.com",), True),
            Brand("UPS", "shipping", ("ups",), ("ups.com",)),
            Brand("GitHub", "work_accounts", ("github",), ("github.com", "github.io")),
        ))

    def test_one_edit_and_transposition(self):
        for token in ("paypa1", "paypl", "payppal"):
            with self.subTest(token=token):
                result, = self.matcher.match(f"{token}-login.example", f"{token}-login")
                self.assertEqual((result.brand, result.match_method, result.context_signal),
                                 ("PayPal", "one_edit", True))
        result, = self.matcher.match("payapl.example", "payapl")
        self.assertEqual(result.match_method, "transposition")
        self.assertIsNone(match_method("paypal", "xxypal"))

    def test_official_domain_requires_dns_label_boundary(self):
        self.assertFalse(self.matcher.match("login.paypal.com", "paypal", "login"))
        result, = self.matcher.match("paypal.com.other.example", "other", "paypal.com")
        self.assertEqual((result.match_method, result.label_source), ("exact_alias", "subdomain"))

    def test_official_hosting_parent_does_not_suppress_tenant(self):
        result, = self.matcher.match("paypal-login.github.io", "paypal-login", platform="github.io")
        self.assertEqual(result.brand, "PayPal")

    def test_short_and_ambiguous_aliases_need_context(self):
        self.assertFalse(self.matcher.match("ups.example", "ups"))
        self.assertFalse(self.matcher.match("up5-tracking.example", "up5-tracking"))
        self.assertFalse(self.matcher.match("apple-orchard.example", "apple-orchard"))
        result, = self.matcher.match("ups-tracking.example", "ups-tracking")
        self.assertEqual(result.brand, "UPS")

    def test_punycode_label_is_compared_in_unicode(self):
        label = "p\u0430ypal".encode("idna").decode("ascii")
        result, = self.matcher.match(f"{label}.example", label)
        self.assertEqual((result.brand, result.matched_token), ("PayPal", "p\u0430ypal"))

    def test_best_evidence_is_returned_once_for_each_brand(self):
        result, = self.matcher.match("paypa1.paypal-help.example", "paypal-help", "paypa1")
        self.assertEqual((result.match_method, result.label_source), ("exact_alias", "site"))

    def test_editable_csv_accepts_custom_buckets_and_extra_domains(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "watchlist.csv"
            path.write_text(
                "brand,bucket,aliases,official_domains,context_required\n"
                "Example Brand,custom_bucket,example;examplemail,example.com,FALSE\n"
                "Example Brand,custom_bucket,example,example.co.uk,FALSE\n",
                encoding="utf-8-sig",
            )
            brand, = load_watchlist(path)
            self.assertEqual(brand.bucket, "custom_bucket")
            self.assertEqual(brand.official_domains, ("example.com", "example.co.uk"))
            matcher = WatchlistMatcher((brand,))
            self.assertFalse(matcher.match("login.example.co.uk", "example", "login"))
            hit, = matcher.match("examplemail-login.other", "examplemail-login")
            self.assertEqual(hit.brand, "Example Brand")

    def test_watchlist_rejects_non_hostnames(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "watchlist.json"
            entry = {"brand": "PayPal", "bucket": "payments", "aliases": ["paypal"],
                     "official_domains": ["PAYPAL.COM."]}
            path.write_text(json.dumps([entry]))
            self.assertEqual(load_watchlist(path)[0].official_domains, ("paypal.com",))
            entry["official_domains"] = ["https://paypal.com/login"]
            path.write_text(json.dumps([entry]))
            with self.assertRaises(ValueError):
                load_watchlist(path)


if __name__ == "__main__":
    unittest.main()
