import email.message
import io
import json
import os
import sys
import unittest
import urllib.error
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import engine


BASE = "http://127.0.0.1:9/v1"
MESSAGES = [{"role": "user", "content": "hi"}]


class _FakeResponse:
    def __init__(self, body=b"", lines=None, headers=None):
        if isinstance(body, str):
            body = body.encode()
        if lines is None:
            lines = body.splitlines(keepends=True)
        self._body = body
        self._lines = list(lines)
        self.headers = headers or {}
        self.closed = False

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.closed = True
        return False

    def __iter__(self):
        return iter(self._lines)

    def read(self):
        return self._body


class _Clock:
    def __init__(self, start=100.0, step=0.05):
        self.now = start
        self.step = step

    def __call__(self):
        self.now += self.step
        return self.now


def _sse_lines(chunks):
    lines = []
    for ch in chunks:
        payload = ch if isinstance(ch, str) else json.dumps(ch)
        lines.append(("data: " + payload + "\n").encode())
    return lines


def _sse_response(chunks):
    return _FakeResponse(lines=_sse_lines(chunks),
                         headers={"Content-Type": "text/event-stream"})


def _http_400(detail):
    body = detail.encode() if isinstance(detail, str) else detail
    return urllib.error.HTTPError(
        BASE + "/chat/completions", 400, "Bad Request",
        email.message.Message(), io.BytesIO(body))


def _body(req):
    return json.loads(req.data.decode("utf-8"))


class EngineCallSseTest(unittest.TestCase):
    def test_streaming_sse_parses_content_reasoning_tools_usage_and_ttft(self):
        chunks = [
            {"choices": [{"delta": {"reasoning_content": "think "}}]},
            {"choices": [{"delta": {"content": "Hel"}}]},
            {"choices": [{"delta": {
                "content": "lo",
                "tool_calls": [{
                    "index": 0, "id": "call_1", "type": "function",
                    "function": {"name": "get_", "arguments": '{"a":'}}],
            }}]},
            {"choices": [{"delta": {
                "tool_calls": [
                    {"index": 0, "function": {"name": "weather",
                                              "arguments": "1}"}},
                    {"index": 1, "id": "call_2", "type": "function",
                     "function": {"name": "ping", "arguments": "{}"}},
                ],
            }, "finish_reason": "tool_calls"}]},
            {"choices": [], "usage": {"prompt_tokens": 10,
                                      "completion_tokens": 4}},
            "[DONE]",
        ]
        resp = _sse_response(chunks)
        with mock.patch.object(engine.urllib.request, "urlopen",
                               return_value=resp) as urlopen, \
                mock.patch("engine.time.time", side_effect=_Clock()):
            res = engine.call(BASE, "key", "test-model", MESSAGES, 32)
        self.assertEqual(urlopen.call_count, 1)
        self.assertTrue(resp.closed)
        self.assertEqual(res["content"], "Hello")
        self.assertEqual(res["reasoning"], "think ")
        self.assertEqual(res["usage"], {"prompt_tokens": 10,
                                        "completion_tokens": 4})
        self.assertEqual(res["timings"], {})
        self.assertEqual(res["finish_reason"], "tool_calls")
        self.assertEqual(res["tool_calls"], [
            {"id": "call_1", "type": "function",
             "function": {"name": "get_weather", "arguments": '{"a":1}'}},
            {"id": "call_2", "type": "function",
             "function": {"name": "ping", "arguments": "{}"}},
        ])
        self.assertIsNotNone(res["ttft"])
        self.assertGreater(res["ttft"], 0)
        self.assertGreater(res["total"], res["ttft"])


