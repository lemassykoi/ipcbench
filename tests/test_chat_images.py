import copy
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import engine
import runner


TARGET = {"base": "http://127.0.0.1:9/v1", "model": "test-model"}


def _image_part():
    return {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}


def _tool_msg_with_image():
    return {"role": "tool", "tool_call_id": "call_1",
            "name": "browser_take_screenshot",
            "content": [{"type": "text", "text": "screenshot taken"}, _image_part()]}


def _msgs_with_image():
    return [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "do it"},
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": "call_1", "type": "function",
                         "function": {"name": "browser_take_screenshot",
                                      "arguments": "{}"}}]},
        _tool_msg_with_image(),
    ]


def _ok(content="ok", **extra):
    r = {"content": content, "reasoning": "", "usage": {}, "timings": {},
         "total": 0.1, "tool_calls": [], "finish_reason": "stop"}
    r.update(extra)
    return r


class _FakeToolbox:
    def __init__(self, tools=None):
        self.tools = tools or []
        self.calls = []
        self.closed = False

    def start(self):
        pass

    def close(self):
        self.closed = True

    def dispatch(self, name, args):
        rec = {"tool": name, "args": args, "result": "ok", "error": None}
        self.calls.append(rec)
        return [{"type": "text", "text": "ok"}], rec


class ChatImageFallbackTest(unittest.TestCase):
    def test_transient_errors_do_not_strip_images(self):
        cases = [
            TimeoutError("timed out"),
            RuntimeError("HTTP 503 from http://x: upstream unavailable"),
            ConnectionResetError("connection reset by peer"),
        ]
        for exc in cases:
            with self.subTest(exc=type(exc).__name__, msg=str(exc)):
                msgs = _msgs_with_image()
                orig = copy.deepcopy(msgs)
                with mock.patch.object(runner, "call_with_retry",
                                       side_effect=exc) as cwr, \
                        redirect_stdout(io.StringIO()) as out:
                    with self.assertRaises(type(exc)):
                        runner.chat(TARGET, "key", msgs, 10)
                self.assertEqual(cwr.call_count, 1)
                self.assertEqual(msgs, orig)
                self.assertTrue(runner._has_image_content(msgs))
                self.assertNotIn("[image]", out.getvalue())

    def test_non_image_400_does_not_strip_images(self):
        for detail in ("invalid tools schema", "invalid JSON body",
                       "max_tokens too large"):
            with self.subTest(detail=detail):
                msgs = _msgs_with_image()
                orig = copy.deepcopy(msgs)
                err = RuntimeError(f"HTTP 400 from http://x: {detail}")
                with mock.patch.object(runner, "call_with_retry",
                                       side_effect=err) as cwr, \
                        redirect_stdout(io.StringIO()) as out:
                    with self.assertRaises(RuntimeError):
                        runner.chat(TARGET, "key", msgs, 10)
                self.assertEqual(cwr.call_count, 1)
                self.assertEqual(msgs, orig)
                self.assertNotIn("[image]", out.getvalue())

    def test_image_rejection_strips_and_retries_once(self):
        cases = [
            'HTTP 400 from http://x: {"error": {"message": "image input is not supported"}}',
            "HTTP 400 from http://x: unknown variant `image_url`, expected `text`",
            "HTTP 422 from http://x: multimodal content part is not supported",
            "vision is not supported",
        ]
        for err in cases:
            with self.subTest(err=err):
                msgs = _msgs_with_image()
                seen = []

                def fake(base, key, model, m, max_tokens, tools=None, extra=None):
                    seen.append(copy.deepcopy(m))
                    if len(seen) == 1:
                        raise RuntimeError(err)
                    return _ok("final")

                with mock.patch.object(runner, "call_with_retry",
                                       side_effect=fake) as cwr, \
                        redirect_stdout(io.StringIO()) as out:
                    res = runner.chat(TARGET, "key", msgs, 10)
                self.assertEqual(cwr.call_count, 2)
                self.assertTrue(runner._has_image_content(seen[0]))
                self.assertFalse(runner._has_image_content(seen[1]))
                self.assertIn("image_url",
                              [p.get("type") for p in seen[0][-1]["content"]])
                self.assertFalse(runner._has_image_content(msgs))
                self.assertEqual(seen[1][-1]["content"],
                                 [{"type": "text", "text": "screenshot taken"}])
                self.assertEqual(res["content"], "final")
                self.assertIs(res["images_stripped"], True)
                log = out.getvalue()
                self.assertIn("[image]", log)
                self.assertIn("retrying without images", log)

    def test_image_rejection_without_images_raises_unchanged(self):
        msgs = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {"role": "tool", "tool_call_id": "c1", "name": "read_file",
             "content": "plain text"},
        ]
        orig = copy.deepcopy(msgs)
        err = RuntimeError("image input is not supported")
        with mock.patch.object(runner, "call_with_retry",
                               side_effect=err) as cwr:
            with self.assertRaises(RuntimeError):
                runner.chat(TARGET, "key", msgs, 10)
        self.assertEqual(cwr.call_count, 1)
        self.assertEqual(msgs, orig)


