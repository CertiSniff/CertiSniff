"""Serve CertiSniff's campaign dashboard and feed on the loopback interface."""

import argparse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import threading
import time
from urllib.parse import urlsplit

from feed import read_snapshot


ROOT = Path(__file__).resolve().parent
ASSETS = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
          "/styles.css": ("styles.css", "text/css")}


class Feed:
    def __init__(self, location):
        self.location = location
        self.value = None
        self.error = False
        self.expires = 0
        self.lock = threading.Lock()

    def read(self):
        with self.lock:
            if time.monotonic() >= self.expires:
                try:
                    snapshot = read_snapshot(self.location)
                    if not isinstance(snapshot.get("campaigns"), list) or not snapshot.get("updated_at"):
                        raise ValueError("Invalid live snapshot")
                    datetime.fromisoformat(snapshot["updated_at"].replace("Z", "+00:00"))
                    self.value, self.error = snapshot, False
                except FileNotFoundError:
                    self.value, self.error = None, False
                except (OSError, ValueError, subprocess.SubprocessError):
                    self.error = True
                self.expires = time.monotonic() + (15 if str(self.location).startswith("gs://") else 2)
            return self.value, self.error


def read_verdicts(directories):
    verdicts = {}
    paths = [path for directory in directories for path in directory.glob("*.json")]
    for path in sorted(paths, key=lambda item: item.stat().st_mtime):
        verdict = json.loads(path.read_text())
        verdicts[verdict["campaign_id"]] = verdict
    return verdicts


def read_investigations(directory):
    cases = {}
    for path in directory.glob("*.json"):
        case = json.loads(path.read_text())
        cases[case["campaign"]["campaign_id"]] = {
            "status": case["status"], "steps": case["steps"], "verdict": case.get("verdict"),
        }
    return cases


def build_dashboard(historical, live, feed_error, verdicts, investigations=None):
    campaigns = {row["campaign_id"]: {**row, "source": "historical"} for row in historical["campaigns"]}
    for row in (live or {}).get("campaigns", []):
        existing = campaigns.get(row["campaign_id"], {})
        campaigns[row["campaign_id"]] = {**existing, **row, "source": "live"}
    for campaign in campaigns.values():
        case = (investigations or {}).get(campaign["campaign_id"])
        if case:
            campaign["investigation"] = case
        verdict = verdicts.get(campaign["campaign_id"])
        if verdict:
            campaign["review"] = {field: verdict.get(field) for field in (
                "verdict", "reason", "uncertainty", "evidence_ids", "model", "model_calls", "pattern_history",
            )}
            if verdict.get("evidence") and verdict["evidence"][0].get("distinct_sites") != campaign["site_count"]:
                campaign["review"]["previous_snapshot"] = True

    updater = (live or {}).get("updated_at")
    status = "unavailable" if feed_error else "waiting"
    if updater and not feed_error:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(updater.replace("Z", "+00:00"))).total_seconds()
        status = "stale" if age > max(300, (live or {}).get("poll_seconds", 60) * 3) else "connected"
    current = sorted((row for row in campaigns.values() if row["source"] == "live"),
                     key=lambda row: (row["last_seen"], row["site_count"]), reverse=True)
    archived = sorted((row for row in campaigns.values() if row["source"] == "historical"),
                      key=lambda row: (-row["site_count"], row["campaign_id"]))
    return {
        "run_id": historical["run_id"], "metrics": historical["metrics"],
        "campaigns": current + archived,
        "live": {"status": status, "updated_at": updater, "data_through": (live or {}).get("data_through"),
                 "processed_tiles": (live or {}).get("processed_tiles")},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--historical", type=Path, default=Path("data/dashboard/historical.json"))
    parser.add_argument("--live-feed", default="data/dashboard/live.json", help="local file or gs:// object URI")
    parser.add_argument("--verdicts", type=Path, action="append")
    parser.add_argument("--investigations", type=Path, default=Path("data/investigations"))
    parser.add_argument("--investigation-feed", help="Optional live investigation snapshot URI")
    args = parser.parse_args()
    historical = read_snapshot(args.historical)
    feed = Feed(args.live_feed)
    investigation_feed = Feed(args.investigation_feed) if args.investigation_feed else None
    directories = args.verdicts or [Path("data/campaign-review/2026-11-22/verdicts"),
                                    Path("data/dashboard/verdicts")]

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            route = urlsplit(self.path).path
            if route == "/api/dashboard":
                try:
                    investigations = read_investigations(args.investigations)
                    if investigation_feed:
                        snapshot, _ = investigation_feed.read()
                        investigations.update((item["campaign_id"], item)
                                              for item in (snapshot or {}).get("campaigns", []))
                    payload = build_dashboard(historical, *feed.read(), read_verdicts(directories),
                                              investigations)
                    self.send_bytes(200, "application/json", json.dumps(payload).encode())
                except (OSError, ValueError, KeyError):
                    self.send_bytes(500, "application/json", b'{"error":"Could not read dashboard data"}')
            elif route in ASSETS:
                name, kind = ASSETS[route]
                self.send_bytes(200, kind, (ROOT / "static" / name).read_bytes())
            else:
                self.send_error(404)

        def send_bytes(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)

    with ThreadingHTTPServer((args.host, args.port), Handler) as server:
        print(f"CertiSniff dashboard at http://{args.host}:{server.server_port}/", flush=True)
        server.serve_forever()


if __name__ == "__main__":
    main()
