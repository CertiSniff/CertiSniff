"""
test_spark_domains_profile.py - Tests for processing/spark_domains.py and processing/spark_profile.py.

Builds a few certificates by hand where every right answer is known (a .co.uk name,
a wildcard, a pages.dev site, a punycode lookalike, an IP address, an issuer name
with an escaped comma) and checks the domain table and each statistic.

Needs pyspark, pandas, pyarrow, tldextract and Java 17+; skipped if pyspark is missing.
Run from the repo root:
    python -m unittest tests/test_spark_domains_profile.py -v
"""

import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROCESSING = os.path.join(REPO_ROOT, "processing")
sys.path.insert(0, PROCESSING)

try:
    from pyspark.sql import types as T
    import spark_common
    import spark_domains
    import spark_profile
    HAVE_SPARK = True
except ImportError:
    HAVE_SPARK = False

LETS_ENCRYPT = "CN=R11,O=Let's Encrypt,C=US"
GOOGLE = "CN=WE1,O=Google Trust Services,C=US"
COMMA_CA = "CN=Test\\, Inc CA,O=Test\\, Inc,C=US"   # rfc4514 escapes commas inside values


def utc(day, hour):
    return datetime(2026, 11, 30, hour, tzinfo=timezone.utc) + timedelta(days=day)


def certificate(day, hour, entry_type, serial, issuer, valid_days, domains):
    logged = utc(day, hour)
    return (logged, entry_type, serial, issuer, logged - timedelta(hours=1),
            logged - timedelta(hours=1) + timedelta(days=valid_days), domains, logged.date())


# Window under test: Nov 30 and Dec 1. The last certificate (Dec 2) is outside it.
CERTIFICATES = [
    certificate(0, 10, "precert", "a1", LETS_ENCRYPT, 90, ["secure.paypa1-login.com", "paypa1-login.com"]),
    certificate(0, 11, "cert", "b2", GOOGLE, 6, ["*.shop.example.co.uk"]),
    certificate(1, 10, "precert", "c3", LETS_ENCRYPT, 47,
                ["paypal-login.pages.dev", "xn--pypal-4ve.com", "192.168.0.1", "localhost"]),
    certificate(1, 23, "cert", "d4", COMMA_CA, 90, ["paypa1-login.com"]),
    certificate(2, 1, "cert", "e5", LETS_ENCRYPT, 90, ["outside-window.com"]),
]


