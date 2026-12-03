"""
spark_profile.py - Spark job: summary statistics of the dataset, for the report and slides.

Reads parsed/ (one row per certificate) and domains/ (one row per domain name) for a
date window and writes one small CSV per statistic to <output>/<name>/:

  certificates_per_day     certificates per day, split by how they were first logged
  certificates_per_hour    certificates per UTC hour of each day (for a heatmap)
  issuers                  certificates per issuing organization and intermediate (CA share)
  domains_per_certificate  how many names certificates cover (1, 2, 3, 4-10, 11-100, 101+)
  validity_days            certificate lifetimes in days (e.g. 90, 45, 6)
  suffixes                 top 100 public suffixes ("com", "co.uk", ...) by names and sites
  platforms                top 50 hosting platforms ("pages.dev", ...) by names and sites
  top_registered_domains   the 100 registered domains with the most certificates
  new_sites_per_day        sites first seen on each day of the window
  totals                   one row of headline numbers

Each CSV is a folder with a single part-*.csv file in it (Spark's format).
Download with: gcloud storage cp -r gs://<bucket>/results/profile .

Run on Dataproc:
  gcloud dataproc jobs submit pyspark processing/spark_profile.py \\
      --cluster=<cluster> --region=us-east1 --py-files=processing/spark_common.py -- \\
      --parsed gs://<bucket>/parsed --domains gs://<bucket>/domains \\
      --output gs://<bucket>/results/profile --start-date 2026-11-14 --end-date 2026-12-01

Run locally:
  spark-submit --py-files processing/spark_common.py processing/spark_profile.py \\
      --parsed data/parsed --domains data/domains --output data/profile \\
      --start-date 2026-11-30 --end-date 2026-12-02
"""

import argparse
import time
from datetime import date

from pyspark.sql import functions as F

from spark_common import create_spark_session  # processing/spark_common.py, shipped with --py-files


# ---------------------------------------------------------------------------
# Statistics (each takes DataFrames and returns a small DataFrame)
# ---------------------------------------------------------------------------

def certificates_per_day(certificates):
    return (certificates.groupBy("date")
            .agg(F.count("*").alias("certificates"),
                 F.sum((F.col("entry_type") == "precert").cast("long")).alias("first_seen_as_precert"),
                 F.sum((F.col("entry_type") == "cert").cast("long")).alias("first_seen_as_final_cert"))
            .orderBy("date"))


def certificates_per_hour(certificates):
    return (certificates
            .groupBy("date", F.hour("log_time").alias("hour_utc"))
            .count().withColumnRenamed("count", "certificates")
            .orderBy("date", "hour_utc"))


def issuers(certificates):
    """Certificates per issuing organization (O=) and intermediate certificate (CN=)."""
    total = certificates.count()
    return (certificates
            # Issuer text looks like "CN=R11,O=Let's Encrypt,C=US"; commas inside a
            # value are escaped as "\,", so a value is "anything but an unescaped comma".
            .withColumn("organization", F.regexp_extract("issuer", r"(?:^|,)O=((?:[^,\\]|\\.)+)", 1))
            .withColumn("intermediate", F.regexp_extract("issuer", r"(?:^|,)CN=((?:[^,\\]|\\.)+)", 1))
            .groupBy("organization", "intermediate")
            .count().withColumnRenamed("count", "certificates")
            .withColumn("share_percent", F.round(F.col("certificates") * 100.0 / total, 3))
            .orderBy(F.desc("certificates")))


def domains_per_certificate(certificates):
    names = F.size("domains")
    bucket = (F.when(names <= 3, names.cast("string"))
              .when(names <= 10, F.lit("4-10"))
              .when(names <= 100, F.lit("11-100"))
              .otherwise(F.lit("101+")))
    order = (F.when(names <= 3, names)
             .when(names <= 10, F.lit(4))
             .when(names <= 100, F.lit(5))
             .otherwise(F.lit(6)))
    return (certificates
            .groupBy(bucket.alias("names_on_certificate"), order.alias("sort_order"))
            .count().withColumnRenamed("count", "certificates")
            .orderBy("sort_order").drop("sort_order"))


def validity_days(certificates):
    seconds = F.col("not_after").cast("long") - F.col("not_before").cast("long")
    return (certificates
            .groupBy(F.round(seconds / 86400).cast("int").alias("validity_days"))
            .count().withColumnRenamed("count", "certificates")
            .orderBy(F.desc("certificates")))


def suffixes(domains, top=100):
    public = domains.where(F.col("suffix").isNotNull())
    return (public.groupBy("suffix")
            .agg(F.count("*").alias("names"),
                 F.approx_count_distinct("site").alias("sites_approx"))
            .orderBy(F.desc("names")).limit(top))


