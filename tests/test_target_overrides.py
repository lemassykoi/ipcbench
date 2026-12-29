import importlib.util
import json
import os
import sys
import tempfile
import types
import unittest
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


STATUS = _load_module("dashboard/status.py", "f10_status")
RUNNER = _load_module("runner.py", "f10_runner")


class EngineTargetMaxTokensTest(unittest.TestCase):
    def test_64k_target_declares_max_tokens(self):
        self.assertEqual(engine.TARGETS["pgx2-nemochonk-64k"]["max_tokens"], 65536)

    def test_other_targets_have_no_max_tokens(self):
        for name, spec in engine.TARGETS.items():
            if name == "pgx2-nemochonk-64k":
                continue
            self.assertNotIn("max_tokens", spec, name)

    def test_find_target_returns_max_tokens_copy(self):
        t = engine.find_target("pgx2-nemochonk-64k")
        self.assertEqual(t["max_tokens"], 65536)
        self.assertEqual(t["model"], "nemochonk")
        t["max_tokens"] = 1
        self.assertEqual(engine.TARGETS["pgx2-nemochonk-64k"]["max_tokens"], 65536)

    def test_find_target_adhoc_spec_max_tokens_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = os.path.join(tmp, "f10-adhoc.json")
            with open(p, "w") as f:
                json.dump({"base": "http://127.0.0.1:9/v1", "model": "m",
                           "max_tokens": 12345}, f)
            with mock.patch.object(engine, "adhoc_path", return_value=p):
                t = engine.find_target("f10-adhoc")
            self.assertEqual(t["max_tokens"], 12345)
            self.assertTrue(t["_adhoc"])
            with open(p, "w") as f:
                json.dump({"base": "http://127.0.0.1:9/v1", "model": "m"}, f)
            with mock.patch.object(engine, "adhoc_path", return_value=p):
                t = engine.find_target("f10-adhoc")
            self.assertIsNone(t["max_tokens"])


class RunnerTargetOverrideTest(unittest.TestCase):
    def _load_default_tasks(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("BENCH_MAX_TOKENS", None)
            return RUNNER.load_tasks()

    def test_target_override_applies_to_repo_tasks(self):
        tasks = self._load_default_tasks()
        self.assertTrue(tasks)
        self.assertTrue(any(c.get("max_tokens") != 65536 for c in tasks))
        target = engine.find_target("pgx2-nemochonk-64k")
        out = RUNNER.apply_target_overrides(tasks, target)
        self.assertIs(out, tasks)
        for cfg in tasks:
            self.assertEqual(cfg["max_tokens"], 65536, cfg["id"])

    def test_target_without_override_keeps_task_defaults(self):
        tasks = self._load_default_tasks()
        defaults = {c["id"]: c["max_tokens"] for c in tasks}
        target = engine.find_target("pgx2-nemochonk-nvfp4")
        self.assertNotIn("max_tokens", target)
        RUNNER.apply_target_overrides(tasks, target)
        for cfg in tasks:
            self.assertEqual(cfg["max_tokens"], defaults[cfg["id"]], cfg["id"])

    def test_target_spec_overrides_task_json_in_sample_dicts(self):
        tasks = [{"id": "a", "max_tokens": 8192}, {"id": "b", "max_tokens": 4096}]
        RUNNER.apply_target_overrides(tasks, {"max_tokens": 65536})
        self.assertEqual([c["max_tokens"] for c in tasks], [65536, 65536])

    def test_env_override_wins_over_target_spec(self):
        with mock.patch.dict(os.environ, {"BENCH_MAX_TOKENS": "12345"}, clear=False):
            tasks = [{"id": "a", "max_tokens": 8192}]
            RUNNER.apply_target_overrides(tasks, {"max_tokens": 65536})
            self.assertEqual(tasks[0]["max_tokens"], 12345)
            loaded = RUNNER.load_tasks()
            self.assertTrue(loaded)
            for cfg in loaded:
                self.assertEqual(cfg["max_tokens"], 12345, cfg["id"])

    def test_apply_target_overrides_ignores_absent_or_none(self):
        tasks = [{"id": "a", "max_tokens": 8192}]
        RUNNER.apply_target_overrides(tasks, {"max_tokens": None})
        self.assertEqual(tasks[0]["max_tokens"], 8192)
        RUNNER.apply_target_overrides(tasks, {})
        self.assertEqual(tasks[0]["max_tokens"], 8192)
        RUNNER.apply_target_overrides(tasks, None)
        self.assertEqual(tasks[0]["max_tokens"], 8192)

    def test_main_locked_passes_target_max_tokens_to_tasks(self):
        target = engine.find_target("pgx2-nemochonk-64k")
        target["sample_host"] = None
        captured = []

        def fake_run_single(t, key, cfg, prompt, outdir, name, extra):
            captured.append(cfg["max_tokens"])
            return ("ok", {"decode_tps": 1.0, "turns": 1}, {}, None)

        args = types.SimpleNamespace(target="pgx2-nemochonk-64k", only="long-context-log-dig",
                                     runs=1)
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {}, clear=False), \
             mock.patch.object(RUNNER, "get_key", return_value="k"), \
             mock.patch.object(RUNNER, "run_single", side_effect=fake_run_single):
            os.environ.pop("BENCH_MAX_TOKENS", None)
            args.out = tmp
            rc = RUNNER._main_locked(args, target)
        self.assertEqual(rc, 0)
        self.assertEqual(captured, [65536])


