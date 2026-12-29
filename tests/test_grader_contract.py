import contextlib
import hashlib
import importlib.util
import json
import math
import os
import subprocess
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import runner


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GRADE = _load_module("grade.py", "f18_grade")

EXPECTED_TASK_IDS = {
    "blender-ipc-sensor",
    "fr-devis-docx",
    "long-context-log-dig",
    "netgear-port-remap",
    "online-veille-reglementaire",
    "pfsense-rule-triage",
    "playwright-captcha",
    "tool-discipline-ipc",
}


def _grade_without_subprocess(mod, ctx):
    """Run a grader without letting it launch real commands (netgear)."""
    if hasattr(mod, "subprocess") and hasattr(mod.subprocess, "run"):
        patcher = mock.patch.object(
            mod.subprocess, "run",
            return_value=SimpleNamespace(stdout="", stderr="", returncode=0))
        with patcher:
            return mod.grade(ctx)
    return mod.grade(ctx)


class TaskContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks = runner.load_tasks()
        cls.by_id = {cfg["id"]: cfg for cfg in cls.tasks}

    def test_discovers_all_eight_tasks(self):
        ids = [cfg["id"] for cfg in self.tasks]
        self.assertEqual(len(ids), 8)
        self.assertEqual(set(ids), EXPECTED_TASK_IDS)
        self.assertEqual(ids, sorted(ids))
        for cfg in self.tasks:
            with self.subTest(task=cfg["id"]):
                self.assertEqual(os.path.basename(cfg["dir"]), cfg["id"])
                with open(os.path.join(cfg["dir"], "task.json"),
                          encoding="utf-8") as f:
                    raw = json.load(f)
                self.assertEqual(raw["id"], cfg["id"])

    def test_required_task_files_and_fixtures_exist(self):
        root_real = os.path.realpath(REPO_ROOT)
        for cfg in self.tasks:
            tid = cfg["id"]
            with self.subTest(task=tid):
                td = cfg["dir"]
                self.assertTrue(os.path.isdir(td), td)
                task_json = os.path.join(td, "task.json")
                self.assertTrue(os.path.isfile(task_json), task_json)
                for key, default in (("prompt", "prompt.txt"),
                                     ("checks", "checks.py"),
                                     ("reference", "reference.md")):
                    rel = cfg.get(key, default)
                    path = os.path.join(td, rel)
                    self.assertTrue(os.path.isfile(path), path)
                    with open(path, encoding="utf-8") as f:
                        self.assertTrue(f.read().strip(), f"{path} is empty")
                if cfg.get("turns"):
                    turns_path = os.path.join(td, cfg["turns"])
                    self.assertTrue(os.path.isfile(turns_path), turns_path)
                    with open(turns_path, encoding="utf-8") as f:
                        self.assertIsInstance(json.load(f), list)

                fixtures = cfg.get("fixtures", [])
                self.assertIsInstance(fixtures, list)
                for entry in fixtures:
                    self.assertIsInstance(entry, (list, tuple))
                    self.assertEqual(len(entry), 2)
                    src, dst = entry
                    self.assertTrue(isinstance(src, str) and src)
                    self.assertFalse(os.path.isabs(src), src)
                    src_abs = os.path.realpath(os.path.join(REPO_ROOT, src))
                    self.assertEqual(
                        os.path.commonpath([root_real, src_abs]), root_real)
                    self.assertTrue(os.path.isfile(src_abs), src_abs)
                    self.assertGreater(os.path.getsize(src_abs), 0, src_abs)
                    self.assertTrue(isinstance(dst, str) and dst.strip(), dst)

                inject = cfg.get("inject")
                if inject:
                    rel = inject.get("fixture")
                    self.assertTrue(isinstance(rel, str) and rel)
                    self.assertFalse(os.path.isabs(rel), rel)
                    path = os.path.realpath(os.path.join(REPO_ROOT, rel))
                    self.assertEqual(
                        os.path.commonpath([root_real, path]), root_real)
                    self.assertTrue(os.path.isfile(path), path)
                    self.assertGreater(os.path.getsize(path), 0, path)

                if cfg.get("serve"):
                    self.assertTrue(cfg.get("serve_dir"), "serve requires serve_dir")
                if cfg.get("serve_dir"):
                    serve_dir = os.path.join(REPO_ROOT, cfg["serve_dir"])
                    self.assertTrue(os.path.isdir(serve_dir), serve_dir)
                    self.assertTrue(os.listdir(serve_dir), serve_dir)

    def test_checks_module_loads_and_grade_callable(self):
        for cfg in self.tasks:
            with self.subTest(task=cfg["id"]):
                mod = runner.load_checks(cfg)
                self.assertTrue(callable(getattr(mod, "grade", None)))

    def test_grade_empty_ctx_returns_contract_dict(self):
        for cfg in self.tasks:
            tid = cfg["id"]
            with self.subTest(task=tid), tempfile.TemporaryDirectory() as ws:
                mod = runner.load_checks(cfg)
                ctx = {
                    "outdir": ws,
                    "taskdir": cfg["dir"],
                    "answer": "",
                    "answers": [""],
                    "rounds": [],
                    "tool_calls": [],
                    "files": [],
                    "metrics": {},
                    "config": cfg,
                }
                g = _grade_without_subprocess(mod, ctx)
                self.assertIsInstance(g, dict)
                for key in ("pass", "issues", "checks", "score"):
                    self.assertIn(key, g)
                self.assertIsInstance(g["pass"], bool)
                self.assertIsInstance(g["issues"], list)
                self.assertTrue(all(isinstance(x, str) for x in g["issues"]))
                self.assertIsInstance(g["checks"], dict)
                score = g["score"]
                self.assertIsInstance(score, (int, float))
                self.assertNotIsInstance(score, bool)
                self.assertTrue(math.isfinite(score))
                self.assertGreaterEqual(score, 0)
                self.assertIs(g["pass"], not g["issues"])
                self.assertFalse(g["pass"])
                self.assertTrue(g["issues"])
                json.dumps(g)

    def test_grader_metadata_deterministic_for_all_tasks(self):
        tasks = {cfg["id"]: cfg for cfg in self.tasks}
        m1 = GRADE.grader_metadata(tasks, ts="2026-12-29 00:00:00")
        m2 = GRADE.grader_metadata(tasks, ts="2026-12-29 00:00:00")
        self.assertEqual(m1, m2)
        self.assertEqual(set(m1), {"checks_digest", "tasks", "ts"})
        self.assertEqual(m1["ts"], "2026-12-29 00:00:00")
        self.assertEqual(set(m1["tasks"]), EXPECTED_TASK_IDS)
        self.assertEqual(len(m1["tasks"]), 8)
        for tid, digest in m1["tasks"].items():
            with self.subTest(task=tid):
                self.assertRegex(digest, r"^[0-9a-f]{64}$")
                checks_p = os.path.join(
                    self.by_id[tid]["dir"],
                    self.by_id[tid].get("checks", "checks.py"))
                with open(checks_p, "rb") as f:
                    expected = hashlib.sha256(f.read()).hexdigest()
                self.assertEqual(digest, expected)
        lines = "".join(f"{tid}:{m1['tasks'][tid]}\n"
                        for tid in sorted(m1["tasks"]))
        self.assertEqual(
            m1["checks_digest"],
            hashlib.sha256(lines.encode("utf-8")).hexdigest())
        m_now = GRADE.grader_metadata(tasks)
        self.assertRegex(m_now["ts"], r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$")
        self.assertEqual(m_now["tasks"], m1["tasks"])
        self.assertEqual(m_now["checks_digest"], m1["checks_digest"])

    def test_run_tests_script_executable_and_valid_bash(self):
        script = os.path.join(REPO_ROOT, "scripts", "run_tests.sh")
        self.assertTrue(os.path.isfile(script), script)
        self.assertTrue(os.access(script, os.X_OK), f"{script} is not executable")
        r = subprocess.run(["bash", "-n", script], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(script, encoding="utf-8") as f:
            src = f.read()
        self.assertIn('exec python3 -m unittest discover -s tests -v "$@"', src)


if __name__ == "__main__":
    unittest.main()
