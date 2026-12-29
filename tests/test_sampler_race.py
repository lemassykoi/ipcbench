import json
import os
import sys
import tempfile
import threading
import unittest
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import engine
import runner


class SamplerRaceTest(unittest.TestCase):
    def test_concurrent_record_and_snapshot(self):
        smp = engine.Sampler(None)
        n_threads, per_thread = 4, 500
        total = n_threads * per_thread
        errors = []
        done = threading.Event()

        def producer(tid):
            try:
                for i in range(per_thread):
                    smp._record({"t": float(i), "tid": tid, "i": i})
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        def consumer():
            last_len = 0
            try:
                while not done.is_set():
                    snap = smp.snapshot()
                    self.assertIsInstance(snap, list)
                    json.dumps(snap)
                    self.assertGreaterEqual(len(snap), last_len)
                    last_len = len(snap)
                snap = smp.snapshot()
                json.dumps(snap)
                self.assertGreaterEqual(len(snap), last_len)
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        consumer_thread = threading.Thread(target=consumer)
        producer_threads = [threading.Thread(target=producer, args=(i,))
                            for i in range(n_threads)]
        consumer_thread.start()
        for t in producer_threads:
            t.start()
        for t in producer_threads:
            t.join(timeout=10)
            self.assertFalse(t.is_alive())
        done.set()
        consumer_thread.join(timeout=10)
        self.assertFalse(consumer_thread.is_alive())

        self.assertEqual(errors, [])
        final = smp.snapshot()
        self.assertEqual(len(final), total)
        self.assertEqual(len(smp.samples), total)
        self.assertEqual(sorted(s["i"] for s in final),
                         sorted(list(range(per_thread)) * n_threads))

    def test_snapshot_is_independent_shallow_copy(self):
        smp = engine.Sampler(None)
        smp._record({"t": 1.0})
        snap = smp.snapshot()
        self.assertIsNot(snap, smp.samples)
        self.assertEqual(snap, [{"t": 1.0}])
        snap.append({"t": 2.0})
        self.assertEqual(smp.snapshot(), [{"t": 1.0}])
        self.assertEqual(len(smp.samples), 1)

    def test_run_records_through_lock(self):
        smp = engine.Sampler("example.invalid")
        out = SimpleNamespace(stdout="42, 1024\n2048 4096\n")
        with mock.patch.object(engine.subprocess, "run", return_value=out):
            with mock.patch.object(smp.stop_flag, "wait",
                                   side_effect=lambda *_: smp.stop_flag.set()):
                smp.run()
        snap = smp.snapshot()
        self.assertEqual(len(snap), 1)
        self.assertEqual(snap[0]["gpu_util"], 42)
        self.assertEqual(snap[0]["vram_mib"], 1024)
        self.assertEqual(snap[0]["ram_used_mib"], 2048)
        self.assertEqual(snap[0]["ram_avail_mib"], 4096)

    def test_dump_resources_uses_snapshot_and_valid_json(self):
        class FakeSmp:
            def __init__(self, samples):
                self._samples = samples
                self.calls = 0

            def snapshot(self):
                self.calls += 1
                return list(self._samples)

            @property
            def samples(self):
                raise AssertionError("dump_resources must use snapshot(), not samples")

        samples = [{"t": 1.0, "gpu_util": 10}, {"t": 6.0, "gpu_util": 90}]
        fake = FakeSmp(samples)
        with tempfile.TemporaryDirectory() as tmp:
            outdir = os.path.join(tmp, "nested", "target")
            runner.dump_resources(outdir, fake)
            self.assertEqual(fake.calls, 1)
            path = os.path.join(outdir, "resources.json")
            with open(path) as f:
                self.assertEqual(json.load(f), samples)
            self.assertEqual(os.listdir(outdir), ["resources.json"])

    def test_dump_resources_none_sampler_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            runner.dump_resources(tmp, None)
            self.assertEqual(os.listdir(tmp), [])

    def test_concurrent_dump_resources_never_corrupts_json(self):
        smp = engine.Sampler(None)
        total = 1000
        errors = []

        def producer():
            try:
                for i in range(total):
                    smp._record({"t": float(i), "i": i})
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)

        with tempfile.TemporaryDirectory() as tmp:
            p = threading.Thread(target=producer)
            p.start()
            seen = 0
            try:
                for _ in range(100):
                    runner.dump_resources(tmp, smp)
                    path = os.path.join(tmp, "resources.json")
                    with open(path) as f:
                        data = json.load(f)
                    self.assertIsInstance(data, list)
                    self.assertGreaterEqual(len(data), seen)
                    seen = len(data)
            except BaseException as exc:  # pragma: no cover - failure path
                errors.append(exc)
            p.join(timeout=10)
            self.assertFalse(p.is_alive())
            runner.dump_resources(tmp, smp)
            with open(os.path.join(tmp, "resources.json")) as f:
                final = json.load(f)
            self.assertEqual(len(final), total)
            self.assertEqual(os.listdir(tmp), ["resources.json"])

        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