class OneshotSampleHostDispatchTest(unittest.TestCase):
    def _body(self, **over):
        body = {"label": "f10 oneshot", "endpoint": "http://127.0.0.1:9/v1",
                "model": "m", "api_key": "k", "effort": "high", "runs": 1,
                "tasks": "all"}
        body.update(over)
        return body

    def _dispatch(self, body):
        h = object.__new__(STATUS.Handler)
        with mock.patch.object(STATUS, "runner_busy", return_value=[]), \
             mock.patch.object(STATUS, "spawn", return_value=4242) as spawn, \
             mock.patch.object(STATUS, "joblog_append") as joblog:
            code, obj = h._dispatch_post("/api/oneshot", body)
        return code, obj, spawn, joblog

    def test_sample_host_forwarded_and_logged(self):
        code, obj, spawn, joblog = self._dispatch(
            self._body(sample_host=" 10.0.0.51 "))
        self.assertEqual(code, 202)
        self.assertEqual(obj["pid"], 4242)
        cmd = spawn.call_args[0][0]
        self.assertEqual(cmd[0], sys.executable)
        self.assertEqual(cmd[1], "oneshot.py")
        self.assertIn("--sample-host", cmd)
        self.assertEqual(cmd[cmd.index("--sample-host") + 1], "10.0.0.51")
        self.assertEqual(spawn.call_args[1]["env_extra"], {"IPC_ONESHOT_KEY": "k"})
        self.assertNotIn("k", cmd)
        rec = joblog.call_args[0][0]
        self.assertEqual(rec["sample_host"], "10.0.0.51")
        self.assertNotIn("k", rec.values())
        self.assertNotIn("api_key", rec)

    def test_bad_sample_host_rejected_without_spawn(self):
        for bad in ("", "   ", "bad host", "host;id", "host$(id)", "a/b",
                    "a\nb", "-oops", ".", "..", 123, ["10.0.0.1"]):
            code, obj, spawn, joblog = self._dispatch(
                self._body(sample_host=bad))
            self.assertEqual(code, 400, repr(bad))
            self.assertIn("sample_host", obj["error"])
            spawn.assert_not_called()
            joblog.assert_not_called()

    def test_absent_sample_host_leaves_command_unchanged(self):
        code, obj, spawn, joblog = self._dispatch(self._body())
        self.assertEqual(code, 202)
        cmd = spawn.call_args[0][0]
        self.assertNotIn("--sample-host", cmd)
        rec = joblog.call_args[0][0]
        self.assertNotIn("sample_host", rec)

    def test_null_sample_host_treated_as_absent(self):
        code, obj, spawn, joblog = self._dispatch(
            self._body(sample_host=None))
        self.assertEqual(code, 202)
        self.assertNotIn("--sample-host", spawn.call_args[0][0])

    def test_run_64k_target_spawns_run_target(self):
        h = object.__new__(STATUS.Handler)
        with mock.patch.object(STATUS, "runner_busy", return_value=[]), \
             mock.patch.object(STATUS, "spawn", return_value=777) as spawn, \
             mock.patch.object(STATUS, "joblog_append"):
            code, obj = h._dispatch_post(
                "/api/run", {"target": "pgx2-nemochonk-64k"})
        self.assertEqual(code, 202)
        self.assertEqual(spawn.call_args[0][0][:3],
                         ["bash", "scripts/run_target.sh",
                          "pgx2-nemochonk-64k"])


if __name__ == "__main__":
    unittest.main()