@unittest.skipUnless(HAVE_SPARK, "pyspark is not installed")
class DomainAndProfileTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp()
        cls.spark = spark_common.create_spark_session("certisniff-test", master="local[2]")
        cls.spark.sparkContext.setLogLevel("ERROR")
        for module in ("spark_common.py", "spark_domains.py", "spark_profile.py"):
            cls.spark.sparkContext.addPyFile(os.path.join(PROCESSING, module))

        schema = T.StructType([
            T.StructField("log_time", T.TimestampType()), T.StructField("entry_type", T.StringType()),
            T.StructField("serial", T.StringType()), T.StructField("issuer", T.StringType()),
            T.StructField("not_before", T.TimestampType()), T.StructField("not_after", T.TimestampType()),
            T.StructField("domains", T.ArrayType(T.StringType())), T.StructField("date", T.DateType()),
        ])
        all_certificates = cls.spark.createDataFrame(CERTIFICATES, schema)
        cls.certificates = all_certificates.where("date >= '2026-11-30' AND date < '2026-12-02'")

        # Build the domain table, write and read it back like the real job does.
        domains_path = os.path.join(cls.folder, "domains")
        spark_domains.build_domain_table(cls.certificates).write.partitionBy("date").parquet(domains_path)
        cls.domains = cls.spark.read.parquet(domains_path)
        cls.domain_rows = {row["name"]: row for row in cls.domains.collect()}

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()
        shutil.rmtree(cls.folder)

    def rows(self, table):
        return [row.asDict() for row in table.collect()]

    # --- domain table -------------------------------------------------------

    def test_one_row_per_name_inside_window(self):
        self.assertEqual(self.domains.count(), 8)
        self.assertNotIn("outside-window.com", self.domain_rows)

    def test_normal_name_is_split(self):
        row = self.domain_rows["secure.paypa1-login.com"]
        self.assertEqual((row["suffix"], row["registered_domain"], row["site"], row["site_label"], row["subdomain"]),
                         ("com", "paypa1-login.com", "paypa1-login.com", "paypa1-login", "secure"))
        self.assertIsNone(row["platform"])
        self.assertIsNone(self.domain_rows["paypa1-login.com"]["subdomain"])

    def test_wildcard_and_multi_part_suffix(self):
        row = self.domain_rows["shop.example.co.uk"]
        self.assertTrue(row["is_wildcard"])
        self.assertEqual((row["suffix"], row["registered_domain"], row["subdomain"]),
                         ("co.uk", "example.co.uk", "shop"))

    def test_hosting_platform_site(self):
        row = self.domain_rows["paypal-login.pages.dev"]
        self.assertEqual((row["registered_domain"], row["site"], row["site_label"], row["platform"]),
                         ("pages.dev", "paypal-login.pages.dev", "paypal-login", "pages.dev"))

    def test_punycode_is_decoded(self):
        row = self.domain_rows["xn--pypal-4ve.com"]
        self.assertTrue(row["is_punycode"])
        self.assertEqual(row["unicode_name"], "pаypal.com")   # а is a Cyrillic "a"
        self.assertIsNone(self.domain_rows["paypa1-login.com"]["unicode_name"])

    def test_names_that_are_not_public_domains(self):
        for name in ("192.168.0.1", "localhost"):
            row = self.domain_rows[name]
            self.assertEqual((row["suffix"], row["registered_domain"], row["site"]), (None, None, None))

    def test_certificate_columns_are_kept(self):
        row = self.domain_rows["paypal-login.pages.dev"]
        self.assertEqual((row["serial"], row["issuer"], str(row["date"])), ("c3", LETS_ENCRYPT, "2026-12-01"))

    # --- profile statistics ---------------------------------------------------

    def test_certificates_per_day(self):
        rows = self.rows(spark_profile.certificates_per_day(self.certificates))
        self.assertEqual([(str(r["date"]), r["certificates"], r["first_seen_as_precert"], r["first_seen_as_final_cert"])
                          for r in rows],
                         [("2026-11-30", 2, 1, 1), ("2026-12-01", 2, 1, 1)])

    def test_certificates_per_hour(self):
        rows = self.rows(spark_profile.certificates_per_hour(self.certificates))
        self.assertEqual([(str(r["date"]), r["hour_utc"], r["certificates"]) for r in rows],
                         [("2026-11-30", 10, 1), ("2026-11-30", 11, 1), ("2026-12-01", 10, 1), ("2026-12-01", 23, 1)])

    def test_issuers(self):
        rows = {(r["organization"], r["intermediate"]): (r["certificates"], r["share_percent"])
                for r in self.rows(spark_profile.issuers(self.certificates))}
        self.assertEqual(rows, {("Let's Encrypt", "R11"): (2, 50.0),
                                ("Google Trust Services", "WE1"): (1, 25.0),
                                ("Test\\, Inc", "Test\\, Inc CA"): (1, 25.0)})

    def test_domains_per_certificate(self):
        rows = [(r["names_on_certificate"], r["certificates"])
                for r in self.rows(spark_profile.domains_per_certificate(self.certificates))]
        self.assertEqual(rows, [("1", 2), ("2", 1), ("4-10", 1)])

    def test_validity_days(self):
        rows = {r["validity_days"]: r["certificates"] for r in self.rows(spark_profile.validity_days(self.certificates))}
        self.assertEqual(rows, {90: 2, 47: 1, 6: 1})

    def test_suffixes_and_platforms(self):
        suffixes = {r["suffix"]: (r["names"], r["sites_approx"]) for r in self.rows(spark_profile.suffixes(self.domains))}
        self.assertEqual(suffixes, {"com": (4, 2), "co.uk": (1, 1), "dev": (1, 1)})
        platforms = {r["platform"]: r["names"] for r in self.rows(spark_profile.platforms(self.domains))}
        self.assertEqual(platforms, {"pages.dev": 1})

    def test_top_registered_domains_count_each_certificate_once(self):
        rows = {r["registered_domain"]: r["certificates"]
                for r in self.rows(spark_profile.top_registered_domains(self.domains))}
        self.assertEqual(rows["paypa1-login.com"], 2)   # certificates a1 (two names) and d4

    def test_new_sites_per_day(self):
        rows = [(str(r["date"]), r["new_sites"]) for r in self.rows(spark_profile.new_sites_per_day(self.domains))]
        # Nov 30: paypa1-login.com, example.co.uk. Dec 1: paypal-login.pages.dev, xn--pypal-4ve.com
        # (paypa1-login.com appears again on Dec 1 but is not new).
        self.assertEqual(rows, [("2026-11-30", 2), ("2026-12-01", 2)])

    def test_totals(self):
        row = spark_profile.totals(self.certificates, self.domains).first().asDict()
        self.assertEqual((row["certificates"], row["domain_names"], row["not_public_names"], row["wildcard_names"],
                          row["names_on_platforms"], row["punycode_names"], row["domains_per_certificate"]),
                         (4, 8, 2, 1, 1, 1, 2.0))


if __name__ == "__main__":
    unittest.main()
