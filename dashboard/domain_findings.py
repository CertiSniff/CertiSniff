"""Index the original spark_detect Parquet output for read-only dashboard search."""

import argparse
from contextlib import closing
from pathlib import Path
import sqlite3
from tempfile import NamedTemporaryFile

DEFAULT_INDEX = Path("data/dashboard/domain-findings.db")
PAGE_SIZE = 15
FIELDS = ("name", "brand", "alias", "matched_token", "match_method",
          "label_source", "context_signal", "first_seen_in_window")


def build_index(source, output):
    import pyarrow.dataset as ds

    parts = sorted(source.rglob("*.parquet")) if source.is_dir() else [source]
    if not parts:
        raise ValueError(f"No Parquet files in {source}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".tmp", delete=False) as pending:
        temp = Path(pending.name)
    try:
        with closing(sqlite3.connect(temp)) as db, db:
            db.executescript("""
                CREATE TABLE run (name TEXT NOT NULL);
                CREATE TABLE findings (
                    name TEXT NOT NULL, brand TEXT NOT NULL, brand_key TEXT NOT NULL,
                    alias TEXT, matched_token TEXT, match_method TEXT,
                    label_source TEXT, context_signal INTEGER, first_seen_in_window TEXT
                );
            """)
            db.execute("INSERT INTO run VALUES (?)", (source.name,))
            for batch in ds.dataset(parts, format="parquet").to_batches(columns=list(FIELDS)):
                rows = zip(*(column.to_pylist() for column in batch.columns))
                db.executemany("INSERT INTO findings VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", (
                    (name.lower(), brand, brand.strip().lower(), alias, token, method, label,
                     context, first.isoformat(timespec="seconds") + ("Z" if first.tzinfo is None else ""))
                    for name, brand, alias, token, method, label, context, first in rows
                ))
            db.execute("CREATE INDEX findings_by_brand ON findings (brand_key, first_seen_in_window DESC, name)")
            db.execute("CREATE INDEX findings_by_name ON findings (name, brand_key)")
        temp.replace(output)
    finally:
        temp.unlink(missing_ok=True)


def search_index(index, *, hostname="", brands=(), page=0, rules=(), detail=False):
    if not index.is_file():
        return {"run": None, "rows": [], "total": 0}
    with closing(sqlite3.connect(index.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        run = db.execute("SELECT name FROM run").fetchone()["name"]
        conditions = []
        params = []
        if hostname:
            conditions.append("f.name = ?")
            params.append(hostname.lower().rstrip("."))
        if brands:
            conditions.append("f.brand_key IN (" + ", ".join("?" for _ in brands) + ")")
            params.extend(brand.strip().lower() for brand in brands)
        if not conditions:
            return {"run": run, "rows": [], "total": 0}
        db.execute("CREATE TEMP TABLE excluded (name TEXT, brand_key TEXT, PRIMARY KEY(name, brand_key))")
        if not detail:
            db.executemany("INSERT OR IGNORE INTO excluded VALUES (?, ?)", (
                (row["domain"], row["brand"].strip().lower()) for row in rules
            ))
        where = " AND ".join(conditions)
        if not detail:
            where += " AND NOT EXISTS (SELECT 1 FROM excluded WHERE name = f.name AND brand_key = f.brand_key)"
        total = db.execute("SELECT COUNT(*) FROM findings f WHERE " + where, params).fetchone()[0]
        page = max(0, min(page, (total - 1) // PAGE_SIZE))
        rows = db.execute(
            "SELECT " + ", ".join(FIELDS) + " FROM findings f WHERE " + where
            + " ORDER BY first_seen_in_window DESC, name, brand_key LIMIT ? OFFSET ?",
            (*params, PAGE_SIZE, page * PAGE_SIZE),
        )
        return {"run": run, "rows": [dict(row) for row in rows], "total": total, "page": page}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True, help="Local spark_detect Parquet output folder")
    parser.add_argument("--output", type=Path, default=DEFAULT_INDEX)
    args = parser.parse_args()
    build_index(args.input, args.output)
