import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import bench_lock


HOLDER_CODE = r"""
import sys
sys.path.insert(0, sys.argv[1])
import bench_lock
fd = bench_lock.acquire(sys.argv[2])
print("READY", flush=True)
sys.stdin.readline()
bench_lock.release(fd)
"""


class BenchLockTest(unittest.TestCase):
    def _start_holder(self, lockpath):
        p = subprocess.Popen(
            [sys.executable, "-c", HOLDER_CODE, REPO_ROOT, lockpath],
            cwd=REPO_ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True)
        self.addCleanup(self._stop_holder, p)
        line = p.stdout.readline()
        if line.strip() != "READY":
            err = p.stderr.read()
            self.fail(f"holder did not become ready: stdout={line!r} stderr={err!r}")
        return p

    @staticmethod
    def _stop_holder(p):
        if p.poll() is None:
            try:
                if p.stdin:
                    p.stdin.write("\n")
                    p.stdin.flush()
            except Exception:
                pass
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        for stream in (p.stdin, p.stdout, p.stderr):
            try:
                stream.close()
            except Exception:
                pass

    def test_lock_path_default_and_env_override(self):
        env = {k: v for k, v in os.environ.items() if k != "BENCH_LOCK_PATH"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(bench_lock.lock_path(), bench_lock.LOCK_PATH)
            self.assertEqual(bench_lock.LOCK_PATH,
                             os.path.join(REPO_ROOT, "results", ".bench.lock"))
        with tempfile.TemporaryDirectory() as tmp:
            custom = os.path.join(tmp, "custom.lock")
            with mock.patch.dict(os.environ, {"BENCH_LOCK_PATH": custom}):
                self.assertEqual(bench_lock.lock_path(), custom)
                self.assertEqual(bench_lock.lock_path("/explicit.lock"), "/explicit.lock")
                fd = bench_lock.acquire()
                try:
                    self.assertTrue(os.path.isfile(custom))
                finally:
                    bench_lock.release(fd)

    def test_acquire_busy_release_and_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            lockpath = os.path.join(tmp, "nested", ".bench.lock")
            self.assertFalse(bench_lock.is_held(lockpath))
            self.assertFalse(os.path.exists(lockpath))

            fd = bench_lock.acquire(lockpath)
            try:
                self.assertTrue(os.path.isfile(lockpath))
                self.assertEqual(stat.S_IMODE(os.stat(lockpath).st_mode), 0o644)
                self.assertTrue(bench_lock.is_held(lockpath))

                holder = bench_lock.read_holder(lockpath)
                self.assertIsInstance(holder, dict)
                self.assertEqual(holder["pid"], os.getpid())
                self.assertTrue(holder["cmdline"])
                self.assertTrue(holder["ts"])
                self.assertIn("python", holder["cmdline"].lower())

                with self.assertRaises(bench_lock.LockBusy) as cm:
                    bench_lock.acquire(lockpath)
                self.assertIn("bench lock busy", str(cm.exception))
                self.assertIn(lockpath, str(cm.exception))
                self.assertEqual(cm.exception.holder.get("pid"), os.getpid())
                # The failed contender must not have released our lock.
                self.assertTrue(bench_lock.is_held(lockpath))
            finally:
                bench_lock.release(fd)

            self.assertTrue(os.path.exists(lockpath), "lock file must never be unlinked")
            self.assertFalse(bench_lock.is_held(lockpath))

            fd2 = bench_lock.acquire(lockpath)
            try:
                self.assertTrue(bench_lock.is_held(lockpath))
            finally:
                bench_lock.release(fd2)
            self.assertFalse(bench_lock.is_held(lockpath))

    def test_separate_process_holder_blocks_acquire(self):
        with tempfile.TemporaryDirectory() as tmp:
            lockpath = os.path.join(tmp, ".bench.lock")
            p = self._start_holder(lockpath)
            try:
                self.assertTrue(bench_lock.is_held(lockpath))
                holder = bench_lock.read_holder(lockpath)
                self.assertEqual(holder.get("pid"), p.pid)
                with self.assertRaises(bench_lock.LockBusy) as cm:
                    bench_lock.acquire(lockpath)
                self.assertIn("bench lock busy", str(cm.exception))
                self.assertEqual(cm.exception.holder.get("pid"), p.pid)
            finally:
                self._stop_holder(p)
            self.assertFalse(bench_lock.is_held(lockpath))
            fd = bench_lock.acquire(lockpath)
            bench_lock.release(fd)

    def test_skip_if_inherited(self):
        env = {k: v for k, v in os.environ.items() if k != "BENCH_LOCK_HELD"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertFalse(bench_lock.skip_if_inherited())
        with mock.patch.dict(os.environ, {"BENCH_LOCK_HELD": "1"}):
            self.assertTrue(bench_lock.skip_if_inherited())
        for val in ("0", "", "yes"):
            with mock.patch.dict(os.environ, {"BENCH_LOCK_HELD": val}):
                self.assertFalse(bench_lock.skip_if_inherited(), val)

    def test_import_runner_does_not_take_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            lockpath = os.path.join(tmp, ".bench.lock")
            env = {**os.environ, "BENCH_LOCK_PATH": lockpath}
            env.pop("BENCH_LOCK_HELD", None)
            r = subprocess.run(
                [sys.executable, "-c", "import runner"], cwd=REPO_ROOT, env=env,
                capture_output=True, text=True, timeout=15)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(os.path.exists(lockpath))

    def test_runner_refuses_when_locked_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            lockpath = os.path.join(tmp, ".bench.lock")
            out = os.path.join(tmp, "out")
            p = self._start_holder(lockpath)
            env = {**os.environ, "BENCH_LOCK_PATH": lockpath}
            env.pop("BENCH_LOCK_HELD", None)
            t0 = time.monotonic()
            r = subprocess.run(
                [sys.executable, os.path.join(REPO_ROOT, "runner.py"),
                 "--target", "pgx1-qwen4-vllm", "--runs", "1", "--out", out],
                cwd=REPO_ROOT, env=env, capture_output=True, text=True, timeout=15)
            elapsed = time.monotonic() - t0
            self.assertNotEqual(r.returncode, 0)
            combined = r.stdout + r.stderr
            self.assertIn("bench lock busy", combined)
            self.assertLess(elapsed, 5)
            self.assertFalse(os.path.exists(out),
                             "runner must not create result dirs when lock is busy")
            self.assertIsNone(p.poll())

    def test_oneshot_refuses_when_locked_without_side_effects(self):
        with tempfile.TemporaryDirectory() as tmp:
            repo = os.path.join(tmp, "repo")
            os.makedirs(repo)
            shutil.copyfile(os.path.join(REPO_ROOT, "bench_lock.py"),
                            os.path.join(repo, "bench_lock.py"))
            shutil.copyfile(os.path.join(REPO_ROOT, "oneshot.py"),
                            os.path.join(repo, "oneshot.py"))
            lockpath = os.path.join(tmp, ".bench.lock")
            fd = bench_lock.acquire(lockpath)
            try:
                env = {**os.environ, "BENCH_LOCK_PATH": lockpath,
                       "IPC_ONESHOT_KEY": "dummy-key"}
                env.pop("BENCH_LOCK_HELD", None)
                r = subprocess.run(
                    [sys.executable, os.path.join(repo, "oneshot.py"),
                     "--label", "locktest", "--endpoint", "http://127.0.0.1:9/v1",
                     "--model", "m", "--slug", "locktest-slug", "--runs", "1"],
                    cwd=repo, env=env, capture_output=True, text=True, timeout=15)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("bench lock busy", r.stderr)
                self.assertFalse(os.path.exists(
                    os.path.join(repo, "results", ".adhoc", "locktest-slug.json")))
                self.assertFalse(os.path.exists(
                    os.path.join(repo, "results", "locktest-slug")))
            finally:
                bench_lock.release(fd)

    def test_run_target_script_rejects_busy_and_parses(self):
        script = os.path.join(REPO_ROOT, "scripts", "run_target.sh")
        chk = subprocess.run(["bash", "-n", script], capture_output=True, text=True)
        self.assertEqual(chk.returncode, 0, chk.stderr)
        with tempfile.TemporaryDirectory() as tmp:
            lockpath = os.path.join(tmp, ".bench.lock")
            fd = bench_lock.acquire(lockpath)
            try:
                target = f"f6-locktest-{os.getpid()}-{uuid.uuid4().hex[:8]}"
                env = {**os.environ, "BENCH_LOCK_PATH": lockpath}
                env.pop("BENCH_LOCK_HELD", None)
                r = subprocess.run(
                    ["bash", script, target], cwd=REPO_ROOT, env=env,
                    capture_output=True, text=True, timeout=15)
                self.assertEqual(r.returncode, 1)
                self.assertIn("bench lock busy", r.stderr)
                tdir = os.path.join(REPO_ROOT, "results", target)
                self.assertFalse(os.path.exists(tdir))
                self.assertFalse(os.path.exists(os.path.join(tdir, ".complete")))
            finally:
                bench_lock.release(fd)


if __name__ == "__main__":
    unittest.main()
