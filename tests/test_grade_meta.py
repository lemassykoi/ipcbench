import contextlib
import hashlib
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


GRADE = _load_module("grade.py", "f5_grade")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode) as f:
        f.write(data)


class GradeMetadataTest(unittest.TestCase):
    def _make_tasks(self, root):
        tasks = {}
        for tid, src in (("task-a", "def grade(ctx):\n    return {'pass': True}\n"),
                         ("task-b", "def grade(ctx):\n    return {'pass': False}\n")):
            td = os.path.join(root, "tasks", tid)
            _write(os.path.join(td, "checks.py"), src)
            tasks[tid] = {"id": tid, "dir": td, "checks": "checks.py"}
        return tasks

    def test_metadata_is_deterministic(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = self._make_tasks(tmp)
            m1 = GRADE.grader_metadata(tasks, ts="2026-12-29 00:00:00")
            m2 = GRADE.grader_metadata(tasks, ts="2026-12-29 00:00:00")
            self.assertEqual(m1, m2)
            self.assertEqual(m1["ts"], "2026-12-29 00:00:00")
            self.assertEqual(set(m1), {"checks_digest", "tasks", "ts"})
            self.assertEqual(sorted(m1["tasks"]), ["task-a", "task-b"])
            for tid in tasks:
                path = os.path.join(tasks[tid]["dir"], "checks.py")
                with open(path, "rb") as f:
                    expected = hashlib.sha256(f.read()).hexdigest()
                self.assertEqual(m1["tasks"][tid], expected)
            lines = "".join(f"{tid}:{m1['tasks'][tid]}\n" for tid in sorted(tasks))
            self.assertEqual(
                m1["checks_digest"],
                hashlib.sha256(lines.encode("utf-8")).hexdigest())
            self.assertIsInstance(GRADE.grader_metadata(tasks)["ts"], str)

    def test_changing_a_checks_byte_changes_hash_and_digest(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = self._make_tasks(tmp)
            before = GRADE.grader_metadata(tasks, ts="fixed")
            path = os.path.join(tasks["task-a"]["dir"], "checks.py")
            with open(path, "rb") as f:
                data = f.read()
            with open(path, "wb") as f:
                f.write(data + b"# one more byte\n")
            after = GRADE.grader_metadata(tasks, ts="fixed")
            self.assertNotEqual(before["tasks"]["task-a"], after["tasks"]["task-a"])
            self.assertEqual(before["tasks"]["task-b"], after["tasks"]["task-b"])
            self.assertNotEqual(before["checks_digest"], after["checks_digest"])

    def test_grade_main_writes_grader_block_and_keeps_stdout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks_root = os.path.join(tmp, "tasks")
            td = os.path.join(tasks_root, "demo-task")
            _write(os.path.join(td, "checks.py"),
                   "def grade(ctx):\n"
                   "    return {'pass': True, 'issues': [], 'checks': {'ok': True}}\n")
            cfg = {"id": "demo-task", "dir": td, "checks": "checks.py"}
            target = "demo-target"
            outdir = os.path.join(tmp, "results", target)
            _write(os.path.join(outdir, "metrics.jsonl"),
                   json.dumps({"test": "demo-task_r1", "decode_tps": 10.0,
                               "turns": 1, "tool_calls": 0, "re": True,
                               "re_mode": "no_think"}) + "\n" +
                   json.dumps({"test": "demo-task_r2", "decode_tps": 12.0,
                               "turns": 1, "tool_calls": 0}) + "\n")
            _write(os.path.join(outdir, "transcripts", "demo-task_r1.out.txt"), "ok\n")
            _write(os.path.join(outdir, "transcripts", "demo-task_r2.out.txt"), "ok\n")
            buf = io.StringIO()
            with mock.patch.object(GRADE, "HERE", tmp), \
                 mock.patch.object(GRADE, "load_tasks", return_value=[dict(cfg)]), \
                 mock.patch.object(sys, "argv", ["grade.py", "--target", target]):
                with contextlib.redirect_stdout(buf):
                    GRADE.main()
            expected_summary = {"pass": 1, "partial": 0, "fail": 0}
            self.assertEqual(buf.getvalue().strip(),
                             f"{target} {expected_summary}")
            with open(os.path.join(outdir, "GRADES.json")) as f:
                grades = json.load(f)
            self.assertEqual(grades["target"], target)
            self.assertEqual(grades["suite"], "ipcbench")
            self.assertEqual(grades["summary"], expected_summary)
            self.assertIn("demo-task", grades["tests"])
            self.assertEqual(grades["tests"]["demo-task"]["verdict"], "pass")
            runs = grades["tests"]["demo-task"]["runs"]
            self.assertEqual([r["run"] for r in runs],
                             ["demo-task_r1", "demo-task_r2"])
            self.assertIs(runs[0]["re"], True)
            self.assertEqual(runs[0]["re_mode"], "no_think")
            self.assertIs(runs[1]["re"], False)
            self.assertIsNone(runs[1]["re_mode"])
            self.assertIn("grader", grades)
            meta = grades["grader"]
            self.assertEqual(set(meta), {"checks_digest", "tasks", "ts"})
            with open(os.path.join(td, "checks.py"), "rb") as f:
                digest = hashlib.sha256(f.read()).hexdigest()
            self.assertEqual(meta["tasks"], {"demo-task": digest})
            self.assertEqual(
                meta["checks_digest"],
                hashlib.sha256(f"demo-task:{digest}\n".encode()).hexdigest())


if __name__ == "__main__":
    unittest.main()
