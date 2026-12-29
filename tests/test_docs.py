import os
import re
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(rel):
    with open(os.path.join(REPO_ROOT, rel), encoding="utf-8") as f:
        return f.read()


class DocsConsistencyTest(unittest.TestCase):
    def test_readme_references_existing_scripts(self):
        readme = _read("README.md")
        refs = set(re.findall(
            r"(?<![\w/.-])(?:\./)?(scripts/[A-Za-z0-9._-]+)", readme))
        self.assertIn("scripts/run_target.sh", refs)
        self.assertIn("scripts/run_tests.sh", refs)
        for ref in sorted(refs):
            self.assertTrue(
                os.path.exists(os.path.join(REPO_ROOT, ref)),
                f"README references missing script {ref}")

    def test_readme_has_no_stale_swap_or_comparison_claims(self):
        readme = _read("README.md")
        self.assertNotIn("swap_dashboard_8046.sh", readme)
        self.assertNotIn("Hy4↔3090", readme)
        self.assertNotRegex(readme, r"Hy4\s*(?:↔|<->|->)\s*3090")

    def test_readme_mentions_tests_and_state(self):
        readme = _read("README.md")
        self.assertIn("run_tests.sh", readme)
        self.assertIn("STATE.md", readme)

    def test_readme_examples_do_not_run_historical_targets(self):
        readme = _read("README.md")
        self.assertNotRegex(readme, r"run_target\.sh\s+(?:pair-hy4|3090)\b")

    def test_readme_documents_api_and_lock(self):
        readme = _read("README.md")
        for token in ("8047", "Bearer", "/api/run", "/api/oneshot",
                      "/api/abort", "bench_lock.py", ".complete", ".failed"):
            self.assertIn(token, readme)

    def test_config_has_no_dead_calibration_references(self):
        cfg = _read("config.md").lower()
        self.assertNotIn("calib.json", cfg)
        self.assertNotIn("calibrate", cfg)
        self.assertNotIn("calibration", cfg)

    def test_config_documents_current_metrics_and_verdicts(self):
        cfg = _read("config.md")
        for token in ("decode_tps", "output_tps", "checks_digest", "partial",
                      "reempty"):
            self.assertIn(token, cfg)

    def test_task_texts_have_no_known_typos(self):
        patterns = [
            (r"\btu finds\b", "Tu finds"),
            (r"\btu disposers\b", "Tu disposers"),
            (r"\btu disposons\b", "Tu disposons"),
            (r"source publique cite pour", "source publique cite pour"),
            (r"\ble tva\b", "le TVA"),
        ]
        files = []
        for name in sorted(os.listdir(os.path.join(REPO_ROOT, "tasks"))):
            td = os.path.join(REPO_ROOT, "tasks", name)
            if not os.path.isdir(td):
                continue
            for fname in ("prompt.txt", "reference.md", "turns.json"):
                p = os.path.join(td, fname)
                if os.path.isfile(p):
                    files.append(os.path.relpath(p, REPO_ROOT))
        self.assertTrue(files)
        for rel in files:
            text = _read(rel)
            low = text.lower()
            for pattern, label in patterns:
                self.assertIsNone(
                    re.search(pattern, low),
                    f"known typo {label!r} still present in {rel}")
            self.assertNotIn("\ufffd", text, f"replacement char in {rel}")


if __name__ == "__main__":
    unittest.main()
