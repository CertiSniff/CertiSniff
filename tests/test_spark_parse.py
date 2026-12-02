"""
test_spark_parse.py - Tests for processing/spark_parse.py, run on a local Spark.

Builds a small fake raw/ folder where the right answer is known: unique
certificates, precertificate/certificate pairs (some crossing midnight), entries
outside the date window, one unreadable certificate, one cut-off tile, and one
tile outside the requested tile range. Then checks every row Spark produces.

Needs pyspark and Java 17+; the tests are skipped if pyspark isn't installed.
Run from the repo root:
    python -m unittest tests/test_spark_parse.py -v
"""

import gzip
import os
import shutil
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PROCESSING = os.path.join(REPO_ROOT, "processing")
sys.path.insert(0, PROCESSING)
sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))

from test_parser import final_certificate_entry, precertificate_entry  # noqa: E402

try:
    import spark_parse  # noqa: E402
    HAVE_SPARK = True
except ImportError:
    HAVE_SPARK = False

WINDOW_START = date(2026, 11, 30)
WINDOW_END = date(2026, 12, 2)          # Nov 30 and Dec 1
FIRST_TILE = 1000
ENTRIES_PER_TILE = 256
GOOD_TILES = 4                          # tiles 1000-1003
BROKEN_TILE = 1004                      # cut off mid-entry
OUTSIDE_RANGE_TILE = 1005               # exists but is not requested
PAIR_GAP = 300                          # a precert at entry k has its final cert at entry k + 300


