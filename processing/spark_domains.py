"""
spark_domains.py - Spark job: one row per domain name, with the name split into its parts.

The parsed/ data has one row per certificate, with its domains as a list. Detection
works on single domain names, so this job "explodes" each certificate's list into
separate rows and splits every name using the Public Suffix List (via tldextract):

  name                      suffix   registered_domain   site                     platform
  secure.paypa1-login.com   com      paypa1-login.com    paypa1-login.com         (none)
  shop.example.co.uk        co.uk    example.co.uk       example.co.uk            (none)
  paypal-login.pages.dev    dev      pages.dev           paypal-login.pages.dev   pages.dev

  - registered_domain: what someone registered with a domain registrar.
  - site: what a visitor sees as "the website". Same as registered_domain, except on
    hosting platforms (pages.dev, workers.dev, github.io, ...) where anyone can get a
    free subdomain. Phishing often uses these, so `site` is usually the column to check.
  - Names that aren't public domains (IP addresses, "localhost", unknown endings) get
    nulls in suffix / registered_domain / site.

Output: <output>/date=YYYY-MM-DD/, Parquet. Columns are listed in DOMAIN_COLUMNS below.
No shuffle: each day's rows are read and written by the same tasks.

Run on Dataproc (needs tldextract on the cluster; see README):
  gcloud dataproc jobs submit pyspark processing/spark_domains.py \\
      --cluster=<cluster> --region=us-east1 --py-files=processing/spark_common.py -- \\
      --input gs://<bucket>/parsed --output gs://<bucket>/domains \\
      --start-date 2026-11-14 --end-date 2026-12-01

Run locally:
  spark-submit --py-files processing/spark_common.py processing/spark_domains.py \\
      --input data/parsed --output data/domains --start-date 2026-11-30 --end-date 2026-12-02
"""

import argparse
import time
from datetime import date

from pyspark.sql import functions as F
from pyspark.sql import types as T

from spark_common import create_spark_session  # processing/spark_common.py, shipped with --py-files

# Output columns, in order, with a short description of each.
DOMAIN_COLUMNS = [
    T.StructField("log_time", T.TimestampType()),        # first time the certificate was logged (UTC)
    T.StructField("serial", T.StringType()),             # certificate serial number (hex)
    T.StructField("issuer", T.StringType()),             # certificate issuer; serial + issuer = the certificate
    T.StructField("name", T.StringType()),               # domain name, without a leading "*."
    T.StructField("is_wildcard", T.BooleanType()),       # the certificate had "*.name"
    T.StructField("suffix", T.StringType()),             # public suffix: "com", "co.uk", "dev"
    T.StructField("registered_domain", T.StringType()),  # "paypa1-login.com", "pages.dev"
    T.StructField("site", T.StringType()),               # "paypa1-login.com", "paypal-login.pages.dev"
    T.StructField("site_label", T.StringType()),         # the site's own name part: "paypa1-login", "paypal-login"
    T.StructField("subdomain", T.StringType()),          # part before the site: "secure" in secure.paypa1-login.com
    T.StructField("platform", T.StringType()),           # hosting platform if any: "pages.dev", else null
    T.StructField("is_punycode", T.BooleanType()),       # contains "xn--" (an internationalized name)
    T.StructField("unicode_name", T.StringType()),       # decoded form of punycode names, else null
    T.StructField("date", T.DateType()),                 # UTC day of log_time (partition column)
]
DOMAIN_SCHEMA = T.StructType(DOMAIN_COLUMNS)


def explode_names(certificates):
    """One row per domain name, with the columns that Spark can compute by itself."""
    names = (certificates
             .select("date", "log_time", "serial", "issuer", F.explode("domains").alias("raw_name")))
    return (names
            .withColumn("is_wildcard", F.col("raw_name").startswith("*."))
            .withColumn("name", F.regexp_replace("raw_name", r"^\*\.", ""))
            .withColumn("is_punycode", F.col("name").contains("xn--"))
            .drop("raw_name"))


