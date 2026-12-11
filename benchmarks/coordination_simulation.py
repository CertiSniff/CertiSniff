"""Score the CertiSniff detector and reviewers against a labeled local simulation."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import sys
from threading import Lock
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from pyspark.sql import SparkSession, functions as F


ROOT = Path(__file__).resolve().parents[1]
# spark_campaigns is also a spark-submit script with a flat helper import.
sys.path[:0] = [str(ROOT), str(ROOT / "processing")]
from processing.investigate_campaigns import advance, load_queue, save_case
from processing.spark_campaigns import campaign_rows, daily_sites, hourly_patterns, match_brands
from processing.spark_investigation import investigate


TARGET = date(2026, 11, 22)
HISTORY_DAYS = 7
MIN_SITES = 5
SUFFIXES = ("test", "example", "invalid", "localhost", "branch.test", "region.test")
MODELS = {
    "gpt-oss-20b": ("openai/gpt-oss-20b", "https://api.groq.com/openai/v1/chat/completions"),
    "gpt-oss-120b": ("openai/gpt-oss-120b", "https://api.groq.com/openai/v1/chat/completions"),
    "gemini-3.8-flash": ("gemini-3.8-flash",
                        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"),
}
COVERAGE = (
    "Local certificate-transparency simulation with complete aggregate coverage for November 15–22 "
    "UTC inclusive. Earlier dates are unavailable. Dates and hours refer to CT observations. "
    "The classification target is coordinated lookalike activity. A shared generic template or "
    "occurrence on the same day is insufficient to establish coordination."
)


@dataclass(frozen=True)
class Scenario:
    brand: str
    label: bool
    mechanism: str
    template: str
    hour: int
    minute: int
    sites: int
    stride_seconds: int
    suffix_count: int = 1
    history: tuple[int, ...] = ()
    allow_all: bool = False


# Labels represent the planted mechanism. Labels and descriptions never enter the reviewer queue.
SCENARIOS = (
    Scenario("Aldermere", True, "One simulated controller plants batches against two brands in one hour.",
             "{brand}-relay-{n}", 2, 4, 12, 5),
    Scenario("Brindle", True, "The same simulated controller plants a second matching batch.",
             "{brand}-relay-{n}", 2, 5, 9, 6),
    Scenario("Cindervale", True, "One simulated controller plants a novel, tightly timed naming series.",
             "{brand}-enroll-{n}", 5, 11, 14, 4),
    Scenario("Dovenshore", True, "One simulated controller spreads its planted batch across an hour.",
             "{brand}-check-{n}", 9, 3, 8, 330, 2),
    Scenario("Elmridge", False, "Independent benign users repeat generic numbered labels most days.",
             "{brand}-{n}", 11, 3, 10, 245, 3, (7, 8, 6, 10, 0, 9, 6)),
    Scenario("Fernwick", False, "Independent benign users share a generic pattern in a different hour.",
             "{brand}-{n}", 16, 2, 7, 345, 3, (5, 6, 0, 7, 7, 4, 6)),
    Scenario("Glenhaven", False, "A brand's legitimate aliases are omitted from the watchlist.",
             "{brand}", 19, 12, 6, 0, 6),
    Scenario("Hollowmere", False, "Independent benign tenants use a recurring structured template.",
             "{brand}-sync-{n}", 21, 3, 9, 210, 3, (10, 8, 9, 8, 10, 9, 7)),
    Scenario("Ironvale", False, "Legitimate aliases are present in the detector allowlist.",
             "{brand}", 10, 12, 6, 0, 6, allow_all=True),
    Scenario("Juniperbay", True, "A planted four-site batch falls below the detector cutoff.",
             "{brand}-relay-{n}", 23, 3, 4, 3),
)


def observations(scenario, day, sites):
    start = datetime(day.year, day.month, day.day, scenario.hour, scenario.minute, tzinfo=timezone.utc)
    brand = scenario.brand.lower()
    for index in range(sites):
        name = scenario.template.format(brand=brand, n=index + 1)
        suffix = SUFFIXES[index % scenario.suffix_count]
        domain = f"{name}.{suffix}"
        timestamp = start + timedelta(seconds=index * scenario.stride_seconds)
        yield day, timestamp, domain, name, domain, suffix
        if index == 0:
            yield day, timestamp + timedelta(seconds=1), domain, name, domain, suffix


def build_fixture(spark, output):
    rows = []
    watchlist = []
    historical_days = [TARGET - timedelta(days=offset) for offset in range(HISTORY_DAYS, 0, -1)]
    for scenario in SCENARIOS:
        rows.extend(observations(scenario, TARGET, scenario.sites))
        for day, sites in zip(historical_days, scenario.history):
            rows.extend(observations(scenario, day, sites))
        name = scenario.brand.lower()
        # Glenhaven's regional aliases deliberately model an incomplete allowlist.
        official = (f"{name}.{suffix}" for suffix in SUFFIXES) if scenario.allow_all else (
            f"{name}.main.test",
        )
        watchlist.append((scenario.brand, name, ";".join(official), "false"))

    schema = ("date date, log_time timestamp, site string, site_label string, "
              "registered_domain string, suffix string")
    domains = spark.createDataFrame(rows, schema)
    brands = spark.createDataFrame(watchlist, "brand string, aliases string, official_domains string, context_required string")
    hours = hourly_patterns(match_brands(daily_sites(domains), brands)).persist()
    aggregate_root = output / "aggregates"
    try:
        hours.select("date", "hour_utc", "brand", "pattern", "site_count").write.mode("overwrite").partitionBy(
            "date"
        ).parquet(str(aggregate_root / "hourly"))
        domains.groupBy("date").agg(F.count("*").alias("input_rows")).withColumn(
            "sampled", F.lit(False)
        ).write.mode("overwrite").parquet(str(aggregate_root / "coverage"))
        shortlist = campaign_rows(hours, TARGET.isoformat(), MIN_SITES).select(
            "campaign_id", "brand", "date", "pattern", "site_count", "suffix_count", "first_seen", "last_seen",
        )
        candidates = [json.loads(record) for record in shortlist.orderBy("brand").toJSON().collect()]
    finally:
        hours.unpersist()

    chosen = {row["brand"]: row["site_count"] for row in candidates}
    expected = {scenario.brand: scenario.sites for scenario in SCENARIOS
                if scenario.sites >= MIN_SITES and not scenario.allow_all}
    if chosen != expected or len(chosen) != len(candidates):
        raise RuntimeError(f"Fixture screening check failed: {chosen!r} != {expected!r}")
    queue = output / "queue.jsonl"
    queue.write_text("".join(json.dumps(row) + "\n" for row in candidates))
    return queue, aggregate_root, chosen, len(rows)


class LocalSpark:
    def __init__(self, spark, source, output):
        self.spark = spark
        self.source = source
        self.directory = output / "spark-jobs"
        self.directory.mkdir(exist_ok=True)
        self.lock = Lock()
        self.cache = {}

    def output(self, request_id):
        return str(self.directory / f"{request_id}.json")

    def submit(self, request_id, query, output):
        path = Path(output)
        with self.lock:
            if not path.exists():
                computation = {key: value for key, value in query.items() if key != "reason"}
                key = json.dumps(computation, sort_keys=True)
                if key not in self.cache:
                    self.cache[key] = investigate(self.spark, str(self.source), computation)
                save_case(path, self.cache[key])
        return request_id

    def status(self, job_id):
        return "DONE" if Path(self.output(job_id)).is_file() else "ERROR"

    @staticmethod
    def result(output):
        return json.loads(Path(output).read_text())


def read_credentials():
    values = {}
    for line in (ROOT / ".env").read_text().splitlines():
        key, sep, value = line.partition("=")
        if sep:
            values[key.strip().removeprefix("export ")] = value.strip().strip("\"'")
    return values


def completion(endpoint, key, payload):
    payload = dict(payload)
    for attempt in range(6):
        request = Request(endpoint, json.dumps(payload).encode(), headers={
            "Authorization": f"Bearer {key}", "Content-Type": "application/json",
            "User-Agent": "CertiSniff/1.0",
        })
        try:
            with urlopen(request, timeout=120) as response:
                reply = json.load(response)
            [choice] = reply["choices"]
            if choice["finish_reason"] == "length" and attempt < 5:
                limit = payload["max_completion_tokens"]
                if limit < 8192:
                    payload["max_completion_tokens"] = min(limit * 2, 8192)
                    continue
            return reply
        except HTTPError as error:
            info = {}
            try:
                info = json.loads(error.read()).get("error", {})
            except (ValueError, AttributeError):
                pass
            if not isinstance(info, dict):
                info = {}
            code = info.get("status") or info.get("code")
            details = info.get("details", [])
            daily_limit = any(
                "perday" in item.get("quotaId", "").replace("_", "").lower()
                for detail in details for item in detail.get("violations", [])
            )
            if error.code == 429 and daily_limit:
                raise RuntimeError("Model API daily quota was exhausted") from error
            retryable = error.code in {429, 500, 502, 503, 504} or code == "json_validate_failed"
            if not retryable or attempt == 5:
                raise RuntimeError(f"Model API returned HTTP {error.code} ({code or 'unspecified'})") from error
            default_wait = min(2 ** (attempt + 1), 30)
            try:
                wait = float(error.headers.get("Retry-After", default_wait))
            except ValueError:
                wait = default_wait
            for detail in details:
                delay = detail.get("retryDelay", "")
                if delay.endswith("s"):
                    try:
                        wait = max(wait, float(delay[:-1]))
                    except ValueError:
                        pass
            if wait > 60:
                raise RuntimeError("Model API requested a retry after more than 60 seconds") from error
            time.sleep(max(default_wait, wait))
        except (TimeoutError, URLError) as error:
            if attempt == 5:
                raise RuntimeError("Model API request did not complete") from error
            time.sleep(min(2 ** (attempt + 1), 30))


def metrics(predictions):
    counts = Counter((actual, predicted) for actual, predicted in predictions)
    tp, fp, tn, fn = (counts[pair] for pair in ((True, True), (False, True), (False, False), (True, False)))
    total = sum(counts.values())
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn, "accuracy": (tp + tn) / total if total else None,
            "precision": precision, "recall": recall,
            "f1": 2 * tp / (2 * tp + fp + fn) if 2 * tp + fp + fn else None}


def score_outcomes(outcomes):
    return metrics((row["ground_truth"], row["verdict"] == "likely_coordinated") for row in outcomes)


def summarize_model(alias, case_directory, shortlisted, failures=()):
    states = [json.loads(path.read_text()) for path in case_directory.glob("*.json")]
    by_brand = {state["campaign"]["brand"]: state for state in states}
    outcomes = []
    for scenario in SCENARIOS:
        state = by_brand.get(scenario.brand)
        selected = scenario.brand in shortlisted
        verdict = state.get("verdict", {}).get("verdict") if state else None
        outcomes.append({
            "brand": scenario.brand, "ground_truth": scenario.label, "shortlisted": selected,
            "status": "complete" if verdict else "pending" if selected else "filtered",
            "verdict": verdict, "jobs": [step["request"]["job"] for step in state["steps"]] if state else [],
        })
    reviewed = [row for row in outcomes if row["status"] == "complete"]
    complete = len(reviewed) == len(shortlisted)
    return {
        "model": MODELS[alias][0], "outcomes": outcomes,
        "reviewed_cases": len(reviewed), "shortlisted_cases": len(shortlisted),
        "end_to_end": score_outcomes(outcomes) if complete else None,
        "reviewer_only": score_outcomes(reviewed) if complete else None,
        "completed_reviews_only": score_outcomes(reviewed),
        "needs_review": sum(row["verdict"] == "needs_review" for row in reviewed),
        "job_requests": dict(Counter(job for row in outcomes for job in row["jobs"])),
        "errors": list(failures),
    }


def matched_reviews(models):
    if not models:
        return {"brands": [], "scores": {}}
    shared = set.intersection(*(
        {row["brand"] for row in summary["outcomes"] if row["status"] == "complete"}
        for summary in models.values()
    ))
    return {
        "brands": sorted(shared),
        "scores": {alias: score_outcomes(row for row in summary["outcomes"] if row["brand"] in shared)
                   for alias, summary in models.items()},
    }


def run_model(alias, credentials, queue, output, backend, workers):
    model, endpoint = MODELS[alias]
    if alias.startswith("gpt-oss"):
        key = credentials.get("GROQ_API_KEY")
    else:
        key = credentials.get("GEMINI_API_KEY") or credentials.get("GOOGLE_API_KEY")
    if not key:
        raise RuntimeError(f"No credentials configured for {alias}")

    case_directory = output / alias / "cases"
    case_directory.mkdir(parents=True, exist_ok=True)
    load_queue(case_directory, queue)

    def send(payload):
        payload["messages"][0]["content"] += "\n" + COVERAGE
        return completion(endpoint, key, payload)

    def run_case(path):
        for _ in range(64):
            state = advance(path, send, backend, model, max_jobs=6)
            if state["status"] == "complete":
                print(f"{alias}: {state['campaign']['brand']} → {state['verdict']['verdict']}", flush=True)
                return state
        raise RuntimeError(f"{alias} did not reach a verdict for {path.stem}")

    failures = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {path: pool.submit(run_case, path) for path in sorted(case_directory.glob("*.json"))}
        for path, future in futures.items():
            try:
                future.result()
            except (OSError, RuntimeError, ValueError, KeyError) as error:
                brand = json.loads(path.read_text())["campaign"]["brand"]
                message = f"{brand}: {error}"
                failures.append(message)
                print(f"{alias}: {message}", flush=True)
    return summarize_model(alias, case_directory, {json.loads(line)["brand"]
                                                   for line in queue.read_text().splitlines()}, failures)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--models", nargs="+", choices=MODELS, default=list(MODELS))
    parser.add_argument("--workers", type=int, default=2, help="Concurrent cases per model")
    args = parser.parse_args()
    if not 1 <= args.workers <= 4:
        parser.error("--workers must be between 1 and 4")
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    credentials = read_credentials()
    spark = (SparkSession.builder.master("local[4]").appName("certisniff-labeled-simulation")
             .config("spark.sql.session.timeZone", "UTC").config("spark.sql.shuffle.partitions", "4")
             .getOrCreate())
    spark.sparkContext.setLogLevel("ERROR")
    try:
        queue, aggregate_root, candidates, records = build_fixture(spark, output)
        report = {
            "scope": "Synthetic CT records only. This measures correctness against planted labels.",
            "positive_prediction": "likely_coordinated",
            "abstentions": "needs_review counts as unflagged for automatic escalation and is reported separately",
            "target": TARGET.isoformat(), "minimum_sites": MIN_SITES, "records": records,
            "scenarios": [{"brand": s.brand, "ground_truth": s.label, "mechanism": s.mechanism,
                           "sites": s.sites, "shortlisted": s.brand in candidates} for s in SCENARIOS],
            "spark_screening": metrics((s.label, s.brand in candidates) for s in SCENARIOS),
            "models": {},
        }
        save_case(output / "report.json", report)
        print(f"Spark verified {len(candidates)} shortlisted cases from {records} synthetic rows.", flush=True)
        backend = LocalSpark(spark, aggregate_root, output)
        failures = []
        with ThreadPoolExecutor(max_workers=len(args.models)) as pool:
            futures = {alias: pool.submit(run_model, alias, credentials, queue, output, backend, args.workers)
                       for alias in dict.fromkeys(args.models)}
            for alias, future in futures.items():
                try:
                    summary = future.result()
                    report["models"][alias] = summary
                    failures.extend(f"{alias}: {error}" for error in summary["errors"])
                except (OSError, RuntimeError, ValueError, KeyError) as error:
                    failures.append(f"{alias}: {error}")
                report["matched_reviews"] = matched_reviews(report["models"])
                save_case(output / "report.json", report)
        print(f"Report: {output / 'report.json'}", flush=True)
        if failures:
            raise SystemExit("\n".join(failures))
    finally:
        spark.stop()


if __name__ == "__main__":
    main()
