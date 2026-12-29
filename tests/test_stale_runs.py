import contextlib
import importlib.util
import io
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
import runner


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


GRADE = _load_module("grade.py", "f15_grade")


def _write(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    mode = "wb" if isinstance(data, bytes) else "w"
    with open(path, mode, encoding=None if isinstance(data, bytes) else "utf-8") as f:
        f.write(data)


def _write_jsonl(path, lines):
    _write(path, "".join(
        line if isinstance(line, str) else json.dumps(line) + "\n"
        for line in lines))


def _mkdir_marker(path, marker="stale"):
    os.makedirs(path, exist_ok=True)
    _write(os.path.join(path, "marker.txt"), marker)


class CleanTaskArtifactsTest(unittest.TestCase):
    def test_removes_only_selected_task_artifacts(self):
        with tempfile.TemporaryDirectory() as tmp:
            outdir = os.path.join(tmp, "target")
            metrics_path = os.path.join(outdir, "metrics.jsonl")
            rows = [
                {"test": "taskA_r1", "task": "taskA", "marker": "old-a1"},
                {"test": "taskA_r2", "marker": "legacy-a2"},  # no task field
                {"test": "taskA_r3", "task": "taskA", "marker": "old-a3"},
                {"test": "taskA_extra", "task": "taskA", "marker": "a-extra"},
                {"test": "taskB_r1", "task": "taskB", "marker": "keep-b1"},
                {"test": "taskA2_r1", "task": "taskA2", "marker": "keep-a2"},
            ]
            malformed = '{"test": "taskA_r1", broken\n'
            non_object = '["taskA_r1"]\n'
            _write_jsonl(metrics_path, rows + [malformed, non_object])
            os.chmod(metrics_path, 0o640)

            for name in ("taskA_r1", "taskA_r2", "taskA_r3", "taskB_r1",
                         "taskA2_r1"):
                _write(os.path.join(outdir, "traces", name + ".json"),
                       '{"stale": "%s"}' % name)
                _write(os.path.join(outdir, "transcripts", name + ".out.txt"),
                       "old " + name)
            _write(os.path.join(outdir, "traces", "taskA_extra.json"), "{}")
            _write(os.path.join(outdir, "traces", "taskA_r1.json.bak"), "{}")
            _write(os.path.join(outdir, "transcripts",
                                "taskA_r1.out.txt.old"), "old")
            for name, marker in (("taskA_r1", "a1"), ("taskA_r2", "a2"),
                                 ("taskA_r3", "a3"), ("taskB_r1", "b1"),
                                 ("taskA2_r1", "a2r1")):
                _mkdir_marker(os.path.join(outdir, "workspaces", name), marker)
            _write(os.path.join(outdir, "GRADES.json"), '{"sentinel": "grades"}')
            _write(os.path.join(outdir, "status.json"), '{"sentinel": "status"}')

            stats = runner.clean_task_artifacts(outdir, ["taskA"])

            self.assertEqual(stats["metrics_rows"], 4)
            self.assertEqual(stats["files"], 6)
            self.assertEqual(stats["workspaces"], 3)
            self.assertFalse([n for n in os.listdir(outdir)
                              if n.startswith(".metrics.")])
            self.assertEqual(os.stat(metrics_path).st_mode & 0o777, 0o640)

            with open(metrics_path, encoding="utf-8") as f:
                raw = f.read()
            self.assertIn(malformed.strip(), raw)
            self.assertIn(non_object.strip(), raw)
            kept = []
            for line in raw.splitlines():
                try:
                    row = json.loads(line)
                except Exception:
                    continue
                if isinstance(row, dict):
                    kept.append(row)
            self.assertEqual([r["test"] for r in kept],
                             ["taskB_r1", "taskA2_r1"])
            self.assertEqual([r["marker"] for r in kept],
                             ["keep-b1", "keep-a2"])

            self.assertEqual(
                sorted(os.listdir(os.path.join(outdir, "traces"))),
                ["taskA2_r1.json", "taskA_extra.json", "taskA_r1.json.bak",
                 "taskB_r1.json"])
            self.assertEqual(
                sorted(os.listdir(os.path.join(outdir, "transcripts"))),
                ["taskA2_r1.out.txt", "taskA_r1.out.txt.old",
                 "taskB_r1.out.txt"])
            self.assertEqual(
                sorted(os.listdir(os.path.join(outdir, "workspaces"))),
                ["taskA2_r1", "taskB_r1"])
            with open(os.path.join(outdir, "workspaces", "taskB_r1",
                                   "marker.txt")) as f:
                self.assertEqual(f.read(), "b1")
            with open(os.path.join(outdir, "GRADES.json")) as f:
                self.assertEqual(f.read(), '{"sentinel": "grades"}')
            with open(os.path.join(outdir, "status.json")) as f:
                self.assertEqual(f.read(), '{"sentinel": "status"}')

    def test_symlink_and_root_safety(self):
        with tempfile.TemporaryDirectory() as tmp:
            outdir = os.path.join(tmp, "target")
            ws_root = os.path.join(outdir, "workspaces")
            os.makedirs(ws_root)
            outside = os.path.join(tmp, "outside")
            _mkdir_marker(os.path.join(outside, "taskA_r1"), "outside-ws")
            outside_trace = os.path.join(outside, "trace_target.json")
            _write(outside_trace, '{"outside": true}')
            outside_transcript = os.path.join(outside, "transcript_target.txt")
            _write(outside_transcript, "outside transcript")
            os.symlink(os.path.join(outside, "taskA_r1"),
                       os.path.join(ws_root, "taskA_r1"))
            _mkdir_marker(os.path.join(ws_root, "taskA_r2"), "inside-stale")
            os.makedirs(os.path.join(outdir, "traces"))
            os.makedirs(os.path.join(outdir, "transcripts"))
            os.symlink(outside_trace,
                       os.path.join(outdir, "traces", "taskA_r1.json"))
            os.symlink(outside_transcript,
                       os.path.join(outdir, "transcripts",
                                    "taskA_r1.out.txt"))

            stats = runner.clean_task_artifacts(outdir, ["taskA"])

            # Symlinks are unlinked, targets outside outdir stay intact.
            self.assertFalse(os.path.lexists(
                os.path.join(ws_root, "taskA_r1")))
            self.assertFalse(os.path.lexists(
                os.path.join(outdir, "traces", "taskA_r1.json")))
            self.assertFalse(os.path.lexists(
                os.path.join(outdir, "transcripts", "taskA_r1.out.txt")))
            self.assertFalse(os.path.exists(
                os.path.join(ws_root, "taskA_r2")))
            self.assertTrue(os.path.isdir(ws_root))
            with open(os.path.join(outside, "taskA_r1",
                                   "marker.txt")) as f:
                self.assertEqual(f.read(), "outside-ws")
            with open(outside_trace) as f:
                self.assertEqual(json.load(f), {"outside": True})
            with open(outside_transcript) as f:
                self.assertEqual(f.read(), "outside transcript")
            self.assertEqual(stats["workspaces"], 2)
            self.assertEqual(stats["files"], 2)

            # A symlinked workspaces root is never traversed or modified.
            outdir2 = os.path.join(tmp, "target2")
            os.makedirs(outdir2)
            outside_ws = os.path.join(tmp, "outside_ws")
            _mkdir_marker(os.path.join(outside_ws, "taskA_r1"), "outside-root")
            os.symlink(outside_ws, os.path.join(outdir2, "workspaces"))
            stats2 = runner.clean_task_artifacts(outdir2, ["taskA"])
            self.assertEqual(stats2["workspaces"], 0)
            self.assertTrue(os.path.islink(os.path.join(outdir2, "workspaces")))
            with open(os.path.join(outside_ws, "taskA_r1",
                                   "marker.txt")) as f:
                self.assertEqual(f.read(), "outside-root")

    def test_noop_for_empty_ids_or_missing_outdir(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "traces"))
            _write(os.path.join(tmp, "traces", "taskA_r1.json"), "{}")
            _write(os.path.join(tmp, "metrics.jsonl"),
                   json.dumps({"test": "taskA_r1", "task": "taskA"}) + "\n")
            stats = runner.clean_task_artifacts(tmp, [])
            self.assertEqual(stats, {"metrics_rows": 0, "files": 0,
                                     "workspaces": 0})
            self.assertTrue(os.path.isfile(
                os.path.join(tmp, "traces", "taskA_r1.json")))
            stats = runner.clean_task_artifacts(
                os.path.join(tmp, "does-not-exist"), ["taskA"])
            self.assertEqual(stats, {"metrics_rows": 0, "files": 0,
                                     "workspaces": 0})


