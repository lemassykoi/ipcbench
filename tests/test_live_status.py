import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


STATUS = _load_module("dashboard/status.py", "f8_status")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data)


def _write_live(results_dir, target, ws, record):
    path = os.path.join(results_dir, target, "workspaces", ws, "_live.json")
    _write(path, record if isinstance(record, str) else json.dumps(record))
    return path


SIGTERM_CHILD = r"""
import os, sys, time
repo, tmp = sys.argv[1], sys.argv[2]
sys.path.insert(0, repo)
sys.path.insert(0, os.path.join(repo, "bridges"))
import runner

class Toolbox:
    tools = []
    def close(self):
        print("TOOLBOX_CLOSED", flush=True)

class Checks:
    def grade(self, ctx):
        return {"pass": True, "issues": [], "checks": {}}

def fake_chat(*a, **k):
    time.sleep(60)
    return {"content": "x", "reasoning": "", "tool_calls": [], "usage": {},
            "total": 0.0}

runner.open_toolbox = lambda *a, **k: Toolbox()
runner.load_checks = lambda cfg: Checks()
runner.chat = fake_chat
cfg = {"id": "sig-task", "dir": os.path.join(tmp, "task"),
       "mode": "agent", "max_tokens": 16, "max_rounds": 2}
os.makedirs(cfg["dir"], exist_ok=True)
outdir = os.path.join(tmp, "results", "sig-target")
t = {"_name": "sig-target"}
runner.run_agent(t, "key", cfg, "prompt", outdir, "sig-task_r1", {})
"""


