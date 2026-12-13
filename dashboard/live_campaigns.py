"""Process newly ingested CT tiles and publish campaign updates for the dashboard."""

import argparse
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import time

from feed import write_snapshot


DOMAIN_LIMIT = 500
REVIEW_WINDOW_SIZE = 100


SCHEMA = """
CREATE TABLE IF NOT EXISTS progress (
    singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
    next_tile INTEGER NOT NULL,
    processed_tiles INTEGER NOT NULL DEFAULT 0,
    data_through TEXT
);
CREATE TABLE IF NOT EXISTS batch_metrics (
    end_tile INTEGER PRIMARY KEY, finished_at TEXT NOT NULL, tiles INTEGER NOT NULL,
    parsed_rows INTEGER NOT NULL, cleaned_sites INTEGER NOT NULL, matched_rows INTEGER NOT NULL,
    inserted_rows INTEGER NOT NULL, updated_rows INTEGER NOT NULL, seconds REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS observations (
    hour_utc TEXT NOT NULL, brand TEXT NOT NULL, pattern TEXT NOT NULL,
    site TEXT NOT NULL, suffix TEXT, first_seen TEXT NOT NULL,
    PRIMARY KEY (hour_utc, brand, pattern, site)
);
"""


def open_state(path, start_tile):
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path)
    try:
        db.executescript(SCHEMA)
        if db.execute("SELECT 1 FROM progress").fetchone() is None:
            if start_tile is None:
                raise ValueError("--start-tile is required when creating a checkpoint")
            with db:
                db.execute("INSERT INTO progress (singleton, next_tile) VALUES (1, ?)", (start_tile,))
        return db
    except Exception:
        db.close()
        raise


def next_tile(db):
    return db.execute("SELECT next_tile FROM progress").fetchone()[0]


def commit_batch(db, first, end, observations, data_through, retain_hours, metrics=None):
    # Holding the write lock protects the cursor from a competing driver.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if next_tile(db) != first:
            raise RuntimeError("Checkpoint changed while processing this batch")
        inserted = updated = matched = 0
        for observation in observations:
            matched += 1
            result = db.execute("""
                INSERT INTO observations VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(hour_utc, brand, pattern, site) DO NOTHING
            """, observation)
            if result.rowcount:
                inserted += 1
            else:
                hour, brand, pattern, site, suffix, first_seen = observation
                updated += db.execute("""
                    UPDATE observations SET suffix = ?, first_seen = ?
                    WHERE hour_utc = ? AND brand = ? AND pattern = ? AND site = ? AND first_seen > ?
                """, (suffix, first_seen, hour, brand, pattern, site, first_seen)).rowcount
        if metrics is not None:
            db.execute("INSERT INTO batch_metrics VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                       (end, datetime.now(timezone.utc).isoformat(), end - first + 1,
                        metrics["parsed_rows"], metrics["cleaned_sites"], matched, inserted, updated,
                        round(time.monotonic() - metrics["started"], 2)))
            db.execute("DELETE FROM batch_metrics WHERE end_tile NOT IN "
                       "(SELECT end_tile FROM batch_metrics ORDER BY end_tile DESC LIMIT 36)")
        db.execute("""
            UPDATE progress SET next_tile = ?, processed_tiles = processed_tiles + ?,
                data_through = CASE WHEN data_through IS NULL OR data_through < ?
                    THEN ? ELSE data_through END
        """, (end + 1, end - first + 1, data_through, data_through))
        latest = db.execute("SELECT data_through FROM progress").fetchone()[0]
        if latest:
            cutoff = datetime.fromisoformat(latest.replace("Z", "+00:00")) - timedelta(hours=retain_hours)
            db.execute("DELETE FROM observations WHERE hour_utc < ?",
                       (cutoff.strftime("%Y-%m-%dT%H:00:00.000Z"),))


