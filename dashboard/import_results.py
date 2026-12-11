"""Import a CertiSniff Dataproc output ZIP into a dashboard snapshot."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from feed import write_snapshot


def import_results(archive_path):
    from pyspark.sql import SparkSession

    with TemporaryDirectory(prefix="certisniff-dashboard-") as temp, ZipFile(archive_path) as archive:
        root = Path(temp)
        names = archive.namelist()
        metrics_file, = [name for name in names if "/metrics/part-" in name and name.endswith(".json")]
        metrics, = [json.loads(line) for line in archive.read(metrics_file).splitlines()]
        queue = [json.loads(line) for name in names
                 if "/review_queue/part-" in name and name.endswith(".json")
                 for line in archive.read(name).splitlines()]
        selected = {row["campaign_id"]: row for row in queue}
        directories = {}
        for section in ("shortlist", "pattern_history"):
            directory = root / section
            directory.mkdir()
            for number, name in enumerate(names):
                if f"/{section}/part-" in name and name.endswith(".parquet"):
                    (directory / f"part-{number}.parquet").write_bytes(archive.read(name))
            directories[section] = str(directory)
        spark = (SparkSession.builder.master("local[2]").appName("certisniff-dashboard-import")
                 .config("spark.ui.enabled", "false").config("spark.sql.session.timeZone", "UTC")
                 .getOrCreate())
        try:
            spark.sparkContext.setLogLevel("ERROR")
            history = {(row["brand"], row["pattern"]): row["history"]
                       for row in map(json.loads, spark.read.parquet(directories["pattern_history"]).toJSON().collect())}
            campaigns = list(map(json.loads, spark.read.parquet(directories["shortlist"]).toJSON().collect()))
        finally:
            spark.stop()
    if len(campaigns) != metrics["shortlisted_campaigns"] or len(queue) != metrics["selected_campaigns"]:
        raise ValueError("Parquet or queue counts differ from the Dataproc metrics")
    campaign_ids = {row["campaign_id"] for row in campaigns}
    if len(campaign_ids) != len(campaigns) or not set(selected).issubset(campaign_ids):
        raise ValueError("Duplicate campaign IDs or a queue record missing from the shortlist")
    for row in campaigns:
        candidate = selected.get(row["campaign_id"])
        row["selected_for_review"] = candidate is not None
        if candidate is not None:
            row["history"] = history.get((row["brand"], row["pattern"]), [])
            row["history_days"] = candidate["history_days"]
            row["history_start"] = candidate["history_start"]
    campaigns.sort(key=lambda row: (-row["site_count"], row["campaign_id"]))
    return {"run_id": archive_path.stem, "metrics": metrics, "campaigns": campaigns}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--output", type=Path, default=Path("data/dashboard/historical.json"))
    args = parser.parse_args()
    snapshot = import_results(args.archive)
    write_snapshot(args.output, snapshot)
    print(f"Imported {len(snapshot['campaigns'])} campaigns into {args.output}")


if __name__ == "__main__":
    main()