class StripImagesTest(unittest.TestCase):
    def test_keeps_text_parts_intact(self):
        msgs = [{"role": "tool", "content": [
            {"type": "text", "text": "before"},
            _image_part(),
            {"type": "text", "text": "after"},
        ]}]
        runner.strip_images(msgs)
        self.assertEqual(msgs[0]["content"],
                         [{"type": "text", "text": "before"},
                          {"type": "text", "text": "after"}])

    def test_inserts_text_fallback_when_only_image(self):
        msgs = [{"role": "tool", "content": [_image_part()]}]
        runner.strip_images(msgs)
        self.assertEqual(msgs[0]["content"],
                         [{"type": "text", "text": "(screenshot unavailable)"}])

    def test_non_tool_message_untouched(self):
        msg = {"role": "user", "content": [_image_part()]}
        msgs = [msg]
        runner.strip_images(msgs)
        self.assertEqual(msg["content"], [_image_part()])


class ImagePredicateTest(unittest.TestCase):
    def test_has_image_content(self):
        self.assertFalse(runner._has_image_content([]))
        self.assertFalse(runner._has_image_content(None))
        self.assertFalse(runner._has_image_content(
            [{"role": "tool", "content": [{"type": "text", "text": "x"}]}]))
        self.assertFalse(runner._has_image_content(
            [{"role": "user", "content": "plain string"}]))
        self.assertTrue(runner._has_image_content(_msgs_with_image()))
        self.assertTrue(runner._has_image_content(
            [{"role": "user", "content": [_image_part()]}]))
        self.assertTrue(runner._has_image_content(
            [{"role": "tool", "content": [{"type": "image",
                                            "source": {"data": "x"}}]}]))
        self.assertTrue(runner._has_image_content(
            [{"role": "tool", "content": [{"type": "weird",
                                            "image_url": {"url": "x"}}]}]))

    def test_is_image_rejection_error_true_cases(self):
        cases = [
            RuntimeError('HTTP 400 from http://x: {"error": {"message": "image input is not supported"}}'),
            RuntimeError("HTTP 400 from http://x: unknown variant `image_url`, expected `text`"),
            RuntimeError("HTTP 400 from http://x: invalid content part type"),
            RuntimeError("HTTP 400 from http://x: vision is not supported"),
            RuntimeError("HTTP 422 from http://x: multimodal input rejected"),
            RuntimeError("HTTP 422 from http://x: image too large"),
            RuntimeError("vision is not supported"),
            RuntimeError("image input is not supported"),
            RuntimeError("image_url"),
            RuntimeError("multimodal"),
        ]
        for exc in cases:
            with self.subTest(msg=str(exc)):
                self.assertTrue(runner._is_image_rejection_error(exc))

    def test_is_image_rejection_error_false_cases(self):
        cases = [
            TimeoutError("timed out"),
            TimeoutError("image_url request timed out"),
            ConnectionError("connection refused"),
            ConnectionResetError("image_url connection reset"),
            RuntimeError("HTTP 400 from http://x: invalid tools schema"),
            RuntimeError("HTTP 400 from http://x: max_tokens too large"),
            RuntimeError("HTTP 401 from http://x: image input not allowed"),
            RuntimeError("HTTP 500 from http://x: image backend crashed"),
            RuntimeError("HTTP 503 from http://x: upstream unavailable"),
            RuntimeError("HTTP 422 from http://x: validation failed"),
            RuntimeError("timed out waiting for image"),
            ValueError("boom"),
        ]
        for exc in cases:
            with self.subTest(msg=str(exc)):
                self.assertFalse(runner._is_image_rejection_error(exc))


