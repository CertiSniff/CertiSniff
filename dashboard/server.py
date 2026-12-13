"""Serve the CertiSniff analyst workspace on the loopback interface."""

import argparse
from datetime import datetime, timezone
from hmac import compare_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import subprocess
import sqlite3
import threading
import time
from urllib.parse import parse_qs, urlsplit

from feed import read_snapshot
from domain_findings import DEFAULT_INDEX, search_index
from pipeline import RawTelemetry, detector_telemetry
from triage import AnalystState


ROOT = Path(__file__).resolve().parent
FRONTEND = ROOT / "frontend/dist"
ASSETS = {
    "/": ROOT / "static/index.html",
    "/app.js": ROOT / "static/app.js",
    "/styles.css": ROOT / "static/styles.css",
    "/workspace.css": ROOT / "workspace.css",
    "/triage.js": ROOT / "static/triage.js",
    "/workspace-pages.js": ROOT / "static/workspace-pages.js",
    "/intel/": ROOT / "index.html",
    "/intel/workspace.css": ROOT / "workspace.css",
    **{"/intel/" + name: ROOT / name for name in ("app.js", "style.css", "data.js", "assets/orbit.webp")},
}
CLOUD_ROOT = "gs://certisniff-7f3c9a2e8b614d05/results/dashboard"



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


