"""Review live campaign aggregates with Gemini and request evidence from the Spark driver."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from .investigate_campaigns import ModelDeferred, advance, enqueue_case
from .live_evidence import LiveEvidence, write_json


MODEL = os.getenv("CERTISNIFF_GEMINI_MODEL", "gemini-3.5-flash-lite")
ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
EVIDENCE_FIELDS = ("campaign_id", "date", "brand", "pattern", "site_count", "suffix_count",
                   "first_seen", "last_seen", "hour_utc")


class Gemini:
    def __init__(self, key):
        self.key = key

    def send(self, payload):
        payload["messages"][0]["content"] += (
            "\nThis is a live investigation. Only recent consecutive CT tiles are available. "
            "Zero matches on a partially covered date provide limited evidence. "
            "Use same_utc_hour_sites to assess time overlap. A same-day pattern match alone "
            "cannot establish synchronization. A site count measures distinct sites, "
            "and CT observation times cannot establish issuance times or operator identity."
        )
        payload["max_completion_tokens"] = 4096
        request = Request(ENDPOINT, data=json.dumps(payload).encode(), headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json",
        })
        try:
            with urlopen(request, timeout=100) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code == 429:
                raise ModelDeferred("Gemini quota limit", 900) from error
            raise ModelDeferred(f"Gemini API returned HTTP {error.code}", 300) from error
        except (URLError, TimeoutError) as error:
            raise ModelDeferred("Gemini connection timed out", 120) from error


def case_feed(paths, status, retry_at, active_ids):
    cases = []
    for path in paths:
        state = json.loads(path.read_text())
        campaign = state["campaign"]
        if campaign["campaign_id"] not in active_ids:
            continue
        cases.append({
            "campaign_id": campaign["campaign_id"], "site_count": campaign["site_count"],
            "status": state["status"], "steps": state["steps"], "verdict": state.get("verdict"),
            "model": state.get("model", MODEL), "model_calls": state["model_calls"],
            "provider_status": status if state["status"] == "waiting_for_model" else None,
        })
    return {
        "updated_at": datetime.now(timezone.utc).isoformat(), "campaigns": cases, "model": MODEL,
        "status": status, "retry_at": datetime.fromtimestamp(retry_at, timezone.utc).isoformat()
        if retry_at > time.time() else None,
    }


def run_cycle(args, backend, client, service):
    snapshot = json.loads(args.live_feed.read_text())
    candidates = [{key: row[key] for key in EVIDENCE_FIELDS} for row in snapshot["campaigns"]]
    paths = [enqueue_case(args.state / "cases", candidate) for candidate in candidates]
    active_ids = {row["campaign_id"] for row in candidates}

    def publish():
        feedback = case_feed(paths, service["status"], service["retry_at"], active_ids)
        write_json(args.state / "investigations.json", feedback)
        subprocess.run(["gcloud", "storage", "cp", "--quiet", str(args.state / "investigations.json"),
                        args.output], check=True, timeout=45, stdout=subprocess.DEVNULL)

    # Show pending cases and quota status independently of the next provider response.
    publish()
    for path in paths:
        state = json.loads(path.read_text())
        if state["status"] == "complete":
            continue
        if state["status"] in {"ready", "waiting_for_model"} and time.time() < service["retry_at"]:
            continue
        previous_status = state["status"]
        try:
            state = advance(path, client.send, backend, MODEL, args.max_jobs)
            if previous_status in {"ready", "waiting_for_model"} and service["retry_at"]:
                service.update(status="running", retry_at=0)
                write_json(args.state / "provider.json", service)
        except ModelDeferred as error:
            service.update(status=str(error), retry_at=time.time() + error.retry_after)
            write_json(args.state / "provider.json", service)
            print(str(error), flush=True)
            publish()
            break
        except RuntimeError as error:
            # A truncated generation still counts toward the controller's turn limit.
            print(str(error), flush=True)
        else:
            if state["status"] != previous_status:
                print(f"{state['campaign']['campaign_id'][:12]}: {state['status']}", flush=True)
                publish()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live-feed", type=Path, required=True)
    parser.add_argument("--state", type=Path, required=True)
    parser.add_argument("--output", required=True, help="Private GCS investigation snapshot")
    parser.add_argument("--poll-seconds", type=int, default=30)
    parser.add_argument("--max-jobs", type=int, default=6)
    args = parser.parse_args()
    if args.poll_seconds < 5 or not 1 <= args.max_jobs <= 30 or not args.output.startswith("gs://"):
        parser.error("Use a GCS output, a poll interval ≥5 seconds, and a job limit of 1–30")

    key = (Path(os.environ["CREDENTIALS_DIRECTORY"]) / "gemini_key").read_text().strip()
    if not key:
        raise RuntimeError("Gemini credential is empty")
    args.state.mkdir(parents=True, exist_ok=True)
    (args.state / "cases").mkdir(exist_ok=True)
    backend = LiveEvidence(args.state / "requests")
    client = Gemini(key)
    provider = args.state / "provider.json"
    saved_provider = json.loads(provider.read_text()) if provider.exists() else {}
    service = (saved_provider if saved_provider.get("model") == MODEL
               else {"status": "running", "retry_at": 0, "model": MODEL})
    print(f"{MODEL} live investigation service started", flush=True)
    while True:
        try:
            run_cycle(args, backend, client, service)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
            print(f"Live investigation cycle retry: {type(error).__name__}", flush=True)
        time.sleep(args.poll_seconds)


if __name__ == "__main__":
    main()
