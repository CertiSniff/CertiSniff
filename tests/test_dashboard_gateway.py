"""Regression checks for the HTTPS gateway's session and redirect boundaries."""

from pathlib import Path
import sys
import time
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "deploy" / "dashboard_gateway"))
from gateway import SESSION, return_path, sign, valid_session


class DashboardGatewayTests(unittest.TestCase):
    def test_login_returns_to_the_workspace(self):
        self.assertEqual(return_path("/?view=pipeline"), "/?view=pipeline")
        for target in ("//example.com", "https://example.com", "/api/dashboard", "/?bad=\r\nheader"):
            with self.subTest(target=target):
                self.assertEqual(return_path(target), "/")

    def test_only_unexpired_sessions_with_a_valid_signature_are_accepted(self):
        key = b"test-signing-key"
        fresh = f"{int(time.time()) + 120}.nonce"
        expired = f"{int(time.time()) - 120}.nonce"
        self.assertTrue(valid_session(key, f"{SESSION}={fresh}.{sign(key, fresh)}"))
        self.assertFalse(valid_session(key, f"{SESSION}={expired}.{sign(key, expired)}"))
        self.assertFalse(valid_session(key, f"{SESSION}={fresh}.{sign(b'other-key', fresh)}"))
        self.assertFalse(valid_session(key, f"{SESSION}=invalid"))
        self.assertFalse(valid_session(key, ""))
