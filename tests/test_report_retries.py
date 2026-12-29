import contextlib
import importlib.util
import io
import json
import os
import sys
import tempfile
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


REPORT = _load_module("report.py", "f11_report")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data)


def _run(name, passed=True, re=False, re_mode=None, tps=100.0, turns=4, tools=2):
    return {"run": name, "pass": passed, "issues": [], "checks": {},
            "re": re, "re_mode": re_mode, "degenerate": False,
            "decode_tps": tps, "turns": turns, "tool_calls": tools}


def _grade_run(name, passed=True, re=False, re_mode=None, tps=100.0,
               turns=4, tools=2, omit_re_mode=False):
    r = _run(name, passed=passed, re=re, re_mode=re_mode,
             tps=tps, turns=turns, tools=tools)
    if omit_re_mode:
        r.pop("re_mode")
    return r


def _grades(target, tests):
    verdicts = [t["verdict"] for t in tests.values()]
    return {
        "target": target, "suite": "ipcbench",
        "summary": {"pass": verdicts.count("pass"),
                    "partial": verdicts.count("partial"),
                    "fail": verdicts.count("fail")},
        "tests": tests,
    }


def _metric(test, re=False, re_mode=None, tps=100.0, turns=4, tools=2):
    r = {"test": test, "decode_tps": tps, "turns": turns, "tool_calls": tools}
    if re:
        r["re"] = True
    if re_mode is not None:
        r["re_mode"] = re_mode
    return json.dumps(r) + "\n"


