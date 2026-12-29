import importlib.util
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import engine


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


RUNNER = _load_module("runner.py", "f19_runner")
REPORT = _load_module("report.py", "f19_report")
VEILLE_CHECKS = _load_module(
    "tasks/online-veille-reglementaire/checks.py", "f19_veille_checks")

EXPECTED_ACTIVE = {
    "pgx1-qwen4-vllm", "pgx1-basalt", "pgx2-qwen4-flare",
    "pgx2-qwen4-flare-frozen", "3090-qwen4-strata", "pgx2-nemochonk-nvfp4",
    "pgx2-nemochonk-64k",
}
EXPECTED_HISTORY = {
    "4070", "3090", "gb10", "pgx1", "pgx-tp2", "pair-tf", "pair-qwen",
    "pair-hy4", "pair-glm53", "3090-v31-yarn524k",
}


class TargetsSplitTest(unittest.TestCase):
    def test_targets_contains_only_active_lanes(self):
        self.assertEqual(set(engine.TARGETS), EXPECTED_ACTIVE)
        self.assertTrue(set(engine.TARGETS).isdisjoint(engine.HISTORY_TARGETS))

    def test_history_mapping_matches_history_targets(self):
        self.assertEqual(set(engine.HISTORY), EXPECTED_HISTORY)
        self.assertEqual(engine.HISTORY_TARGETS, EXPECTED_HISTORY)

    def test_history_targets_are_not_runnable_or_resolvable(self):
        for name in EXPECTED_HISTORY:
            self.assertFalse(engine.is_runnable_target(name), name)
            self.assertIsNone(engine.find_target(name), name)
            self.assertIn(name, engine.HISTORY, name)
        for name in EXPECTED_ACTIVE:
            self.assertTrue(engine.is_runnable_target(name), name)
            spec = engine.find_target(name)
            self.assertIsInstance(spec, dict, name)
            self.assertEqual(spec["model"], engine.TARGETS[name]["model"], name)
            self.assertNotIn("_adhoc", spec)

    def test_all_configured_and_history_labels_present(self):
        for name in set(engine.TARGETS) | set(engine.HISTORY):
            self.assertIn(name, engine.LABEL, name)
            self.assertTrue(str(engine.LABEL[name]).strip(), name)

    def test_active_targets_have_endpoint_model_and_extra(self):
        for name, spec in engine.TARGETS.items():
            self.assertTrue(spec.get("base", "").startswith(("http://", "https://")), name)
            self.assertTrue(spec.get("model"), name)
            self.assertIn("extra", spec, name)


class DeadCodeCleanupTest(unittest.TestCase):
    def test_engine_dead_calibration_symbols_removed(self):
        for symbol in ("CALIB_PATH", "OUTPUT_TOKENS", "FILLER", "filler_unit",
                       "calibrate", "pad_to"):
            self.assertFalse(hasattr(engine, symbol), symbol)

    def test_reempty_support_symbols_kept(self):
        self.assertIn("chat_template_kwargs", engine.NO_THINK)
        self.assertIn("reasoning_effort", engine.NO_THINK)

    def test_runner_does_not_import_no_think(self):
        self.assertFalse(hasattr(RUNNER, "NO_THINK"))

    def test_online_veille_checks_has_no_dead_json_query(self):
        self.assertFalse(hasattr(VEILLE_CHECKS, "json_query"))


class ReportHistoryBaselineTest(unittest.TestCase):
    def test_target_order_is_active_then_history(self):
        self.assertEqual(REPORT.TARGET_ORDER,
                         list(engine.TARGETS) + list(engine.HISTORY))
        self.assertEqual(len(REPORT.TARGET_ORDER),
                         len(engine.TARGETS) + len(engine.HISTORY))

    def test_canonical_targets_include_history_with_grades(self):
        with tempfile.TemporaryDirectory() as tmp:
            for target in ("pgx1-qwen4-vllm", "3090"):
                d = os.path.join(tmp, "results", target)
                os.makedirs(d)
                with open(os.path.join(d, "GRADES.json"), "w") as f:
                    json.dump({"tests": {"task-x": {"verdict": "pass", "runs": []}}}, f)
            with mock.patch.object(REPORT, "HERE", tmp):
                canonical = REPORT.canonical_targets()
            self.assertEqual(canonical, ["pgx1-qwen4-vllm", "3090"])


if __name__ == "__main__":
    unittest.main()
