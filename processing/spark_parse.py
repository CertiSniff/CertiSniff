"""
spark_parse.py - Spark job: turn raw CT log tiles into one Parquet row per certificate.

Steps:
  1. Read the gzipped tiles for a tile range from raw/ (a DataFrame of files).
  2. Parse each tile with parse_tile() from parser.py (a Python UDF), then
     "explode" each tile's list of entries into separate rows.
  3. Keep only rows logged inside the date window [start-date, end-date), UTC.
  4. Remove duplicates: the same certificate is usually logged twice, as a
     precertificate and as the final certificate, with the same serial + issuer.
     We keep one row per certificate: the EARLIEST one, because the first time
     a certificate appears is what matters for an early-warning service.
  5. Write Parquet to <output>/date=YYYY-MM-DD/, one folder per day (UTC).
     Re-running a window replaces only the days in that window.

Get the tile range for a window with ingest/find_tile.py: the tile at the start
of the first day, and the tile at the start of the day after the last day.

Run on Dataproc (parser.py must be shipped with --py-files):
  gcloud dataproc jobs submit pyspark processing/spark_parse.py \\
      --cluster=<cluster> --region=us-east1 --py-files=processing/parser.py -- \\
      --input gs://<bucket>/raw --output gs://<bucket>/parsed \\
      --start-date 2026-11-14 --end-date 2026-11-15 \\
      --start-tile <tile> --end-tile <tile>

Run locally (needs Java 17+ and pyspark; see README):
  spark-submit --py-files processing/parser.py processing/spark_parse.py \\
      --input data/raw --output data/parsed \\
      --start-date 2026-11-30 --end-date 2026-12-02 --start-tile 1803 --end-tile 1936
"""

import argparse
import time
from datetime import date

from pyspark.sql import SparkSession, Window
from pyspark.sql import functions as F
from pyspark.sql import types as T

import parser as tile_parser  # processing/parser.py, shipped to the workers with --py-files

TILES_PER_FOLDER = 1000           # each raw/ folder holds tiles ...000 to ...999
ROWS_PER_OUTPUT_FILE = 5_000_000  # caps Parquet file size

# Schema of one parsed entry, matching the dicts returned by parse_tile().
ENTRY_SCHEMA = T.StructType([
    T.StructField("log_time", T.TimestampType()),
    T.StructField("entry_type", T.StringType()),
    T.StructField("serial", T.StringType()),
    T.StructField("issuer", T.StringType()),
    T.StructField("not_before", T.TimestampType()),
    T.StructField("not_after", T.TimestampType()),
    T.StructField("domains", T.ArrayType(T.StringType())),
])


# ---------------------------------------------------------------------------
# Pipeline steps (each takes and returns a DataFrame, so they can be tested)
# ---------------------------------------------------------------------------

