"""Find bursts of brand-lookalike sites in the partitioned domain table."""

import argparse
from datetime import date, timedelta
import time

from pyspark.sql import functions as F

from spark_common import create_spark_session


PATTERN_KEYS = ["brand", "pattern"]


def daily_sites(domains):
    first_observation = F.min(F.struct(F.col("log_time").isNull().alias("missing_time"),
                                       "log_time", "site_label", "registered_domain", "suffix"))
    return (domains.where(F.col("site").isNotNull() & F.col("site_label").isNotNull())
            .groupBy("date", "site")
            .agg(first_observation.alias("observation"))
            .select("date", "site", F.col("observation.log_time").alias("first_seen"),
                    "observation.site_label", "observation.registered_domain", "observation.suffix"))


def match_brands(sites, watchlist):
    brands = watchlist.select(
        "brand", F.explode(F.split(F.lower("aliases"), ";")).alias("alias"),
        F.split(F.lower("official_domains"), ";").alias("official_domains"),
        (F.lower("context_required") == "true").alias("context_required"),
    ).where(F.col("alias") != "")

    sites = sites.withColumn("tokens", F.filter(
        F.split(F.lower("site_label"), "-+"), lambda token: token != "",
    ))
    tokens = sites.withColumn("token", F.explode(F.array_distinct("tokens")))
    variants = F.array_distinct(F.array(
        "token", F.translate("token", "013457", "oieast"),
        F.translate("token", "013457", "oleast"),
    ))
    candidates = tokens.withColumn("alias", F.explode(variants))
    matches = candidates.join(F.broadcast(brands), "alias")
    official = F.coalesce(F.array_contains("official_domains", F.col("registered_domain")),
                          F.lit(False))
    # A bare exact alias from a context-required brand needs corroboration.
    matches = matches.where(
        ~official & (~F.col("context_required") | (F.size("tokens") > 1)
                     | (F.col("token") != F.col("alias")))
    )
    pattern = F.concat_ws("-", F.transform(
        "tokens", lambda part: F.when(part == F.col("token"), F.lit("{brand}"))
        .otherwise(F.regexp_replace(part, "[0-9]+", "#")),
    ))
    return matches.select(
        "date", "site", "suffix", "first_seen", "brand", pattern.alias("pattern"),
    ).distinct()


def hourly_patterns(matches):
    # One deterministic representative per hash bucket keeps aggregation state bounded.
    sample_bucket = F.pmod(F.xxhash64("site"), F.lit(5))
    samples = [F.min(F.when(sample_bucket == i, F.col("site"))) for i in range(5)]
    return (matches.withColumn("hour_utc", F.date_trunc("hour", "first_seen"))
            .groupBy("date", "hour_utc", *PATTERN_KEYS)
            .agg(F.count("*").alias("site_count"), F.min("first_seen").alias("first_seen"),
                 F.max("first_seen").alias("last_seen"),
                 # Public suffixes come from a finite list. Counting the set lets
                 # Spark compute it with the other aggregates in one shuffle.
                 F.size(F.collect_set("suffix")).alias("suffix_count"),
                 F.array(*samples).alias("sample_slots"))
            .withColumn("sample_sites", F.filter("sample_slots", lambda site: site.isNotNull()))
            .drop("sample_slots"))


def campaign_rows(hours, target, min_sites):
    shortlist = hours.where((F.col("date") == F.lit(target))
                            & (F.col("site_count") >= min_sites))
    campaign_id = F.sha2(F.to_json(F.struct("brand", "pattern", "hour_utc")), 256)
    return shortlist.withColumn("campaign_id", campaign_id)


def pattern_history(hours, target, selected):
    daily = (hours.where(F.col("date") < F.lit(target))
             .join(F.broadcast(selected.select(*PATTERN_KEYS).distinct()), PATTERN_KEYS)
             .groupBy(*PATTERN_KEYS, "date")
             .agg(F.sum("site_count").alias("daily_sites"),
                  F.max("site_count").alias("peak_hourly_sites")))
    return daily.groupBy(*PATTERN_KEYS).agg(
        F.sort_array(F.collect_list(F.struct("date", "daily_sites", "peak_hourly_sites")))
        .alias("history"),
    )


def limit_parquet_files(spark, partition_paths, files_per_day):
    """Pick a reproducible file subset for a smoke test."""
    context = spark.sparkContext
    configuration = context._jsc.hadoopConfiguration()
    paths = []
    for partition in partition_paths:
        path = context._jvm.org.apache.hadoop.fs.Path(partition)
        filesystem = path.getFileSystem(configuration)
        files = sorted(status.getPath().toString() for status in filesystem.listStatus(path)
                       if status.isFile() and status.getPath().getName().endswith(".parquet"))
        if not files:
            raise ValueError(f"No Parquet files in {partition}")
        paths.extend(files[:files_per_day])
    return paths


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="partitioned domains/ Parquet")
    parser.add_argument("--watchlist", required=True, help="brand watchlist CSV")
    parser.add_argument("--output", required=True, help="fresh output prefix for this run")
    parser.add_argument("--date", required=True, type=date.fromisoformat, help="target UTC date")
    parser.add_argument("--history-days", type=int, default=7)
    parser.add_argument("--min-sites", type=int, default=5)
    parser.add_argument("--review-limit", type=int, default=1000)
    parser.add_argument("--files-per-day", type=int, help="limit input files per day for a smoke test")
    parser.add_argument("--export-investigation-data", action="store_true",
                        help="export hourly aggregates and their input coverage")
    args = parser.parse_args()
    if not (1 <= args.history_days <= 30 and args.min_sites >= 2
            and 1 <= args.review_limit <= 1000):
        parser.error("use 1–30 history days, at least 2 sites, and a review limit of 1–1000")
    if args.files_per_day is not None and args.files_per_day < 1:
        parser.error("--files-per-day must be positive")
    return args


