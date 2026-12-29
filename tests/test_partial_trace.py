import io
import json
import os
import signal
import sys
import tempfile
import types
import unittest
from contextlib import redirect_stdout
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import runner


def _ok(content="", tool_calls=None, usage=None, total=0.1):
    return {"content": content, "reasoning": "reasoning", "tool_calls": tool_calls or [],
            "usage": usage or {}, "total": total}


def _tool_call(name, args):
    return {"id": "call_1", "type": "function",
            "function": {"name": name, "arguments": json.dumps(args)}}


class _FakeToolbox:
    def __init__(self, kinds=None, workspace=None, images=False):
        self.tools = []
        self.calls = []
        self.closed = False
        self.started = False

    def start(self):
        self.started = True
        return self.tools

    def dispatch(self, name, args):
        rec = {"tool": name, "args": args, "result": "ok", "error": None,
               "dt_s": 0.0, "ts": "now"}
        self.calls.append(rec)
        return [{"type": "text", "text": "ok"}], rec

    def close(self):
        self.closed = True


class RunAgentPartialTraceTest(unittest.TestCase):
    def test_mid_run_error_preserves_partial_trace_and_metrics(self):
        with tempfile.TemporaryDirectory() as tmp:
            td = os.path.join(tmp, "task")
            os.makedirs(td)
            with open(os.path.join(td, "checks.py"), "w", encoding="utf-8") as f:
                f.write("def grade(ctx):\n"
                        "    return {'pass': False, 'issues': ['partial'],\n"
                        "            'checks': {'has_note': 'note.txt' in ctx['files'],\n"
                        "                        'rounds': len(ctx['rounds'])}}\n")
            cfg = {"id": "partial-agent", "mode": "agent", "tools": ["fs"],
                   "images": False, "max_rounds": 4, "max_tokens": 64,
                   "checks": "checks.py", "dir": td, "fixtures": []}
            outdir = os.path.join(tmp, "out")
            first = _ok("", tool_calls=[_tool_call(
                "write_file", {"path": "note.txt", "content": "partial"})],
                usage={"prompt_tokens": 10, "completion_tokens": 5}, total=0.5)
            responses = iter([first, RuntimeError("boom HTTP 500")])

            def fake_chat(*args, **kwargs):
                nxt = next(responses)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt

            prev_handler = signal.getsignal(signal.SIGTERM)
            with mock.patch.object(runner, "chat", side_effect=fake_chat), \
                    redirect_stdout(io.StringIO()):
                with self.assertRaises(runner.TaskRunError) as cm:
                    runner.run_agent({"_name": "fake-target"}, "key", cfg,
                                     "do work", outdir, "partial-agent_r1", {})
            err = cm.exception
            self.assertIsInstance(err.original, RuntimeError)
            self.assertIn("boom HTTP 500", str(err.original))

            trace = err.trace
            self.assertEqual(len(trace["rounds"]), 2)
            self.assertEqual(trace["rounds"][0]["tools"][0][0], "write_file")
            self.assertIn("boom HTTP 500", trace["rounds"][1]["error"])
            self.assertEqual(len(trace["tool_calls"]), 1)
            self.assertEqual(trace["tool_calls"][0]["tool"], "write_file")
            self.assertIn("note.txt", trace["workspace_files"])
            self.assertNotIn("_live.json", trace["workspace_files"])
            self.assertIn("serve_url", trace)
            self.assertIn("boom HTTP 500", trace["error"])
            self.assertTrue(trace["final_grade"]["checks"]["has_note"])
            self.assertIsInstance(trace["answers"], list)

            ws = os.path.join(outdir, "workspaces", "partial-agent_r1")
            self.assertTrue(os.path.isfile(os.path.join(ws, "note.txt")))
            self.assertFalse(os.path.exists(os.path.join(ws, "_live.json")))
            self.assertEqual(signal.getsignal(signal.SIGTERM), prev_handler)

            rec = err.rec
            self.assertEqual(rec["test"], "partial-agent_r1")
            self.assertEqual(rec["task"], "partial-agent")
            self.assertEqual(rec["verdict"], "error")
            self.assertTrue(rec["degenerate"])
            self.assertIn("boom HTTP 500", rec["error"])
            self.assertTrue(rec["ts"])
            self.assertEqual(rec["turns"], 2)
            self.assertEqual(rec["tool_calls"], 1)
            self.assertEqual(rec["completion_tokens"], 5)
            self.assertGreaterEqual(rec["total_s"], 0)