def build_dashboard(historical, live, feed_error, verdicts, investigations=None, domain_evidence=None):
    live = live or {}
    campaigns = {row["campaign_id"]: {**row, "source": "historical"} for row in historical["campaigns"]}
    evidence = (domain_evidence or {}).get("campaigns", {})
    review_window = live.get("campaigns", [])
    review_ids = {row["campaign_id"] for row in review_window}
    for row in [*review_window, *live.get("additional_campaigns", [])]:
        existing = campaigns.get(row["campaign_id"], {})
        campaign = {**existing, **row, "source": "live", "in_review_window": row["campaign_id"] in review_ids}
        archived_sites = evidence.get(row["campaign_id"])
        if "matched_sites" not in campaign and archived_sites:
            campaign.update(matched_sites=sorted(set(archived_sites) | set(row.get("sample_sites", []))),
                            matched_sites_through=domain_evidence.get("data_through"))
        campaigns[row["campaign_id"]] = campaign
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

    updater = live.get("updated_at")
    status = "unavailable" if feed_error else "waiting"
    if updater and not feed_error:
        age = (datetime.now(timezone.utc) - datetime.fromisoformat(updater.replace("Z", "+00:00"))).total_seconds()
        status = "stale" if age > max(300, live.get("poll_seconds", 60) * 3) else "connected"
    current = sorted((row for row in campaigns.values() if row["source"] == "live"),
                     key=lambda row: (row["last_seen"], row["site_count"]), reverse=True)
    archived = sorted((row for row in campaigns.values() if row["source"] == "historical"),
                      key=lambda row: (-row["site_count"], row["campaign_id"]))
    return {
        "run_id": historical["run_id"], "metrics": historical["metrics"],
        "campaigns": current + archived,
        "domains": live.get("domains", []),
        "domain_feed": {"published": "domains" in live, "truncated": live.get("domains_truncated", False)},
        "live": {"status": status, "updated_at": updater, "data_through": live.get("data_through"),
                 "processed_tiles": live.get("processed_tiles"), "campaign_count": live.get("campaign_count"),
                 "retain_hours": live.get("retain_hours"), "review_window_count": len(review_ids)},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", default=8765, type=int)
    parser.add_argument("--historical", type=Path, default=Path("data/dashboard/historical.json"))
    parser.add_argument("--cloud", action="store_true", help="Read the CertiSniff cloud campaign and investigation feeds")
    parser.add_argument("--live-feed", help="Override the campaign snapshot with a local file or gs:// object URI")
    parser.add_argument("--verdicts", type=Path, action="append")
    parser.add_argument("--investigations", type=Path, default=Path("data/investigations"))
    parser.add_argument("--investigation-feed", help="Optional live investigation snapshot URI")
    parser.add_argument("--domain-evidence", type=Path, default=Path("data/dashboard/domain-evidence.json"),
                        help="Optional archive of domain names exported from a detector checkpoint")
    parser.add_argument("--analyst-state", type=Path, default=Path("data/dashboard/analyst.db"),
                        help="SQLite file for the workspace's allowlist and reviewed items")
    parser.add_argument("--domain-findings", type=Path, default=DEFAULT_INDEX,
                        help="Search index built from the original spark_detect Parquet output")
    parser.add_argument("--raw-tiles", help="Cloud Storage raw tile prefix for the live ingestion metrics")
    args = parser.parse_args()
    gateway_token = os.environ.get("CERTISNIFF_GATEWAY_TOKEN")
    if args.host not in {"127.0.0.1", "localhost", "::1"} and not gateway_token:
        parser.error("Set CERTISNIFF_GATEWAY_TOKEN when listening outside loopback.")
    if args.raw_tiles is not None and not args.raw_tiles.startswith("gs://"):
        parser.error("--raw-tiles must be a gs:// URI")
    raw_metrics = RawTelemetry(args.raw_tiles or ("gs://certisniff-7f3c9a2e8b614d05/raw" if args.cloud else None))
    analyst = AnalystState(args.analyst_state)
    try:
        historical = read_snapshot(args.historical)
    except FileNotFoundError:
        historical = {"run_id": None, "metrics": {}, "campaigns": []}
    live_location = args.live_feed or (CLOUD_ROOT + "/live.json" if args.cloud else "data/dashboard/live.json")
    investigation_location = args.investigation_feed or (CLOUD_ROOT + "/investigations.json" if args.cloud else None)
    feed = Feed(live_location)
    investigation_feed = Feed(investigation_location) if investigation_location else None
    directories = args.verdicts or [Path("data/campaign-review/2026-11-22/verdicts"),
                                    Path("data/dashboard/verdicts")]

    class Handler(BaseHTTPRequestHandler):
        def authorize_gateway(self):
            supplied = self.headers.get("X-CertiSniff-Gateway", "")
            if gateway_token and not compare_digest(supplied.encode(), gateway_token.encode()):
                self.send_json(401, {"error": "API gateway authorization required."})
                return False
            return True

        def do_GET(self):
            if not self.authorize_gateway():
                return
            request = urlsplit(self.path)
            route = request.path
            if route == "/api/dashboard":
                try:
                    investigation_error = False
                    investigations = read_investigations(args.investigations)
                    if investigation_feed:
                        snapshot, investigation_error = investigation_feed.read()
                        investigations.update((item["campaign_id"], item)
                                              for item in (snapshot or {}).get("campaigns", []))
                    domain_evidence = read_snapshot(args.domain_evidence) if args.domain_evidence.is_file() else None
                    payload = build_dashboard(historical, *feed.read(), read_verdicts(directories),
                                              investigations, domain_evidence)
                    payload["live"]["investigations_unavailable"] = investigation_error
                    payload["analyst"] = analyst.read()
                    self.send_json(200, payload)
                except (OSError, ValueError, KeyError, sqlite3.Error):
                    self.send_bytes(500, "application/json", b'{"error":"Could not read dashboard data"}')
            elif route == "/api/catalog":
                try:
                    source = (ROOT / "data.js").read_text(encoding="utf-8").strip()
                    self.send_json(200, json.loads(source.removeprefix("const snapshot = ").removesuffix(";")))
                except (OSError, ValueError):
                    self.send_json(500, {"error": "Could not read the watchlist and historical catalog."})
            elif route == "/api/domain-findings":
                try:
                    params = parse_qs(request.query, max_num_fields=32)
                    name = params.get("hostname", [""])[0]
                    brands = params.get("brand", [])
                    detail = params.get("detail") == ["1"] and bool(name and len(brands) == 1)
                    page = max(0, int(params.get("page", ["0"])[0]))
                    rules = () if detail else analyst.read()["allowlist"]
                    self.send_json(200, search_index(args.domain_findings, hostname=name, brands=brands,
                                                    page=page, rules=rules, detail=detail))
                except ValueError:
                    self.send_json(400, {"error": "Invalid domain findings query."})
                except (OSError, sqlite3.Error):
                    self.send_json(500, {"error": "Could not read the domain detector’s batch index."})
            elif route == "/api/pipeline":
                snapshot, error = feed.read()
                detector = detector_telemetry(snapshot, error)
                self.send_json(200, {"ingest": raw_metrics.read(detector["next_tile"]), "detector": detector})
            elif route == "/intel":
                self.send_response(308)
                self.send_header("Location", "/intel/" + ("?" + request.query if request.query else ""))
                self.end_headers()
            elif route == "/" and (FRONTEND / "index.html").is_file():
                self.send_asset(FRONTEND / "index.html")
            elif (parts := route.split("/")) and len(parts) == 3 and parts[1] in {"assets", "fonts"}:
                path = FRONTEND / parts[1] / parts[2]
                if path.is_file() and not path.is_symlink():
                    self.send_asset(path)
                else:
                    self.send_error(404)
            elif route in ASSETS:
                path = ASSETS[route]
                self.send_asset(path)
            else:
                self.send_error(404)

        def do_POST(self):
            if not self.authorize_gateway():
                return
            handlers = {
                "/api/allowlist": analyst.update_allowlist,
                "/api/review": analyst.update_review,
                "/api/cases": analyst.update_case,
            }
            update = handlers.get(urlsplit(self.path).path)
            if update is None:
                self.send_error(404)
                return
            origin = self.headers.get("Origin")
            if (self.headers.get("Sec-Fetch-Site") == "cross-site" or
                    (origin and urlsplit(origin).netloc != self.headers.get("Host"))):
                self.send_json(403, {"error": "Use the analyst workspace to save changes."})
                return
            try:
                if self.headers.get_content_type() != "application/json":
                    raise ValueError("Send a JSON request.")
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 16384:
                    raise ValueError("Invalid request size.")
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError("Expected a JSON object.")
                self.send_json(200, update(data))
            except (ValueError, UnicodeError) as exc:
                self.send_json(400, {"error": str(exc)})
            except (OSError, sqlite3.Error):
                self.send_json(500, {"error": "Could not save the analyst decision."})

        def send_asset(self, path):
            kind = mimetypes.guess_type(path)[0] or "application/octet-stream"
            self.send_bytes(200, kind, path.read_bytes())

        def send_json(self, code, payload):
            self.send_bytes(code, "application/json", json.dumps(payload).encode())

        def send_bytes(self, code, content_type, body):
            self.send_response(code)
            self.send_header("Content-Type", content_type + "; charset=utf-8" if content_type.startswith("text/") or content_type in {"application/json", "application/javascript"} else content_type)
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
