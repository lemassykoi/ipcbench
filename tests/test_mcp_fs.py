import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import mcp_client


class McpFsSandboxTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = os.path.realpath(self._tmp.name)
        self.ws = os.path.join(self.tmp, "ws")
        self.outside = os.path.join(self.tmp, "outside")
        os.makedirs(os.path.join(self.ws, "exports"))
        os.makedirs(os.path.join(self.ws, "_shots"))
        os.makedirs(self.outside)

        self._write(os.path.join(self.ws, "file.txt"), "hello")
        self._write(os.path.join(self.ws, "generate.py"), "print('hi')\n")
        self._write(os.path.join(self.ws, "verify.py"), "print('verify')\n")
        self._write(os.path.join(self.ws, "script.py"), "print('script')\n")
        self._write(os.path.join(self.ws, "diagram.html"), "<html></html>\n")
        self._write(os.path.join(self.ws, "a.html"), "<html>a</html>\n")
        self._write(os.path.join(self.ws, "doc.docx"), "PK\x03\x04dummy")
        self._write(os.path.join(self.ws, "exports", "preview.png"), "png")
        self._write(os.path.join(self.ws, "exports", "led_closeup.png"), "png")
        self._write(os.path.join(self.outside, "secret.txt"), "top secret")
        self._write(os.path.join(self.outside, "x.py"), "print('evil')\n")
        self._write(os.path.join(self.outside, "x.zip"), "PK\x03\x04evil")

        os.symlink(os.path.join(self.outside, "secret.txt"),
                   os.path.join(self.ws, "symlink-to-outside"))
        os.symlink(self.outside, os.path.join(self.ws, "outlink"))

        self.tb = mcp_client.ToolBox(["fs"], self.ws)

    def tearDown(self):
        self._tmp.cleanup()

    @staticmethod
    def _write(path, content):
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def _exec_mocked(self, cmd):
        with mock.patch("mcp_client.subprocess.run") as run:
            run.return_value = subprocess.CompletedProcess(
                args=shlex.split(cmd), returncode=0, stdout="ok\n", stderr="")
            res = self.tb._fs("exec", {"cmd": cmd})
        return res, run

    # --- allowed ---------------------------------------------------------

    def test_write_read_list_normal(self):
        res = self.tb._fs("write_file", {"path": "notes/out.txt", "content": "bonjour"})
        self.assertIn("wrote notes/out.txt", res)
        with open(os.path.join(self.ws, "notes", "out.txt"), encoding="utf-8") as f:
            self.assertEqual(f.read(), "bonjour")
        self.assertEqual(self.tb._fs("read_file", {"path": "notes/out.txt"}), "bonjour")
        listing = self.tb._fs("list_dir", {})
        self.assertIn("file.txt", listing)
        self.assertIn("notes", listing)

    def test_ls_cat_real_commands(self):
        out = self.tb._fs("exec", {"cmd": "ls"})
        self.assertTrue(out.startswith("exit=0\n"), out)
        self.assertIn("file.txt", out)
        out = self.tb._fs("exec", {"cmd": "ls -la exports"})
        self.assertTrue(out.startswith("exit=0\n"), out)
        self.assertIn("preview.png", out)
        out = self.tb._fs("exec", {"cmd": "cat file.txt"})
        self.assertTrue(out.startswith("exit=0\n"), out)
        self.assertIn("hello", out)

    def test_allowed_commands_argv(self):
        cases = [
            ("ls", ["ls"]),
            ("ls -la", ["ls", "-la"]),
            ("ls exports", ["ls", "exports"]),
            ("cat file.txt", ["cat", "file.txt"]),
            ("unzip -l doc.docx", ["unzip", "-l", "doc.docx"]),
            ("python3 generate.py", ["python3", "generate.py"]),
            ("python3 verify.py exports/preview.png",
             ["python3", "verify.py", "exports/preview.png"]),
            ("python3 check_red.py exports/preview.png exports/led_closeup.png",
             ["python3", "check_red.py", "exports/preview.png", "exports/led_closeup.png"]),
            ("node script.py exports/preview.png",
             ["node", "script.py", "exports/preview.png"]),
        ]
        # check_red.py does not need to exist: only the script path is
        # required to be an existing workspace file.
        self._write(os.path.join(self.ws, "check_red.py"), "print('red')\n")
        for cmd, expected_argv in cases:
            with self.subTest(cmd=cmd):
                res, run = self._exec_mocked(cmd)
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], expected_argv)
                self.assertEqual(run.call_args.kwargs.get("cwd"), self.ws)
                self.assertTrue(run.call_args.kwargs.get("capture_output"))
                self.assertTrue(run.call_args.kwargs.get("text"))
                self.assertEqual(run.call_args.kwargs.get("timeout"), 120)
                self.assertTrue(res.startswith("exit=0\n"), res)

    def test_brave_allowed(self):
        url = "file://" + self.ws + "/diagram.html"
        cmd = (f"brave-browser --headless=new --disable-gpu --no-sandbox "
               f"--virtual-time-budget=5000 --dump-dom {url}")
        res, run = self._exec_mocked(cmd)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0], shlex.split(cmd))
        self.assertTrue(res.startswith("exit=0\n"), res)

    # --- denied ----------------------------------------------------------

    def assertDenied(self, cmd):
        res, run = self._exec_mocked(cmd)
        run.assert_not_called()
        self.assertIn("DENIED", res, f"{cmd!r} -> {res!r}")
        return res

    def test_denied_paths_and_code_exec(self):
        bad = [
            "cat ../x",
            "cat /etc/passwd",
            "cat symlink-to-outside",
            "cat outlink/secret.txt",
            "cat exports",
            "python3 -c \"import os\"",
            "python3 -m http.server",
            "python3 -",
            "python3 ../x.py",
            "python3 /tmp/evil.py",
            "python3 symlink-to-outside",
            "python3 script.py /etc/passwd",
            "python3 script.py ../outside/secret.txt",
            "node -e \"1\"",
            "node -p \"1\"",
            "node -",
            "node ../x.js",
            "unzip -l ../x.zip",
            "unzip -p doc.docx word/document.xml",
            "ls -a",
            "ls /etc",
            "ls ../outside",
            "brave-browser --headless --dump-dom file:///etc/passwd",
            "brave-browser --headless --dump-dom file://" + self.outside + "/secret.txt",
            "brave-browser --headless --dump-dom file://" + self.ws + "/symlink-to-outside",
            "brave-browser --headless --user-data-dir=/tmp/x --dump-dom "
            "file://" + self.ws + "/a.html",
            "brave-browser --headless --screenshot=/tmp/x.png --dump-dom "
            "file://" + self.ws + "/a.html",
            "brave-browser --headless --allow-file-access-from-files --dump-dom "
            "file://" + self.ws + "/a.html",
            "brave-browser --headless --dump-dom https://example.com/",
            "brave-browser --headless --dump-dom file://" + self.ws + "/a.html "
            "file://" + self.ws + "/diagram.html",
            "cat file.txt; ls",
            "cat file.txt | ls",
            "cat file.txt && ls",
            "cat file.txt > out.txt",
            "cat file.txt < file.txt",
            "ls\ncat file.txt",
            "cat `file.txt`",
            "rm file.txt",
            "",
        ]
        for cmd in bad:
            with self.subTest(cmd=cmd):
                self.assertDenied(cmd)

    def test_dispatch_rejects_escaped_paths_with_error(self):
        parts, rec = self.tb.dispatch(
            "write_file", {"path": "../evil", "content": "x"})
        self.assertTrue(parts[0]["text"].startswith("ERROR:"), parts[0]["text"])
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "evil")))
        self.assertIsNotNone(rec.get("error"))

        parts, rec = self.tb.dispatch(
            "read_file", {"path": "../outside/secret.txt"})
        self.assertTrue(parts[0]["text"].startswith("ERROR:"), parts[0]["text"])
        self.assertNotIn("top secret", parts[0]["text"])

        parts, rec = self.tb.dispatch(
            "write_file", {"path": "outlink/evil.txt", "content": "x"})
        self.assertTrue(parts[0]["text"].startswith("ERROR:"), parts[0]["text"])
        self.assertFalse(os.path.exists(os.path.join(self.outside, "evil.txt")))

    def test_dispatch_exec_denied_is_clean(self):
        with mock.patch("mcp_client.subprocess.run") as run:
            parts, rec = self.tb.dispatch("exec", {"cmd": "cat ../x"})
        run.assert_not_called()
        self.assertTrue(parts[0]["text"].startswith("DENIED"), parts[0]["text"])
        self.assertIn("DENIED", rec.get("result", ""))


if __name__ == "__main__":
    unittest.main()