def campaign_id(brand, pattern, hour):
    key = json.dumps({"brand": brand, "pattern": pattern, "hour_utc": hour},
                     separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(key.encode()).hexdigest()


def snapshot(db, min_sites, poll_seconds, retain_hours=48):
    cursor, processed, data_through = db.execute(
        "SELECT next_tile, processed_tiles, data_through FROM progress",
    ).fetchone()
    campaigns = []
    bursts = db.execute("""
        SELECT hour_utc, brand, pattern, COUNT(*), COUNT(DISTINCT suffix), MIN(first_seen), MAX(first_seen)
        FROM observations GROUP BY hour_utc, brand, pattern HAVING COUNT(*) >= ?
        ORDER BY hour_utc DESC, COUNT(*) DESC, brand, pattern
    """, (min_sites,))
    for hour, brand, pattern, count, suffixes, first, last in bursts:
        examples = db.execute("""
            SELECT site FROM observations WHERE hour_utc = ? AND brand = ? AND pattern = ?
            ORDER BY first_seen, site LIMIT 5
        """, (hour, brand, pattern))
        campaigns.append({
            "campaign_id": campaign_id(brand, pattern, hour), "brand": brand, "pattern": pattern,
            "date": hour[:10], "hour_utc": hour, "site_count": count, "suffix_count": suffixes,
            "first_seen": first, "last_seen": last, "sample_sites": [site for site, in examples],
            "matched_sites": [site for site, in db.execute("""
                SELECT site FROM observations WHERE hour_utc = ? AND brand = ? AND pattern = ?
                ORDER BY site LIMIT 500
            """, (hour, brand, pattern))],
        })
    # Fetch individual sites even when their hourly pattern never reached the campaign threshold.
    # Suppress duplicates only for groups included in the published campaign list.
    published = json.dumps([[row["hour_utc"], row["brand"], row["pattern"]] for row in campaigns])
    individual = db.execute("""
        WITH published AS (
            SELECT json_extract(value, '$[0]') AS hour_utc, json_extract(value, '$[1]') AS brand,
                json_extract(value, '$[2]') AS pattern
            FROM json_each(?)
        ),
        sites AS (
            SELECT o.brand, o.site, MIN(o.first_seen) AS first_seen,
                MAX(o.first_seen) AS last_seen, COUNT(DISTINCT o.hour_utc) AS observed_hours,
                MIN(o.pattern) AS pattern, MAX(p.hour_utc IS NOT NULL) AS in_campaign
            FROM observations AS o
            LEFT JOIN published AS p USING (hour_utc, brand, pattern)
            GROUP BY o.brand, o.site
        )
        SELECT brand, site, first_seen, last_seen, observed_hours, pattern
        FROM sites WHERE in_campaign = 0
        ORDER BY last_seen DESC, brand, site LIMIT ?
    """, (published, DOMAIN_LIMIT + 1)).fetchall()
    domains = [dict(brand=brand, domain=site, first_seen=first, last_seen=last,
                    observed_hours=hours, pattern=pattern)
               for brand, site, first, last, hours, pattern in individual[:DOMAIN_LIMIT]]
    batch_query = db.execute("SELECT * FROM batch_metrics ORDER BY end_tile DESC LIMIT 36")
    columns = [column[0] for column in batch_query.description]
    batches = [dict(zip(columns, row)) for row in batch_query]
    return {"updated_at": datetime.now(timezone.utc).isoformat(), "data_through": data_through,
            "next_tile": cursor, "processed_tiles": processed, "poll_seconds": poll_seconds,
            "campaigns": campaigns[:REVIEW_WINDOW_SIZE],
            "additional_campaigns": campaigns[REVIEW_WINDOW_SIZE:],
            "campaign_count": len(campaigns), "retain_hours": retain_hours,
            "domains": domains, "domains_truncated": len(individual) > DOMAIN_LIMIT,
            "pipeline_batches": batches}


def available_tile_paths(spark, root, first, max_tiles):
    from spark_parse import tile_path

    context = spark.sparkContext
    filesystem = context._jvm.org.apache.hadoop.fs
    configuration = context._jsc.hadoopConfiguration()
    paths = []
    next_number = first
    while len(paths) < max_tiles:
        key = tile_path(next_number)
        folder, _, _ = key.rpartition("/")
        parent = filesystem.Path(f"{root.rstrip('/')}/{folder}" if folder else root)
        storage = parent.getFileSystem(configuration)
        if not storage.exists(parent):
            break
        files = {item.getPath().getName(): item.getPath().toString()
                 for item in storage.listStatus(parent) if item.isFile()}
        last_in_folder = (next_number // 1000 + 1) * 1000
        while len(paths) < max_tiles and next_number < last_in_folder:
            filename = f"{next_number % 1000:03d}.bin.gz"
            if filename not in files:
                return paths
            paths.append(files[filename])
            next_number += 1
    return paths


def available_memory_mib():
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) // 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def batch_tile_limit(max_tiles, min_tiles, memory_mib):
    if memory_mib is None or memory_mib >= 4096:
        return max_tiles
    divisor = 4 if memory_mib < 2048 else 2
    return max(min_tiles, max_tiles // divisor)


def process_batch(spark, paths, watchlist, db, first, retain_hours):
    from pyspark.sql import functions as F
    from pyspark import StorageLevel
    from spark_campaigns import match_brands
    from spark_domains import build_domain_table
    from spark_parse import QualityCounters, parse_entries

    started = time.monotonic()
    counters = QualityCounters(spark.sparkContext)
    tiles = spark.read.format("binaryFile").load(paths)
    entries = parse_entries(tiles, counters).persist(StorageLevel.MEMORY_AND_DISK)
    iso_utc = "yyyy-MM-dd'T'HH:mm:ss.SSS'Z'"
    sites = None
    try:
        report = entries.agg(F.date_format(F.max("log_time"), iso_utc).alias("data_through"),
                             F.count("*").alias("parsed_rows")).first()
        if counters.broken_tiles.value or not report.data_through:
            raise RuntimeError("Unreadable tile batch; checkpoint is unchanged")
        certificates = entries.withColumn("date", F.to_date("log_time"))
        sites = (build_domain_table(certificates)
                 .where(F.col("site").isNotNull() & F.col("site_label").isNotNull())
                 .withColumn("hour_utc", F.date_trunc("hour", "log_time"))
                 .groupBy("date", "hour_utc", "site", "site_label", "registered_domain", "suffix")
                 .agg(F.min("log_time").alias("first_seen"))
                 .persist(StorageLevel.MEMORY_AND_DISK))
        cleaned_sites = sites.count()
        matches = match_brands(sites, watchlist)
        changes = (matches.withColumn("hour_utc", F.date_trunc("hour", "first_seen"))
                   .groupBy("hour_utc", "brand", "pattern", "site", "suffix")
                   .agg(F.min("first_seen").alias("first_seen"))
                   .select(F.date_format("hour_utc", iso_utc), "brand", "pattern", "site", "suffix",
                           F.date_format("first_seen", iso_utc)))
        observations = (tuple(row) for row in changes.toLocalIterator())
        commit_batch(db, first, first + len(paths) - 1, observations, report.data_through, retain_hours,
                     {"parsed_rows": report.parsed_rows, "cleaned_sites": cleaned_sites, "started": started})
    finally:
        if sites is not None:
            sites.unpersist()
        entries.unpersist()


def main():
    from spark_common import create_spark_session

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, help="the ingester's raw tile prefix")
    parser.add_argument("--watchlist", required=True, help="watchlist CSV readable by the cluster")
    parser.add_argument("--checkpoint", type=Path, required=True, help="persistent SQLite file on the Spark driver")
    parser.add_argument("--start-tile", type=int, help="first tile, used when initializing the checkpoint")
    parser.add_argument("--output", type=Path, required=True, help="local dashboard feed JSON file")
    parser.add_argument("--publish-gcs", help="optionally also publish the feed JSON to this GCS object URI")
    parser.add_argument("--investigation-requests", type=Path,
                        help="local evidence queue shared with the investigation service")
    parser.add_argument("--poll-seconds", type=int, default=60)
    parser.add_argument("--max-tiles", type=int, default=400)
    parser.add_argument("--min-tiles", type=int,
                        help="minimum adaptive batch size on Linux nodes under memory pressure")
    parser.add_argument("--retain-hours", type=int, default=48)
    parser.add_argument("--min-sites", type=int, default=5)
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args()
    if (args.start_tile is not None and args.start_tile < 0
            or min(args.poll_seconds, args.max_tiles, args.retain_hours) < 1 or args.min_sites < 2):
        parser.error("use a nonnegative tile, positive limits, and a threshold of at least two sites")
    if args.min_tiles is not None and not 1 <= args.min_tiles <= args.max_tiles:
        parser.error("--min-tiles must be between 1 and --max-tiles")
    if args.publish_gcs and not args.publish_gcs.startswith("gs://"):
        parser.error("--publish-gcs must be a gs:// object URI")

    spark = create_spark_session("certisniff-live-campaigns")
    try:
        with closing(open_state(args.checkpoint, args.start_tile)) as db:
            watchlist = spark.read.option("header", True).csv(args.watchlist).cache()
            last_batch = None
            while True:
                started = time.monotonic()
                first = next_tile(db)
                memory_mib = available_memory_mib()
                limit = batch_tile_limit(args.max_tiles, args.min_tiles or args.max_tiles, memory_mib)
                paths = available_tile_paths(spark, args.input, first, limit)
                if paths:
                    process_batch(spark, paths, watchlist, db, first, args.retain_hours)
                    last_batch = {"tiles": len(paths), "limit": limit,
                                  "available_memory_mib": memory_mib,
                                  "seconds": round(time.monotonic() - started, 2)}
                if args.investigation_requests:
                    from live_evidence import process_request

                    process_request(spark, db, args.investigation_requests)
                feed = snapshot(db, args.min_sites, args.poll_seconds, args.retain_hours)
                if last_batch:
                    feed["last_batch"] = last_batch
                write_snapshot(args.output, feed)
                if args.publish_gcs:
                    try:
                        subprocess.run(["gcloud", "storage", "cp", str(args.output),
                                        args.publish_gcs, "--quiet"], check=True, timeout=60)
                    except (OSError, subprocess.SubprocessError):
                        if args.once:
                            raise
                        print("Feed upload failed; the checkpoint is saved. Retrying on the next poll.",
                              flush=True)
                        time.sleep(args.poll_seconds)
                        continue
                print(json.dumps({"batch_tiles": len(paths), "next_tile": next_tile(db),
                                  "data_through": feed["data_through"],
                                  "batch_limit": limit, "available_memory_mib": memory_mib,
                                  "campaigns": len(feed["campaigns"]),
                                  "cycle_seconds": round(time.monotonic() - started, 2)}), flush=True)
                if args.once:
                    break
                time.sleep(1 if len(paths) == limit else args.poll_seconds)
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