def tile_path(tile_number):
    """Tile number -> path, same rule as ingest/ct_log.py: 1234567 -> 'x001/x234/567'."""
    digits = str(tile_number)
    digits = digits.zfill(((len(digits) + 2) // 3) * 3)
    groups = [digits[i:i + 3] for i in range(0, len(digits), 3)]
    return "/".join(["x" + group for group in groups[:-1]] + [groups[-1]])


def tile_folder_paths(input_root, start_tile, end_tile):
    """The raw/ folders that hold tiles start_tile..end_tile.

    Reading these folders (one per 1,000 tiles) instead of all of raw/ means
    Spark only lists and reads the files we need.
    """
    root = input_root.rstrip("/")
    paths = []
    for folder_number in range(start_tile // TILES_PER_FOLDER, end_tile // TILES_PER_FOLDER + 1):
        # A folder is a tile path without its last part: tile 5024550 -> "x005/x024".
        # Tiles 0-999 have no folder and sit directly in the root.
        folder = "/".join(tile_path(folder_number * TILES_PER_FOLDER).split("/")[:-1])
        paths.append(root + "/" + folder if folder else root)
    return paths


def read_tiles(spark, input_root, start_tile, end_tile):
    """Step 1: one row per tile file, with columns tile (number) and content (bytes)."""
    files = (spark.read.format("binaryFile")
             .option("pathGlobFilter", "*.bin.gz")
             .load(tile_folder_paths(input_root, start_tile, end_tile)))
    # ".../x005/x024/550.bin.gz" -> 5024550, then drop tiles outside the range
    # (the first and last folder can hold tiles we don't want).
    path_part = F.regexp_extract("path", r"((?:x\d{3}/)*\d{3})\.bin\.gz$", 1)
    return (files
            .withColumn("tile", F.regexp_replace(path_part, "[x/]", "").cast("long"))
            .where(F.col("tile").between(start_tile, end_tile))
            .select("tile", "content"))


class QualityCounters:
    """Counts kept while parsing, for the report.

    These are Spark accumulators: counters the workers add to and the driver
    reads at the end. They can come out slightly high if Spark re-runs a
    failed task, which is fine for a quality report.
    """

    def __init__(self, spark_context):
        self.tiles = spark_context.accumulator(0)
        self.entries = spark_context.accumulator(0)
        self.bad_entries = spark_context.accumulator(0)
        self.broken_tiles = spark_context.accumulator(0)


def parse_entries(tiles, counters):
    """Step 2: one row per log entry, with the ENTRY_SCHEMA columns."""

    def parse_one_tile(content):
        counters.tiles.add(1)
        try:
            rows, bad_entries = tile_parser.parse_tile(bytes(content))
        except tile_parser.TileFormatError:
            counters.broken_tiles.add(1)
            return []
        counters.entries.add(len(rows) + bad_entries)
        counters.bad_entries.add(bad_entries)
        return rows

    # The UDF returns just the list of entries, so Spark calls it once per tile.
    # (Returning a struct and then selecting its fields can make Spark call a
    # Python UDF once per field, parsing every tile several times.)
    parse_tile_udf = F.udf(parse_one_tile, T.ArrayType(ENTRY_SCHEMA))
    return (tiles
            .select(F.explode(parse_tile_udf("content")).alias("entry"))
            .select("entry.*"))


def first_sightings(entries, start_date, end_date):
    """Steps 3 and 4: entries in [start_date, end_date), one row per certificate.

    A certificate is identified by serial + issuer. Of its rows, the earliest
    is kept; entry_type breaks exact ties so results don't change between runs.
    Adds a `date` column (UTC day of log_time) for the output folders.
    """
    in_window = entries.where(
        (F.col("log_time") >= F.lit(start_date.isoformat()).cast("timestamp"))
        & (F.col("log_time") < F.lit(end_date.isoformat()).cast("timestamp")))
    earliest_first = Window.partitionBy("serial", "issuer").orderBy("log_time", "entry_type")
    return (in_window
            .withColumn("rank", F.row_number().over(earliest_first))
            .where(F.col("rank") == 1)
            .drop("rank")
            .withColumn("date", F.to_date("log_time")))


def write_by_day(certificates, output):
    """Step 5: Parquet, one folder per day.

    repartition("date") puts each day's rows together, so each day gets a few
    large files instead of hundreds of small ones.
    """
    (certificates
     .repartition("date")
     .write.mode("overwrite")
     .partitionBy("date")
     .parquet(output))


def create_spark_session(app_name="certisniff-parse", master=None):
    """Spark session with the settings this job needs. master is only set by tests;
    spark-submit and Dataproc choose it otherwise."""
    builder = SparkSession.builder
    if master:
        builder = builder.master(master)
    return (builder
            .appName(app_name)
            # All times in the data are UTC; this makes to_date() split days in UTC too.
            .config("spark.sql.session.timeZone", "UTC")
            # Overwrite only the date folders a run writes, not the whole output.
            .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
            .config("spark.sql.files.maxRecordsPerFile", ROWS_PER_OUTPUT_FILE)
            .getOrCreate())


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def parse_arguments():
    parser = argparse.ArgumentParser(description="Parse raw CT tiles into Parquet with Spark.")
    parser.add_argument("--input", required=True, help="raw tiles folder, e.g. gs://<bucket>/raw")
    parser.add_argument("--output", required=True, help="Parquet output folder, e.g. gs://<bucket>/parsed")
    parser.add_argument("--start-date", required=True, type=date.fromisoformat,
                        help="first day to keep (UTC), e.g. 2026-11-14")
    parser.add_argument("--end-date", required=True, type=date.fromisoformat,
                        help="day AFTER the last day to keep (UTC), e.g. 2026-12-01")
    parser.add_argument("--start-tile", required=True, type=int,
                        help="first tile to read (ingest/find_tile.py at start-date)")
    parser.add_argument("--end-tile", required=True, type=int,
                        help="last tile to read (ingest/find_tile.py at end-date)")
    return parser.parse_args()


def main():
    args = parse_arguments()
    started = time.time()
    spark = create_spark_session()

    counters = QualityCounters(spark.sparkContext)
    tiles = read_tiles(spark, args.input, args.start_tile, args.end_tile)
    entries = parse_entries(tiles, counters)
    certificates = first_sightings(entries, args.start_date, args.end_date)
    write_by_day(certificates, args.output)

    # Report. Counting from the written Parquet is cheap (no re-parsing).
    written = (spark.read.parquet(args.output)
               .where((F.col("date") >= args.start_date.isoformat())
                      & (F.col("date") < args.end_date.isoformat())))
    per_day = written.groupBy("date").count().orderBy("date").collect()

    print("\n=== certisniff-parse summary ===")
    print("Window:        %s to %s (UTC, end day excluded)" % (args.start_date, args.end_date))
    print("Tiles read:    %d (tiles %d to %d), %d broken and skipped"
          % (counters.tiles.value, args.start_tile, args.end_tile, counters.broken_tiles.value))
    print("Log entries:   %d (%d unreadable and skipped)"
          % (counters.entries.value, counters.bad_entries.value))
    print("Certificates:  %d unique in the window (one row per serial + issuer)"
          % sum(row["count"] for row in per_day))
    for row in per_day:
        print("  %s  %12d" % (row["date"], row["count"]))
    print("Finished in %.1f minutes" % ((time.time() - started) / 60))

    spark.stop()


if __name__ == "__main__":
    main()
