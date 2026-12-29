import os
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import runner


class PrepareWsTest(unittest.TestCase):
    FIXTURE_SRC = "fixtures/rules/lab_config.txt"
    FIXTURE_DST = "lab_config.txt"

    def test_rerun_resets_workspace(self):
        with tempfile.TemporaryDirectory() as tmp:
            name = "demo_task_r1"
            ws_root = os.path.join(tmp, "workspaces")
            ws = os.path.join(ws_root, name)
            sibling = os.path.join(ws_root, "other_r1")
            stale = [
                os.path.join(ws, "result.txt"),
                os.path.join(ws, "exports", "sensor.glb"),
                os.path.join(ws, "_shots", "x.png"),
                os.path.join(ws, "_live.json"),
                os.path.join(ws, "FINAL.md"),
            ]
            for path in stale:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w") as f:
                    f.write("stale")
            os.makedirs(sibling, exist_ok=True)
            keep = os.path.join(sibling, "keep.txt")
            with open(keep, "w") as f:
                f.write("keep")

            out = runner.prepare_ws(
                tmp, {"fixtures": [[self.FIXTURE_SRC, self.FIXTURE_DST]]}, name)

            self.assertEqual(os.path.realpath(out), os.path.realpath(ws))
            self.assertTrue(os.path.isdir(ws_root))
            for path in stale:
                self.assertFalse(os.path.lexists(path), path)
            self.assertFalse(os.path.exists(os.path.join(ws, "exports")))
            self.assertFalse(os.path.exists(os.path.join(ws, "_shots")))
            dst = os.path.join(ws, self.FIXTURE_DST)
            self.assertTrue(os.path.isfile(dst))
            with open(os.path.join(REPO_ROOT, self.FIXTURE_SRC), "rb") as f:
                expected = f.read()
            with open(dst, "rb") as f:
                self.assertEqual(f.read(), expected)
            with open(keep) as f:
                self.assertEqual(f.read(), "keep")

    def test_invalid_names_raise(self):
        for bad in ["../x", "..", ".", "", "a/b", "/abs", "foo bar", "a\\b"]:
            with self.subTest(name=bad):
                with tempfile.TemporaryDirectory() as tmp:
                    os.makedirs(os.path.join(tmp, "workspaces"), exist_ok=True)
                    with self.assertRaises(ValueError):
                        runner.prepare_ws(tmp, {"fixtures": []}, bad)
                    self.assertFalse(os.path.exists(os.path.join(tmp, "x")))

    def test_symlinked_workspace_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws_root = os.path.join(tmp, "workspaces")
            os.makedirs(ws_root)
            target = os.path.join(tmp, "outside")
            os.makedirs(target)
            marker = os.path.join(target, "keep.txt")
            with open(marker, "w") as f:
                f.write("keep")
            os.symlink(target, os.path.join(ws_root, "evil_r1"))
            with self.assertRaises(ValueError):
                runner.prepare_ws(tmp, {"fixtures": []}, "evil_r1")
            self.assertTrue(os.path.isfile(marker))

    def test_workspaces_root_is_not_deleted(self):
        with tempfile.TemporaryDirectory() as tmp:
            name = "task_r2"
            ws_root = os.path.join(tmp, "workspaces")
            os.makedirs(os.path.join(ws_root, "other_r1"))
            runner.prepare_ws(tmp, {"fixtures": []}, name)
            self.assertTrue(os.path.isdir(ws_root))
            self.assertTrue(os.path.isdir(os.path.join(ws_root, "other_r1")))
            self.assertTrue(os.path.isdir(os.path.join(ws_root, name)))


if __name__ == "__main__":
    unittest.main()