class RunScenarioPartialTraceTest(unittest.TestCase):
    def test_mid_run_error_closes_toolbox_and_preserves_partial_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {"id": "partial-scenario", "mode": "scenario",
                   "tools": ["fs"], "max_rounds": 4, "max_tokens": 64,
                   "dir": tmp}
            outdir = os.path.join(tmp, "out")
            first = _ok("", tool_calls=[_tool_call(
                "write_file", {"path": "a.txt", "content": "x"})],
                usage={"prompt_tokens": 7, "completion_tokens": 3}, total=0.25)
            responses = iter([first, RuntimeError("scenario boom HTTP 503")])

            def fake_chat(*args, **kwargs):
                nxt = next(responses)
                if isinstance(nxt, Exception):
                    raise nxt
                return nxt

            fake_tb = _FakeToolbox()
            with mock.patch.object(runner, "ToolBox", return_value=fake_tb), \
                    mock.patch.object(runner, "chat", side_effect=fake_chat), \
                    redirect_stdout(io.StringIO()):
                with self.assertRaises(runner.TaskRunError) as cm:
                    runner.run_scenario({"_name": "fake-target"}, "key", cfg,
                                        "prompt", outdir, "partial-scenario_r1", {})
            err = cm.exception
            self.assertIsInstance(err.original, RuntimeError)
            self.assertTrue(fake_tb.closed)
            trace = err.trace
            self.assertEqual(trace["mode"], "scenario")
            self.assertEqual(len(trace["rounds"]), 2)
            self.assertEqual(trace["rounds"][0]["tools"][0][0], "write_file")
            self.assertIn("boom HTTP 503", trace["rounds"][1]["error"])
            self.assertEqual(len(trace["tool_calls"]), 1)
            self.assertEqual(trace["tool_calls"][0]["tool"], "write_file")
            self.assertEqual(trace["tool_calls"][0]["turn"], 1)
            self.assertIn("boom HTTP 503", trace["error"])
            rec = err.rec
            self.assertEqual(rec["test"], "partial-scenario_r1")
            self.assertEqual(rec["task"], "partial-scenario")
            self.assertEqual(rec["verdict"], "error")
            self.assertTrue(rec["degenerate"])
            self.assertEqual(rec["turns"], 2)
            self.assertEqual(rec["tool_calls"], 1)
            self.assertEqual(rec["completion_tokens"], 3)
            self.assertTrue(rec["ts"])


class RunSinglePartialTraceTest(unittest.TestCase):
    def test_mid_run_error_raises_task_run_error(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, "chat",
                                  side_effect=RuntimeError("single boom HTTP 502")):
            cfg = {"id": "partial-single", "mode": "single", "max_tokens": 16,
                   "dir": tmp}
            with self.assertRaises(runner.TaskRunError) as cm:
                runner.run_single({"_name": "fake-target"}, "key", cfg, "prompt",
                                  tmp, "partial-single_r1", {})
        err = cm.exception
        self.assertIsInstance(err.original, RuntimeError)
        self.assertEqual(err.trace["mode"], "single")
        self.assertEqual(err.trace["rounds"], [])
        self.assertEqual(err.trace["tool_calls"], [])
        self.assertIn("single boom HTTP 502", err.trace["error"])
        self.assertEqual(err.rec["verdict"], "error")
        self.assertTrue(err.rec["degenerate"])
        self.assertEqual(err.rec["test"], "partial-single_r1")
        self.assertEqual(err.rec["task"], "partial-single")