class EngineCallNonStreamTest(unittest.TestCase):
    def test_json_response_normalized(self):
        payload = {
            "choices": [{
                "message": {
                    "role": "assistant",
                    "content": "Hello",
                    "reasoning_content": "deep thought",
                    "tool_calls": [
                        {"id": "call_1", "type": "function",
                         "function": {"name": "do_x",
                                      "arguments": {"a": 1}}},
                        {"id": "call_2",
                         "function": {"name": "do_y",
                                      "arguments": '{"b":2}'}},
                    ],
                },
                "finish_reason": "tool_calls",
            }],
            "usage": {"prompt_tokens": 5, "completion_tokens": 7},
            "timings": {"prompt_ms": 12.5},
        }
        resp = _FakeResponse(
            body=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json; charset=utf-8"})
        with mock.patch.object(engine.urllib.request, "urlopen",
                               return_value=resp), \
                mock.patch("engine.time.time", side_effect=_Clock()):
            res = engine.call(BASE, "key", "test-model", MESSAGES, 32)
        self.assertEqual(res["content"], "Hello")
        self.assertEqual(res["reasoning"], "deep thought")
        self.assertEqual(res["usage"], {"prompt_tokens": 5,
                                        "completion_tokens": 7})
        self.assertEqual(res["timings"], {"prompt_ms": 12.5})
        self.assertEqual(res["finish_reason"], "tool_calls")
        self.assertIsNone(res["ttft"])
        self.assertGreater(res["total"], 0)
        self.assertEqual(len(res["tool_calls"]), 2)
        first, second = res["tool_calls"]
        self.assertEqual(first["id"], "call_1")
        self.assertEqual(first["type"], "function")
        self.assertEqual(first["function"]["name"], "do_x")
        self.assertEqual(json.loads(first["function"]["arguments"]), {"a": 1})
        self.assertEqual(second["id"], "call_2")
        self.assertEqual(second["type"], "function")
        self.assertEqual(second["function"]["name"], "do_y")
        self.assertEqual(second["function"]["arguments"], '{"b":2}')

    def test_json_sniffed_without_content_type_and_content_parts(self):
        payload = {
            "choices": [{
                "message": {
                    "content": [
                        {"type": "text", "text": "Hello "},
                        {"type": "image_url", "image_url": {"url": "x"}},
                        {"type": "text", "text": "world"},
                    ],
                    "reasoning": [
                        {"type": "text", "text": "be"},
                        {"type": "text", "text": "cause"},
                    ],
                },
                "finish_reason": "stop",
            }],
            "usage": {"prompt_tokens": 1, "completion_tokens": 2},
        }
        resp = _FakeResponse(body=json.dumps(payload).encode(), headers={})
        with mock.patch.object(engine.urllib.request, "urlopen",
                               return_value=resp), \
                mock.patch("engine.time.time", side_effect=_Clock()):
            res = engine.call(BASE, "key", "test-model", MESSAGES, 8)
        self.assertEqual(res["content"], "Hello world")
        self.assertEqual(res["reasoning"], "because")
        self.assertEqual(res["finish_reason"], "stop")
        self.assertEqual(res["usage"], {"prompt_tokens": 1,
                                        "completion_tokens": 2})
        self.assertIsNone(res["ttft"])
        self.assertGreater(res["total"], 0)

    def test_plain_text_html_empty_and_bad_json_raise(self):
        cases = [
            ("plain text", _FakeResponse(
                body=b"Service unavailable",
                headers={"Content-Type": "text/plain"})),
            ("html", _FakeResponse(
                body=b"<html><body>oops</body></html>",
                headers={"Content-Type": "text/html"})),
            ("empty text", _FakeResponse(
                body=b"", headers={"Content-Type": "text/plain"})),
            ("empty json", _FakeResponse(
                body=b"", headers={"Content-Type": "application/json"})),
            ("bad json shape", _FakeResponse(
                body=b'{"error": "oops"}',
                headers={"Content-Type": "application/json"})),
        ]
        for label, resp in cases:
            with self.subTest(label=label):
                with mock.patch.object(engine.urllib.request, "urlopen",
                                       return_value=resp):
                    with self.assertRaises(RuntimeError) as cm:
                        engine.call(BASE, "key", "test-model", MESSAGES, 8)
                msg = str(cm.exception)
                self.assertIn("invalid non-stream response from " + BASE, msg)
                if label == "html":
                    self.assertIn("<html>", msg)
                if label in ("plain text", "empty text", "empty json"):
                    self.assertTrue("<empty>" in msg or "Service" in msg)


class EngineCallRequestBodyTest(unittest.TestCase):
    def test_defaults_exclude_nonstandard_params(self):
        resp = _sse_response([
            {"choices": [{"delta": {"content": "ok"},
                          "finish_reason": "stop"}]},
            "[DONE]",
        ])
        with mock.patch.object(engine.urllib.request, "urlopen",
                               return_value=resp) as urlopen:
            res = engine.call(BASE, "secret-key", "test-model", MESSAGES, 16)
        self.assertEqual(res["content"], "ok")
        req = urlopen.call_args[0][0]
        self.assertTrue(req.full_url.endswith("/chat/completions"))
        self.assertEqual(req.get_header("Authorization"), "Bearer secret-key")
        body = _body(req)
        self.assertNotIn("top_k", body)
        self.assertNotIn("min_p", body)
        self.assertNotIn("repetition_penalty", body)
        self.assertEqual(body["model"], "test-model")
        self.assertEqual(body["messages"], MESSAGES)
        self.assertEqual(body["temperature"], 0.0)
        self.assertEqual(body["seed"], 42)
        self.assertEqual(body["max_tokens"], 16)
        self.assertIs(body["stream"], True)
        self.assertEqual(body["stream_options"], {"include_usage": True})
        self.assertNotIn("tools", body)
        self.assertNotIn("tool_choice", body)

    def test_extra_merges_last_and_can_add_top_k_and_tools(self):
        tools = [{"type": "function",
                  "function": {"name": "f", "parameters": {}}}]
        extra = {
            "top_k": 40,
            "reasoning_effort": "xhigh",
            "chat_template_kwargs": {"reasoning_effort": "xhigh"},
            "temperature": 0.25,
            "stream_options": {"include_usage": False},
        }
        resp = _sse_response([
            {"choices": [{"delta": {"content": "ok"},
                          "finish_reason": "stop"}]},
            "[DONE]",
        ])
        with mock.patch.object(engine.urllib.request, "urlopen",
                               return_value=resp) as urlopen:
            engine.call(BASE, "key", "test-model", MESSAGES, 16,
                        tools=tools, extra=extra)
        body = _body(urlopen.call_args[0][0])
        self.assertEqual(body["top_k"], 40)
        self.assertEqual(body["reasoning_effort"], "xhigh")
        self.assertEqual(body["chat_template_kwargs"],
                         {"reasoning_effort": "xhigh"})
        self.assertEqual(body["temperature"], 0.25)
        self.assertEqual(body["stream_options"], {"include_usage": False})
        self.assertNotIn("min_p", body)
        self.assertNotIn("repetition_penalty", body)
        self.assertEqual(body["tools"], tools)
        self.assertEqual(body["tool_choice"], "auto")
        self.assertEqual(body["seed"], 42)
        self.assertIs(body["stream"], True)


class EngineCall400FallbackTest(unittest.TestCase):
    def _run_fallback(self, detail, expect_seed_removed=False,
                      expect_stream_options_removed=True):
        resp = _sse_response([
            {"choices": [{"delta": {"content": "recovered"},
                          "finish_reason": "stop"}]},
            "[DONE]",
        ])
        bodies = []

        def fake_urlopen(req, timeout=None):
            bodies.append(_body(req))
            if len(bodies) == 1:
                raise _http_400(detail)
            return resp

        with mock.patch.object(engine.urllib.request, "urlopen",
                               side_effect=fake_urlopen), \
                mock.patch("engine.time.time", side_effect=_Clock()):
            res = engine.call(BASE, "key", "test-model", MESSAGES, 16)
        self.assertEqual(len(bodies), 2)
        self.assertIn("stream_options", bodies[0])
        self.assertIn("seed", bodies[0])
        if expect_stream_options_removed:
            self.assertNotIn("stream_options", bodies[1])
        else:
            self.assertIn("stream_options", bodies[1])
        if expect_seed_removed:
            self.assertNotIn("seed", bodies[1])
        else:
            self.assertIn("seed", bodies[1])
        self.assertIs(bodies[1]["stream"], True)
        self.assertEqual(bodies[1]["model"], "test-model")
        self.assertEqual(bodies[1]["temperature"], 0.0)
        self.assertEqual(bodies[1]["max_tokens"], 16)
        self.assertEqual(res["content"], "recovered")
        self.assertIsNotNone(res["ttft"])

    def test_stream_options_and_include_usage_rejections_fall_back(self):
        details = [
            '{"error":{"message":"Unsupported parameter: stream_options"}}',
            '{"error": {"message": "include_usage is not supported"}}',
            '{"error": "unknown field: stream_options"}',
            '{"detail": "Unrecognized request argument: stream_options"}',
            '{"error": {"message": "Unknown parameter: stream_options"}}',
        ]
        for detail in details:
            with self.subTest(detail=detail):
                self._run_fallback(detail)

    def test_seed_unsupported_falls_back_without_seed(self):
        self._run_fallback(
            '{"error":{"message":"seed is not supported"}}',
            expect_seed_removed=True, expect_stream_options_removed=False)
        self._run_fallback(
            '{"error":{"message":"seed and stream_options are unsupported"}}',
            expect_seed_removed=True, expect_stream_options_removed=True)

    def test_non_parameter_400_not_retried(self):
        details = [
            "invalid tools schema",
            "max_tokens too large",
            "invalid JSON body",
            "temperature out of range",
        ]
        for detail in details:
            with self.subTest(detail=detail):
                err = _http_400(detail)
                with mock.patch.object(engine.urllib.request, "urlopen",
                                       side_effect=[err]) as urlopen:
                    with self.assertRaises(RuntimeError) as cm:
                        engine.call(BASE, "key", "test-model", MESSAGES, 16)
                self.assertEqual(urlopen.call_count, 1)
                msg = str(cm.exception)
                self.assertIn("HTTP 400 from " + BASE, msg)
                self.assertIn(detail, msg)

    def test_call_with_retry_non_parameter_400_no_sleep_no_retry(self):
        err = _http_400("max_tokens too large")
        with mock.patch.object(engine.urllib.request, "urlopen",
                               side_effect=[err]) as urlopen, \
                mock.patch("engine.time.sleep") as sleep:
            with self.assertRaises(RuntimeError):
                engine.call_with_retry(BASE, "key", "test-model",
                                       MESSAGES, 16)
        self.assertEqual(urlopen.call_count, 1)
        sleep.assert_not_called()

    def test_fallback_failure_raises_http_detail_once(self):
        errs = [_http_400('{"error":"Unsupported parameter: stream_options"}'),
                _http_400("model not found")]
        with mock.patch.object(engine.urllib.request, "urlopen",
                               side_effect=errs) as urlopen, \
                mock.patch("engine.time.sleep") as sleep:
            with self.assertRaises(RuntimeError) as cm:
                engine.call_with_retry(BASE, "key", "test-model",
                                       MESSAGES, 16)
        self.assertEqual(urlopen.call_count, 2)
        sleep.assert_not_called()
        msg = str(cm.exception)
        self.assertIn("HTTP 400 from " + BASE, msg)
        self.assertIn("model not found", msg)


if __name__ == "__main__":
    unittest.main()
