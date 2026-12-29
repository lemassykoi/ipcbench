import http.client
import importlib.util
import json
import os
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


STATUS = _load_module("dashboard/status.py", "f24_status")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data)


class TailAllowedTest(unittest.TestCase):
    def test_accepts_legitimate_paths(self):
        allowed = (
            "results/pgx1/runner.log",
            "dashboard-8047.log",
            "results/t/metrics.jsonl",
            "results/t/grade.log",
            "results/.jobs.jsonl",
            "notes.txt",
            "results/t/run.nohup",
            "results/t/oneshot.json",
            "dir.with.dots-1/file_name.txt",
        )
        for rel in allowed:
            with self.subTest(rel=rel):
                self.assertTrue(STATUS.tail_allowed(rel))

    def test_rejects_traversal_and_noncanonical_paths(self):
        denied = (
            "../etc/passwd.log",
            "results/../../x.log",
            "../x.json",
            "/etc/passwd.log",
            "//etc/passwd.log",
            "results/t//x.log",
            "results/./x.log",
            "results/t/../t/runner.log",
            "a\\b.log",
            "results/t/x.log/..",
            "results/t/",
            ".",
            "..",
            "results/t/x.log\x00",
            "results/t/x\x01.log",
            "results/t/x\n.log",
            "",
            "foo.php",
            "foo.LOG",
            "tail",
            ".log",
            None,
            123,
            b"foo.log",
        )
        for rel in denied:
            with self.subTest(rel=rel):
                self.assertFalse(STATUS.tail_allowed(rel))


class TailHttpTest(unittest.TestCase):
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

    def test_tail_serves_allowed_file(self):
        _write(os.path.join(self.root, "results", "t", "runner.log"),
               "alpha\nbeta\ngamma\n")
        status, headers, body = self._get(
            "/api/tail?" + urlencode({"file": "results/t/runner.log"}))
        self.assertEqual(status, 200)
        self.assertIn("application/json", headers.get("Content-Type") or "")
        data = json.loads(body)
        self.assertEqual(data["file"], "results/t/runner.log")
        self.assertEqual(data["lines"], ["alpha", "beta", "gamma"])

    def test_tail_rejects_traversal_encoded_and_noncanonical(self):
        secret = b"top-secret-outside\n"
        _write(os.path.join(self.tmp, "secret.log"), secret)
        _write(os.path.join(self.root, "results", "t", "runner.log"),
               "safe\n")
        paths = (
            "/api/tail?file=%2e%2e%2fsecret.log",
            "/api/tail?file=results/%2e%2e/%2e%2e/secret.log",
            "/api/tail?file=%2Fetc%2Fpasswd.log",
            "/api/tail?file=results%2Ft%2F%2e%2e%2Ft%2Frunner.log",
            "/api/tail?file=foo.php",
            "/api/tail",
        )
        for path in paths:
            with self.subTest(path=path):
                status, _, body = self._get(path)
                self.assertEqual(status, 403)
                self.assertNotIn(secret, body)
                self.assertNotIn(b"top-secret", body)
                self.assertNotIn(b"root:", body)


if __name__ == "__main__":
    unittest.main()
