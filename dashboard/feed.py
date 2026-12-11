"""Read and atomically publish the small JSON snapshots used by the dashboard."""

import json
import os
from pathlib import Path
import subprocess
from tempfile import NamedTemporaryFile


def read_snapshot(location):
    if str(location).startswith("gs://"):
        result = subprocess.run(
            ["gcloud", "storage", "cat", str(location), "--quiet"],
            capture_output=True, text=True, check=True, timeout=15,
        )
        return json.loads(result.stdout)
    return json.loads(Path(location).read_text())


def write_snapshot(path, snapshot):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
        try:
            json.dump(snapshot, handle, ensure_ascii=False, separators=(",", ":"))
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)