class ReportRetriesTest(unittest.TestCase):
    def _build(self, tmp):
        tasks = {
            "task-a": {"id": "task-a", "category": "cat-a"},
            "task-b": {"id": "task-b", "category": "cat-b"},
        }
        labels = {"alpha": "Alpha Target", "beta": "Beta Target"}
        # alpha: task-a has one normal run and one no_think retry; task-b clean.
        alpha = os.path.join(tmp, "results", "alpha")
        _write(os.path.join(alpha, "metrics.jsonl"),
               _metric("task-a_r1", tps=100.0, turns=5, tools=2) +
               _metric("task-a_r2", re=True, re_mode="no_think",
                       tps=80.0, turns=1, tools=0) +
               _metric("task-b_r1") + _metric("task-b_r2"))
        _write(os.path.join(alpha, "GRADES.json"), json.dumps(_grades("alpha", {
            "task-a": {"verdict": "pass", "runs": [
                _grade_run("task-a_r1", tps=100.0, turns=5, tools=2),
                _grade_run("task-a_r2", re=True, re_mode="no_think",
                           tps=80.0, turns=1, tools=0),
            ]},
            "task-b": {"verdict": "pass", "runs": [
                _grade_run("task-b_r1"), _grade_run("task-b_r2"),
            ]},
        })))
        # beta: no retries anywhere.
        beta = os.path.join(tmp, "results", "beta")
        _write(os.path.join(beta, "metrics.jsonl"),
               _metric("task-a_r1") + _metric("task-b_r1"))
        _write(os.path.join(beta, "GRADES.json"), json.dumps(_grades("beta", {
            "task-a": {"verdict": "pass", "runs": [
                _grade_run("task-a_r1"),
            ]},
            "task-b": {"verdict": "pass", "runs": [
                _grade_run("task-b_r1"),
            ]},
        })))
        return tasks, labels

    def _run_report(self, tmp, tasks, labels):
        buf = io.StringIO()
        with mock.patch.object(REPORT, "HERE", tmp), \
             mock.patch.object(REPORT, "TASKS", tasks), \
             mock.patch.object(REPORT, "LABEL", labels), \
             mock.patch.object(REPORT, "TARGET_ORDER", list(labels)):
            with contextlib.redirect_stdout(buf):
                REPORT.main()
        with open(os.path.join(tmp, "REPORT.md")) as f:
            return f.read()

    def _row_cells(self, text, tid):
        line = next(l for l in text.splitlines() if l.startswith(f"| `{tid}` |"))
        return [c.strip() for c in line.strip("|").split("|")]

    def test_retry_marker_header_legend_and_method(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks, labels = self._build(tmp)
            text = self._run_report(tmp, tasks, labels)

        cells_a = self._row_cells(text, "task-a")
        # columns: Task, Category, Alpha, Beta
        self.assertIn("↻no_think", cells_a[2])
        self.assertNotIn("↻", cells_a[3])
        cells_b = self._row_cells(text, "task-b")
        self.assertNotIn("↻", cells_b[2])
        self.assertNotIn("↻", cells_b[3])

        header = text.splitlines()[1]
        self.assertIn("_seed 42 · temp 0 · runs/task vary by target", header)
        self.assertNotIn("2 runs/task", text)
        self.assertIn("reempty retry with different effort", text)
        self.assertIn("no_think", text)
        self.assertIn("↻no_think / ↻reasoning / ↻retry", text)
        self.assertIn("Verdicts: ✅ all runs pass · ⚠️ mixed · ❌ all runs fail", text)
        self.assertIn("reempty.py", text)

    def test_retry_marker_falls_back_to_metrics_row_for_old_grades(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = {"task-a": {"id": "task-a", "category": "cat-a"}}
            labels = {"gamma": "Gamma Target"}
            d = os.path.join(tmp, "results", "gamma")
            _write(os.path.join(d, "metrics.jsonl"),
                   _metric("task-a_r1", re=True, re_mode="no_think"))
            _write(os.path.join(d, "GRADES.json"), json.dumps(_grades("gamma", {
                "task-a": {"verdict": "pass", "runs": [
                    _grade_run("task-a_r1", re=True, re_mode=None,
                               omit_re_mode=True),
                ]},
            })))
            text = self._run_report(tmp, tasks, labels)
        cells = self._row_cells(text, "task-a")
        self.assertIn("↻no_think", cells[2])

    def test_retry_marker_modes(self):
        self.assertEqual(
            REPORT.retry_markers([{"re": True, "re_mode": "no_think"}]), " · ↻no_think")
        self.assertEqual(
            REPORT.retry_markers([{"re": True, "re_mode": "reasoning"}]), " · ↻reasoning")
        self.assertEqual(
            REPORT.retry_markers([{"re": True}], {}), " · ↻retry")
        self.assertEqual(
            REPORT.retry_markers([{"re": False, "re_mode": "no_think"}]), "")
        self.assertEqual(
            REPORT.retry_markers([
                {"re": True, "re_mode": "no_think"},
                {"re": True, "re_mode": "reasoning"},
                {"re": True, "re_mode": "no_think"},
            ]), " · ↻no_think ↻reasoning")


class GradeRunRetryModeTest(unittest.TestCase):
    def test_grade_main_records_re_and_re_mode_on_runs(self):
        GRADE = _load_module("grade.py", "f11_grade")
        with tempfile.TemporaryDirectory() as tmp:
            td = os.path.join(tmp, "tasks", "demo-task")
            _write(os.path.join(td, "checks.py"),
                   "def grade(ctx):\n"
                   "    return {'pass': True, 'issues': [], 'checks': {}}\n")
            cfg = {"id": "demo-task", "dir": td, "checks": "checks.py"}
            target = "demo-target"
            outdir = os.path.join(tmp, "results", target)
            _write(os.path.join(outdir, "metrics.jsonl"),
                   _metric("demo-task_r1", re=True, re_mode="no_think") +
                   _metric("demo-task_r2"))
            _write(os.path.join(outdir, "transcripts", "demo-task_r1.out.txt"), "ok\n")
            _write(os.path.join(outdir, "transcripts", "demo-task_r2.out.txt"), "ok\n")
            buf = io.StringIO()
            with mock.patch.object(GRADE, "HERE", tmp), \
                 mock.patch.object(GRADE, "load_tasks", return_value=[dict(cfg)]), \
                 mock.patch.object(sys, "argv", ["grade.py", "--target", target]):
                with contextlib.redirect_stdout(buf):
                    GRADE.main()
            with open(os.path.join(outdir, "GRADES.json")) as f:
                runs = json.load(f)["tests"]["demo-task"]["runs"]
        self.assertEqual(len(runs), 2)
        self.assertIs(runs[0]["re"], True)
        self.assertEqual(runs[0]["re_mode"], "no_think")
        self.assertIs(runs[1]["re"], False)
        self.assertIsNone(runs[1]["re_mode"])


if __name__ == "__main__":
    unittest.main()
