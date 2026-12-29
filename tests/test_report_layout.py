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


REPORT = _load_module("report.py", "f12_report")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        f.write(data)


def _run(name, passed=True, re=False, re_mode=None, tps=100.0, turns=4, tools=2):
    return {"run": name, "pass": passed, "issues": [], "checks": {},
            "re": re, "re_mode": re_mode, "degenerate": False,
            "decode_tps": tps, "turns": turns, "tool_calls": tools}


def _grades(target, tests, digest=None):
    verdicts = [t["verdict"] for t in tests.values()]
    g = {
        "target": target, "suite": "ipcbench",
        "summary": {"pass": verdicts.count("pass"),
                    "partial": verdicts.count("partial"),
                    "fail": verdicts.count("fail")},
        "tests": tests,
    }
    if digest:
        g["grader"] = {"checks_digest": digest, "tasks": {}, "ts": "2026-12-29 10:00:00"}
    return g


def _metric(test, re=False, re_mode=None, tps=100.0, turns=4, tools=2):
    r = {"test": test, "decode_tps": tps, "turns": turns, "tool_calls": tools}
    if re:
        r["re"] = True
    if re_mode is not None:
        r["re_mode"] = re_mode
    return json.dumps(r) + "\n"


class ReportLayoutTest(unittest.TestCase):
    def _build(self, tmp):
        tasks = {f"task-{i}": {"id": f"task-{i}", "category": f"cat-{i}"}
                 for i in range(1, 9)}
        labels = {"A": "Alpha Target", "Z": "Zeta Target"}
        # A: canonical target with valid GRADES covering all tasks and an F11 retry.
        a = os.path.join(tmp, "results", "A")
        _write(os.path.join(a, "metrics.jsonl"),
               _metric("task-1_r1", tps=100.0, turns=5, tools=2) +
               _metric("task-1_r2", re=True, re_mode="no_think",
                       tps=80.0, turns=1, tools=0))
        _write(os.path.join(a, "GRADES.json"), json.dumps(_grades("A", {
            tid: {"verdict": "pass", "runs": [_run(f"{tid}_r1")]}
            for tid in tasks
        } | {
            "task-1": {"verdict": "pass", "runs": [
                _run("task-1_r1", tps=100.0, turns=5, tools=2),
                _run("task-1_r2", re=True, re_mode="no_think",
                     tps=80.0, turns=1, tools=0),
            ]}
        }, digest="deadbeefcafebabe0123456789abcdef")))
        # B: complete full-suite ad-hoc one-shot with .adhoc spec (no oneshot.json).
        b = os.path.join(tmp, "results", "exp-b")
        _write(os.path.join(b, "metrics.jsonl"), _metric("task-1_r1"))
        _write(os.path.join(b, "GRADES.json"), json.dumps(_grades("exp-b", {
            tid: {"verdict": "pass", "runs": [_run(f"{tid}_r1")]}
            for tid in tasks
        })))
        _write(os.path.join(b, ".complete"), "RUN_COMPLETE exp-b\n")
        _write(os.path.join(tmp, "results", ".adhoc", "exp-b.json"), json.dumps({
            "base": "http://10.0.0.99:8000/v1", "model": "model-b",
            "extra": {"chat_template_kwargs": {"reasoning_effort": "high"}},
            "label": "B One-Shot — model-b (one-shot 2026-12-29 10:00:00)",
            "ts": "2026-12-29 10:00:00",
        }))
        # C: aborted ad-hoc run (.failed marker, valid GRADES but must be omitted).
        c = os.path.join(tmp, "results", "exp-c")
        _write(os.path.join(c, "metrics.jsonl"), _metric("task-1_r1"))
        _write(os.path.join(c, "GRADES.json"), json.dumps(_grades("exp-c", {
            tid: {"verdict": "fail", "runs": [_run(f"{tid}_r1", passed=False)]}
            for tid in tasks
        })))
        _write(os.path.join(c, ".failed"), '{"failed_step": "grade"}')
        _write(os.path.join(tmp, "results", ".adhoc", "exp-c.json"), json.dumps({
            "base": "http://10.0.0.99:8001/v1", "model": "model-c",
            "label": "C Aborted — model-c", "ts": "2026-12-29 09:00:00",
        }))
        # D: complete subset ad-hoc run (1 task, omitted from the matrix).
        d = os.path.join(tmp, "results", "exp-d")
        _write(os.path.join(d, "GRADES.json"), json.dumps(_grades("exp-d", {
            "task-1": {"verdict": "pass", "runs": [_run("task-1_r1")]},
        })))
        _write(os.path.join(d, ".complete"), "RUN_COMPLETE exp-d\n")
        _write(os.path.join(tmp, "results", ".adhoc", "exp-d.json"), json.dumps({
            "base": "http://10.0.0.99:8002/v1", "model": "model-d",
            "extra": {"reasoning_effort": "no_think"},
            "label": "D Subset — model-d", "ts": "2026-12-29 08:00:00",
        }))
        # E: stale non-canonical GRADES with no completion marker.
        e = os.path.join(tmp, "results", "adhoc-stale")
        _write(os.path.join(e, "GRADES.json"), json.dumps(_grades("adhoc-stale", {
            tid: {"verdict": "pass", "runs": [_run(f"{tid}_r1")]}
            for tid in tasks
        })))
        return tasks, labels

    def _run_report(self, tmp, tasks, labels, argv=None):
        buf = io.StringIO()
        with mock.patch.object(REPORT, "HERE", tmp), \
             mock.patch.object(REPORT, "TASKS", tasks), \
             mock.patch.object(REPORT, "LABEL", labels), \
             mock.patch.object(REPORT, "TARGET_ORDER", ["A", "Z"]):
            if argv is not None:
                with mock.patch.object(sys, "argv", ["report.py"] + argv):
                    with contextlib.redirect_stdout(buf):
                        REPORT.main()
            else:
                with contextlib.redirect_stdout(buf):
                    REPORT.main()
            canonical = REPORT.canonical_targets()
        with open(os.path.join(tmp, "REPORT.md")) as f:
            return f.read(), canonical

    def _section(self, text, start, end=None):
        part = text.split(start, 1)[1]
        if end:
            part = part.split(end, 1)[0]
        return part

    def _row_cells(self, text, tid):
        line = next(l for l in text.splitlines() if l.startswith(f"| `{tid}` |"))
        return [c.strip() for c in line.strip("|").split("|")]

    def test_canonical_matrix_and_experiment_section(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks, labels = self._build(tmp)
            text, canonical = self._run_report(tmp, tasks, labels)

        # Z is configured but has no GRADES: only A is canonical.
        self.assertEqual(canonical, ["A"])

        lines = text.splitlines()
        header = next(l for l in lines if l.startswith("| Task | Category |"))
        self.assertIn("Alpha Target", header)
        for absent in ("B One-Shot", "C Aborted", "D Subset", "Zeta Target",
                       "exp-b", "exp-c", "exp-d", "adhoc-stale"):
            self.assertNotIn(absent, header)
        # Task, Category, one canonical target.
        self.assertEqual(len(header.strip("|").split("|")), 3)
        sep = lines[lines.index(header) + 1]
        self.assertEqual(len(sep.strip("|").split("|")), 3)
        for tid in tasks:
            self.assertEqual(len(self._row_cells(text, tid)), 3)

        # F11 retry marker still works in the canonical matrix.
        cells_1 = self._row_cells(text, "task-1")
        self.assertIn("↻no_think", cells_1[2])
        self.assertNotIn("↻", self._row_cells(text, "task-2")[2])

        # Summary only has the canonical target.
        summary = self._section(text, "## Summary", "## Experiment runs")
        self.assertIn("Alpha Target", summary)
        for absent in ("B One-Shot", "C Aborted", "D Subset", "Zeta Target"):
            self.assertNotIn(absent, summary)

        # Experiment section: B is present; C, D and stale E are not.
        exp = self._section(text, "## Experiment runs (one-shot)", "## Method")
        self.assertIn("B One-Shot", exp)
        self.assertIn("model-b", exp)
        self.assertIn("http://10.0.0.99:8000/v1", exp)
        self.assertIn("| high |", exp)
        self.assertIn("8 / 8", exp)
        self.assertIn("2026-12-29", exp)
        for absent in ("C Aborted", "D Subset", "adhoc-stale", "exp-c", "exp-d"):
            self.assertNotIn(absent, exp)
        self.assertIn("_2 incomplete/aborted dirs omitted", text)
        self.assertIn("_1 subset/partial-suite experiment runs omitted", text)

        # Grader digest note appears in Method when canonical grades share it.
        method = self._section(text, "## Method")
        self.assertIn("Grader checks digest (canonical targets)", method)
        self.assertIn("deadbeefcafebabe", method)

    def test_all_flag_lists_every_metrics_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks, labels = self._build(tmp)
            text, _canonical = self._run_report(tmp, tasks, labels, argv=["--all"])
        header = next(l for l in text.splitlines() if l.startswith("| Task | Category |"))
        self.assertIn("Alpha Target", header)
        self.assertIn("B One-Shot", header)
        self.assertIn("C Aborted", header)
        self.assertIn("D Subset", header)
        self.assertNotIn("## Experiment runs (one-shot)", text)


if __name__ == "__main__":
    unittest.main()
