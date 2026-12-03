"""
spark_common.py - Settings shared by all CertiSniff Spark jobs.

Not run directly. The jobs import it, so on Dataproc it must be shipped with
--py-files (see README).
"""

from pyspark.sql import SparkSession

ROWS_PER_OUTPUT_FILE = 5_000_000  # caps Parquet file size


def create_spark_session(app_name, master=None):
    """Spark session with the settings every CertiSniff job needs.

    master is only set by tests; spark-submit and Dataproc choose it otherwise.
    """
    builder = SparkSession.builder
    if master:
        builder = builder.master(master)
    return (builder
            .appName(app_name)
            # All times in the data are UTC; this makes to_date() and hour() use UTC too.
            .config("spark.sql.session.timeZone", "UTC")
            # Overwrite only the date folders a run writes, not the whole output.
            .config("spark.sql.sources.partitionOverwriteMode", "dynamic")
            .config("spark.sql.files.maxRecordsPerFile", ROWS_PER_OUTPUT_FILE)
            .getOrCreate())
