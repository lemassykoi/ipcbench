import contextlib
import importlib.util
import io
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

import engine
import runner


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


REPORT = _load_module("report.py", "f17_report")
GRADE = _load_module("grade.py", "f17_grade")
STATUS = _load_module("dashboard/status.py", "f17_status")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data)


class _FakeTime:
    """Controllable clock for runner.time (only runner module reference)."""

    def __init__(self, start=1000.0):
        self.t = start

    def time(self):
        return self.t

    def strftime(self, fmt, *args):
        return time.strftime(fmt, *args)

    def sleep(self, _s):
        pass


class _FakeToolbox:
    def __init__(self, on_dispatch=None):
        self.tools = []
        self.calls = []
        self.started = False
        self.closed = False
        self.on_dispatch = on_dispatch

    def start(self):
        self.started = True
        return self.tools

    def dispatch(self, name, args):
        if self.on_dispatch:
            self.on_dispatch()
        rec = {"tool": name, "args": args, "result": "ok", "error": None,
               "dt_s": 0.0, "ts": "now"}
        self.calls.append(rec)
        return [{"type": "text", "text": "ok"}], rec

    def close(self):
        self.closed = True


def _tool_call(name, args):
    return {"id": "call_1", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


def _ok(content="", tool_calls=None, usage=None, ttft=None, total=0.1):
    return {"content": content, "reasoning": "r", "tool_calls": tool_calls or [],
            "usage": usage or {}, "timings": {}, "ttft": ttft, "total": total,
            "finish_reason": "stop"}


class DecodeTpsFromCallsTest(unittest.TestCase):
    def test_aggregate_multiple_calls_excluding_invalid(self):
        calls = [
            # 10 tokens / 1.0s = 10
            {"usage": {"completion_tokens": 11}, "ttft": 0.2, "total": 1.2},
            # 30 tokens / 1.0s = 30
            {"usage": {"completion_tokens": 31}, "ttft": 0.5, "total": 1.5},
            # excluded: ct <= 1
            {"usage": {"completion_tokens": 1}, "ttft": 0.1, "total": 1.0},
            {"usage": {"completion_tokens": 0}, "ttft": 0.1, "total": 1.0},
            # excluded: missing/false/zero ttft
            {"usage": {"completion_tokens": 9}, "ttft": None, "total": 2.0},
            {"usage": {"completion_tokens": 9}, "ttft": 0.0, "total": 2.0},
            {"usage": {"completion_tokens": 9}, "total": 2.0},
            # excluded: total <= ttft
            {"usage": {"completion_tokens": 9}, "ttft": 0.5, "total": 0.5},
            {"usage": {"completion_tokens": 9}, "ttft": 0.5, "total": 0.4},
            # excluded: missing usage / malformed entries
            {"usage": {}, "ttft": 0.1, "total": 1.0},
            {"ttft": 0.1, "total": 1.0},
            "not-a-dict",
            None,
        ]
        # 40 tokens / 2.0s = 20.0
        self.assertEqual(engine.decode_tps_from_calls(calls), 20.0)
        self.assertEqual(runner.decode_tps_from_calls(calls), 20.0)

    def test_none_when_no_valid_data(self):
        for bad in (None, [], [
            {"usage": {"completion_tokens": 1}, "ttft": 0.1, "total": 1.0},
            {"usage": {"completion_tokens": 5}, "ttft": None, "total": 1.0},
            {"usage": {"completion_tokens": 5}, "ttft": 0.5, "total": 0.5},
        ]):
            self.assertIsNone(engine.decode_tps_from_calls(bad))


class MetricRowThroughputTest(unittest.TestCase):
    def test_metric_row_single_decode_pure_and_output(self):
        res = {"content": "x" * 20, "reasoning": "r" * 5,
               "usage": {"prompt_tokens": 100, "completion_tokens": 51},
               "timings": {"prompt_ms": 400}, "ttft": 0.5, "total": 2.5}
        rec = engine.metric_row("t_r1", "single", res)
        # pure decode: (51 - 1) / (2.5 - 0.5)
        self.assertEqual(rec["decode_tps"], 25.0)
        # end-to-end output: 51 / 2.5
        self.assertEqual(rec["output_tps"], 20.4)
        self.assertEqual(rec["prefill_tps"], 250.0)

    def test_metric_row_output_tps_without_ttft(self):
        rec = engine.metric_row("t_r1", "single", {
            "content": "hi", "usage": {"completion_tokens": 10}, "total": 1.0})
        self.assertNotIn("decode_tps", rec)
        self.assertEqual(rec["output_tps"], 10.0)


class ScenarioThroughputTest(unittest.TestCase):
    def test_scenario_decode_excludes_tool_wall_time(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"id": "scn", "mode": "scenario", "tools": ["fs"],
                   "max_rounds": 4, "max_tokens": 64, "dir": tmp}
            outdir = os.path.join(tmp, "out")
            clock = _FakeTime(1000.0)
            first = _ok("", tool_calls=[_tool_call(
                "write_file", {"path": "a.txt", "content": "x"})],
                usage={"prompt_tokens": 100, "completion_tokens": 11},
                ttft=0.1, total=1.1)
            second = _ok("done",
                         usage={"prompt_tokens": 200, "completion_tokens": 21},
                         ttft=0.2, total=1.2)
            responses = iter([first, second])

            def fake_chat(*args, **kwargs):
                nxt = next(responses)
                clock.t += 10.0
                return nxt

            fake_tb = _FakeToolbox(on_dispatch=lambda: setattr(
                clock, "t", clock.t + 5.0))
            with mock.patch.object(runner, "time", clock), \
                    mock.patch.object(runner, "ToolBox", return_value=fake_tb), \
                    mock.patch.object(runner, "chat", side_effect=fake_chat), \
                    contextlib.redirect_stdout(io.StringIO()):
                answer, rec, trace, _ctx = runner.run_scenario(
                    {"_name": "fake-target"}, "key", cfg, "prompt", outdir,
                    "scn_r1", {})

            self.assertEqual(answer, "done")
            self.assertEqual(rec["completion_tokens"], 32)
            self.assertEqual(rec["prompt_tokens"], 300)
            self.assertEqual(rec["turns"], 2)
            self.assertEqual(rec["tool_calls"], 1)
            # Wall clock: 10s chat + 5s tool + 10s chat = 25s.
            self.assertEqual(rec["total_s"], 25.0)
            # Aggregate call decode: (10 + 20) / (1.0 + 1.0) = 15.0
            self.assertEqual(rec["decode_tps"], 15.0)
            # End-to-end output: 32 / (25.0 - 0.2) = 1.29
            self.assertEqual(rec["output_tps"],
                             round(32 / max(rec["total_s"] - 0.2, 0.2), 2))
            self.assertEqual(rec["output_tps"], 1.29)
            self.assertNotEqual(rec["decode_tps"], rec["output_tps"])


class AgentThroughputTest(unittest.TestCase):
    def test_agent_decode_aggregates_calls_including_final_nudge(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = os.path.join(tmp, "task")
            _write(os.path.join(td, "checks.py"),
                   "def grade(ctx):\n"
                   "    return {'pass': True, 'issues': [], 'checks': {}}\n")
            cfg = {"id": "agt", "mode": "agent", "tools": ["fs"],
                   "images": False, "max_rounds": 1, "max_tokens": 64,
                   "checks": "checks.py", "dir": td, "fixtures": []}
            outdir = os.path.join(tmp, "out")
            clock = _FakeTime(2000.0)
            first = _ok("", tool_calls=[_tool_call(
                "write_file", {"path": "a.txt", "content": "x"})],
                usage={"prompt_tokens": 50, "completion_tokens": 3},
                ttft=0.1, total=1.1)
            second = _ok("final answer",
                         usage={"prompt_tokens": 60, "completion_tokens": 5},
                         ttft=0.2, total=1.2)
            responses = iter([first, second])

            def fake_chat(*args, **kwargs):
                nxt = next(responses)
                clock.t += 10.0
                return nxt

            fake_tb = _FakeToolbox(on_dispatch=lambda: setattr(
                clock, "t", clock.t + 5.0))
            with mock.patch.object(runner, "time", clock), \
                    mock.patch.object(runner, "ToolBox", return_value=fake_tb), \
                    mock.patch.object(runner, "chat", side_effect=fake_chat), \
                    contextlib.redirect_stdout(io.StringIO()):
                answer, rec, trace, _ctx = runner.run_agent(
                    {"_name": "fake-target"}, "key", cfg, "do work", outdir,
                    "agt_r1", {})

            self.assertEqual(answer, "final answer")
            self.assertTrue(rec["final_nudge"])
            self.assertEqual(rec["completion_tokens"], 8)
            self.assertEqual(rec["turns"], 2)
            self.assertEqual(rec["tool_calls"], 1)
            self.assertEqual(rec["total_s"], 25.0)
            # Includes both the tool round and the final-nudge retry:
            # (2 + 4) tokens / (1.0 + 1.0)s = 3.0
            self.assertEqual(rec["decode_tps"], 3.0)
            # End-to-end output: 8 / (25.0 - 0.2) = 0.32
            self.assertEqual(rec["output_tps"],
                             round(8 / max(rec["total_s"] - 0.2, 0.2), 2))
            self.assertEqual(rec["output_tps"], 0.32)
            self.assertNotEqual(rec["decode_tps"], rec["output_tps"])


class ReportOutputTpsTest(unittest.TestCase):
    def _grades(self, target, runs):
        verdict = "pass" if all(r.get("pass") for r in runs) else "fail"
        return {"target": target, "suite": "ipcbench",
                "summary": {"pass": 1 if verdict == "pass" else 0,
                            "partial": 0, "fail": 0 if verdict == "pass" else 1},
                "tests": {"task-a": {"verdict": verdict, "runs": runs}}}

    def _run(self, name, passed=True, decode_tps=None, output_tps=None,
             turns=2, tools=1):
        r = {"run": name, "pass": passed, "issues": [], "checks": {},
             "re": False, "re_mode": None, "degenerate": False,
             "decode_tps": decode_tps, "turns": turns, "tool_calls": tools}
        if output_tps is not None:
            r["output_tps"] = output_tps
        return r

    def test_report_prefers_output_tps_and_falls_back_to_decode(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = {"task-a": {"id": "task-a", "category": "cat-a"}}
            labels = {"alpha": "Alpha Target", "beta": "Beta Target"}
            a = os.path.join(tmp, "results", "alpha")
            # Metrics rows deliberately carry bogus tps: report must read GRADES.
            _write(os.path.join(a, "metrics.jsonl"), json.dumps({
                "test": "task-a_r1", "decode_tps": 999.0, "output_tps": 999.0,
                "turns": 2, "tool_calls": 1}) + "\n")
            _write(os.path.join(a, "GRADES.json"), json.dumps(
                self._grades("alpha", [
                    # output_tps wins over decode_tps=99.0
                    self._run("task-a_r1", decode_tps=99.0, output_tps=10.0),
                    # legacy run: no output_tps -> decode_tps fallback 30.0
                    self._run("task-a_r2", decode_tps=30.0),
                ])))
            b = os.path.join(tmp, "results", "beta")
            _write(os.path.join(b, "metrics.jsonl"), json.dumps({
                "test": "task-a_r1", "decode_tps": 999.0,
                "turns": 2, "tool_calls": 1}) + "\n")
            _write(os.path.join(b, "GRADES.json"), json.dumps(
                self._grades("beta", [
                    # output_tps explicitly None -> legacy decode_tps fallback
                    self._run("task-a_r1", decode_tps=40.0, output_tps=None),
                    self._run("task-a_r2", decode_tps=60.0),
                ])))
            buf = io.StringIO()
            with mock.patch.object(REPORT, "HERE", tmp), \
                    mock.patch.object(REPORT, "TASKS", tasks), \
                    mock.patch.object(REPORT, "LABEL", labels), \
                    mock.patch.object(REPORT, "TARGET_ORDER", ["alpha", "beta"]):
                with contextlib.redirect_stdout(buf):
                    REPORT.main()
            with open(os.path.join(tmp, "REPORT.md")) as f:
                text = f.read()

        line = next(l for l in text.splitlines() if l.startswith("| `task-a` |"))
        cells = [c.strip() for c in line.strip("|").split("|")]
        # alpha median(output_tps=10.0, fallback decode=30.0) = 20.0
        self.assertIn("20.0 t/s", cells[2])
        # beta median(fallback decode=40.0, 60.0) = 50.0
        self.assertIn("50.0 t/s", cells[3])
        self.assertNotIn("999", text)
        self.assertNotIn("64.5", text)

        self.assertIn("Median output tok/s", text)
        self.assertNotIn("Median decode tok/s", text)
        summary = text.split("## Summary", 1)[1].split("## Experiment", 1)[0]
        alpha_row = next(l for l in summary.splitlines()
                         if l.startswith("| Alpha Target |"))
        beta_row = next(l for l in summary.splitlines()
                        if l.startswith("| Beta Target |"))
        self.assertEqual(alpha_row.strip("|").split("|")[-1].strip(), "20.0")
        self.assertEqual(beta_row.strip("|").split("|")[-1].strip(), "50.0")

        self.assertIn("t/s = output tokens/s (end-to-end, includes tool time for "
                      "agent/scenario); decode_tps in metrics.jsonl is pure "
                      "generation rate", text)
        self.assertIn("Median output tok/s", text)
        method = text.split("## Method", 1)[1]
        self.assertIn("end-to-end output tokens/s", method)
        self.assertIn("pure generation rate", method)


class GradeOutputTpsTest(unittest.TestCase):
    def test_grade_main_records_output_tps_field(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = os.path.join(tmp, "tasks", "demo-task")
            _write(os.path.join(td, "checks.py"),
                   "def grade(ctx):\n"
                   "    return {'pass': True, 'issues': [], 'checks': {}}\n")
            cfg = {"id": "demo-task", "dir": td, "checks": "checks.py"}
            target = "demo-target"
            outdir = os.path.join(tmp, "results", target)
            _write(os.path.join(outdir, "metrics.jsonl"),
                   json.dumps({"test": "demo-task_r1", "decode_tps": 11.0,
                               "output_tps": 7.5, "turns": 2,
                               "tool_calls": 1}) + "\n" +
                   json.dumps({"test": "demo-task_r2", "decode_tps": 12.0,
                               "turns": 1, "tool_calls": 0}) + "\n")
            _write(os.path.join(outdir, "transcripts", "demo-task_r1.out.txt"), "ok\n")
            _write(os.path.join(outdir, "transcripts", "demo-task_r2.out.txt"), "ok\n")
            with mock.patch.object(GRADE, "HERE", tmp), \
                    mock.patch.object(GRADE, "load_tasks", return_value=[dict(cfg)]), \
                    mock.patch.object(sys, "argv", ["grade.py", "--target", target]):
                with contextlib.redirect_stdout(io.StringIO()):
                    GRADE.main()
            with open(os.path.join(outdir, "GRADES.json")) as f:
                runs = json.load(f)["tests"]["demo-task"]["runs"]
        self.assertEqual(runs[0]["decode_tps"], 11.0)
        self.assertEqual(runs[0]["output_tps"], 7.5)
        self.assertEqual(runs[1]["decode_tps"], 12.0)
        self.assertIsNone(runs[1]["output_tps"])


class DashboardOutputTpsTest(unittest.TestCase):
    def test_ipc_tasks_prefers_output_tps_with_decode_fallback(self):
        grades = {"tests": {"task-a": {"verdict": "pass",
                                       "runs": [{"run": "task-a_r1"}]}}}
        rows = [{"task": "task-a", "test": "task-a_r1", "error": None,
                 "decode_tps": 50.0, "output_tps": 7.5, "turns": 2,
                 "tool_calls": 1}]
        tasks = STATUS._ipc_tasks("/nonexistent", grades, rows)
        # F25: separate end-to-end output_tps from pure decode_tps.
        self.assertEqual(tasks["task-a"]["output_tps"], 7.5)
        self.assertEqual(tasks["task-a"]["decode_tps"], 50.0)
        legacy_rows = [{"task": "task-a", "test": "task-a_r1", "error": None,
                        "decode_tps": 50.0, "turns": 2, "tool_calls": 1}]
        legacy = STATUS._ipc_tasks("/nonexistent", grades, legacy_rows)
        self.assertEqual(legacy["task-a"]["output_tps"], 50.0)
        self.assertEqual(legacy["task-a"]["decode_tps"], 50.0)

    def test_target_state_last_tps_prefers_output_tps_with_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = os.path.join(tmp, "results", "tgt")
            _write(os.path.join(d, "metrics.jsonl"),
                   json.dumps({"test": "task-a_r1", "decode_tps": 50.0,
                               "output_tps": 7.5, "ts": "now"}) + "\n")
            suites = {"ipcbench": {"dir": tmp,
                                   "results": os.path.join(tmp, "results"),
                                   "targets": ["tgt"]}}
            with mock.patch.object(STATUS, "SUITES", suites):
                st = STATUS.target_state("ipcbench", "tgt")
            self.assertEqual(st["last_tps"], 7.5)
            _write(os.path.join(d, "metrics.jsonl"),
                   json.dumps({"test": "task-a_r1", "decode_tps": 50.0,
                               "ts": "now"}) + "\n")
            with mock.patch.object(STATUS, "SUITES", suites):
                st = STATUS.target_state("ipcbench", "tgt")
            self.assertEqual(st["last_tps"], 50.0)


if __name__ == "__main__":
    unittest.main()
