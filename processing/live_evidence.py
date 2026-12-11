"""Exchange evidence requests with the live Spark driver over its local disk."""

from datetime import datetime
import json
from pathlib import Path
from tempfile import NamedTemporaryFile


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream)
            stream.flush()
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)


class LiveEvidence:
    def __init__(self, directory):
        self.directory = directory

    def output(self, request_id):
        return str(self.directory / f"{request_id}.result")

    def submit(self, request_id, query, output):
        request = self.directory / f"{request_id}.request"
        if not request.exists() and not Path(output).exists():
            write_json(request, query)
        return request_id

    def status(self, job_id):
        return "DONE" if Path(self.output(job_id)).exists() else "RUNNING"

    @staticmethod
    def result(output):
        from .investigate_campaigns import DataprocRejected

        response = json.loads(Path(output).read_text())
        if "error" in response:
            raise DataprocRejected(response["error"])
        return response["evidence"]


def query_checkpoint(spark, db, query):
    if __package__:
        from .spark_investigation import evaluate_hours, query_dates
    else:
        from spark_investigation import evaluate_hours, query_dates

    earliest = db.execute("SELECT MIN(first_seen) FROM observations").fetchone()[0]
    latest = db.execute("SELECT data_through FROM progress").fetchone()[0]
    days = query_dates(query)
    covered, partial = [], []
    if earliest and latest:
        first_day, last_day = earliest[:10], latest[:10]
        covered = [day for day in days if first_day < day < last_day]
        partial = [day for day in days if first_day <= day <= last_day and day not in covered]

    hours = None
    if covered or partial:
        records = db.execute("""
            SELECT substr(hour_utc, 1, 10), hour_utc, brand, pattern, COUNT(*)
            FROM observations
            WHERE substr(hour_utc, 1, 10) BETWEEN ? AND ? AND pattern = ?
            GROUP BY hour_utc, brand, pattern
        """, (query["start"], query["end"], query["pattern"]))
        rows = [(day, datetime.fromisoformat(hour.replace("Z", "+00:00")), brand, pattern, count)
                for day, hour, brand, pattern, count in records]
        hours = spark.createDataFrame(
            rows, "date string, hour_utc timestamp, brand string, pattern string, site_count long"
        )
    evidence = evaluate_hours(hours, query, covered, partial)
    evidence["source_scope"] = "Consecutive tiles retained in the live detector checkpoint"
    return evidence


def process_request(spark, db, directory):
    """Handle at most one agent request per detection cycle."""
    for request in sorted(directory.glob("*.request")):
        result = request.with_suffix(".result")
        if result.exists():
            continue
        try:
            query = json.loads(request.read_text())
            response = {"evidence": query_checkpoint(spark, db, query)}
        except Exception as error:
            print(f"Investigation {request.stem} failed: {type(error).__name__}", flush=True)
            response = {"error": "Spark evidence request failed"}
        write_json(result, response)
        return True
    return False
