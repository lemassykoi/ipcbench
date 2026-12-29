import http.client
import importlib.util
import os
import re
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock
from urllib.parse import urlencode

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


STATUS = _load_module("dashboard/status.py", "f16_status")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data)


class DashboardHttpSecurityTest(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tmp = td.name
        self.root = os.path.join(self.tmp, "root")
        os.makedirs(self.root)
        self.dashboard_dir = os.path.join(REPO_ROOT, "dashboard")

        for patcher in (
            mock.patch.object(STATUS, "ROOT", self.root),
            mock.patch.object(STATUS, "HERE", self.dashboard_dir),
            mock.patch.object(STATUS, "TOKEN_FILE", None),
            mock.patch.object(STATUS, "SUITES", {}),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), STATUS.Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05},
            daemon=True)
        self.thread.start()
        self.addCleanup(self._stop_server)
        self.port = self.server.server_address[1]

    def _stop_server(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.assertFalse(self.thread.is_alive(), "server thread did not stop")

    def _get(self, path):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        try:
            conn.request("GET", path)
            r = conn.getresponse()
            body = r.read()
            return r.status, r.headers, body
        finally:
            conn.close()

    def _assert_security_headers(self, headers):
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
        self.assertEqual(headers.get("X-Frame-Options"), "DENY")

    def test_root_html_has_security_headers_and_csp(self):
        status, headers, body = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", headers.get("Content-Type") or "")
        self._assert_security_headers(headers)
        csp = headers.get("Content-Security-Policy")
        self.assertIsNotNone(csp, "CSP header missing on HTML response")
        self.assertIn("default-src 'self'", csp)
        self.assertIn("script-src 'self' 'unsafe-inline'", csp)
        self.assertIn("style-src 'self' 'unsafe-inline'", csp)
        self.assertIn("object-src 'none'", csp)
        self.assertIn("base-uri 'none'", csp)
        self.assertIn("frame-ancestors 'none'", csp)
        with open(os.path.join(REPO_ROOT, "dashboard", "status.html"), "rb") as f:
            self.assertEqual(body, f.read())

    def test_json_endpoint_has_base_security_headers(self):
        status, headers, _ = self._get("/api/engines")
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type") or "")
        self._assert_security_headers(headers)

    def test_media_allows_images_only_with_nosniff(self):
        shots = os.path.join(self.root, "shots")
        cases = {
            "a.png": ("image/png", b"\x89PNG\r\n\x1a\nfake"),
            "b.jpg": ("image/jpeg", b"\xff\xd8\xff\xe0fake"),
            "c.jpeg": ("image/jpeg", b"\xff\xd8\xff\xe0fake2"),
            "d.webp": ("image/webp", b"RIFFfakeWEBP"),
            "e.gif": ("image/gif", b"GIF89afake"),
        }
        for name, (_, data) in cases.items():
            _write(os.path.join(shots, name), data)
        for name, (ctype, data) in cases.items():
            status, headers, body = self._get("/media?" + urlencode({"file": "shots/" + name}))
            self.assertEqual(status, 200, name)
            self.assertEqual(headers.get("Content-Type"), ctype, name)
            self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
            self.assertEqual(headers.get("Referrer-Policy"), "no-referrer")
            self.assertEqual(headers.get("X-Frame-Options"), "DENY")
            self.assertEqual(body, data, name)

    def test_media_denies_active_and_other_extensions(self):
        cases = {
            "evil.html": b"<script>fetch('/api/run')</script>",
            "notes.txt": b"secret text",
            "data.json": b'{"secret": true}',
            "model.glb": b"glTF\x02\x00\x00\x00",
            "vec.svg": b"<svg onload=alert(1)>",
            "script.js": b"alert(document.cookie)",
            "page.htm": b"<html></html>",
        }
        for name, data in cases.items():
            _write(os.path.join(self.root, name), data)
        for name, data in cases.items():
            status, _, body = self._get("/media?" + urlencode({"file": name}))
            self.assertEqual(status, 404, name)
            self.assertNotIn(data, body, name)
            self.assertNotIn(b"secret", body.lower(), name)

    def test_media_denies_traversal_and_outside_root(self):
        secret = b"\x89PNG\r\n\x1a\noutside-secret"
        outside = os.path.join(self.tmp, "secret.png")
        _write(outside, secret)
        for rel in ("../secret.png", outside, "/etc/passwd", "shots/../../secret.png"):
            status, _, body = self._get("/media?" + urlencode({"file": rel}))
            self.assertIn(status, (403, 404), f"{rel}: {status}")
            self.assertNotIn(secret, body, rel)
            self.assertNotIn(b"root:", body, rel)

    def test_media_missing_image_is_404(self):
        status, _, _ = self._get("/media?" + urlencode({"file": "shots/nope.png"}))
        self.assertEqual(status, 404)


class DashboardHtmlStaticTest(unittest.TestCase):
    @staticmethod
    def _src():
        with open(os.path.join(REPO_ROOT, "dashboard", "status.html")) as f:
            return f.read()

    def test_token_is_not_persisted(self):
        src = self._src()
        self.assertNotIn("localStorage", src)
        self.assertNotIn("sessionStorage", src)
        self.assertNotIn("benchtok", src)
        self.assertNotIn("setItem", src)
        self.assertIsNone(re.search(r"tokEl\.onchange", src))
        self.assertIsNone(re.search(r"tokEl\.value\s*=", src),
                          "token input must initialize empty and not be persisted")
        self.assertRegex(src, r'<input id="tok"[^>]*type="password"')
        self.assertNotIn("stored in this browser only", src)

    def test_esc_escapes_all_html_special_chars(self):
        src = self._src()
        line = next((l for l in src.splitlines() if l.strip().startswith("const esc =")), None)
        self.assertIsNotNone(line)
        self.assertIn("/[&<>\"']/g", line)
        for entity in ("&amp;", "&lt;", "&gt;", "&quot;", "&#39;"):
            self.assertIn(entity, line)
        self.assertIn("const jsStr =", src)
        self.assertIn("esc(JSON.stringify(t.summary))", src)
        self.assertIn('location.hash=${jsStr(hash)}', src)


if __name__ == "__main__":
    unittest.main()
