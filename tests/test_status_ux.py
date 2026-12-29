import importlib.util
import json
import os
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


STATUS = _load_module("dashboard/status.py", "f25_status")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data if isinstance(data, (str, bytes)) else json.dumps(data))


def _suites(tmp, targets=()):
    results = os.path.join(tmp, "results")
    return {"ipcbench": {"dir": tmp, "results": results,
                         "targets": list(targets)}}


class ConfigMetadataTest(unittest.TestCase):
    def _state(self, tmp, target, proc_cmds=None):
        suites = _suites(tmp, [target])
        with mock.patch.object(STATUS, "SUITES", suites):
            return STATUS.target_state("ipcbench", target,
                                       proc_cmds=[] if proc_cmds is None else proc_cmds)

    def test_active_target_config_and_no_secrets(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "pgx2-nemochonk-64k")
            os.makedirs(d)
            _write(os.path.join(d, "status.json"),
                   {"target": "pgx2-nemochonk-64k", "current": "START",
                    "done": [], "plan_total": 16, "started_ts": 1000.0})
            st = self._state(tmp, "pgx2-nemochonk-64k")
            c = st["config"]
            self.assertEqual(c["kind"], "active")
            self.assertEqual(c["model"], "nemochonk")
            self.assertEqual(c["endpoint"], "http://10.0.0.193:11474/v1")
            self.assertEqual(c["effort"], "max")
            self.assertEqual(c["max_tokens"], 65536)
            self.assertEqual(c["max_tokens_source"], "target")
            self.assertEqual(c["sample_host"], "10.0.0.193")
            self.assertEqual(c["seed"], 42)
            self.assertEqual(c["temperature"], 0.0)
            self.assertTrue(c["label"])
            blob = json.dumps(st)
            for bad in ("key_path", "key_host", "key_env", "key_file",
                        ".config/opencode", "keys/bench"):
                self.assertNotIn(bad, blob)

    def test_active_target_effort_from_chat_template_kwargs_and_task_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "results", "pgx1-qwen4-vllm"))
            st = self._state(tmp, "pgx1-qwen4-vllm")
            c = st["config"]
            self.assertEqual(c["kind"], "active")
            self.assertEqual(c["effort"], "xhigh")
            self.assertIsNone(c["max_tokens"])
            self.assertEqual(c["max_tokens_source"], "task default")

    def test_history_target_config(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "results", "3090"))
            st = self._state(tmp, "3090")
            c = st["config"]
            self.assertEqual(c["kind"], "history")
            self.assertEqual(c["model"], "qwen3.8-flash-next-unsloth-ud-iq4_xs")
            self.assertEqual(c["effort"], "high")
            self.assertEqual(c["temperature"], 0.0)
            blob = json.dumps(st)
            self.assertNotIn("key_path", blob)
            self.assertNotIn("api-key", blob)

    def test_adhoc_slug_reads_spec_and_oneshot_without_secret_leak(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f25-adhoc-slug"
            results = os.path.join(tmp, "results")
            spec = {
                "base": "http://10.0.0.51:8014/v1",
                "model": "muse-glimmer-1.5-30b",
                "key_env": "F25_SUPER_SECRET_ENV",
                "key_path": "/secret/f25/keyfile",
                "extra": {"chat_template_kwargs": {"reasoning_effort": "xhigh"},
                          "top_k": 20},
                "sample_host": "10.0.0.99",
                "max_tokens": 1234,
                "label": "F25 Spec Label",
            }
            _write(os.path.join(results, ".adhoc", slug + ".json"), spec)
            d = os.path.join(results, slug)
            _write(os.path.join(d, "oneshot.json"), {
                "slug": slug, "label": "F25 Run Label",
                "endpoint": "http://10.0.0.51:8014/v1",
                "model": "muse-glimmer-1.5-30b", "effort": "xhigh",
                "runs": 3, "tasks": "all", "failed_step": None,
            })
            st = self._state(tmp, slug)
            c = st["config"]
            self.assertEqual(c["kind"], "adhoc")
            self.assertEqual(c["label"], "F25 Run Label")
            self.assertEqual(c["endpoint"], "http://10.0.0.51:8014/v1")
            self.assertEqual(c["model"], "muse-glimmer-1.5-30b")
            self.assertEqual(c["effort"], "xhigh")
            self.assertEqual(c["max_tokens"], 1234)
            self.assertEqual(c["max_tokens_source"], "adhoc")
            self.assertEqual(c["sample_host"], "10.0.0.99")
            self.assertEqual(c["runs"], 3)
            self.assertEqual(c["tasks"], "all")
            self.assertEqual(c["seed"], 42)
            self.assertEqual(c["temperature"], 0.0)
            self.assertEqual(c["extra_params"].get("top_k"), 20)
            blob = json.dumps(st)
            for bad in ("F25_SUPER_SECRET_ENV", "/secret/f25/keyfile",
                        "key_env", "key_path"):
                self.assertNotIn(bad, blob)

    def test_adhoc_default_effort_and_tasks_list_from_spec_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "f25-adhoc-interrupted"
            results = os.path.join(tmp, "results")
            spec = {
                "base": "http://10.0.0.126:11474/v1",
                "model": "NemoChonk",
                "key_env": "IPC_ONESHOT_KEY",
                "extra": {"chat_template_kwargs": {"enable_thinking": False}},
                "label": "F25 Spec Only Label",
            }
            _write(os.path.join(results, ".adhoc", slug + ".json"), spec)
            d = os.path.join(results, slug)
            _write(os.path.join(d, "status.json"),
                   {"target": slug, "current": "task_r1", "done": [],
                    "plan_total": 4, "started_ts": 1000.0})
            _write(os.path.join(d, "metrics.jsonl"), "")
            st = self._state(tmp, slug)
            c = st["config"]
            self.assertEqual(c["kind"], "adhoc")
            self.assertEqual(c["label"], "F25 Spec Only Label")
            self.assertEqual(c["effort"], "default")
            self.assertEqual(c["extra_params"],
                             {"chat_template_kwargs": {"enable_thinking": False}})
            self.assertEqual(c["tasks"], None)
            self.assertEqual(st["state"], "interrupted")

    def test_runs_inferred_from_grades_runs_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "pgx1-qwen4-vllm")
            _write(os.path.join(d, "status.json"),
                   {"target": "pgx1-qwen4-vllm", "current": "ALL DONE",
                    "done": ["task-a_r1", "task-a_r2"],
                    "plan_total": 2, "started_ts": 900.0})
            _write(os.path.join(d, "GRADES.json"), {
                "summary": {"pass": 1, "partial": 0, "fail": 0},
                "tests": {"task-a": {"verdict": "pass",
                                     "runs": [{"run": "task-a_r1"},
                                              {"run": "task-a_r2"}]}},
            })
            st = self._state(tmp, "pgx1-qwen4-vllm")
            self.assertEqual(st["config"]["runs"], 2)
            self.assertEqual(st["config"]["tasks"], 1)
            self.assertEqual(st["state"], "completed")