class LiveStatusTest(unittest.TestCase):
    @staticmethod
    def _stop_proc(p):
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def _spawn(self, code, *extra):
        p = subprocess.Popen([sys.executable, "-c", code, *extra])
        self.addCleanup(self._stop_proc, p)
        return p

    def _wait_cmdline(self, p, needle, timeout=5):
        deadline = time.time() + timeout
        cmd = ""
        while time.time() < deadline:
            if p.poll() is not None:
                break
            cmd = STATUS._proc_cmdline(p.pid) or ""
            if needle in cmd:
                return cmd
            time.sleep(0.02)
        self.fail(f"cmdline for pid {p.pid} never contained {needle!r}: {cmd!r}")

    def _dead_pid(self):
        p = subprocess.Popen([sys.executable, "-c", "pass"])
        p.wait(timeout=5)
        return p.pid

    def _suites(self, tmp, results, targets):
        return {"ipcbench": {"dir": tmp, "results": results, "targets": list(targets)}}

    def test_dead_pid_hidden_by_target_state_and_removed_by_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            target = "t-dead"
            os.makedirs(os.path.join(results, target, "workspaces", "task_r1"))
            dead = self._dead_pid()
            live = {"test": "task", "target": target, "round": 1,
                    "max_rounds": 4, "phase": "tools_done", "pid": dead}
            path = _write_live(results, target, "task_r1", live)
            self.assertFalse(STATUS._live_is_active(live, target))
            with mock.patch.object(STATUS, "SUITES", self._suites(tmp, results, [target])):
                st = STATUS.target_state("ipcbench", target)
            self.assertEqual(st["live"], [])
            self.assertEqual(STATUS.cleanup_stale_live(results), 1)
            self.assertFalse(os.path.exists(path))

    def test_active_runner_is_shown_and_kept_by_cleanup(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            target = "t-active"
            os.makedirs(os.path.join(results, target, "workspaces", "task_r1"))
            p = self._spawn("import time; time.sleep(60)",
                            "runner.py", "--target", target)
            self._wait_cmdline(p, "runner.py --target")
            live = {"test": "task", "target": target, "round": 2, "max_rounds": 4,
                    "phase": "tools_done", "pid": p.pid}
            path = _write_live(results, target, "task_r1", live)
            self.assertTrue(STATUS._live_is_active(dict(live), target))
            with mock.patch.object(STATUS, "SUITES", self._suites(tmp, results, [target])):
                st = STATUS.target_state("ipcbench", target)
            self.assertEqual(len(st["live"]), 1)
            self.assertEqual(st["live"][0]["name"], "task_r1")
            self.assertEqual(st["live"][0]["pid"], p.pid)
            self.assertEqual(STATUS.cleanup_stale_live(results), 0)
            self.assertTrue(os.path.exists(path))
            # Explicitly killed pids are cleaned even while still alive.
            self.assertEqual(STATUS.cleanup_stale_live(results, killed_pids=[p.pid]), 1)
            self.assertFalse(os.path.exists(path))

    def test_alive_non_runner_pid_is_treated_as_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            target = "t-unrelated"
            os.makedirs(os.path.join(results, target, "workspaces", "task_r1"))
            p = self._spawn("import time; time.sleep(60)")
            self._wait_cmdline(p, "time.sleep")
            live = {"test": "task", "target": target, "pid": p.pid}
            path = _write_live(results, target, "task_r1", live)
            self.assertFalse(STATUS._live_is_active(live, target))
            with mock.patch.object(STATUS, "SUITES", self._suites(tmp, results, [target])):
                st = STATUS.target_state("ipcbench", target)
            self.assertEqual(st["live"], [])
            self.assertEqual(STATUS.cleanup_stale_live(results), 1)
            self.assertFalse(os.path.exists(path))

    def test_target_mismatch_is_stale(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            target_a, target_b = "t-a", "t-b"
            os.makedirs(os.path.join(results, target_a, "workspaces", "task_r1"))
            p = self._spawn("import time; time.sleep(60)",
                            "runner.py", "--target", target_b)
            self._wait_cmdline(p, f"runner.py --target {target_b}")
            live_b = {"test": "task", "target": target_b, "pid": p.pid}
            self.assertTrue(STATUS._live_is_active(live_b, target_b))
            self.assertFalse(STATUS._live_is_active(live_b, target_a))
            # Record claims target_a but runner cmdline is for target_b.
            live_claim_a = {"test": "task", "target": target_a, "pid": p.pid}
            self.assertFalse(STATUS._live_is_active(live_claim_a, target_a))
            path = _write_live(results, target_a, "task_r1", live_b)
            with mock.patch.object(STATUS, "SUITES",
                                   self._suites(tmp, results, [target_a])):
                st = STATUS.target_state("ipcbench", target_a)
            self.assertEqual(st["live"], [])
            self.assertEqual(STATUS.cleanup_stale_live(results), 1)
            self.assertFalse(os.path.exists(path))

    def test_old_or_corrupt_formats_are_not_active_and_cleaned(self):
        with tempfile.TemporaryDirectory() as tmp:
            results = os.path.join(tmp, "results")
            target = "t-old"
            for rec in ({}, {"pid": None}, {"pid": "abc"}, {"pid": 0},
                        {"pid": -1}, {"pid": True}, "junk"):
                self.assertFalse(STATUS._live_is_active(rec, target))
            bad = _write_live(results, target, "ws-r1", "{not json")
            _write_live(results, target, "ws-r2", {"test": "task"})
            self.assertEqual(STATUS.cleanup_stale_live(results), 2)
            self.assertFalse(os.path.exists(bad))

    def test_abort_cleans_stale_live_and_keeps_response_compatible(self):
        seen = {}

        def fake_cleanup(root=None, killed_pids=None):
            seen["killed_pids"] = set(killed_pids or ())
            return 3

        with mock.patch.object(STATUS.glob, "glob", return_value=[]), \
                mock.patch.object(STATUS, "runner_busy", return_value=[]), \
                mock.patch.object(STATUS, "cleanup_stale_live", side_effect=fake_cleanup), \
                mock.patch.object(STATUS, "joblog_append"):
            code, obj = STATUS.Handler._dispatch_post(object(), "/api/abort", {})
        self.assertEqual(code, 200)
        self.assertTrue(obj["ok"])
        self.assertEqual(obj["killed"], [])
        self.assertEqual(obj["cleaned"], 3)
        self.assertEqual(seen["killed_pids"], set())

    def test_run_agent_sigterm_removes_live_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = subprocess.Popen(
                [sys.executable, "-c", SIGTERM_CHILD, REPO_ROOT, tmp],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.addCleanup(self._stop_proc, p)
            live_path = os.path.join(tmp, "results", "sig-target", "workspaces",
                                     "sig-task_r1", "_live.json")
            deadline = time.time() + 10
            while time.time() < deadline and not os.path.exists(live_path):
                if p.poll() is not None:
                    break
                time.sleep(0.05)
            if not os.path.exists(live_path):
                out, err = p.communicate(timeout=5)
                self.fail(f"child never wrote _live.json: rc={p.returncode} "
                          f"out={out!r} err={err!r}")
            p.terminate()
            try:
                out, err = p.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
                out, err = p.communicate()
                self.fail(f"child did not exit on SIGTERM: out={out!r} err={err!r}")
            self.assertEqual(p.returncode, 143, f"out={out!r} err={err!r}")
            self.assertFalse(os.path.exists(live_path),
                             "SIGTERM handler must let run_agent finally remove _live.json")
            self.assertIn("TOOLBOX_CLOSED", out)


if __name__ == "__main__":
    unittest.main()