class MainPartialTracePersistenceTest(unittest.TestCase):
    def _make_tasks(self, tmp, specs):
        tasks = []
        for tid, mode in specs:
            td = os.path.join(tmp, "tasks", tid)
            os.makedirs(td, exist_ok=True)
            with open(os.path.join(td, "prompt.txt"), "w", encoding="utf-8") as f:
                f.write("prompt " + tid)
            tasks.append({"id": tid, "mode": mode, "dir": td, "max_tokens": 16})
        return tasks

    def test_main_persists_partial_trace_and_continues(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = self._make_tasks(
                tmp, [("t-partial", "agent"), ("t-next", "single")])
            partial_trace = {
                "target": "partial-target", "test": "t-partial", "mode": "agent",
                "rounds": [
                    {"round": 0, "content": "working",
                     "tools": [["write_file", {"path": "a.txt"}]]},
                    {"round": 1, "content": "", "error": "boom HTTP 500"},
                ],
                "tool_calls": [{"tool": "write_file", "args": {"path": "a.txt"},
                                "result": "ok"}],
                "answers": ["partial answer"],
                "final_grade": {"pass": False, "issues": ["partial"], "checks": {}},
                "workspace_files": ["a.txt"],
                "serve_url": None,
                "images_stripped": False,
                "error": "boom HTTP 500",
            }
            partial_rec = {
                "test": "t-partial_r1", "task": "t-partial",
                "error": "boom HTTP 500", "verdict": "error", "degenerate": True,
                "ts": "2026-01-01 00:00:00", "turns": 2, "tool_calls": 1,
                "completion_tokens": 5, "total_s": 1.2,
            }

            def fake_run_agent(t, key, cfg, prompt, outdir, name, extra):
                raise runner.TaskRunError(RuntimeError("boom HTTP 500"),
                                          partial_trace, partial_rec)

            def fake_run_single(t, key, cfg, prompt, outdir, name, extra):
                return ("next ok",
                        {"decode_tps": 10.0, "turns": 1,
                         "preview_grade": {"pass": True}},
                        {"target": "partial-target", "test": "t-next",
                         "mode": "single", "rounds": [], "tool_calls": [],
                         "answers": ["next ok"]},
                        None)

            args = types.SimpleNamespace(target="partial-target", only=None,
                                         runs=1, out=tmp)
            target = {"base": "http://127.0.0.1:9/v1", "model": "m"}
            outdir = os.path.join(tmp, "partial-target")
            with mock.patch.object(runner, "load_tasks", return_value=tasks), \
                    mock.patch.object(runner, "get_key", return_value="k"), \
                    mock.patch.object(runner, "run_agent", side_effect=fake_run_agent), \
                    mock.patch.object(runner, "run_single", side_effect=fake_run_single), \
                    redirect_stdout(io.StringIO()):
                rc = runner._main_locked(args, target)
            self.assertEqual(rc, 0)

            with open(os.path.join(outdir, "traces", "t-partial_r1.json"),
                      encoding="utf-8") as f:
                trace = json.load(f)
            self.assertEqual([r["round"] for r in trace["rounds"]], [0, 1])
            self.assertIn("boom HTTP 500", trace["error"])
            self.assertEqual(trace["workspace_files"], ["a.txt"])
            self.assertEqual(trace["answers"], ["partial answer"])
            with open(os.path.join(outdir, "transcripts", "t-partial_r1.out.txt"),
                      encoding="utf-8") as f:
                self.assertEqual(f.read(), "partial answer")

            with open(os.path.join(outdir, "metrics.jsonl"), encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            self.assertEqual([r["test"] for r in rows], ["t-partial_r1", "t-next_r1"])
            first = rows[0]
            self.assertEqual(first["test"], "t-partial_r1")
            self.assertEqual(first["task"], "t-partial")
            self.assertEqual(first["verdict"], "error")
            self.assertTrue(first["degenerate"])
            self.assertIn("boom HTTP 500", first["error"])
            self.assertTrue(first["ts"])
            self.assertEqual(first["turns"], 2)
            self.assertEqual(first["tool_calls"], 1)
            self.assertEqual(first["completion_tokens"], 5)
            self.assertAlmostEqual(first["total_s"], 1.2)
            self.assertEqual(rows[1]["test"], "t-next_r1")
            self.assertEqual(rows[1]["verdict"], True)
            self.assertTrue(os.path.isfile(
                os.path.join(outdir, "traces", "t-next_r1.json")))

    def test_generic_exception_keeps_minimal_trace_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = self._make_tasks(tmp, [("t-bad", "single")])
            args = types.SimpleNamespace(target="generic-target", only=None,
                                         runs=1, out=tmp)
            target = {"base": "http://127.0.0.1:9/v1", "model": "m"}
            outdir = os.path.join(tmp, "generic-target")
            with mock.patch.object(runner, "load_tasks", return_value=tasks), \
                    mock.patch.object(runner, "get_key", return_value="k"), \
                    mock.patch.object(runner, "run_single",
                                      side_effect=ValueError("prepare failed")), \
                    redirect_stdout(io.StringIO()):
                rc = runner._main_locked(args, target)
            self.assertEqual(rc, 0)
            with open(os.path.join(outdir, "traces", "t-bad_r1.json"),
                      encoding="utf-8") as f:
                trace = json.load(f)
            self.assertEqual(trace, {"target": "generic-target", "test": "t-bad",
                                     "error": "prepare failed"})
            with open(os.path.join(outdir, "metrics.jsonl"), encoding="utf-8") as f:
                row = json.loads(f.readline())
            self.assertEqual(row["test"], "t-bad_r1")
            self.assertEqual(row["task"], "t-bad")
            self.assertEqual(row["verdict"], "error")
            self.assertTrue(row["degenerate"])
            self.assertEqual(row["error"], "prepare failed")


if __name__ == "__main__":
    unittest.main()
