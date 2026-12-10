"""Build the offline dashboard snapshot from repository data and optional Spark output."""
import argparse
import csv
import json
import re
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "processing"))
from domain_detection import WatchlistMatcher, load_watchlist

OUTPUT = ROOT / "dashboard/data.js"
FIELDS = ["name", "brand", "bucket", "match_method", "alias", "matched_token",
          "label_source", "context_signal", "site", "registered_domain", "platform",
          "is_punycode", "first_seen_in_window", "verdict"]
LIMIT = 5000


def findings(path):
    if path is None:
        return None
    import pyarrow.dataset as ds

    dataset = ds.dataset(path, format="parquet")
    sample = dataset.head(LIMIT, columns=FIELDS).to_pylist()
    # spark_detect emits exactly one row per (brand, hostname). Count every row,
    # including brands whose first hit is outside the Findings table preview.
    by_brand = {}
    for batch in dataset.to_batches(columns=["brand", "name"], batch_size=65536):
        for brand, name in zip(batch.column("brand").to_pylist(), batch.column("name").to_pylist()):
            entry = by_brand.setdefault(brand, {"count": 0, "examples": []})
            entry["count"] += 1
            if len(entry["examples"]) < 5:
                entry["examples"].append(name)
    return {"total": sum(item["count"] for item in by_brand.values()), "rows": sample,
            "by_brand": by_brand, "source": Path(path).resolve().name}


def example_lookup(watchlist):
    """Screen a small synthetic corpus using the same matcher as spark_detect."""
    matcher = WatchlistMatcher(load_watchlist(watchlist))
    # All fixture hosts use a single-label suffix and have no subdomains.
    hosts = ("amazon.com", "amazon-login.example", "amaz0n-account.example",
             "amzaon.example", "paypal.com", "paypa1-login.example", "garden.example")
    result = {}
    for name in hosts:
        for hit in matcher.match(name, name.split(".")[0]):
            result.setdefault(hit.brand, []).append(name)
    return {"source": f"Example dataset · {len(hosts)} synthetic observations",
            "by_brand": {brand: {"count": len(names), "examples": names}
                         for brand, names in result.items()}}


def snapshot(path=None, watchlist=ROOT / "reference/brand_watchlist.csv"):
    report = (ROOT / "docs/parsing_runs.md").read_text()
    daily = [{"day": int(day), "count": int(count.replace(",", ""))}
             for day, count in re.findall(r"\| \w{3} Nov (\d+) \| ([\d,]+) \|", report)]
    runs = []
    for line in report.splitlines():
        if re.match(r"\| \d+ \|", line):
            number, window, tiles, entries, certs, duplicates, duration, _ = (
                cell.strip() for cell in line.strip("|").split("|"))
            runs.append(dict(number=int(number), window=window, tiles=int(tiles.replace(",", "")),
                             entries=int(entries.replace(",", "")), certs=int(certs.replace(",", "")),
                             duplicates=duplicates, duration=duration))
    if not daily or not runs or sum(d["count"] for d in daily) != sum(r["certs"] for r in runs):
        raise ValueError("Check the November parsing report: daily counts must equal the run totals.")
    with Path(watchlist).open(encoding="utf-8-sig", newline="") as stream:
        brands = list(csv.DictReader(stream))
    return dict(daily=daily, runs=runs, brands=brands, buckets=Counter(b["bucket"] for b in brands),
                findings=findings(path), example_lookup=example_lookup(watchlist))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--findings", type=Path, help="Local spark_detect Parquet output")
    parser.add_argument("--watchlist", type=Path, default=ROOT / "reference/brand_watchlist.csv",
                        help="Watchlist CSV used by the detector for this run")
    args = parser.parse_args()
    content = json.dumps(snapshot(args.findings, args.watchlist), ensure_ascii=True, default=str, separators=(",", ":"))
    OUTPUT.write_text("const snapshot = " + content + ";\n")
