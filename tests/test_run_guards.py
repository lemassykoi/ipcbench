import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import engine


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


STATUS = _load_module("dashboard/status.py", "f9_status")
RUNNER = _load_module("runner.py", "f9_runner")

EXPECTED_HISTORY = {
    "4070", "3090", "gb10", "pgx1", "pgx-tp2", "pair-tf", "pair-qwen",
    "pair-hy4", "pair-glm53", "3090-v31-yarn524k",
}
ACTIVE_TARGETS = sorted(engine.TARGETS)


class EngineHistoryTargetTest(unittest.TestCase):
    def test_history_targets_contents(self):
        self.assertEqual(engine.HISTORY_TARGETS, EXPECTED_HISTORY)
        self.assertEqual(set(engine.HISTORY), EXPECTED_HISTORY)
        self.assertTrue(set(engine.TARGETS).isdisjoint(EXPECTED_HISTORY))
        for name in EXPECTED_HISTORY:
            self.assertIsNone(engine.find_target(name), name)

    def test_is_runnable_target(self):
        self.assertTrue(ACTIVE_TARGETS)
        for name in ACTIVE_TARGETS:
            self.assertTrue(engine.is_runnable_target(name), name)
        for name in EXPECTED_HISTORY:
            self.assertFalse(engine.is_runnable_target(name), name)
        self.assertFalse(engine.is_runnable_target("some-adhoc-slug"))
        self.assertFalse(engine.is_runnable_target("no-such-target"))

    def test_get_key_adhoc_env_unset_clear_runtime_error(self):
        env_name = "IPC_TEST_ADHOC_KEY_UNSET"
        target = {"key_env": env_name, "key_path": None, "key_host": None,
                  "key_file": None}
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(env_name, None)
            with self.assertRaises(RuntimeError) as cm:
                engine.get_key(target)
        msg = str(cm.exception)
        self.assertIn(env_name, msg)
        self.assertIn("missing API key env", msg)
        self.assertIn("ad-hoc slugs cannot be re-run without the key", msg)

    def test_get_key_adhoc_env_set_returns_key(self):
        env_name = "IPC_TEST_ADHOC_KEY_SET"
        with mock.patch.dict(os.environ, {env_name: "  secret-key-123  "},
                             clear=False):
            self.assertEqual(engine.get_key({"key_env": env_name, "key_path": None}),
                             "secret-key-123")

    def test_get_key_no_key_source_raises_runtime_error_not_typeerror(self):
        with self.assertRaises(RuntimeError) as cm:
            engine.get_key({"key_path": None})
        self.assertIn("no API key configured", str(cm.exception))


class StatusRunGuardTest(unittest.TestCase):
    def test_active_configured_target_ok(self):
        self.assertTrue(ACTIVE_TARGETS)
        for name in ACTIVE_TARGETS:
            self.assertEqual(STATUS.check_run_target(name), (200, None), name)

    def test_history_target_400(self):
        for name in EXPECTED_HISTORY:
            code, err = STATUS.check_run_target(name)
            self.assertEqual(code, 400, name)
            self.assertIsNotNone(err)
            self.assertIn("historical/disabled", err)
            self.assertIn(name, err)

    def test_unknown_target_404(self):
        code, err = STATUS.check_run_target("definitely-unknown-target-f9")
        self.assertEqual(code, 404)
        self.assertIn("unknown target", err)

    def test_adhoc_slug_400_mentions_oneshot(self):
        slug = "f9-adhoc-slug-not-in-targets"
        self.assertNotIn(slug, engine.TARGETS)
        with mock.patch.object(STATUS, "find_target",
                               return_value={"base": "http://127.0.0.1:9/v1",
                                             "_adhoc": True}):
            code, err = STATUS.check_run_target(slug)
        self.assertEqual(code, 400)
        self.assertIn("ad-hoc", err)
        self.assertIn("/api/oneshot", err)

    def test_bad_target_chars_400(self):
        for bad in ("", "bad target", "../etc", "foo/bar", "a;b"):
            code, err = STATUS.check_run_target(bad)
            self.assertEqual(code, 400, repr(bad))
            self.assertEqual(err, "bad target")

    def test_dispatch_run_history_rejected_without_spawn(self):
        h = object.__new__(STATUS.Handler)
        with mock.patch.object(STATUS, "runner_busy", return_value=[]), \
             mock.patch.object(STATUS, "spawn") as spawn, \
             mock.patch.object(STATUS, "joblog_append") as joblog:
            code, obj = h._dispatch_post("/api/run", {"target": "3090"})
        self.assertEqual(code, 400)
        self.assertIn("historical/disabled", obj["error"])
        spawn.assert_not_called()
        joblog.assert_not_called()

    def test_dispatch_run_active_still_spawns(self):
        active = ACTIVE_TARGETS[0]
        h = object.__new__(STATUS.Handler)
        with mock.patch.object(STATUS, "runner_busy", return_value=[]), \
             mock.patch.object(STATUS, "spawn", return_value=12345) as spawn, \
             mock.patch.object(STATUS, "joblog_append"):
            code, obj = h._dispatch_post("/api/run", {"target": active})
        self.assertEqual(code, 202)
        self.assertEqual(obj["pid"], 12345)
        cmd = spawn.call_args[0][0]
        self.assertEqual(cmd[:3], ["bash", "scripts/run_target.sh", active])

    def test_api_engines_marks_runnable_and_history(self):
        with tempfile.TemporaryDirectory() as tmp:
            ad = os.path.join(tmp, "results", ".adhoc")
            os.makedirs(ad)
            with open(os.path.join(ad, "f9-temp-adhoc.json"), "w") as f:
                json.dump({"base": "http://127.0.0.1:9/v1", "model": "m",
                           "label": "temp"}, f)
            h = object.__new__(STATUS.Handler)
            h.path = "/api/engines"
            captured = {}
            h._send = lambda code, body, ctype: captured.update(code=code, body=body)
            with mock.patch.object(STATUS, "ROOT", tmp):
                h.do_GET()
        self.assertEqual(captured["code"], 200)
        items = json.loads(captured["body"])
        by_name = {x["name"]: x for x in items}
        for name in EXPECTED_HISTORY:
            self.assertIs(by_name[name]["runnable"], False, name)
            self.assertIs(by_name[name]["history"], True, name)
        for name in ACTIVE_TARGETS:
            self.assertIs(by_name[name]["runnable"], True, name)
            self.assertNotIn("history", by_name[name], name)
        self.assertEqual(by_name["f9-temp-adhoc"]["kind"], "adhoc")
        self.assertIs(by_name["f9-temp-adhoc"]["runnable"], False)


