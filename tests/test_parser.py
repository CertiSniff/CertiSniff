"""
test_parser.py - Tests for processing/parser.py.

Uses the fake log's tile builder (tests/fake_ct_log.py) to make tiles with real
certificates, plus hand-made broken tiles, and checks what parse_tile() returns.

Run from the repo root:
    python -m unittest tests/test_parser.py -v
"""

import gzip
import hashlib
import os
import sys
import unittest
from datetime import datetime, timedelta, timezone

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(REPO_ROOT, "processing"))
sys.path.insert(0, os.path.join(REPO_ROOT, "tests"))

import parser as tile_parser  # noqa: E402  (processing/parser.py)
from fake_ct_log import SAMPLE_DOMAINS, FakeLog  # noqa: E402


def make_certificate(common_name, san_names=None):
    """A self-signed certificate, optionally with a SAN extension."""
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
    now = datetime.now(timezone.utc)
    builder = (x509.CertificateBuilder()
               .subject_name(name).issuer_name(name)
               .public_key(key.public_key())
               .serial_number(0xABC)
               .not_valid_before(now - timedelta(days=1))
               .not_valid_after(now + timedelta(days=89)))
    if san_names is not None:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(n) for n in san_names]), critical=False)
    return builder.sign(key, hashes.SHA256())


def final_certificate_entry(timestamp_ms, certificate_der):
    """One type-0 entry in the static-ct-api layout, with empty extensions and chain."""
    return (timestamp_ms.to_bytes(8, "big") + (0).to_bytes(2, "big")
            + len(certificate_der).to_bytes(3, "big") + certificate_der
            + (0).to_bytes(2, "big")    # extensions
            + (0).to_bytes(2, "big"))   # chain fingerprints


def precertificate_entry(timestamp_ms, certificate):
    """One type-1 entry in the static-ct-api layout, with empty extensions and chain."""
    tbs = certificate.tbs_certificate_bytes
    der = certificate.public_bytes(serialization.Encoding.DER)
    return (timestamp_ms.to_bytes(8, "big") + (1).to_bytes(2, "big")
            + hashlib.sha256(b"issuer key").digest()         # issuer key hash
            + len(tbs).to_bytes(3, "big") + tbs
            + (0).to_bytes(2, "big")                          # extensions
            + len(der).to_bytes(3, "big") + der               # full precertificate
            + (0).to_bytes(2, "big"))                         # chain fingerprints


class ParseTileTests(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        cls.fake_log = FakeLog(tiles=10, days=1, growth=0)

    def test_full_tile_gives_256_rows_with_correct_fields(self):
        rows, bad_entries = tile_parser.parse_tile(self.fake_log.tile(3))
        self.assertEqual(len(rows), 256)
        self.assertEqual(bad_entries, 0)

        first_index = 3 * 256
        for position, row in enumerate(rows):
            index = first_index + position
            self.assertEqual(list(row.keys()), tile_parser.FIELDS)
            # The fake log alternates final certificates (even) and precertificates (odd)
            self.assertEqual(row["entry_type"], "cert" if index % 2 == 0 else "precert")
            self.assertEqual(row["domains"], SAMPLE_DOMAINS[index % len(SAMPLE_DOMAINS)])
            self.assertEqual(row["log_time"],
                             datetime.fromtimestamp(self.fake_log.timestamp(index) / 1000, tz=timezone.utc))
            self.assertIn("CN=Fake Test CA R1", row["issuer"])
            self.assertLess(row["not_before"], row["not_after"])
            self.assertIsNotNone(row["not_before"].tzinfo)

    def test_gzip_tile_gives_same_rows(self):
        plain = self.fake_log.tile(1)
        self.assertEqual(tile_parser.parse_tile(gzip.compress(plain)), tile_parser.parse_tile(plain))

    def test_precert_and_final_cert_share_serial_and_issuer(self):
        # The same certificate logged twice, as a precertificate and as the final
        # certificate: the two rows must match on serial + issuer (used to remove duplicates).
        cert = make_certificate("pair.example", ["pair.example"])
        tile = (precertificate_entry(1000, cert)
                + final_certificate_entry(2000, cert.public_bytes(serialization.Encoding.DER)))
        rows, bad_entries = tile_parser.parse_tile(tile)
        self.assertEqual(bad_entries, 0)
        self.assertEqual([row["entry_type"] for row in rows], ["precert", "cert"])
        self.assertEqual((rows[0]["serial"], rows[0]["issuer"]), (rows[1]["serial"], rows[1]["issuer"]))
        self.assertEqual(rows[0]["serial"], "abc")

    def test_unreadable_certificate_is_skipped_and_counted(self):
        good = make_certificate("good.example").public_bytes(serialization.Encoding.DER)
        tile = (final_certificate_entry(1000, good)
                + final_certificate_entry(2000, b"this is not a certificate")
                + final_certificate_entry(3000, good))
        rows, bad_entries = tile_parser.parse_tile(tile)
        self.assertEqual(len(rows), 2)
        self.assertEqual(bad_entries, 1)

    def test_tile_cut_off_mid_entry_raises_tile_format_error(self):
        tile = self.fake_log.tile(2)
        with self.assertRaises(tile_parser.TileFormatError):
            tile_parser.parse_tile(tile[:len(tile) // 2 + 7])

    def test_tile_cut_off_between_entries_parses_fewer_entries(self):
        # Can't be detected from the bytes alone, which is why the command-line
        # tool reports tiles with fewer than 256 entries.
        tile = self.fake_log.tile(2)
        rows, _ = tile_parser.parse_tile(tile[:len(tile) // 2])
        self.assertEqual(len(rows), 128)

    def test_unknown_entry_type_raises_tile_format_error(self):
        broken = (1000).to_bytes(8, "big") + (7).to_bytes(2, "big") + b"\x00" * 20
        with self.assertRaises(tile_parser.TileFormatError):
            tile_parser.parse_tile(broken)


class DomainTests(unittest.TestCase):

    def test_falls_back_to_common_name_without_san(self):
        cert = make_certificate("Only-CN.Example.com")
        self.assertEqual(tile_parser.get_domains(cert), ["only-cn.example.com"])

    def test_lowercases_and_removes_duplicates_keeping_order(self):
        cert = make_certificate("x", ["WWW.Example.com", "example.com", "www.example.com", "*.Example.com"])
        self.assertEqual(tile_parser.get_domains(cert), ["www.example.com", "example.com", "*.example.com"])


class TileNumberTests(unittest.TestCase):

    def test_paths(self):
        self.assertEqual(tile_parser.tile_number_from_path("data/raw/x005/x024/550.bin.gz"), 5024550)
        self.assertEqual(tile_parser.tile_number_from_path("gs://bucket/raw/x001/933.bin.gz"), 1933)
        self.assertEqual(tile_parser.tile_number_from_path("data/raw/005.bin.gz"), 5)
        self.assertIsNone(tile_parser.tile_number_from_path("data/raw/readme.txt"))


if __name__ == "__main__":
    unittest.main()
