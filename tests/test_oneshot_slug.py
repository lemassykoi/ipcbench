import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import oneshot


class _FakeRun:
    """Stand-in for subprocess.run: records the chain steps with rc=0."""

    def __init__(self):
        self.calls = []

    def __call__(self, cmd, *args, **kwargs):
        step = None
        for tok in cmd:
            base = os.path.basename(str(tok))
            if base in ("runner.py", "reempty.py", "grade.py", "report.py"):
                step = base[:-3]
                break
        self.calls.append(step)
        return subprocess.CompletedProcess(cmd, 0)


class ValidateSlugTest(unittest.TestCase):
    def test_accepts_safe_slugs(self):
        for slug in (
            "my-model-1229-0000",
            "qwen4.1_test-2",
            "A1",
            "a",
            "0",
            "a" * oneshot.SLUG_MAX_LEN,
            "a.b-c_d09",
            "oneshot-0101-0000",
        ):
            with self.subTest(slug=slug):
                self.assertTrue(oneshot.validate_slug(slug))

    def test_rejects_unsafe_slugs(self):
        for slug in (
            "..",
            ".",
            "...",
            "../x",
            "../../evil",
            "a/b",
            "/abs",
            "a\\b",
            ".hidden",
            "-flag",
            "_under",
            "a..b",
            "",
            "   ",
            "a b",
            "\t",
            "a\tb",
            "abc\n",
            "a\nb",
            "\n",
            "\r\n",
            "a\rb",
            "a\x00b",
            "\x01",
            "\x7f",
            "café",
            "a" * (oneshot.SLUG_MAX_LEN + 1),
            "a" * 200,
        ):
            with self.subTest(slug=slug):
                self.assertFalse(oneshot.validate_slug(slug))

    def test_rejects_non_strings(self):
        for slug in (None, 123, 1.5, b"abc", ["abc"], {"a": 1}, True):
            with self.subTest(slug=slug):
                self.assertFalse(oneshot.validate_slug(slug))

    def test_generated_slugs_validate(self):
        labels = (
            "",
            "my model",
            "Qwen4.1 / Test #2",
            "  spaced   out  ",
            "!!!",
            "a" * 200,
            "f7 marker test",
            "model_with_underscores",
        )
        for label in labels:
            with self.subTest(label=label):
                slug = oneshot.make_slug(label)
                self.assertLessEqual(len(slug), 128)
                self.assertTrue(oneshot.validate_slug(slug), slug)
                self.assertRegex(slug, r"^[a-z0-9][a-z0-9-]*-\d{4}-\d{4}$")


class _OneshotMainTestBase(unittest.TestCase):
    def _argv(self, *extra, label="f21 slug test"):
        return [
            "oneshot.py",
            "--label", label,
            "--endpoint", "http://127.0.0.1:9/v1",
            "--model", "dummy-model",
            "--runs", "1",
            *extra,
        ]

    def _invoke(self, argv, base):
        fake = _FakeRun()
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(oneshot, "HERE", base), \
             mock.patch.object(oneshot.sys, "argv", argv), \
             mock.patch.object(oneshot.subprocess, "run", side_effect=fake), \
             mock.patch.object(oneshot.bench_lock, "skip_if_inherited",
                               return_value=True), \
             mock.patch.object(oneshot.bench_lock, "acquire") as acquire, \
             mock.patch.dict(os.environ, {"IPC_ONESHOT_KEY": "dummy-key"}), \
             contextlib.redirect_stderr(stderr), \
             contextlib.redirect_stdout(stdout):
            try:
                rc = oneshot.main()
                exc = None
            except SystemExit as e:
                exc = e
                rc = e.code
        return rc, exc, stderr.getvalue(), stdout.getvalue(), fake, acquire