def split_name_batches(batches):
    """Add the Public Suffix List columns to each batch of rows (pandas DataFrames).

    Used with mapInPandas: Spark hands this function batches of rows, and it
    returns the same rows with the new columns added. The suffix list is loaded
    once per batch stream, from the copy bundled with tldextract (no internet
    access needed, so results don't change between runs).
    """
    import tldextract  # imported here so it is loaded on the workers

    extract = tldextract.TLDExtract(suffix_list_urls=(), cache_dir=None,
                                    include_psl_private_domains=True)

    def empty_to_none(text):
        return text if text else None

    def decode_punycode(name):
        try:
            return name.encode("ascii").decode("idna")
        except (UnicodeError, ValueError):
            return None  # badly formed punycode; keep the row, leave this column empty

    for batch in batches:
        parts = [extract(name) for name in batch["name"]]
        batch["suffix"] = [empty_to_none(p.registry_suffix) for p in parts]
        batch["registered_domain"] = [empty_to_none(p.top_domain_under_registry_suffix) for p in parts]
        batch["site"] = [empty_to_none(p.top_domain_under_public_suffix) for p in parts]
        batch["site_label"] = [p.domain if p.suffix else None for p in parts]
        batch["subdomain"] = [empty_to_none(p.subdomain) if p.suffix else None for p in parts]
        batch["platform"] = [p.suffix if p.is_private else None for p in parts]
        batch["unicode_name"] = [decode_punycode(name) if is_puny else None
                                 for name, is_puny in zip(batch["name"], batch["is_punycode"])]
        yield batch[[field.name for field in DOMAIN_COLUMNS]]


def build_domain_table(certificates):
    """parsed/ rows (one per certificate) -> domain table rows (one per name)."""
    return explode_names(certificates).mapInPandas(split_name_batches, schema=DOMAIN_SCHEMA)


def parse_arguments():
    parser = argparse.ArgumentParser(description="Build the domain table from parsed certificates.")
    parser.add_argument("--input", required=True, help="parsed/ folder, e.g. gs://<bucket>/parsed")
    parser.add_argument("--output", required=True, help="output folder, e.g. gs://<bucket>/domains")
    parser.add_argument("--start-date", required=True, type=date.fromisoformat,
                        help="first day to include (UTC), e.g. 2026-11-14")
    parser.add_argument("--end-date", required=True, type=date.fromisoformat,
                        help="day AFTER the last day to include, e.g. 2026-12-01")
    return parser.parse_args()


def main():
    args = parse_arguments()
    started = time.time()
    spark = create_spark_session("certisniff-domains")

    def in_window(df):
        return df.where((F.col("date") >= args.start_date.isoformat())
                        & (F.col("date") < args.end_date.isoformat()))

    certificates = in_window(spark.read.parquet(args.input))
    (build_domain_table(certificates)
     .write.mode("overwrite")
     .partitionBy("date")
     .parquet(args.output))

    # Report, counted from the written output (cheap: only a few columns are read).
    written = in_window(spark.read.parquet(args.output))
    totals = written.agg(
        F.count("*").alias("names"),
        F.sum(F.col("registered_domain").isNull().cast("long")).alias("not_public"),
        F.sum(F.col("is_wildcard").cast("long")).alias("wildcards"),
        F.sum(F.col("platform").isNotNull().cast("long")).alias("on_platform"),
        F.sum(F.col("is_punycode").cast("long")).alias("punycode"),
    ).first()
    per_day = written.groupBy("date").count().orderBy("date").collect()

    print("\n=== certisniff-domains summary ===")
    print("Window:          %s to %s (UTC, end day excluded)" % (args.start_date, args.end_date))
    print("Domain names:    %d" % totals["names"])
    print("  not public:    %d (IP addresses, internal names; registered_domain is null)" % totals["not_public"])
    print("  wildcards:     %d" % totals["wildcards"])
    print("  on platforms:  %d (hosting platforms such as pages.dev)" % totals["on_platform"])
    print("  punycode:      %d" % totals["punycode"])
    for row in per_day:
        print("  %s  %12d" % (row["date"], row["count"]))
    print("Finished in %.1f minutes" % ((time.time() - started) / 60))
    spark.stop()


if __name__ == "__main__":
    main()