class LifecycleStateTest(unittest.TestCase):
    def _state(self, tmp, target, proc_cmds=(), targets=None):
        suites = _suites(tmp, targets if targets is not None else [target])
        with mock.patch.object(STATUS, "SUITES", suites):
            return STATUS.target_state("ipcbench", target,
                                       proc_cmds=list(proc_cmds))

    def test_running_from_matching_process_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-run")
            _write(os.path.join(d, "status.json"),
                   {"target": "t-run", "current": "task-a_r1", "done": [],
                    "plan_total": 16, "started_ts": time.time() - 30})
            _write(os.path.join(d, "metrics.jsonl"), "")
            procs = [{"pid": 42, "cmd": "python3 runner.py --target t-run"}]
            st = self._state(tmp, "t-run", proc_cmds=procs)
            self.assertEqual(st["state"], "running")
            self.assertIn("active process", st["state_detail"])
            self.assertIsNotNone(st["elapsed_s"])
            # A process for another target must not mark this one running.
            other = [{"pid": 43, "cmd": "python3 runner.py --target t-other"}]
            st2 = self._state(tmp, "t-run", proc_cmds=other)
            self.assertEqual(st2["state"], "interrupted")

    def test_running_from_live_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-live")
            os.makedirs(d)
            live = [{"name": "task-a_r1", "round": 1, "max_rounds": 4,
                     "phase": "start", "pid": 99}]
            info = STATUS._run_lifecycle(d, "t-live", None, None, None, live,
                                         proc_cmds=[])
            self.assertEqual(info["state"], "running")
            self.assertIn("live task-a_r1", info["state_detail"])

    def test_process_helpers_match_targets_and_slugs(self):
        procs = [
            {"pid": 1, "cmd": "python3 runner.py --target foo"},
            {"pid": 2, "cmd": "python3 runner.py --target=bar"},
            {"pid": 3, "cmd": "python3 oneshot.py --slug baz --key-env IPC_KEY"},
            {"pid": 4, "cmd": "bash scripts/run_target.sh qux --runs 2"},
            {"pid": 5, "cmd": "python3 runner.py --target other"},
        ]
        self.assertTrue(STATUS._target_proc_active("foo", proc_cmds=procs))
        self.assertTrue(STATUS._target_proc_active("bar", proc_cmds=procs))
        self.assertTrue(STATUS._target_proc_active("baz", proc_cmds=procs))
        self.assertTrue(STATUS._target_proc_active("qux", proc_cmds=procs))
        self.assertFalse(STATUS._target_proc_active("missing", proc_cmds=procs))
        redacted = STATUS._scrub_cmd(
            "python3 oneshot.py --slug s --key-env IPC_ONESHOT_KEY --endpoint x")
        self.assertNotIn("IPC_ONESHOT_KEY", redacted)
        self.assertIn("--key-env=***", redacted)

    def test_completed_from_complete_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-ok")
            _write(os.path.join(d, "status.json"),
                   {"target": "t-ok", "current": "ALL DONE",
                    "done": ["a_r1"], "plan_total": 1, "started_ts": 1000.0})
            _write(os.path.join(d, ".complete"), "RUN_COMPLETE t-ok 2026-12-29_01:00:00\n")
            os.utime(os.path.join(d, ".complete"), (1700000100, 1700000100))
            st = self._state(tmp, "t-ok")
            self.assertEqual(st["state"], "completed")
            self.assertEqual(st["state_detail"], "RUN_COMPLETE marker")
            self.assertEqual(st["started_ts"], 1000.0)
            self.assertEqual(st["completed_ts"], 1700000100.0)
            self.assertIsNone(st["failed_step"])

    def test_completed_from_all_done_plus_grades(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-ok2")
            _write(os.path.join(d, "status.json"),
                   {"target": "t-ok2", "current": "ALL DONE",
                    "done": ["a_r1"], "plan_total": 1, "started_ts": 1000.0})
            _write(os.path.join(d, "GRADES.json"),
                   {"summary": {"pass": 1}, "tests": {}})
            st = self._state(tmp, "t-ok2")
            self.assertEqual(st["state"], "completed")
            self.assertIn("ALL DONE", st["state_detail"])

    def test_failed_from_marker_and_oneshot_failed_step(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-fail")
            _write(os.path.join(d, "status.json"),
                   {"target": "t-fail", "current": "a_r1", "done": [],
                    "plan_total": 1})
            _write(os.path.join(d, ".failed"), {
                "slug": "t-fail", "failed_step": "grade", "ts": "now"})
            st = self._state(tmp, "t-fail")
            self.assertEqual(st["state"], "failed")
            self.assertEqual(st["failed_step"], "grade")
            self.assertIn("grade", st["state_detail"])
        with tempfile.TemporaryDirectory() as tmp:
            slug = "t-fail-plain"
            d = os.path.join(tmp, "results", slug)
            _write(os.path.join(d, "status.json"),
                   {"target": slug, "current": "a_r1", "done": [],
                    "plan_total": 1})
            _write(os.path.join(d, ".failed"),
                   f"RUN_FAILED {slug} step=runner rc=2 2026-12-29T00:00:00\n")
            st = self._state(tmp, slug)
            self.assertEqual(st["state"], "failed")
            self.assertEqual(st["failed_step"], "runner")
        with tempfile.TemporaryDirectory() as tmp:
            slug = "t-fail-oneshot"
            d = os.path.join(tmp, "results", slug)
            _write(os.path.join(d, "status.json"),
                   {"target": slug, "current": "ALL DONE", "done": ["a_r1"],
                    "plan_total": 1})
            _write(os.path.join(d, "oneshot.json"), {
                "slug": slug, "label": "x", "endpoint": "http://x/v1",
                "model": "m", "effort": "high", "runs": 1, "tasks": "all",
                "failed_step": "report", "ts": "now"})
            st = self._state(tmp, slug)
            self.assertEqual(st["state"], "failed")
            self.assertEqual(st["failed_step"], "report")

    def test_interrupted_status_not_all_done_no_runner(self):
        with tempfile.TemporaryDirectory() as tmp:
            slug = "3090-muse-strata-full-ab-20261229-1229-0318"
            d = os.path.join(tmp, "results", slug)
            _write(os.path.join(d, "status.json"),
                   {"target": slug, "current": "blender-ipc-sensor_r1",
                    "done": [], "plan_total": 16, "started_ts": 1798510720.7})
            _write(os.path.join(d, "metrics.jsonl"), "")
            st = self._state(tmp, slug)
            self.assertEqual(st["state"], "interrupted")
            self.assertEqual(st["progress"]["done"], 0)
            self.assertEqual(st["progress"]["total"], 16)
            self.assertIn("no active runner", st["state_detail"])

    def test_stale_complete_marker_superseded_by_interrupted_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-stale")
            _write(os.path.join(d, "status.json"),
                   {"target": "t-stale", "current": "task-a_r1", "done": [],
                    "plan_total": 16})
            _write(os.path.join(d, ".complete"), "RUN_COMPLETE t-stale old\n")
            os.utime(os.path.join(d, ".complete"), (1600000000, 1600000000))
            os.utime(os.path.join(d, "status.json"), (1700000000, 1700000000))
            st = self._state(tmp, "t-stale")
            self.assertEqual(st["state"], "interrupted")
            self.assertIn("stale .complete", st["state_detail"])

    def test_idle_and_no_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "results", "t-empty"))
            st = self._state(tmp, "t-empty")
            self.assertEqual(st["state"], "idle")
            self.assertTrue(st["exists"])
            st2 = self._state(tmp, "t-missing")
            self.assertEqual(st2["state"], "no_results")
            self.assertFalse(st2["exists"])

    def test_grades_only_legacy_dir_classified_completed(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-legacy")
            _write(os.path.join(d, "metrics.jsonl"),
                   json.dumps({"test": "a_r1", "ts": "now"}) + "\n")
            _write(os.path.join(d, "GRADES.json"),
                   {"summary": {"pass": 1}, "tests": {}})
            st = self._state(tmp, "t-legacy")
            self.assertEqual(st["state"], "completed")
            self.assertIn("GRADES.json present", st["state_detail"])


class ThroughputSemanticsTest(unittest.TestCase):
    def _write_metrics(self, d, rows):
        _write(os.path.join(d, "metrics.jsonl"),
               "".join(json.dumps(r) + "\n" for r in rows))

    def test_ipc_tasks_and_recent_distinguish_output_and_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-tps")
            _write(os.path.join(d, "status.json"),
                   {"target": "t-tps", "current": "ALL DONE",
                    "done": ["task-a_r1"], "plan_total": 1})
            self._write_metrics(d, [{
                "task": "task-a", "test": "task-a_r1", "error": None,
                "total_s": 12.0, "decode_tps": 50.0, "output_tps": 7.5,
                "prefill_tps": 900.0, "completion_tokens": 90,
                "turns": 2, "tool_calls": 3, "ts": "now"}])
            _write(os.path.join(d, "GRADES.json"), {
                "summary": {"pass": 1, "partial": 0, "fail": 0},
                "tests": {"task-a": {"verdict": "pass",
                                     "runs": [{"run": "task-a_r1"}]}},
            })
            suites = _suites(tmp, ["t-tps"])
            with mock.patch.object(STATUS, "SUITES", suites):
                st = STATUS.target_state("ipcbench", "t-tps", proc_cmds=[])
            t = st["tasks"]["task-a"]
            self.assertEqual(t["output_tps"], 7.5)
            self.assertEqual(t["decode_tps"], 50.0)
            r = st["recent"][-1]
            self.assertEqual(r["output_tps"], 7.5)
            self.assertEqual(r["decode_tps"], 50.0)
            self.assertEqual(r["prefill_tps"], 900.0)
            self.assertEqual(r["turns"], 2)
            self.assertEqual(r["tools"], 3)
            with mock.patch.object(STATUS, "SUITES", suites):
                det = STATUS.detail_state("ipcbench", "t-tps", "task-a")
            m = det["metrics"][0]
            self.assertEqual(m["output_tps"], 7.5)
            self.assertEqual(m["decode_tps"], 50.0)

    def test_legacy_row_falls_back_output_to_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "t-legacy-tps")
            self._write_metrics(d, [{
                "task": "task-a", "test": "task-a_r1", "error": None,
                "total_s": 2.0, "decode_tps": 25.0, "ts": "now"}])
            _write(os.path.join(d, "GRADES.json"), {
                "summary": {"pass": 1, "partial": 0, "fail": 0},
                "tests": {"task-a": {"verdict": "pass",
                                     "runs": [{"run": "task-a_r1"}]}}})
            suites = _suites(tmp, ["t-legacy-tps"])
            with mock.patch.object(STATUS, "SUITES", suites):
                st = STATUS.target_state("ipcbench", "t-legacy-tps", proc_cmds=[])
            self.assertEqual(st["tasks"]["task-a"]["output_tps"], 25.0)
            self.assertEqual(st["tasks"]["task-a"]["decode_tps"], 25.0)
            self.assertEqual(st["recent"][-1]["output_tps"], 25.0)
            self.assertEqual(st["recent"][-1]["decode_tps"], 25.0)
            self.assertEqual(st["last_tps"], 25.0)


