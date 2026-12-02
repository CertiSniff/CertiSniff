"""
parser.py - Turn downloaded CT log tiles into rows of certificate data.

Each tile holds 256 log entries. For every entry this pulls out:
    log_time, entry_type, serial, issuer, not_before, not_after, domains

The file has two parts:
  1. parse_tile(): the parsing logic. It takes a tile's bytes and returns rows,
     with no file or network access, so the Spark job can reuse it unchanged.
  2. A command-line tool that runs parse_tile() on tiles from a local folder or
     a GCS bucket, writes a CSV, and prints a summary including parsing speed.
     Use it to test on a sample before running Spark on everything.

Usage (from the repo root):
  python processing/parser.py --input data/raw --output data/parsed.csv
  python processing/parser.py --input gs://<bucket>/raw/x005/x024/ --limit 20 --output sample.csv
  python processing/parser.py --help

Notes:
  - Domains are lowercased and duplicates within a certificate are removed.
  - The same certificate usually appears twice: as a precertificate and later
    as the final certificate, with the same serial and issuer. Duplicates are
    kept here; the Spark job removes them.
  - An entry whose certificate can't be read is skipped and counted, so one bad
    certificate never stops a whole job.
"""

import argparse
import csv
import gzip
import os
import re
import sys
import time
import warnings
from datetime import datetime, timezone

from cryptography import x509
from cryptography.utils import CryptographyDeprecationWarning
from cryptography.x509.oid import NameOID

# Column order of the output.
FIELDS = ["log_time", "entry_type", "serial", "issuer", "not_before", "not_after", "domains"]

ENTRIES_PER_TILE = 256  # every tile we download is full

ENTRY_TYPE_NAMES = {0: "cert", 1: "precert"}

# Real CT logs contain some certificates that break the rules slightly (for
# example negative serial numbers). cryptography still reads them but prints a
# warning for each one, which would flood the output.
warnings.filterwarnings("ignore", category=CryptographyDeprecationWarning)


# ---------------------------------------------------------------------------
# Part 1: parsing (pure functions, reused by the Spark job)
# ---------------------------------------------------------------------------

class TileFormatError(Exception):
    """The tile's bytes don't follow the static-ct-api layout (e.g. the file is cut off)."""


class _TileReader:
    """Reads a tile front to back: fixed-size numbers and length-prefixed chunks."""

    def __init__(self, data):
        self.data = data
        self.position = 0

    def finished(self):
        return self.position >= len(self.data)

    def number(self, size):
        """Read a big-endian unsigned number of `size` bytes."""
        return int.from_bytes(self._take(size), "big")

    def skip(self, size):
        self._take(size)

    def chunk(self, length_size):
        """Read a chunk that starts with its own length (a `length_size`-byte number)."""
        length = self.number(length_size)
        return self._take(length)

    def _take(self, size):
        end = self.position + size
        if end > len(self.data):
            raise TileFormatError("entry cut off at byte %d of %d" % (self.position, len(self.data)))
        piece = self.data[self.position:end]
        self.position = end
        return piece


def _read_entry(reader):
    """Read one log entry. Returns (timestamp_ms, entry_type, certificate_der).

    Entry layout (static-ct-api):
      8 bytes timestamp, 2 bytes entry type, then
      type 0 (final certificate):
          certificate (3-byte length), extensions (2-byte length)
      type 1 (precertificate):
          32-byte issuer key hash, TBS certificate (3-byte length),
          extensions (2-byte length), full precertificate (3-byte length)
      and finally the chain fingerprints (2-byte length) for both types.
    """
    timestamp = reader.number(8)
    entry_type = reader.number(2)
    if entry_type == 0:
        certificate_der = reader.chunk(3)
        reader.chunk(2)                    # extensions: not needed
    elif entry_type == 1:
        reader.skip(32)                    # issuer key hash: not needed
        reader.chunk(3)                    # TBS certificate: we read the full precertificate instead
        reader.chunk(2)                    # extensions: not needed
        certificate_der = reader.chunk(3)  # full precertificate
    else:
        raise TileFormatError("unknown entry type %d" % entry_type)
    reader.chunk(2)                        # chain fingerprints: not needed
    return timestamp, entry_type, certificate_der


