"""
find_tile.py - Print the tile number that was being logged at a given time (UTC).

Tile names have no dates, so to process a date range (e.g. Nov 14-30) we need
the tile numbers at its start and end. This uses the same binary search as
backfill.py: about 20 small downloads from the log.

The number printed is the last tile whose first entry is at or before the
given time, so it may include a few seconds of earlier entries. The Spark job
filters rows by exact time, so that's fine.

Usage (from the repo root):
  python ingest/find_tile.py 2026-11-14T00:00:00
  python ingest/find_tile.py 2026-12-01T00:00:00
"""

import argparse
import logging
from datetime import datetime, timezone

import ct_log


def main():
    parser = argparse.ArgumentParser(description="Find the tile logged at a given UTC time.")
    parser.add_argument("time", help="UTC time, e.g. 2026-11-14T00:00:00")
    parser.add_argument("--log-url", default=ct_log.DEFAULT_LOG_URL,
                        help="monitoring URL of the log (default: Sycamore 2027h1)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(levelname)s %(message)s")

    moment = datetime.fromisoformat(args.time).replace(tzinfo=timezone.utc)
    target_ms = int(moment.timestamp() * 1000)
    newest = ct_log.last_full_tile(ct_log.get_log_size(args.log_url))
    tile = ct_log.find_tile_at_time(args.log_url, target_ms, newest, sleep_seconds=0.1)
    first_time = ct_log.first_timestamp(ct_log.download_tile(args.log_url, tile))

    print("Tile %d (its first entry was logged at %s)" % (tile, ct_log.ms_to_text(first_time)))


if __name__ == "__main__":
    main()