class OneshotSlugMainTest(_OneshotMainTestBase):
    def test_main_rejects_invalid_slugs_without_side_effects(self):
        bad_slugs = (
            "../evil",
            "../../evil",
            ".",
            "..",
            ".hidden",
            "-flag",
            "_under",
            "a/b",
            "/abs",
            "a\\b",
            "a..b",
            "",
            "a b",
            "bad\nslug",
            "a" * 129,
        )
        for slug in bad_slugs:
            with self.subTest(slug=slug):
                with tempfile.TemporaryDirectory() as tmp:
                    base = os.path.join(tmp, "work")
                    os.makedirs(base)
                    rc, exc, err, out, fake, acquire = self._invoke(
                        self._argv(f"--slug={slug}"), base)
                    self.assertIsInstance(exc, SystemExit)
                    self.assertNotEqual(rc, 0)
                    self.assertIn("slug", (str(exc) + err).lower())
                    self.assertEqual(fake.calls, [])
                    acquire.assert_not_called()
                    self.assertEqual(os.listdir(base), [])
                    self.assertEqual(os.listdir(tmp), ["work"])

    def test_valid_slug_proceeds_and_writes_only_under_results(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(base)
            slug = "valid-model-1229-0000"
            rc, exc, err, out, fake, acquire = self._invoke(
                self._argv("--slug", slug), base)
            self.assertIsNone(exc)
            self.assertEqual(rc, 0)
            self.assertEqual(fake.calls, ["runner", "reempty", "grade", "report"])
            self.assertIn(f"{slug} ONESHOT_DONE", out)
            self.assertEqual(os.listdir(tmp), ["work"])
            results = os.path.join(base, "results")
            self.assertEqual(sorted(os.listdir(results)), [".adhoc", slug])
            spec = os.path.join(results, ".adhoc", slug + ".json")
            self.assertTrue(os.path.isfile(spec))
            d = os.path.join(results, slug)
            self.assertTrue(os.path.isdir(d))
            self.assertTrue(os.path.isfile(os.path.join(d, ".complete")))
            self.assertTrue(os.path.isfile(os.path.join(d, "oneshot.json")))
            for sub in ("transcripts", "traces", "workspaces"):
                self.assertTrue(os.path.isdir(os.path.join(d, sub)))

    def test_omitted_slug_uses_make_slug_and_validates(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(base)
            rc, exc, err, out, fake, acquire = self._invoke(
                self._argv(label="My Model 4.1!"), base)
            self.assertIsNone(exc)
            self.assertEqual(rc, 0)
            results = os.path.join(base, "results")
            entries = sorted(os.listdir(results))
            self.assertEqual(len(entries), 2)
            slug = next(x for x in entries if x != ".adhoc")
            self.assertTrue(slug.startswith("my-model-4-1-"), slug)
            self.assertTrue(oneshot.validate_slug(slug), slug)
            self.assertTrue(os.path.isdir(os.path.join(results, slug)))


class SafeResultPathsTest(_OneshotMainTestBase):
    def test_guard_rejects_traversal_even_if_validation_bypassed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(base)
            with mock.patch.object(oneshot, "validate_slug", return_value=True):
                for slug in ("../evil", "../../evil", ".", ".."):
                    with self.subTest(slug=slug):
                        with self.assertRaises(ValueError):
                            oneshot._safe_result_paths(base, slug)

    def test_main_guard_blocks_traversal_if_validation_bypassed(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(base)
            with mock.patch.object(oneshot, "validate_slug", return_value=True):
                rc, exc, err, out, fake, acquire = self._invoke(
                    self._argv("--slug=../evil"), base)
            self.assertIsInstance(exc, SystemExit)
            self.assertNotEqual(rc, 0)
            self.assertIn("escape", str(exc))
            self.assertEqual(fake.calls, [])
            acquire.assert_not_called()
            self.assertEqual(os.listdir(base), [])
            self.assertEqual(os.listdir(tmp), ["work"])

    def test_symlink_result_dir_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(os.path.join(base, "results"))
            outside = os.path.join(tmp, "outside")
            os.makedirs(outside)
            os.symlink(outside, os.path.join(base, "results", "linked-slug"))
            with self.assertRaises(ValueError):
                oneshot._safe_result_paths(base, "linked-slug")

    def test_symlink_adhoc_dir_escape_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(os.path.join(base, "results"))
            outside = os.path.join(tmp, "outside")
            os.makedirs(outside)
            os.symlink(outside, os.path.join(base, "results", ".adhoc"))
            with self.assertRaises(ValueError):
                oneshot._safe_result_paths(base, "good-slug")

    def test_valid_paths_are_under_results_and_roundtrip_name(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = os.path.join(tmp, "work")
            os.makedirs(base)
            adir, spec, d = oneshot._safe_result_paths(base, "qwen4.1_test-2")
            self.assertEqual(adir, os.path.join(base, "results", ".adhoc"))
            self.assertEqual(spec, os.path.join(adir, "qwen4.1_test-2.json"))
            self.assertEqual(d, os.path.join(base, "results", "qwen4.1_test-2"))


if __name__ == "__main__":
    unittest.main()
