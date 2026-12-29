import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import oneshot


class _FakeRun:
    """Stand-in for subprocess.run: records steps and returns configured rcs."""

    def __init__(self, failures=None, on_call=None):
        self.failures = failures or {}
        self.on_call = on_call
        self.calls = []

    def __call__(self, cmd, *args, **kwargs):
        step = None
        for tok in cmd:
            base = os.path.basename(str(tok))
            if base in ("runner.py", "reempty.py", "grade.py", "report.py"):
                step = base[:-3]
                break
        self.calls.append(step)
        if self.on_call is not None:
            self.on_call(step)
        return subprocess.CompletedProcess(cmd, self.failures.get(step, 0))


class OneshotCompleteMarkerTest(unittest.TestCase):
    def _run_oneshot(self, tmp, slug, failures=None, on_call=None):
        fake = _FakeRun(failures=failures, on_call=on_call)
        argv = [
            "oneshot.py",
            "--label", "f7 marker test",
            "--endpoint", "http://127.0.0.1:9/v1",
            "--model", "dummy-model",
            "--slug", slug,
            "--runs", "1",
        ]
        with mock.patch.object(oneshot, "HERE", tmp), \
             mock.patch.object(oneshot.sys, "argv", argv), \
             mock.patch.object(oneshot.subprocess, "run", side_effect=fake), \
             mock.patch.object(oneshot.bench_lock, "skip_if_inherited",
                               return_value=True), \
             mock.patch.dict(os.environ, {"IPC_ONESHOT_KEY": "dummy-key"}):
            rc = oneshot.main()
        return rc, fake

    def test_all_steps_succeed_writes_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f7-oneshot-ok"
            rc, fake = self._run_oneshot(tmp, slug)
            self.assertEqual(rc, 0)
            self.assertEqual(fake.calls, ["runner", "reempty", "grade", "report"])
            d = os.path.join(tmp, "results", slug)
            complete = os.path.join(d, ".complete")
            self.assertTrue(os.path.isfile(complete))
            with open(complete) as f:
                content = f.read().strip()
            self.assertRegex(
                content,
                rf"^RUN_COMPLETE {re.escape(slug)} "
                r"\d{4}-\d{2}-\d{2}_\d{2}:\d{2}:\d{2}$")
            self.assertFalse(os.path.exists(os.path.join(d, ".failed")))
            with open(os.path.join(d, "oneshot.json")) as f:
                meta = json.load(f)
            self.assertIsNone(meta["failed_step"])

    def test_runner_failure_writes_no_complete_and_stops_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f7-oneshot-fail"
            rc, fake = self._run_oneshot(tmp, slug, failures={"runner": 1})
            self.assertEqual(rc, 1)
            self.assertEqual(fake.calls, ["runner"])
            d = os.path.join(tmp, "results", slug)
            self.assertFalse(os.path.exists(os.path.join(d, ".complete")))
            failed = os.path.join(d, ".failed")
            self.assertTrue(os.path.isfile(failed))
            with open(failed) as f:
                marker = json.load(f)
            self.assertEqual(marker["slug"], slug)
            self.assertEqual(marker["failed_step"], "runner")
            self.assertTrue(marker.get("ts"))
            with open(os.path.join(d, "oneshot.json")) as f:
                meta = json.load(f)
            self.assertEqual(meta["failed_step"], "runner")

    def test_later_step_failure_stops_chain(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f7-oneshot-grade-fail"
            rc, fake = self._run_oneshot(tmp, slug, failures={"grade": 2})
            self.assertEqual(rc, 1)
            self.assertEqual(fake.calls, ["runner", "reempty", "grade"])
            d = os.path.join(tmp, "results", slug)
            self.assertFalse(os.path.exists(os.path.join(d, ".complete")))
            with open(os.path.join(d, ".failed")) as f:
                self.assertEqual(json.load(f)["failed_step"], "grade")

    def test_stale_complete_removed_before_failed_rerun(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f7-oneshot-stale"
            d = os.path.join(tmp, "results", slug)
            os.makedirs(d)
            stale = os.path.join(d, ".complete")
            with open(stale, "w") as f:
                f.write(f"RUN_COMPLETE {slug} 2026-01-01_00:00:00\n")
            seen = {}

            def on_call(step):
                if not seen:
                    seen["complete_exists"] = os.path.exists(stale)

            rc, fake = self._run_oneshot(
                tmp, slug, failures={"reempty": 1}, on_call=on_call)
            self.assertEqual(rc, 1)
            self.assertEqual(fake.calls, ["runner", "reempty"])
            self.assertFalse(seen.get("complete_exists", True),
                             "stale .complete must be removed before steps run")
            self.assertFalse(os.path.exists(stale))
            with open(os.path.join(d, ".failed")) as f:
                marker = json.load(f)
            self.assertEqual(marker["failed_step"], "reempty")

    def test_stale_failed_marker_cleared_on_success(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f7-oneshot-recover"
            d = os.path.join(tmp, "results", slug)
            os.makedirs(d)
            with open(os.path.join(d, ".failed"), "w") as f:
                json.dump({"slug": slug, "failed_step": "runner"}, f)
            rc, _ = self._run_oneshot(tmp, slug)
            self.assertEqual(rc, 0)
            self.assertFalse(os.path.exists(os.path.join(d, ".failed")))
            self.assertTrue(os.path.isfile(os.path.join(d, ".complete")))


class RunTargetScriptCompleteMarkerTest(unittest.TestCase):
    TARGET = "__f7_invalid_target__"

    def test_script_syntax(self):
        script = os.path.join(REPO_ROOT, "scripts", "run_target.sh")
        r = subprocess.run(["bash", "-n", script],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_target_fails_without_complete_and_cleans_up(self):
        # Run the real script body in a sandbox repository copy: only the
        # hard-coded repo cd is redirected so the real results/ tree is never
        # written to by the test suite.
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            os.makedirs(os.path.join(repo, "scripts"))
            real_script = os.path.join(REPO_ROOT, "scripts", "run_target.sh")
            with open(real_script, encoding="utf-8") as f:
                src = f.read()
            sandbox_src = re.sub(r"(?m)^cd .*$", f"cd {repo}", src, count=1)
            self.assertNotEqual(sandbox_src, src, "script cd line not found")
            script = os.path.join(repo, "scripts", "run_target.sh")
            with open(script, "w", encoding="utf-8") as f:
                f.write(sandbox_src)
            os.chmod(script, 0o755)
            with open(os.path.join(repo, "runner.py"), "w", encoding="utf-8") as f:
                f.write("import sys\n"
                        "sys.stderr.write('fake runner failure\\n')\n"
                        "sys.exit(2)\n")

            tdir = os.path.join(repo, "results", self.TARGET)
            os.makedirs(tdir, exist_ok=True)
            # Also prove a stale marker from a previous run does not survive.
            with open(os.path.join(tdir, ".complete"), "w") as f:
                f.write(f"RUN_COMPLETE {self.TARGET} 2026-01-01_00:00:00\n")
            lockpath = os.path.join(tmp, ".bench.lock")
            env = {**os.environ, "BENCH_LOCK_PATH": lockpath}
            env.pop("BENCH_LOCK_HELD", None)
            r = subprocess.run(
                ["bash", script, self.TARGET],
                cwd=repo, env=env, capture_output=True, text=True,
                timeout=60)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("runner", r.stderr)
            self.assertIn("failed", r.stderr)
            self.assertFalse(
                os.path.exists(os.path.join(tdir, ".complete")),
                ".complete must not exist after a failed chain")
            runner_log = os.path.join(tdir, "runner.log")
            self.assertTrue(os.path.isfile(runner_log))
            with open(runner_log, encoding="utf-8") as f:
                self.assertIn("fake runner failure", f.read())
            for later in ("reempty.log", "grade.log", "report.log"):
                self.assertFalse(
                    os.path.exists(os.path.join(tdir, later)),
                    f"{later} must not be produced after runner fails")
        self.assertFalse(os.path.exists(
            os.path.join(REPO_ROOT, "results", self.TARGET)))


if __name__ == "__main__":
    unittest.main()
