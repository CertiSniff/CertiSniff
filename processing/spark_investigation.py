"""Run a bounded investigation over hourly CT aggregates."""

import argparse
from datetime import date, timedelta
import json

from pyspark.sql import SparkSession, functions as F


def query_dates(query):
    start, end = (date.fromisoformat(query[key]) for key in ("start", "end"))
    return [(start + timedelta(days=offset)).isoformat()
            for offset in range((end - start).days + 1)]


def investigate(spark, source, query):
    requested = query_dates(query)
    coverage = (spark.read.parquet(f"{source}/coverage")
                .withColumn("date", F.col("date").cast("string")).where(F.col("date").isin(requested)))
    covered = sorted(row.date for row in coverage.where(~F.col("sampled")).select("date").collect())
    hours = spark.read.schema(
        "date string, hour_utc timestamp, brand string, pattern string, site_count long"
    ).parquet(f"{source}/hourly") if covered else None
    return evaluate_hours(hours, query, covered)


def evaluate_hours(hours, query, covered, partial=()):
    observed = [*covered, *partial]
    result = {
        "job": query["job"], "start": query["start"], "end": query["end"],
        "covered_dates": covered, "missing_dates": sorted(set(query_dates(query)) - set(observed)),
    }
    if partial:
        result["partially_covered_dates"] = list(partial)
    if not observed:
        return {**result, "rows": [], "group_count": 0}
    hours = hours.where(F.col("date").isin(observed) & (F.col("pattern") == query["pattern"]))
    if query["job"] == "pattern_history":
        rows = (hours.where(F.col("brand") == query["brand"]).groupBy("date")
                .agg(F.sum("site_count").alias("daily_sites"),
                     F.max("site_count").alias("peak_hourly_sites")).orderBy("date"))
    elif query["job"] == "related_bursts":
        aggregations = [F.count("*").alias("burst_hours"), F.max("site_count").alias("peak_hourly_sites")]
        if query.get("campaign_hour"):
            target = F.to_timestamp(F.lit(query["campaign_hour"]))
            aggregations.append(F.max(F.when(F.col("hour_utc") == target, F.col("site_count"))
                                      .otherwise(0)).alias("same_utc_hour_sites"))
            result["campaign_hour"] = query["campaign_hour"]
        rows = (hours.groupBy("brand")
                .agg(*aggregations)
                .orderBy(F.desc("peak_hourly_sites"), "brand"))
    elif query["job"] == "backtest_detector":
        # A cross-brand alert requires multiple brands in the same UTC hour.
        rows = (hours.where(F.col("site_count") >= query["min_sites"])
                .groupBy("hour_utc").agg(F.countDistinct("brand").alias("brand_count"))
                .where(F.col("brand_count") >= query["min_brands"])
                .orderBy("hour_utc"))
        result["threshold"] = {"min_sites": query["min_sites"], "min_brands": query["min_brands"]}
    else:
        raise ValueError("Unsupported investigation job")

    rows = rows.persist()
    try:
        return {**result, "group_count": rows.count(),
                "rows": [json.loads(row) for row in rows.limit(25).toJSON().collect()]}
    finally:
        rows.unpersist()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="Investigation aggregate root")
    parser.add_argument("--output", required=True, help="Fresh output prefix for this job")
    parser.add_argument("--query", type=json.loads, required=True)
    args = parser.parse_args()
    spark = (SparkSession.builder.appName("certisniff-investigation")
             .config("spark.sql.session.timeZone", "UTC").getOrCreate())
    try:
        result = investigate(spark, args.input.rstrip("/"), args.query)
        spark.createDataFrame([(json.dumps(result),)], ["value"]).coalesce(1).write.text(args.output)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
