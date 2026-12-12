"""Dashboard telemetry for raw CT uploads and the live Spark detector."""

from datetime import datetime, timedelta, timezone
import json
import subprocess
import threading
import time


ENTRIES_PER_TILE = 256
WINDOW_MINUTES = 30
BIN_MINUTES = 5


def raw_prefixes(cursor):
    """Probe bounded tile folders around the current detector checkpoint."""
    folder = cursor // 1000
    for index in range(max(0, folder - 3), folder + 2):
        if index == 0:
            yield ""
            continue
        digits = f"{index:03d}"
        digits = digits.zfill((len(digits) + 2) // 3 * 3)
        yield "/".join("x" + digits[start:start + 3] for start in range(0, len(digits), 3))


def cloud_objects(location, cursor):
    root = location.rstrip("/") + "/"
    urls = [root + (prefix + "/" if prefix else "") + "*.bin.gz" for prefix in raw_prefixes(cursor)]
    result = subprocess.run(["gcloud", "storage", "ls", "--json", "--quiet", *urls],
                            capture_output=True, text=True, timeout=15)
    # When a future tile folder is still empty, gcloud returns JSON for the other
    # folders but exits with code 1. Errors such as access denial are distinct.
    if result.returncode and result.stderr.strip() != "ERROR: (gcloud.storage.ls) One or more URLs matched no objects.":
        result.check_returncode()
    # gcloud emits a separate JSON array for each matching URI pattern.
    return object_metadata(result.stdout)


def object_metadata(stdout):
    decoder = json.JSONDecoder()
    offset = 0
    while offset < len(stdout):
        if stdout[offset].isspace():
            offset += 1
            continue
        objects, offset = decoder.raw_decode(stdout, offset)
        for obj in objects:
            if obj.get("type") == "cloud_object":
                yield obj["metadata"]


def summarize_uploads(objects, now):
    """Summarize immutable full tiles by their Cloud Storage creation times."""
    start = now - timedelta(minutes=WINDOW_MINUTES)
    recent = now - timedelta(minutes=15)
    bins = [0] * (WINDOW_MINUTES // BIN_MINUTES)
    recent_tiles = recent_bytes = 0
    latest = None
    seen = set()
    for row in objects:
        if row["name"] in seen:
            continue
        seen.add(row["name"])
        stamp = datetime.fromisoformat(row["timeCreated"].replace("Z", "+00:00"))
        if stamp > now:
            continue
        latest = stamp if latest is None else max(stamp, latest)
        if start < stamp <= now:
            index = min(int((stamp - start).total_seconds() // (60 * BIN_MINUTES)), len(bins) - 1)
            bins[index] += ENTRIES_PER_TILE
        if recent < stamp:
            recent_tiles += 1
            recent_bytes += int(row["size"])
    return {
        "sampled_at": now.isoformat(),
        "last_uploaded_at": latest.isoformat() if latest else None,
        "tiles_15m": recent_tiles,
        "entries_15m": ENTRIES_PER_TILE * recent_tiles,
        "compressed_bytes_15m": recent_bytes,
        "intervals": [
            {"from": (start + timedelta(minutes=i * BIN_MINUTES)).isoformat(), "entries": count}
            for i, count in enumerate(bins)
        ],
    }


class RawTelemetry:
    def __init__(self, location):
        self.location = location
        self.expires = 0
        self.status = "waiting"
        self.latest = {}
        self.lock = threading.Lock()

    def read(self, cursor):
        if self.location is None:
            return {"status": "unconfigured"}
        if not isinstance(cursor, int):
            return {"status": "waiting"}
        with self.lock:
            if time.monotonic() >= self.expires:
                try:
                    observed_at = datetime.now(timezone.utc)
                    self.latest = summarize_uploads(cloud_objects(self.location, cursor), observed_at)
                    self.status = "available"
                except (OSError, ValueError, KeyError, subprocess.SubprocessError):
                    self.status = "unavailable"
                self.expires = time.monotonic() + 60
            return {"status": self.status, **self.latest}


def detector_telemetry(snapshot, feed_error):
    snapshot = snapshot or {}
    durable_batches = snapshot.get("pipeline_batches") or []
    batch = {**(snapshot.get("last_batch") or {}), **(durable_batches[0] if durable_batches else {})}
    return {
        "status": "unavailable" if feed_error else "available" if snapshot else "waiting",
        "updated_at": snapshot.get("updated_at"),
        "data_through": snapshot.get("data_through"),
        "next_tile": snapshot.get("next_tile"),
        "processed_tiles": snapshot.get("processed_tiles"),
        "last_batch": batch,
        "input_entry_capacity": batch["tiles"] * ENTRIES_PER_TILE if isinstance(batch.get("tiles"), int) else None,
        "batches": durable_batches,
    }