class RunnerCleanupIntegrationTest(unittest.TestCase):
    def test_main_locked_cleans_selected_task_before_rerun(self):
        task_id = "long-context-log-dig"
        other_id = "fr-devis-docx"
        target_name = "pgx1-qwen4-vllm"
        with tempfile.TemporaryDirectory() as tmp:
            outdir = os.path.join(tmp, target_name)
            _write_jsonl(os.path.join(outdir, "metrics.jsonl"), [
                {"test": task_id + "_r1", "task": task_id,
                 "marker": "stale-r1", "content_chars": 0},
                {"test": task_id + "_r2", "task": task_id,
                 "marker": "stale-r2", "content_chars": 0},
                {"test": other_id + "_r1", "task": other_id,
                 "marker": "keep-other", "content_chars": 42},
            ])
            for name in (task_id + "_r1", task_id + "_r2",
                         other_id + "_r1"):
                _write(os.path.join(outdir, "traces", name + ".json"),
                       json.dumps({"stale": name}))
                _write(os.path.join(outdir, "transcripts", name + ".out.txt"),
                       "stale " + name)
            _mkdir_marker(os.path.join(outdir, "workspaces", task_id + "_r1"),
                          "stale-ws-r1")
            _mkdir_marker(os.path.join(outdir, "workspaces", task_id + "_r2"),
                          "stale-ws-r2")
            _mkdir_marker(os.path.join(outdir, "workspaces", other_id + "_r1"),
                          "keep-ws-other")

            target = dict(engine.find_target(target_name))
            target["sample_host"] = None
            args = types.SimpleNamespace(target=target_name, only=task_id,
                                         runs=1, out=tmp)
            response = {"content": "fresh answer", "reasoning": "why",
                        "tool_calls": [],
                        "usage": {"prompt_tokens": 3,
                                  "completion_tokens": 2},
                        "total": 0.2}
            with mock.patch.object(runner, "get_key",
                                   return_value="k") as get_key, \
                 mock.patch.object(runner, "chat",
                                   return_value=response) as chat_mock, \
                 contextlib.redirect_stdout(io.StringIO()):
                rc = runner._main_locked(args, target)

            self.assertEqual(rc, 0)
            self.assertEqual(get_key.call_count, 1)
            self.assertEqual(chat_mock.call_count, 1)

            with open(os.path.join(outdir, "metrics.jsonl"),
                      encoding="utf-8") as f:
                rows = [json.loads(line) for line in f if line.strip()]
            self.assertEqual([r["test"] for r in rows],
                             [other_id + "_r1", task_id + "_r1"])
            other = rows[0]
            self.assertEqual(other["marker"], "keep-other")
            self.assertEqual(other["content_chars"], 42)
            fresh = rows[1]
            self.assertEqual(fresh["task"], task_id)
            self.assertNotIn("marker", fresh)
            self.assertEqual(fresh["content_chars"], len("fresh answer"))
            self.assertEqual(fresh["verdict"], "ungraded")

            with open(os.path.join(outdir, "traces",
                                   task_id + "_r1.json"),
                      encoding="utf-8") as f:
                trace = json.load(f)
            self.assertEqual(trace["answers"], ["fresh answer"])
            self.assertNotIn("stale", trace)
            self.assertFalse(os.path.exists(
                os.path.join(outdir, "traces", task_id + "_r2.json")))
            with open(os.path.join(outdir, "traces",
                                   other_id + "_r1.json"),
                      encoding="utf-8") as f:
                self.assertEqual(json.load(f), {"stale": other_id + "_r1"})
            with open(os.path.join(outdir, "transcripts",
                                   task_id + "_r1.out.txt"),
                      encoding="utf-8") as f:
                self.assertEqual(f.read(), "fresh answer")
            self.assertFalse(os.path.exists(
                os.path.join(outdir, "transcripts",
                             task_id + "_r2.out.txt")))
            with open(os.path.join(outdir, "transcripts",
                                   other_id + "_r1.out.txt"),
                      encoding="utf-8") as f:
                self.assertEqual(f.read(), "stale " + other_id + "_r1")

            ws_root = os.path.join(outdir, "workspaces")
            self.assertEqual(os.listdir(ws_root), [other_id + "_r1"])
            self.assertFalse(os.path.exists(os.path.join(ws_root,
                                                         task_id + "_r1")))
            self.assertFalse(os.path.exists(os.path.join(ws_root,
                                                         task_id + "_r2")))
            with open(os.path.join(ws_root, other_id + "_r1",
                                   "marker.txt")) as f:
                self.assertEqual(f.read(), "keep-ws-other")
            self.assertFalse(os.path.exists(
                os.path.join(outdir, "GRADES.json")))
            with open(os.path.join(outdir, "status.json"),
                      encoding="utf-8") as f:
                status = json.load(f)
            self.assertEqual(status["current"], "ALL DONE")
            self.assertEqual(status["done"], [task_id + "_r1"])