class CallWithRetryTest(unittest.TestCase):
    def test_non_retryable_4xx_raises_immediately_without_sleep(self):
        for code in (400, 401, 403, 404, 409, 422):
            with self.subTest(code=code):
                fake_call = mock.Mock(
                    side_effect=RuntimeError(f"HTTP {code} from http://x: bad"))
                with mock.patch.object(engine, "call", fake_call), \
                        mock.patch("time.sleep") as sleep:
                    with self.assertRaises(RuntimeError):
                        engine.call_with_retry(TARGET["base"], "key",
                                               TARGET["model"], [], 10)
                self.assertEqual(fake_call.call_count, 1)
                sleep.assert_not_called()

    def test_retryable_5xx_retries_three_times(self):
        for detail in ("HTTP 500 from http://x: oops",
                       "HTTP 503 from http://x: busy",
                       "HTTP 408 from http://x: timeout",
                       "HTTP 429 from http://x: rate limited"):
            with self.subTest(detail=detail):
                fake_call = mock.Mock(side_effect=RuntimeError(detail))
                with mock.patch.object(engine, "call", fake_call), \
                        mock.patch("time.sleep") as sleep:
                    with self.assertRaisesRegex(RuntimeError,
                                                "request failed after 3 attempts"):
                        engine.call_with_retry(TARGET["base"], "key",
                                               TARGET["model"], [], 10)
                self.assertEqual(fake_call.call_count, 3)
                self.assertGreaterEqual(sleep.call_count, 2)

    def test_success_after_retry_returns_retries_count(self):
        fake_call = mock.Mock(side_effect=[
            RuntimeError("HTTP 503 from http://x: busy"), _ok("recovered")])
        with mock.patch.object(engine, "call", fake_call), \
                mock.patch("time.sleep") as sleep:
            res = engine.call_with_retry(TARGET["base"], "key", TARGET["model"],
                                         [], 10)
        self.assertEqual(res["content"], "recovered")
        self.assertEqual(res["retries"], 1)
        self.assertEqual(fake_call.call_count, 2)
        self.assertEqual(sleep.call_count, 1)

    def test_generic_exceptions_still_retried(self):
        for exc in (TimeoutError("timed out"), RuntimeError("boom"),
                    ConnectionResetError("reset")):
            with self.subTest(exc=type(exc).__name__):
                fake_call = mock.Mock(side_effect=exc)
                with mock.patch.object(engine, "call", fake_call), \
                        mock.patch("time.sleep") as sleep:
                    with self.assertRaises(RuntimeError):
                        engine.call_with_retry(TARGET["base"], "key",
                                               TARGET["model"], [], 10)
                self.assertEqual(fake_call.call_count, 3)
                self.assertGreaterEqual(sleep.call_count, 2)

    def test_is_retryable_error_helper(self):
        for code in (400, 401, 403, 404, 409, 422):
            self.assertFalse(engine._is_retryable_error(
                RuntimeError(f"HTTP {code} from http://x: bad")), code)
        for code in (408, 429, 500, 502, 503):
            self.assertTrue(engine._is_retryable_error(
                RuntimeError(f"HTTP {code} from http://x: later")), code)
        self.assertTrue(engine._is_retryable_error(TimeoutError("timed out")))
        self.assertTrue(engine._is_retryable_error(RuntimeError("boom")))
        # exposed from runner as well (call_with_retry lives in engine)
        self.assertIs(runner._is_retryable_error, engine._is_retryable_error)


class ImagesStrippedPropagationTest(unittest.TestCase):
    def test_run_single_sets_flag_true(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, "chat",
                                  return_value=_ok("answer", images_stripped=True)):
            answer, rec, trace, result = runner.run_single(
                {"_name": "fake"}, "key",
                {"id": "t1", "mode": "single", "max_tokens": 16},
                "prompt", tmp, "t1_r1", {})
        self.assertEqual(answer, "answer")
        self.assertIs(rec["images_stripped"], True)
        self.assertIs(trace["images_stripped"], True)
        self.assertIs(result["images_stripped"], True)

    def test_run_single_sets_flag_false_by_default(self):
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, "chat", return_value=_ok("answer")):
            _, rec, trace, _ = runner.run_single(
                {"_name": "fake"}, "key",
                {"id": "t1", "mode": "single", "max_tokens": 16},
                "prompt", tmp, "t1_r1", {})
        self.assertIs(rec["images_stripped"], False)
        self.assertIs(trace["images_stripped"], False)

    def test_run_scenario_sets_flag_true(self):
        fake_tb = _FakeToolbox()
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, "ToolBox", return_value=fake_tb), \
                mock.patch.object(runner, "chat",
                                  return_value=_ok("answer",
                                                   images_stripped=True)), \
                redirect_stdout(io.StringIO()):
            cfg = {"id": "t2", "mode": "scenario", "max_tokens": 16,
                   "dir": tmp, "max_rounds": 1}
            answer, rec, trace, _ = runner.run_scenario(
                {"_name": "fake"}, "key", cfg, "prompt", tmp, "t2_r1", {})
        self.assertEqual(answer, "answer")
        self.assertIs(rec["images_stripped"], True)
        self.assertIs(trace["images_stripped"], True)
        self.assertTrue(fake_tb.closed)

    def test_run_agent_sets_flag_true(self):
        fake_tb = _FakeToolbox()
        fake_checks = SimpleNamespace(
            grade=lambda ctx: {"pass": True, "issues": [], "checks": {}})
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(runner, "open_toolbox", return_value=fake_tb), \
                mock.patch.object(runner, "load_checks", return_value=fake_checks), \
                mock.patch.object(runner, "chat",
                                  return_value=_ok("done",
                                                   images_stripped=True)), \
                redirect_stdout(io.StringIO()):
            cfg = {"id": "t3", "mode": "agent", "max_tokens": 16,
                   "dir": tmp, "max_rounds": 1}
            answer, rec, trace, _ = runner.run_agent(
                {"_name": "fake"}, "key", cfg, "prompt", tmp, "t3_r1", {})
        self.assertEqual(answer, "done")
        self.assertIs(rec["images_stripped"], True)
        self.assertIs(trace["images_stripped"], True)
        self.assertTrue(fake_tb.closed)


if __name__ == "__main__":
    unittest.main()