def _common_names(cert):
    try:
        return [str(attribute.value)
                for attribute in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)]
    except ValueError:  # badly encoded subject
        return []


def get_domains(cert):
    """Domain names in a certificate: the SAN extension, or the Common Name if there's no SAN.

    Lowercased (domains are case-insensitive), duplicates removed, order kept.
    """
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName)
        names = san.value.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        names = _common_names(cert)
    except ValueError:  # badly encoded extensions
        names = _common_names(cert)
    return list(dict.fromkeys(name.lower() for name in names))


def _certificate_row(timestamp, entry_type, certificate_der):
    """Build one output row (a dict with the FIELDS keys) from a log entry."""
    cert = x509.load_der_x509_certificate(certificate_der)
    return {
        "log_time": datetime.fromtimestamp(timestamp / 1000, tz=timezone.utc),
        "entry_type": ENTRY_TYPE_NAMES[entry_type],
        "serial": format(cert.serial_number, "x"),
        "issuer": cert.issuer.rfc4514_string(),
        "not_before": cert.not_valid_before_utc,
        "not_after": cert.not_valid_after_utc,
        "domains": get_domains(cert),
    }


def parse_tile(data):
    """Parse one tile (gzip-compressed or not).

    Returns (rows, bad_entries):
      rows         list of dicts with the FIELDS keys; dates are UTC datetimes,
                   domains is a list of strings
      bad_entries  number of entries whose certificate couldn't be read

    Raises TileFormatError if the tile itself is broken (e.g. cut off).
    """
    if data[:2] == b"\x1f\x8b":  # gzip data starts with bytes 1f 8b
        data = gzip.decompress(data)

    reader = _TileReader(data)
    rows = []
    bad_entries = 0
    while not reader.finished():
        timestamp, entry_type, certificate_der = _read_entry(reader)
        try:
            rows.append(_certificate_row(timestamp, entry_type, certificate_der))
        except Exception:
            # Deliberately broad: CT logs contain malformed certificates, and the
            # certificate library can fail in different ways on them. Skipping one
            # entry is better than failing a job over millions of entries.
            bad_entries += 1
    return rows, bad_entries


def tile_number_from_path(path):
    """Recover the tile number from a saved tile's path.

    ".../raw/x005/x024/550.bin.gz" -> 5024550. Returns None if the path doesn't match.
    """
    match = re.search(r"((?:x\d{3}/)*\d{3})\.bin(?:\.gz)?$", path.replace("\\", "/"))
    if match is None:
        return None
    return int(match.group(1).replace("x", "").replace("/", ""))


# ---------------------------------------------------------------------------
# Part 2: command-line tool (local testing and sampling)
# ---------------------------------------------------------------------------

def list_tiles(input_location, limit):
    """Return up to `limit` tile paths (0 = no limit) from a folder or a gs:// prefix."""
    if input_location.startswith("gs://"):
        # Imported here so local runs don't need Google Cloud credentials.
        from google.cloud import storage
        bucket_name, _, prefix = input_location[len("gs://"):].partition("/")
        paths = []
        # GCS lists files in name order, which is also tile order. The listing
        # arrives in pages, so stopping early avoids listing the whole bucket.
        for blob in storage.Client().list_blobs(bucket_name, prefix=prefix):
            if blob.name.endswith(".bin.gz"):
                paths.append("gs://%s/%s" % (bucket_name, blob.name))
                if limit and len(paths) >= limit:
                    break
        return paths

    paths = []
    for folder, _, file_names in os.walk(input_location):
        paths.extend(os.path.join(folder, name) for name in file_names
                     if name.endswith(".bin.gz"))
    paths.sort(key=lambda path: tile_number_from_path(path) or 0)
    return paths[:limit] if limit else paths


def read_file(path):
    if path.startswith("gs://"):
        from google.cloud import storage
        bucket_name, _, object_name = path[len("gs://"):].partition("/")
        return storage.Client().bucket(bucket_name).blob(object_name).download_as_bytes()
    with open(path, "rb") as f:
        return f.read()