def main():
    args = parse_args()
    started = time.monotonic()
    spark = create_spark_session("certisniff-campaigns")
    try:
        start = args.date - timedelta(days=args.history_days)
        expected_dates = [start + timedelta(days=i) for i in range(args.history_days + 1)]
        input_root = args.input.rstrip("/")
        partition_paths = [f"{input_root}/date={day.isoformat()}" for day in expected_dates]
        paths = (limit_parquet_files(spark, partition_paths, args.files_per_day)
                 if args.files_per_day is not None else partition_paths)
        # A folder-scoped GCS grant can read the partitions but cannot stat the parent path.
        partition_date = F.to_date(F.regexp_extract(F.input_file_name(), r"/date=(\d{4}-\d{2}-\d{2})/", 1))
        domains = (spark.read.option("recursiveFileLookup", "true").parquet(*paths)
                   .withColumn("date", partition_date)
                   .select("date", "log_time", "site", "site_label", "registered_domain", "suffix"))
        input_counts = {row.date: row["count"] for row in domains.groupBy("date").count().collect()}
        missing = [day.isoformat() for day in expected_dates if day not in input_counts]
        if missing:
            raise ValueError("No domain rows for required days: " + ", ".join(missing))

        watchlist = spark.read.option("header", True).csv(args.watchlist)
        sites = daily_sites(domains).persist()
        matches = match_brands(sites, watchlist).persist()
        hours = hourly_patterns(matches).persist()
        shortlist = campaign_rows(hours, args.date, args.min_sites).persist()

        prefix = args.output.rstrip("/")
        if args.export_investigation_data:
            hours.select("date", "hour_utc", "brand", "pattern", "site_count").write.partitionBy(
                "date"
            ).parquet(f"{prefix}/investigation/hourly")
            spark.createDataFrame(
                sorted(input_counts.items()), ["date", "input_rows"]
            ).withColumn("sampled", F.lit(args.files_per_day is not None)).write.parquet(
                f"{prefix}/investigation/coverage"
            )
        shortlisted_count = shortlist.count()
        target_unique_sites = sites.where(F.col("date") == F.lit(args.date)).count()
        target_suspicious_sites = (matches.where(F.col("date") == F.lit(args.date))
                                   .select("site").distinct().count())
        sites.unpersist()
        matches.unpersist()
        shortlist.write.parquet(f"{prefix}/shortlist")
        selected = (shortlist.orderBy(F.when(F.col("pattern") == "{brand}", 1).otherwise(0),
                                      F.desc("site_count"), "campaign_id")
                    .limit(args.review_limit).persist())
        selected_count = selected.count()
        history = pattern_history(hours, args.date, selected).persist()
        history.write.parquet(f"{prefix}/pattern_history")
        metrics = {
            "target_date": args.date.isoformat(),
            "history_start": start.isoformat(),
            "history_days": args.history_days,
            "min_sites": args.min_sites,
            "target_domain_rows": input_counts[args.date],
            "history_domain_rows": sum(input_counts.values()) - input_counts[args.date],
            "target_unique_sites": target_unique_sites,
            "target_suspicious_sites": target_suspicious_sites,
            "shortlisted_campaigns": shortlisted_count,
            "selected_campaigns": selected_count,
            "projected_min_model_calls": selected_count,
            "projected_max_model_calls": 2 * selected_count,
        }
        review_queue = (selected.join(history, PATTERN_KEYS, "left")
                        .withColumn("history", F.coalesce("history", F.array()))
                        .withColumn("history_start", F.lit(start.isoformat()))
                        .withColumn("history_days", F.lit(args.history_days))
                        .orderBy(F.when(F.col("pattern") == "{brand}", 1).otherwise(0),
                                 F.desc("site_count"), "campaign_id"))
        if args.files_per_day is not None:
            metrics["files_per_day_limit"] = args.files_per_day
            review_queue = review_queue.withColumn("files_per_day_limit", F.lit(args.files_per_day))
        metrics["elapsed_seconds_before_queue_export"] = round(time.monotonic() - started, 2)
        spark.createDataFrame([metrics]).coalesce(1).write.json(f"{prefix}/metrics")
        # Export the queue last so it is available only after the other outputs.
        review_queue.coalesce(1).write.json(f"{prefix}/review_queue")
        print(metrics)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