def build_test_log(raw_folder):
    """Write fake tiles into raw_folder. Returns the expected first-sighting rows.

    Entries are spread from Nov 29 23:00 to Dec 2 01:00 UTC, so some fall
    before and after the window. Entries k (k divisible by 7, k < 700) are
    precertificates whose final certificate is entry k + 300.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
    now = datetime.now(timezone.utc)

    def certificate(serial):
        return (x509.CertificateBuilder()
                .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "c%d.example" % serial)]))
                .issuer_name(issuer)
                .public_key(key.public_key())
                .serial_number(serial)
                .not_valid_before(now - timedelta(days=1))
                .not_valid_after(now + timedelta(days=89))
                .add_extension(x509.SubjectAlternativeName([x509.DNSName("c%d.example" % serial)]),
                               critical=False)
                .sign(key, hashes.SHA256()))

    total = GOOD_TILES * ENTRIES_PER_TILE
    start_ms = int(datetime(2026, 11, 29, 23, 0, tzinfo=timezone.utc).timestamp() * 1000)
    step_ms = (50 * 3600 * 1000) // total          # 50 hours spread over all entries
    pair_of = {k + PAIR_GAP: k for k in range(0, 700, 7)}

    entries = []      # (timestamp_ms, entry_type, serial, entry_bytes)
    for index in range(total):
        timestamp = start_ms + index * step_ms
        serial = 10_000 + pair_of.get(index, index)   # a final cert reuses its precert's serial
        cert = certificate(serial)
        if index in pair_of.values():
            entries.append((timestamp, "precert", serial, precertificate_entry(timestamp, cert)))
        else:
            der = cert.public_bytes(serialization.Encoding.DER)
            entries.append((timestamp, "cert", serial, final_certificate_entry(timestamp, der)))

    unreadable_index = 500                      # this entry's certificate is garbage
    timestamp = entries[unreadable_index][0]
    entries[unreadable_index] = (timestamp, None, None,
                                 final_certificate_entry(timestamp, b"not a certificate"))

    def write_tile(tile_number, data):
        path = os.path.join(raw_folder, spark_parse.tile_path(tile_number) + ".bin.gz")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(gzip.compress(data))

    for t in range(GOOD_TILES):
        chunk = entries[t * ENTRIES_PER_TILE:(t + 1) * ENTRIES_PER_TILE]
        write_tile(FIRST_TILE + t, b"".join(e[3] for e in chunk))
    write_tile(BROKEN_TILE, entries[0][3][:-5])                 # cut off mid-entry
    write_tile(OUTSIDE_RANGE_TILE, b"".join(e[3] for e in entries[:ENTRIES_PER_TILE]))

    # Expected result: entries inside the window, earliest row per serial.
    window_start_ms = int(datetime(2026, 11, 30, tzinfo=timezone.utc).timestamp() * 1000)
    window_end_ms = int(datetime(2026, 12, 2, tzinfo=timezone.utc).timestamp() * 1000)
    expected = {}
    for timestamp, entry_type, serial, _ in entries:
        if entry_type is None or not window_start_ms <= timestamp < window_end_ms:
            continue
        if serial not in expected or (timestamp, entry_type) < expected[serial]:
            expected[serial] = (timestamp, entry_type)
    return {format(serial, "x"): value for serial, value in expected.items()}


@unittest.skipUnless(HAVE_SPARK, "pyspark is not installed")
class SparkParseTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp()
        cls.raw = os.path.join(cls.folder, "raw")
        cls.expected = build_test_log(cls.raw)
        cls.spark = spark_parse.create_spark_session("certisniff-test", master="local[2]")
        cls.spark.sparkContext.setLogLevel("ERROR")
        # Ship both modules to Spark's Python workers. (spark-submit does this
        # for the main script automatically; here spark_parse is imported.)
        cls.spark.sparkContext.addPyFile(os.path.join(PROCESSING, "parser.py"))
        cls.spark.sparkContext.addPyFile(os.path.join(PROCESSING, "spark_parse.py"))

        cls.counters = spark_parse.QualityCounters(cls.spark.sparkContext)
        tiles = spark_parse.read_tiles(cls.spark, cls.raw, FIRST_TILE, BROKEN_TILE)
        entries = spark_parse.parse_entries(tiles, cls.counters)
        certificates = spark_parse.first_sightings(entries, WINDOW_START, WINDOW_END)
        cls.output = os.path.join(cls.folder, "parsed")
        spark_parse.write_by_day(certificates, cls.output)
        # Convert times to UTC epoch milliseconds and UTC day text inside Spark.
        # (collect() would turn timestamps into the computer's local time zone.)
        cls.rows = (cls.spark.read.parquet(cls.output)
                    .selectExpr("serial", "entry_type", "date",
                                "CAST(unix_micros(log_time) / 1000 AS BIGINT) AS log_ms",
                                "date_format(log_time, 'yyyy-MM-dd') AS log_day")
                    .collect())

    @classmethod
    def tearDownClass(cls):
        cls.spark.stop()
        shutil.rmtree(cls.folder)

    def test_one_row_per_certificate_with_earliest_sighting(self):
        actual = {row["serial"]: (row["log_ms"], row["entry_type"]) for row in self.rows}
        self.assertEqual(len(self.rows), len(actual), "a certificate appears more than once")
        self.assertEqual(actual, self.expected)

    def test_pairs_were_merged(self):
        precert_rows = [row for row in self.rows if row["entry_type"] == "precert"]
        self.assertGreater(len(precert_rows), 50)   # most pairs fall inside the window

    def test_rows_are_inside_window_and_in_the_right_day_folder(self):
        for row in self.rows:
            self.assertIn(row["log_day"], ("2026-11-30", "2026-12-01"))
            self.assertEqual(str(row["date"]), row["log_day"])
        self.assertEqual(sorted(os.listdir(self.output))[-2:], ["date=2026-11-30", "date=2026-12-01"])

    def test_quality_counters(self):
        self.assertEqual(self.counters.tiles.value, GOOD_TILES + 1)   # tile 1005 not read
        self.assertEqual(self.counters.broken_tiles.value, 1)
        self.assertEqual(self.counters.entries.value, GOOD_TILES * ENTRIES_PER_TILE)
        self.assertEqual(self.counters.bad_entries.value, 1)

    def test_folder_paths(self):
        self.assertEqual(spark_parse.tile_folder_paths("gs://b/raw", 5024550, 5026001),
                         ["gs://b/raw/x005/x024", "gs://b/raw/x005/x025", "gs://b/raw/x005/x026"])
        self.assertEqual(spark_parse.tile_folder_paths("data/raw/", 998, 1001),
                         ["data/raw", "data/raw/x001"])


if __name__ == "__main__":
    unittest.main()
