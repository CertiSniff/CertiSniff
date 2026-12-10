"""Read CertiSniff domain Parquet and write suspected brand lookalikes to Parquet."""

import argparse
from dataclasses import asdict
from datetime import date
from functools import lru_cache

from pyspark.sql import functions as F
from pyspark.sql import types as T

from domain_detection import WatchlistMatcher, load_watchlist
from spark_common import create_spark_session

EVIDENCE = ("bucket", "brand", "alias", "matched_token", "match_method", "label_source", "context_signal")
DOMAIN_FIELDS = ("name", "site", "site_label", "subdomain", "platform", "registered_domain",
                 "is_punycode", "log_time")
MATCH_SCHEMA = T.StructType([
    *[T.StructField(name, T.StringType()) for name in ("name", "site", "registered_domain", "platform")],
    T.StructField("is_punycode", T.BooleanType()),
    T.StructField("log_time", T.TimestampType()),
    *[T.StructField(name, T.StringType()) for name in EVIDENCE if name != "context_signal"],
    T.StructField("context_signal", T.BooleanType()),
])


def detect_domains(domains, watchlist):
    """Keep one result per hostname and brand over the supplied date window."""
    def score(batches):
        import pandas as pd

        match = lru_cache(maxsize=16_384)(WatchlistMatcher(watchlist).match)
        for batch in batches:
            records = []
            for row in batch.itertuples(index=False):
                for hit in match(row.name, row.site_label, row.subdomain, row.platform):
                    metadata = {key: getattr(row, key) for key in
                                ("name", "site", "registered_domain", "platform", "is_punycode", "log_time")}
                    records.append({**metadata, **asdict(hit)})
            if records:
                yield pd.DataFrame.from_records(records, columns=MATCH_SCHEMA.fieldNames())

    matched = (domains.where(F.col("site_label").isNotNull() & F.col("log_time").isNotNull())
               .select(*DOMAIN_FIELDS)
               .mapInPandas(score, schema=MATCH_SCHEMA))
    details = F.struct("log_time", *[key for key in MATCH_SCHEMA.fieldNames() if key not in
                                  ("name", "brand", "log_time")])
    return (matched.groupBy("name", "brand").agg(F.min(details).alias("first"))
            .select("name", "brand", "first.*")
            .withColumnRenamed("log_time", "first_seen_in_window")
            .withColumn("verdict", F.lit("suspected_lookalike")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Input domain Parquet folder")
    parser.add_argument("--output", required=True, help="New output folder for the detection window")
    parser.add_argument("--watchlist", required=True, help="Local CSV or JSON watchlist, available to the Spark driver")
    parser.add_argument("--start-date", required=True, type=date.fromisoformat)
    parser.add_argument("--end-date", required=True, type=date.fromisoformat, help="Exclusive")
    args = parser.parse_args()
    if args.start_date >= args.end_date:
        parser.error("--end-date must be after --start-date.")
    watchlist = load_watchlist(args.watchlist)
    spark = create_spark_session("certisniff-detect")
    try:
        domains = (spark.read.parquet(args.input)
                   .where((F.col("date") >= args.start_date.isoformat())
                          & (F.col("date") < args.end_date.isoformat())))
        detect_domains(domains, watchlist).write.mode("errorifexists").parquet(args.output)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