def platforms(domains, top=50):
    return (domains.where(F.col("platform").isNotNull())
            .groupBy("platform")
            .agg(F.count("*").alias("names"),
                 F.approx_count_distinct("site").alias("sites_approx"))
            .orderBy(F.desc("names")).limit(top))


def top_registered_domains(domains, top=100):
    """Registered domains on the most certificates (a certificate counts once per domain)."""
    return (domains.where(F.col("registered_domain").isNotNull())
            .select("registered_domain", "serial", "issuer").distinct()
            .groupBy("registered_domain")
            .count().withColumnRenamed("count", "certificates")
            .orderBy(F.desc("certificates")).limit(top))


def new_sites_per_day(domains):
    """Sites whose first certificate in the window was logged on each day.

    The first days are inflated: every site seen on day 1 counts as "new" then,
    even if it had certificates before the window. Later days are closer to
    the real number of new sites per day.
    """
    first_seen = (domains.where(F.col("site").isNotNull())
                  .groupBy("site").agg(F.min("date").alias("date")))
    return first_seen.groupBy("date").count().withColumnRenamed("count", "new_sites").orderBy("date")


def totals(certificates, domains):
    cert_row = certificates.agg(F.count("*").alias("certificates")).first()
    domain_row = domains.agg(
        F.count("*").alias("domain_names"),
        F.approx_count_distinct("name").alias("distinct_names_approx"),
        F.approx_count_distinct("registered_domain").alias("distinct_registered_domains_approx"),
        F.approx_count_distinct("site").alias("distinct_sites_approx"),
        F.sum(F.col("registered_domain").isNull().cast("long")).alias("not_public_names"),
        F.sum(F.col("is_wildcard").cast("long")).alias("wildcard_names"),
        F.sum(F.col("platform").isNotNull().cast("long")).alias("names_on_platforms"),
        F.sum(F.col("is_punycode").cast("long")).alias("punycode_names"),
    ).first()
    row = {**cert_row.asDict(), **domain_row.asDict()}
    row["domains_per_certificate"] = round(row["domain_names"] / row["certificates"], 3) if row["certificates"] else None
    # Pass values and column names separately so the CSV keeps this column order.
    return certificates.sparkSession.createDataFrame([tuple(row.values())], list(row.keys()))


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def parse_arguments():
    parser = argparse.ArgumentParser(description="Write summary statistics of the dataset as CSVs.")
    parser.add_argument("--parsed", required=True, help="parsed/ folder (one row per certificate)")
    parser.add_argument("--domains", required=True, help="domains/ folder (one row per name)")
    parser.add_argument("--output", required=True, help="folder for the CSVs, e.g. gs://<bucket>/results/profile")
    parser.add_argument("--start-date", required=True, type=date.fromisoformat, help="first day (UTC)")
    parser.add_argument("--end-date", required=True, type=date.fromisoformat, help="day AFTER the last day")
    return parser.parse_args()


def write_csv(table, output, name):
    """Write a small result as a single CSV file inside <output>/<name>/."""
    table.coalesce(1).write.mode("overwrite").option("header", True).csv(output.rstrip("/") + "/" + name)


def main():
    args = parse_arguments()
    started = time.time()
    spark = create_spark_session("certisniff-profile")

    def in_window(df):
        return df.where((F.col("date") >= args.start_date.isoformat())
                        & (F.col("date") < args.end_date.isoformat()))

    certificates = in_window(spark.read.parquet(args.parsed))
    domains = in_window(spark.read.parquet(args.domains))

    statistics = {
        "certificates_per_day": lambda: certificates_per_day(certificates),
        "certificates_per_hour": lambda: certificates_per_hour(certificates),
        "issuers": lambda: issuers(certificates),
        "domains_per_certificate": lambda: domains_per_certificate(certificates),
        "validity_days": lambda: validity_days(certificates),
        "suffixes": lambda: suffixes(domains),
        "platforms": lambda: platforms(domains),
        "top_registered_domains": lambda: top_registered_domains(domains),
        "new_sites_per_day": lambda: new_sites_per_day(domains),
        "totals": lambda: totals(certificates, domains),
    }
    for name, compute in statistics.items():
        step_started = time.time()
        write_csv(compute(), args.output, name)
        print("Wrote %-25s (%.1f min)" % (name, (time.time() - step_started) / 60))

    headline = spark.read.option("header", True).csv(args.output.rstrip("/") + "/totals").first()
    print("\n=== certisniff-profile summary ===")
    print("Window: %s to %s (UTC, end day excluded)" % (args.start_date, args.end_date))
    for key, value in headline.asDict().items():
        print("  %-36s %s" % (key, value))
    print("CSVs in %s" % args.output)
    print("Finished in %.1f minutes" % ((time.time() - started) / 60))
    spark.stop()


if __name__ == "__main__":
    main()