def format_for_csv(row):
    """Dates as 'YYYY-MM-DD HH:MM:SS' (UTC), domains separated by spaces."""
    csv_row = dict(row)
    for field in ("log_time", "not_before", "not_after"):
        csv_row[field] = row[field].strftime("%Y-%m-%d %H:%M:%S")
    csv_row["domains"] = " ".join(row["domains"])
    return csv_row


def parse_arguments():
    parser = argparse.ArgumentParser(description="Parse CT log tiles into certificate rows (CSV).")
    parser.add_argument("--input", default="data/raw",
                        help="folder or gs:// prefix with .bin.gz tiles (default: data/raw)")
    parser.add_argument("--output", default="data/parsed.csv",
                        help="CSV file to write (default: data/parsed.csv)")
    parser.add_argument("--limit", type=int, default=0,
                        help="parse at most this many tiles (default: 0 = all)")
    return parser.parse_args()


def main():
    args = parse_arguments()
    tile_paths = list_tiles(args.input, args.limit)
    if not tile_paths:
        sys.exit("No .bin.gz tiles found in " + args.input)
    print("Parsing %d tiles from %s" % (len(tile_paths), args.input))

    output_folder = os.path.dirname(args.output)
    if output_folder:
        os.makedirs(output_folder, exist_ok=True)

    stats = {"entries": 0, "bad_entries": 0, "bad_tiles": 0, "short_tiles": 0,
             "cert": 0, "precert": 0, "domains": 0}
    unique_certificates = set()  # (serial, issuer) pairs, to show how many duplicates there are
    parse_seconds = 0.0          # time spent parsing only, without downloading
    sample_rows = []

    with open(args.output, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDS)
        writer.writeheader()

        for count, path in enumerate(tile_paths, start=1):
            data = read_file(path)
            started = time.perf_counter()
            try:
                rows, bad_entries = parse_tile(data)
            except TileFormatError as error:
                print("Skipping broken tile %s: %s" % (path, error))
                stats["bad_tiles"] += 1
                continue
            parse_seconds += time.perf_counter() - started

            for row in rows:
                writer.writerow(format_for_csv(row))
                stats[row["entry_type"]] += 1
                stats["domains"] += len(row["domains"])
                unique_certificates.add((row["serial"], row["issuer"]))
            stats["entries"] += len(rows) + bad_entries
            stats["bad_entries"] += bad_entries
            if len(rows) + bad_entries != ENTRIES_PER_TILE:
                # A tile that ends cleanly between two entries can't be caught by
                # parse_tile, so check the count here.
                print("Warning: %s has %d entries, expected %d"
                      % (path, len(rows) + bad_entries, ENTRIES_PER_TILE))
                stats["short_tiles"] += 1
            if len(sample_rows) < 5:
                sample_rows.extend(rows[:5 - len(sample_rows)])

            if count % 100 == 0:
                print("  %d / %d tiles" % (count, len(tile_paths)))

    parsed = stats["cert"] + stats["precert"]
    print()
    print("Tiles:                %d (%d broken and skipped, %d with fewer than %d entries)"
          % (len(tile_paths), stats["bad_tiles"], stats["short_tiles"], ENTRIES_PER_TILE))
    print("Entries:              %d (%d unreadable, skipped)" % (stats["entries"], stats["bad_entries"]))
    print("Rows written:         %d (%d final certificates, %d precertificates)"
          % (parsed, stats["cert"], stats["precert"]))
    print("Unique certificates:  %d (by serial + issuer)" % len(unique_certificates))
    if parsed:
        print("Domains per row:      %.2f on average" % (stats["domains"] / parsed))
    if parse_seconds > 0:
        print("Parsing speed:        %.0f entries/s (one CPU core, download time excluded)"
              % (stats["entries"] / parse_seconds))
    print("Saved to:             %s" % args.output)
    print()
    print("First rows:")
    for row in sample_rows:
        print("  %s %-7s %-35s %s" % (row["log_time"].strftime("%Y-%m-%d %H:%M:%S"),
                                     row["entry_type"], row["issuer"][:35], " ".join(row["domains"])))


if __name__ == "__main__":
    main()