class RunnerGuardTest(unittest.TestCase):
    def test_runner_refuses_history_target_early(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            cp = subprocess.run(
                [sys.executable, "runner.py", "--target", "3090", "--out", out],
                cwd=REPO_ROOT, capture_output=True, text=True, timeout=15)
            self.assertNotEqual(cp.returncode, 0)
            self.assertIn("3090", cp.stderr)
            self.assertIn("historical/disabled", cp.stderr)
            self.assertNotIn("Traceback", cp.stderr)
            self.assertFalse(os.path.exists(out))
            self.assertEqual(os.listdir(tmp), [])

    def test_runner_adhoc_missing_key_clean_error(self):
        env_name = "IPC_TEST_RUNNER_ADHOC_MISSING"
        adhoc_t = {"base": "http://127.0.0.1:9/v1", "key_host": None,
                   "key_path": None, "key_env": env_name, "key_file": None,
                   "model": "m", "extra": {}, "sample_host": None, "_adhoc": True}
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "out")
            err = io.StringIO()
            with mock.patch.object(RUNNER, "find_target", return_value=adhoc_t), \
                 mock.patch.object(RUNNER.bench_lock, "skip_if_inherited",
                                   return_value=True), \
                 mock.patch.object(RUNNER.sys, "argv",
                                   ["runner.py", "--target", "adhoc-missing-key",
                                    "--out", out]), \
                 mock.patch.dict(os.environ, {}, clear=False), \
                 redirect_stderr(err):
                os.environ.pop(env_name, None)
                rc = RUNNER.main()
            self.assertEqual(rc, 1)
            msg = err.getvalue()
            self.assertIn("missing API key env", msg)
            self.assertIn(env_name, msg)
            self.assertNotIn("Traceback", msg)
            self.assertFalse(os.path.exists(out))

    def test_runner_adhoc_with_key_present_not_blocked(self):
        env_name = "IPC_TEST_RUNNER_ADHOC_KEY_SET"
        adhoc_t = {"base": "http://127.0.0.1:9/v1", "key_host": None,
                   "key_path": None, "key_env": env_name, "key_file": None,
                   "model": "m", "extra": {}, "sample_host": None, "_adhoc": True}
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.object(RUNNER, "find_target", return_value=adhoc_t), \
             mock.patch.object(RUNNER, "_main_locked", return_value=0) as locked, \
             mock.patch.object(RUNNER.bench_lock, "skip_if_inherited",
                               return_value=True), \
             mock.patch.object(RUNNER.sys, "argv",
                               ["runner.py", "--target", "adhoc-with-key",
                                "--out", tmp]), \
             mock.patch.dict(os.environ, {env_name: "key-present"}, clear=False):
            rc = RUNNER.main()
        self.assertEqual(rc, 0)
        locked.assert_called_once()
        self.assertEqual(locked.call_args[0][1]["key_env"], env_name)


if __name__ == "__main__":
    unittest.main()
