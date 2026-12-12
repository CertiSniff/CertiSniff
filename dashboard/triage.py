"""Persistent analyst decisions for the local CertiSniff workspace."""

from contextlib import closing
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "processing"))
from domain_detection import hostname


CASE_STATES = ("investigating", "resolved")
OUTCOMES = ("suspicious", "legitimate", "inconclusive")
ITEM_PATTERN = re.compile(r"(?:campaign|domain):[^\x00-\x1f]{1,390}")


def case_evidence(item, evidence):
    """Keep a bounded copy of the evidence the local analyst was viewing."""
    if not isinstance(evidence, dict):
        raise ValueError("Open an alert before recording a decision.")
    result = {}
    for key in ("brand", "domain", "campaign_id", "pattern", "match_method", "first_seen", "last_seen",
                "assessment", "assessment_reason", "batch_run", "alias", "matched_token", "label_source"):
        value = evidence.get(key)
        if value is None:
            continue
        limit = 1600 if key == "assessment_reason" else 253
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("The saved alert contains invalid evidence.")
        result[key] = value
    for key in ("site_count", "suffix_count", "observed_hours"):
        value = evidence.get(key)
        if type(value) is int and value >= 0:
            result[key] = value
    if type(evidence.get("context_signal")) is bool:
        result["context_signal"] = evidence["context_signal"]
    brand = result.get("brand", "").strip()
    if not brand or len(brand) > 120:
        raise ValueError("The alert is missing its brand.")
    if item.startswith("domain:"):
        domain = hostname(result.get("domain"))
        if item != f"domain:{brand.lower()}|{domain}" or "campaign_id" in result:
            raise ValueError("The evidence does not match the selected domain.")
    elif item != "campaign:" + result.get("campaign_id", "") or "domain" in result:
        raise ValueError("The evidence does not match the selected campaign.")
    names = evidence.get("sample_sites", [])
    if not isinstance(names, list) or len(names) > 20:
        raise ValueError("Save up to 20 example hostnames.")
    result["sample_sites"] = [hostname(name) for name in names]
    return result


class AnalystState:
    def __init__(self, path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS allowlist (
                    brand TEXT NOT NULL, domain TEXT NOT NULL, reason TEXT NOT NULL,
                    PRIMARY KEY (brand, domain)
                );
                CREATE TABLE IF NOT EXISTS reviewed (item TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS cases (
                    item TEXT PRIMARY KEY, state TEXT NOT NULL, outcome TEXT,
                    evidence TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS case_events (
                    id INTEGER PRIMARY KEY, item TEXT NOT NULL REFERENCES cases(item),
                    state TEXT NOT NULL, outcome TEXT, note TEXT NOT NULL, at TEXT NOT NULL
                );
            """)

    def connect(self):
        db = sqlite3.connect(self.path)
        db.row_factory = sqlite3.Row
        return db

    def read(self):
        with closing(self.connect()) as db, db:
            db.execute("BEGIN")
            cases = {row["item"]: {**dict(row), "evidence": json.loads(row["evidence"]), "events": []}
                     for row in db.execute("SELECT * FROM cases ORDER BY item")}
            for row in db.execute("SELECT item, state, outcome, note, at FROM case_events ORDER BY id DESC"):
                cases[row["item"]]["events"].append(dict(row))
            return {
                "cases": cases,
                "allowlist": [dict(row) for row in db.execute(
                    "SELECT brand, domain, reason FROM allowlist ORDER BY brand, domain")],
                "reviewed": [row["item"] for row in db.execute("SELECT item FROM reviewed ORDER BY item")],
            }

    def update_allowlist(self, data):
        brand = data.get("brand")
        reason = data.get("reason", "")
        action = data.get("action")
        if not isinstance(brand, str) or not brand.strip() or len(brand) > 120:
            raise ValueError("Enter the monitored brand.")
        if action not in ("add", "remove") or not isinstance(reason, str) or len(reason) > 300:
            raise ValueError("Use a reason of up to 300 characters.")
        domain = hostname(data.get("domain"))
        with closing(self.connect()) as db, db:
            if action == "add":
                if not reason.strip():
                    raise ValueError("Enter why this domain is legitimate for this brand.")
                db.execute("""
                    INSERT INTO allowlist VALUES (?, ?, ?)
                    ON CONFLICT(brand, domain) DO UPDATE SET reason = excluded.reason
                """, (brand.strip().casefold(), domain, reason.strip()))
            else:
                db.execute("DELETE FROM allowlist WHERE brand = ? AND domain = ?",
                           (brand.strip().casefold(), domain))
        return self.read()

    def update_review(self, data):
        item, reviewed = data.get("item"), data.get("reviewed")
        if not isinstance(item, str) or not re.fullmatch(r"(?:campaign|domain):[^\x00-\x1f]{1,390}", item):
            raise ValueError("Select an item to review.")
        if not isinstance(reviewed, bool):
            raise ValueError("Choose a review status.")
        with closing(self.connect()) as db, db:
            if reviewed:
                db.execute("INSERT OR IGNORE INTO reviewed VALUES (?)", (item,))
            else:
                db.execute("DELETE FROM reviewed WHERE item = ?", (item,))
        return self.read()

    def update_case(self, data):
        item, state = data.get("item"), data.get("state")
        outcome, note = data.get("outcome"), data.get("note", "")
        if not isinstance(item, str) or not ITEM_PATTERN.fullmatch(item) or state not in CASE_STATES:
            raise ValueError("Choose a valid alert and case status.")
        if not isinstance(note, str) or len(note) > 1200:
            raise ValueError("Keep the investigation note to 1,200 characters.")
        if state == "resolved":
            if outcome not in OUTCOMES or not note.strip():
                raise ValueError("Choose an outcome and enter the reason for your decision.")
        else:
            outcome = None
        evidence = case_evidence(item, data.get("evidence"))
        at = datetime.now(timezone.utc).isoformat()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT state, outcome FROM cases WHERE item = ?", (item,)).fetchone()
            latest = db.execute("SELECT note FROM case_events WHERE item = ? ORDER BY id DESC LIMIT 1",
                                (item,)).fetchone()
            if not current or tuple(current) != (state, outcome) or not latest or latest["note"] != note.strip():
                db.execute("""
                    INSERT INTO cases VALUES (?, ?, ?, ?)
                    ON CONFLICT(item) DO UPDATE SET state = excluded.state, outcome = excluded.outcome,
                        evidence = excluded.evidence
                """, (item, state, outcome, json.dumps(evidence)))
                db.execute("INSERT INTO case_events (item, state, outcome, note, at) VALUES (?, ?, ?, ?, ?)",
                           (item, state, outcome, note.strip(), at))
                db.execute("DELETE FROM reviewed WHERE item = ?", (item,))
        return self.read()
