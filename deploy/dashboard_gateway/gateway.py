"""Authenticate demo viewers and forward dashboard requests to the private API."""

import hashlib
import hmac
from html import escape
from http.client import HTTPConnection, HTTPException
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import time
from urllib.parse import parse_qs, urlsplit

SESSION = "__Host-certisniff"
MAX_AGE = 8 * 60 * 60
GET_PATHS = {"/api/dashboard", "/api/catalog", "/api/pipeline", "/api/domain-findings"}
POST_PATHS = {"/api/allowlist", "/api/review", "/api/cases"}


def return_path(value):
    if value == "/" or (value.startswith("/?") and len(value) <= 2048
                         and not any(ord(char) < 32 or ord(char) == 127 for char in value)):
        return value
    return "/"


def sign(key, value):
    return hmac.new(key, value.encode(), hashlib.sha256).hexdigest()


def valid_session(key, header):
    try:
        cookie = SimpleCookie(header)
        value, signature = cookie[SESSION].value.rsplit(".", 1)
        expires, _ = value.split(".", 1)
        return int(expires) > time.time() and hmac.compare_digest(sign(key, value).encode(), signature.encode())
    except (CookieError, KeyError, ValueError):
        return False


def handler_for(host, config):
    cookie_key = config["session_key"].encode()
    password = config["password"].encode()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # Keep search terms and login parameters out of gateway access logs.
            return

        def reply(self, status, body=b"", kind="application/json", headers=()):
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "private, no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'none'; form-action 'self'; frame-ancestors 'none'; style-src 'unsafe-inline'")
            for name, value in headers:
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(body)

        def problem(self, status, message, **extra):
            self.reply(status, json.dumps({"error": message, **extra}).encode())

        def login_form(self, next_path, failed=False):
            note = '<p role="alert">The access password did not match.</p>' if failed else ''
            html = f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sign in to CertiSniff</title>
<style>
body{{font:16px system-ui;background:#edf2f5;color:#152938;margin:0}}
main{{max-width:25rem;margin:10vh auto;padding:2rem;background:#fff;border:1px solid #d4e0e4;border-radius:1rem}}
form{{display:grid;gap:.75rem}}input,button{{font:inherit;padding:.7rem;border:1px solid #718892;border-radius:.4rem}}
button{{background:#136368;color:white}}@media(max-width:480px){{main{{margin:2rem 1rem}}}}
</style>
<main><h1>Sign in to CertiSniff</h1>{note}
<form method="post" action="/api/session"><label for="password">Workspace password</label>
<input id="password" name="password" type="password" autocomplete="current-password" required>
<input type="hidden" name="next" value="{escape(next_path, quote=True)}">
<button>Sign in</button></form></main></html>"""
            self.reply(401 if failed else 200, html.encode(), "text/html; charset=utf-8")

        def do_GET(self):
            request = urlsplit(self.path)
            if request.path == "/api/session":
                next_path = return_path(parse_qs(request.query).get("next", ["/"])[0])
                if self.signed_in():
                    self.reply(303, headers=(("Location", next_path),))
                else:
                    self.login_form(next_path)
            elif request.path in GET_PATHS:
                self.forward()
            else:
                self.problem(404, "Unknown workspace route.")

        def do_POST(self):
            request = urlsplit(self.path)
            site = self.headers.get("Sec-Fetch-Site")
            if site not in {None, "same-origin"} or (self.headers.get("Origin") and site != "same-origin"):
                self.problem(403, "Submit changes from the workspace.")
                return
            try:
                size = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                size = 0
            if not 0 < size <= 16384:
                self.problem(400, "Invalid request size.")
                return
            if request.path == "/api/session":
                self.login(self.rfile.read(size))
            elif request.path in POST_PATHS:
                if self.headers.get_content_type() != "application/json":
                    self.problem(415, "Send a JSON request.")
                    return
                self.forward(self.rfile.read(size))
            else:
                self.problem(404, "Unknown workspace route.")

        def login(self, body):
            if self.headers.get_content_type() != "application/x-www-form-urlencoded":
                self.problem(415, "Use the sign-in form.")
                return
            try:
                fields = parse_qs(body.decode(), max_num_fields=4)
            except ValueError:
                self.problem(400, "Invalid sign-in request.")
                return
            next_path = return_path(fields.get("next", ["/"])[0])
            if not hmac.compare_digest(fields.get("password", [""])[0].encode(), password):
                self.login_form(next_path, failed=True)
                return
            value = f"{int(time.time()) + MAX_AGE}.{secrets.token_urlsafe(16)}"
            cookie = f"{SESSION}={value}.{sign(cookie_key, value)}; Max-Age={MAX_AGE}; Path=/; Secure; HttpOnly; SameSite=Strict"
            self.reply(303, headers=(("Set-Cookie", cookie), ("Location", next_path)))

        def signed_in(self):
            return valid_session(cookie_key, self.headers.get("Cookie", ""))

        def forward(self, body=None):
            if not self.signed_in():
                self.problem(401, "Sign in to open the workspace.", signIn=True)
                return
            connection = HTTPConnection(host, timeout=40)
            try:
                headers = {"X-CertiSniff-Gateway": config["backend_token"], "Accept": "application/json"}
                if body is not None:
                    headers["Content-Type"] = "application/json"
                connection.request(self.command, self.path, body=body, headers=headers)
                upstream = connection.getresponse()
                payload = upstream.read(8 * 1024 * 1024 + 1)
                kind = upstream.getheader("Content-Type", "")
                if len(payload) > 8 * 1024 * 1024 or not kind.startswith("application/json"):
                    self.problem(502, "Unexpected response from the workspace API.")
                    return
                self.reply(upstream.status, payload, kind)
            except (OSError, HTTPException):
                self.problem(502, "The workspace API is temporarily unavailable.")
            finally:
                connection.close()

    return Handler


if __name__ == "__main__":
    host = os.environ["CERTISNIFF_BACKEND"]
    settings = json.loads(os.environ["CERTISNIFF_ACCESS"])
    if any(len(settings[field]) < 32 for field in ("session_key", "password", "backend_token")):
        raise ValueError("Gateway credentials must be at least 32 characters.")
    with ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), handler_for(host, settings)) as server:
        server.serve_forever()