class ApiEnginesConfigTest(unittest.TestCase):
    def test_engines_include_active_config_summary(self):
        with tempfile.TemporaryDirectory() as tmp:
            h = object.__new__(STATUS.Handler)
            h.path = "/api/engines"
            captured = {}
            h._send = lambda code, body, ctype: captured.update(code=code, body=body)
            with mock.patch.object(STATUS, "ROOT", tmp):
                h.do_GET()
        self.assertEqual(captured["code"], 200)
        items = json.loads(captured["body"])
        by_name = {x["name"]: x for x in items}
        item = by_name["pgx2-nemochonk-64k"]
        self.assertEqual(item["model"], "nemochonk")
        self.assertEqual(item["endpoint"], "http://10.0.0.193:11474/v1")
        self.assertEqual(item["effort"], "max")
        self.assertNotIn("key_path", json.dumps(item))
        self.assertNotIn("key_env", json.dumps(item))


class DashboardHtmlUxTest(unittest.TestCase):
    @staticmethod
    def _src():
        with open(os.path.join(REPO_ROOT, "dashboard", "status.html")) as f:
            return f.read()

    def test_html_renders_config_lifecycle_and_throughput_labels(self):
        src = self._src()
        for needle in ("config", "state", "state_detail", "failed_step",
                       "started", "completed", "elapsed", "heartbeat",
                       "seed", "temperature", "lifecycle",
                       "model", "effort", "endpoint", "max_tokens",
                       "runs", "tasks", "sample_host",
                       "out t/s", "dec t/s", "output_tps", "decode_tps",
                       "tpsOut", "cfgSummary", "stateOf"):
            self.assertIn(needle, src, needle)
        self.assertIn("esc(JSON.stringify(t.summary))", src)
        self.assertNotIn("localStorage", src)
        self.assertNotIn("sessionStorage", src)
        self.assertIn("const esc =", src)
        self.assertIn("const jsStr =", src)


if __name__ == "__main__":
    unittest.main()