class GradeAfterCleanupTest(unittest.TestCase):
    def test_grade_does_not_include_cleaned_stale_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            tasks = []
            for tid in ("task-a", "task-b"):
                td = os.path.join(tmp, "tasks", tid)
                _write(os.path.join(td, "checks.py"),
                       "def grade(ctx):\n"
                       "    return {'pass': True, 'issues': [], 'checks': {}}\n")
                tasks.append({"id": tid, "dir": td, "checks": "checks.py"})
            outdir = os.path.join(tmp, "results", "demo")
            _write_jsonl(os.path.join(outdir, "metrics.jsonl"), [
                {"test": "task-a_r1", "task": "task-a", "error": "old"},
                {"test": "task-a_r2", "task": "task-a", "error": "old"},
                {"test": "task-b_r1", "task": "task-b"},
            ])
            _write(os.path.join(outdir, "traces", "task-a_r2.json"), "{}")
            _write(os.path.join(outdir, "traces", "task-a_r1.json"), "{}")
            _mkdir_marker(os.path.join(outdir, "workspaces", "task-a_r2"))
            runner.clean_task_artifacts(outdir, ["task-a"])
            # Simulate the fresh rerun output appended after cleanup.
            with open(os.path.join(outdir, "metrics.jsonl"), "a") as f:
                f.write(json.dumps({"test": "task-a_r1", "task": "task-a"}) + "\n")
            _write(os.path.join(outdir, "traces", "task-a_r1.json"),
                   json.dumps({"answers": ["fresh"]}))
            _write(os.path.join(outdir, "transcripts",
                                "task-a_r1.out.txt"), "fresh")
            buf = io.StringIO()
            with mock.patch.object(GRADE, "HERE", tmp), \
                 mock.patch.object(GRADE, "load_tasks",
                                   return_value=[dict(t) for t in tasks]), \
                 mock.patch.object(sys, "argv",
                                   ["grade.py", "--target", "demo"]):
                with contextlib.redirect_stdout(buf):
                    GRADE.main()
            with open(os.path.join(outdir, "GRADES.json"),
                      encoding="utf-8") as f:
                grades = json.load(f)
            a_runs = grades["tests"]["task-a"]["runs"]
            self.assertEqual([r["run"] for r in a_runs], ["task-a_r1"])
            self.assertEqual(grades["tests"]["task-a"]["verdict"], "pass")
            b_runs = grades["tests"]["task-b"]["runs"]
            self.assertEqual([r["run"] for r in b_runs], ["task-b_r1"])
            self.assertEqual(grades["summary"],
                             {"pass": 2, "partial": 0, "fail": 0})


if __name__ == "__main__":
    unittest.main()
