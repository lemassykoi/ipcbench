#!/usr/bin/env python3
"""Engine layer for ipcbench: target definitions (active + historical),
streaming chat calls, resource sampling."""
import json
import os
import re
import subprocess
import threading
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
REQ_TIMEOUT = 5400
RETRIES = 2

TARGETS = {
    # --- active fleet lanes behind ipc-llm-proxy (2026-12-07/08).
    # Client key = bench identity (~/.config/opencode/keys/bench). /v1/models is an
    # open passthrough (200 keyless is correct); auth-test on /v1/chat/completions.
    "pgx1-qwen4-vllm": dict(base="http://10.0.0.126:11474/v1", key_host=None,
                       key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                       model="qwen4-35b-a3b-nvfp4",
                       extra={"chat_template_kwargs": {"reasoning_effort": "xhigh"}},
                       sample_host="10.0.0.126"),
    "pgx1-basalt": dict(base="http://10.0.0.126:11474/v1", key_host=None,
                   key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                   model="qwen4-35b-a3b-nvfp4",
                   extra={"reasoning_effort": "xhigh"},  # top-level - Basalt accepts (probed 2026-12-15); NOT ctk
                   sample_host="10.0.0.126"),  # Basalt v0.10.0 NVFP4 behind proxy :11474 (bench identity key)
    "pgx2-qwen4-flare": dict(base="http://10.0.0.193:11474/v1", key_host=None,
                       key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                       model="Qwen4-35B-A3B",
                       extra={"reasoning_effort": "xhigh"},  # top-level — flare accepts (not vLLM ctk)
                       sample_host="10.0.0.193"),
    "pgx2-qwen4-flare-frozen": dict(base="http://10.0.0.193:11474/v1", key_host=None,
                       key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                       model="Qwen4-35B-A3B",
                       extra={"reasoning_effort": "xhigh"},  # top-level — flare accepts (not vLLM ctk)
                       sample_host="10.0.0.193"),  # frozen-runtime gate (flare-frozen = v0.7.2 + #736)
    "3090-qwen4-strata": dict(base="http://10.0.0.51:8014/v1", key_host=None,
                       key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                       model="qwen4-35b-a3b-ud-q6_k_xl",
                       extra={"reasoning_effort": "xhigh"},
                       sample_host="10.0.0.51"),
    # --- NemoChonk Nano trial (2026-12-18): Mistral 5 Nano 95B-A7B. Engine since
    # 2026-12-18: Basalt v0.9.0 MXFP4 official pack, loopback :11500 behind the PGX2
    # proxy :11474 (lane-ops port rule; bench identity key enforced at the proxy).
    # Model id LENIENT (any id -> 200 + canonical echo "nemochonk"). reasoning_effort
    # top-level: native low/high/max + aliases none->low, medium->high, xhigh->max.
    # (Fork era: vLLM-fork NVFP4 container on LAN :11500 - parked, restart=no, warm.)
    "pgx2-nemochonk-nvfp4": dict(base="http://10.0.0.193:11474/v1", key_host=None,
                   key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                   model="nemochonk",
                   extra={"reasoning_effort": "max"},  # top-level - Basalt native effort (aliases ok)
                   sample_host="10.0.0.193"),
    # Same lane as pgx2-nemochonk-nvfp4; separate column for a realistic 64K output budget
    # (operator opencode clients). Task-default 8192 starves verbose reasoning at effort=max:
    # probes 2026-12-18 showed pfsense-rule-triage completes correctly at 65536 (finish=stop,
    # ~15K reasoning tok, all elements) but hits the cap with 0 content at 8192.
    # max_tokens=65536 is carried by this target spec and applied by runner.py to every task
    # (an explicit BENCH_MAX_TOKENS env override still takes precedence).
    "pgx2-nemochonk-64k": dict(base="http://10.0.0.193:11474/v1", key_host=None,
                   key_path=os.path.expanduser("~/.config/opencode/keys/bench"),
                   model="nemochonk",
                   extra={"reasoning_effort": "max"},  # top-level - Basalt native effort (aliases ok)
                   sample_host="10.0.0.193", max_tokens=65536),
}

# Retired historical target configs kept only for the results history. They
# must never be triggerable via /api/run or runner.py (see HISTORY_TARGETS).
HISTORY = {
    "4070": dict(base="http://10.0.0.49:8013/v1", key_host="10.0.0.49",
                 key_path="~/.config/strata/api-key-local", model="qwen3.8-flash-next-iq2_xs"),
    "3090": dict(base="http://10.0.0.51:8013/v1", key_host="10.0.0.51",
                 key_path="~/.config/strata/api-key", model="qwen3.8-flash-next-unsloth-ud-iq4_xs",
                 extra={"reasoning_effort": "high"}),
    "gb10": dict(base="http://10.0.0.126:30001/v1", key_host=None,
                 key_path=os.path.expanduser("~/.config/qwen38/api-key"), model="qwen3.8-flash-next",
                 extra={"chat_template_kwargs": {"reasoning_effort": "xhigh"}}),
    "pgx1": dict(base="http://10.0.0.126:11474/v1", key_host=None,
                 key_path=os.path.expanduser("~/.config/qwen38/api-key"), model="qwen3.8-flash-next",
                 extra={"chat_template_kwargs": {"reasoning_effort": "xhigh"}}, sample_host="10.0.0.126"),
    "pgx-tp2": dict(base="http://10.0.0.126:11474/v1", key_host=None,
                    key_path=os.path.expanduser("~/.config/qwen38/api-key"), model="qwen3.8-flash-next",
                    extra={"chat_template_kwargs": {"reasoning_effort": "xhigh"}}, sample_host="10.0.0.126"),
    "pair-tf": dict(base="http://10.0.0.193:8020/v1", key_host=None,
                    key_path=os.path.expanduser("~/.config/pair/api-key"), model="glm-5.3-flash",
                    extra={"chat_template_kwargs": {"reasoning_effort": "xhigh"}}, sample_host="10.0.0.193"),
    "pair-qwen": dict(base="http://10.0.0.193:8020/v1", key_host=None,
                      key_path=os.path.expanduser("~/.config/pair/api-key"), model="qwen3.8-flash-next",
                      extra={"chat_template_kwargs": {"reasoning_effort": "xhigh"}}, sample_host="10.0.0.193"),
    "pair-hy4": dict(base="http://10.0.0.193:8091/v1", key_host=None,
                     key_path=os.path.expanduser("~/.config/pair/api-key"), model="hy4-flash",
                     extra={"chat_template_kwargs": {"reasoning_effort": "high"}}, sample_host="10.0.0.193"),
    "pair-glm53": dict(base="http://10.0.0.193:8000/v1", key_host=None,
                       key_path=os.path.expanduser("~/.config/pair/api-key"),
                       model="nvidia/GLM-5.3-Flash-FP4-Local",
                       extra={"chat_template_kwargs": {"reasoning_effort": "high"}}, sample_host="10.0.0.193"),
    "3090-v31-yarn524k": dict(base="http://10.0.0.51:8013/v1", key_host="10.0.0.51",
                              key_path="~/.config/strata/api-key",
                              model="qwen3.8-flash-next-unsloth-ud-iq4_xs",
                              extra={"reasoning_effort": "high"}),
}
HISTORY_TARGETS = set(HISTORY)


def is_runnable_target(name):
    """True only for configured, active targets (not history, not ad-hoc)."""
    return name in TARGETS and name not in HISTORY_TARGETS


LABEL = {
    "pair-hy4": "PAIR 2xGB10 vLLM Hy4-flash NVFP4 TP2 (1M)",
    "3090": "3090 Strata Qwen3.8-Flash-Next IQ4_XS (1M)",
    "4070": "4070Ti Strata IQ2_XS",
    "gb10": "GB10 vLLM Qwen3.8-Flash-Next",
    "pgx1": "PGX1 GB10 vLLM Qwen3.8-Flash-Next-FP4-Local (single-box, archived baseline)",
    "pgx-tp2": "Qwen3.8-Flash-Next FP4-Local — vLLM TP2 (both PGX boxes, :11474)",
    "pair-tf": "PAIR TensorFold Qwen3.8-Flash-Next NVFP4",
    "pair-qwen": "PAIR vLLM Qwen3.8-Flash-Next NVFP4",
    "pair-glm53": "PAIR vLLM GLM-5.3-Flash-FP4",
    "3090-v31-yarn524k": "3090 Strata Qwen3.8-Flash-Next yarn-524k",
    "pgx1-qwen4-vllm": "PGX1 vLLM Qwen4-35B-A3B-NVFP4 (proxy :11474 — fleet daily)",
    "pgx1-basalt": "PGX1 Basalt v0.10.0 Qwen4-35B-A3B-NVFP4 (proxy :11474)",
    "pgx2-qwen4-flare": "PGX2 flare v0.7.2 Qwen4-35B-A3B FLARE core (proxy :11474)",
    "pgx2-qwen4-flare-frozen": "PGX2 flare FROZEN v0.7.2+#736 Qwen4-35B-A3B FLARE core (proxy :11474)",
    "3090-qwen4-strata": "3090 Strata Qwen4-35B-A3B-UD-Q6_K_XL (proxy :8014)",
    "pgx2-nemochonk-nvfp4": "PGX2 Nemochonk Nano 95B-A7B Basalt v0.9.0 MXFP4 (proxy :11474 - trial; was vLLM-fork NVFP4)",
    "pgx2-nemochonk-64k": "PGX2 Nemochonk Nano 95B-A7B Basalt v0.9.0 MXFP4 - 64K output budget (max_tokens=65536) - trial",
}

NO_THINK = {"chat_template_kwargs": {"reasoning_effort": "no_think"},
            "reasoning_effort": "no_think"}


def adhoc_path(name):
    """Path of a stored one-shot target spec (results/.adhoc/<name>.json)."""
    return os.path.join(HERE, "results", ".adhoc", name + ".json")


def find_target(name):
    """Active configured TARGETS entry, or an ad-hoc one-shot spec; None if
    unknown or historical."""
    if name in HISTORY_TARGETS:
        return None
    if name in TARGETS:
        return dict(TARGETS[name])
    p = adhoc_path(name)
    if os.path.isfile(p):
        try:
            spec = json.load(open(p))
        except Exception:
            return None
        return {"base": spec["base"], "key_host": None, "key_path": None,
                "key_env": spec.get("key_env"), "key_file": spec.get("key_file"),
                "model": spec["model"], "extra": spec.get("extra") or {},
                "sample_host": spec.get("sample_host"),
                "max_tokens": spec.get("max_tokens"), "_adhoc": True}
    return None


def get_key(target):
    env_name = target.get("key_env")
    if env_name:
        k = os.environ.get(env_name, "").strip()
        if k:
            return k
    if target.get("key_file"):
        return open(os.path.expanduser(target["key_file"])).read().strip()
    key_host = target.get("key_host")
    key_path = target.get("key_path")
    if key_host and key_path:
        r = subprocess.run(["ssh", f"clement@{key_host}", f"cat {key_path}"],
                           capture_output=True, text=True, timeout=20)
        return r.stdout.strip()
    if key_path:
        return open(os.path.expanduser(key_path)).read().strip()
    if env_name:
        raise RuntimeError(
            f"missing API key env {env_name} for this target "
            "(ad-hoc slugs cannot be re-run without the key)")
    raise RuntimeError(
        "no API key configured for this target "
        "(needs key_env/key_file/key_host+key_path/key_path)")


class Sampler(threading.Thread):
    def __init__(self, host):
        super().__init__(daemon=True)
        self.host = host
        self.stop_flag = threading.Event()
        self.samples = []
        self._lock = threading.Lock()

    def _record(self, sample):
        with self._lock:
            self.samples.append(sample)

    def snapshot(self):
        """Return a shallow copy of the recorded samples (thread-safe)."""
        with self._lock:
            return list(self.samples)

    def run(self):
        cmd = ("nvidia-smi --query-gpu=utilization.gpu,memory.used --format=csv,noheader,nounits 2>/dev/null | head -1; "
               "free -m | awk '/^Mem:/{print $3, $7}'")
        while not self.stop_flag.is_set():
            try:
                r = subprocess.run(["ssh", f"clement@{self.host}", cmd],
                                   capture_output=True, text=True, timeout=12)
                lines = [x for x in r.stdout.strip().splitlines() if x.strip()]
                s = {"t": time.time()}
                if lines and "," in lines[0]:
                    gpu, mem = [x.strip() for x in lines[0].split(",")[:2]]
                    v = int(mem) if mem.isdigit() else None
                    s["gpu_util"], s["vram_mib"] = int(gpu), (v if v else None)
                if len(lines) > 1:
                    used, avail = lines[1].split()[:2]
                    s["ram_used_mib"], s["ram_avail_mib"] = int(used), int(avail)
                self._record(s)
            except Exception:
                pass
            self.stop_flag.wait(5)


def _build_call_body(model, messages, max_tokens, tools=None, extra=None,
                     stream_for_ttft=True):
    body = {"model": model, "messages": messages, "temperature": 0.0, "seed": 42,
            "max_tokens": max_tokens, "stream": stream_for_ttft,
            "stream_options": {"include_usage": True}}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if extra:
        body.update(extra)
    return body


_PARAM_UNSUPPORTED_WORDS = (
    "unsupported", "not supported", "does not support", "doesn't support",
    "unknown", "unrecognized", "unexpected", "invalid", "not permitted",
    "not allowed", "additional properties", "extra field", "no such",
    "extra inputs", "unrecognized request argument",
)
_GENERIC_UNKNOWN_FIELD_WORDS = (
    "unknown field", "unknown parameter", "unknown argument",
    "unrecognized field", "unrecognized parameter",
    "unrecognized request argument", "unexpected field",
    "unexpected keyword", "extra fields not permitted", "extra field",
    "additional properties are not allowed", "additional properties not allowed",
)


def _mentions_unsupported_param(detail, names):
    lower = (detail or "").lower()
    mentioned = any(
        re.search(r"\b" + re.escape(n) + r"\b", lower) for n in names)
    return mentioned and any(w in lower for w in _PARAM_UNSUPPORTED_WORDS)


def _fallback_body_for_400(body, detail):
    """Return a copy of body with unsupported stream_options/seed removed when
    an HTTP 400 detail clearly blames one of those optional fields; else None."""
    lower = (detail or "").lower()
    new_body = dict(body)
    changed = False
    stream_opt_blamed = (
        _mentions_unsupported_param(lower, ("stream_options", "include_usage"))
        or any(w in lower for w in _GENERIC_UNKNOWN_FIELD_WORDS))
    if "stream_options" in new_body and stream_opt_blamed:
        new_body.pop("stream_options")
        changed = True
    if "seed" in new_body and _mentions_unsupported_param(lower, ("seed",)):
        new_body.pop("seed")
        changed = True
    return new_body if changed else None


def _content_text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        chunks = []
        for part in value:
            if isinstance(part, str):
                chunks.append(part)
            elif isinstance(part, dict):
                text = part.get("text")
                if isinstance(text, str):
                    chunks.append(text)
        return "".join(chunks)
    return str(value)


def _normalize_tool_calls(tool_calls):
    out = []
    for tc in tool_calls or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        if not isinstance(fn, dict):
            fn = {}
        args = fn.get("arguments")
        if isinstance(args, dict):
            args = json.dumps(args)
        elif args is None:
            args = ""
        elif not isinstance(args, str):
            args = str(args)
        name = fn.get("name") or ""
        out.append({"id": tc.get("id") or "",
                    "type": tc.get("type") or "function",
                    "function": {"name": name if isinstance(name, str) else str(name),
                                 "arguments": args}})
    return out


def _normalize_single_response(obj):
    """Normalize a non-streaming OpenAI chat completion object; None if the
    JSON does not have the minimum choices[0].message shape."""
    if not isinstance(obj, dict):
        return None
    choices = obj.get("choices")
    if not isinstance(choices, list) or not choices:
        return None
    ch = choices[0]
    if not isinstance(ch, dict):
        return None
    msg = ch.get("message")
    if not isinstance(msg, dict):
        return None
    reasoning = msg.get("reasoning_content")
    if reasoning is None:
        reasoning = msg.get("reasoning")
    usage = obj.get("usage")
    timings = obj.get("timings")
    return {
        "content": _content_text(msg.get("content")),
        "reasoning": _content_text(reasoning),
        "usage": usage if isinstance(usage, dict) else {},
        "timings": timings if isinstance(timings, dict) else {},
        "tool_calls": _normalize_tool_calls(msg.get("tool_calls")),
        "finish_reason": ch.get("finish_reason"),
    }


def _snippet(text, limit=200):
    collapsed = " ".join((text or "").split())
    return collapsed[:limit]


def _parse_nonstream_body(text, base):
    stripped = (text or "").lstrip("\ufeff").strip()
    try:
        obj = json.loads(stripped)
    except Exception:
        obj = None
    norm = _normalize_single_response(obj) if obj is not None else None
    if norm is None:
        raise RuntimeError(
            f"invalid non-stream response from {base}: "
            f"{_snippet(stripped) or '<empty>'}")
    return norm


def _http_error_detail(e):
    try:
        raw = e.read()
    except Exception:
        return ""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", "replace")
    return str(raw or "")


def _response_content_type(resp):
    headers = getattr(resp, "headers", None)
    if not headers:
        return ""
    for name in ("Content-Type", "content-type"):
        try:
            val = headers.get(name)
        except Exception:
            val = None
        if val:
            return str(val).lower()
    return ""


def call(base, key, model, messages, max_tokens, tools=None, extra=None,
         stream_for_ttft=True):
    body = _build_call_body(model, messages, max_tokens, tools=tools,
                            extra=extra, stream_for_ttft=stream_for_ttft)
    url = base.rstrip("/") + "/chat/completions"
    fallback_used = False
    while True:
        data = json.dumps(body).encode()
        req = urllib.request.Request(
            url, data=data,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {key}"})
        t0 = time.time()
        try:
            resp = urllib.request.urlopen(req, timeout=REQ_TIMEOUT)
            break
        except urllib.error.HTTPError as e:
            detail = _http_error_detail(e)
            if e.code == 400 and not fallback_used:
                fallback = _fallback_body_for_400(
                    body, detail or str(e.reason or ""))
                if fallback is not None:
                    body = fallback
                    fallback_used = True
                    continue
            raise RuntimeError(
                f"HTTP {e.code} from {base}: {detail[:400] or e.reason}")
    ttft = None
    content, reasoning = [], []
    usage, timings = {}, {}
    calls, finish = {}, None
    with resp:
        ctype = _response_content_type(resp)
        if "application/json" in ctype or "+json" in ctype:
            raw_body = resp.read()
            if isinstance(raw_body, bytes):
                raw_body = raw_body.decode("utf-8", "replace")
            norm = _parse_nonstream_body(raw_body, base)
            return {"content": norm["content"], "reasoning": norm["reasoning"],
                    "usage": norm["usage"], "timings": norm["timings"],
                    "ttft": None, "total": time.time() - t0,
                    "tool_calls": norm["tool_calls"],
                    "finish_reason": norm["finish_reason"]}
        mode = None  # None = undecided, "sse" or "nonstream"
        nonstream_lines = []

        def handle_sse_line(line):
            nonlocal ttft, usage, timings, finish
            if not line.startswith("data:"):
                return
            try:
                j = json.loads(line[5:].strip())
            except Exception:
                return
            if not isinstance(j, dict):
                return
            if j.get("usage"):
                usage = j["usage"]
            if j.get("timings"):
                timings = j["timings"]
            for ch in j.get("choices", []):
                d = ch.get("delta") or ch.get("message") or {}
                rc = d.get("reasoning_content") or d.get("reasoning")
                if d.get("content"):
                    if ttft is None:
                        ttft = time.time() - t0
                    content.append(d["content"])
                if rc:
                    if ttft is None:
                        ttft = time.time() - t0
                    reasoning.append(rc)
                for tc in (d.get("tool_calls") or []):
                    i = tc.get("index", 0)
                    e = calls.setdefault(
                        i, {"id": "", "type": "function",
                            "function": {"name": "", "arguments": ""}})
                    if tc.get("id"):
                        e["id"] = tc["id"]
                    if tc.get("type"):
                        e["type"] = tc["type"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        e["function"]["name"] += fn["name"]
                    if fn.get("arguments"):
                        e["function"]["arguments"] += fn["arguments"]
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]

        for raw in resp:
            line = (raw.decode("utf-8", "replace")
                    if isinstance(raw, bytes) else str(raw))
            stripped = line.strip()
            if mode is None:
                if not stripped:
                    continue
                if stripped.startswith(("data:", ":", "event:", "id:", "retry:")):
                    mode = "sse"
                    handle_sse_line(stripped)
                else:
                    mode = "nonstream"
                    nonstream_lines.append(line)
                continue
            if mode == "sse":
                handle_sse_line(stripped)
            else:
                nonstream_lines.append(line)
        if mode == "nonstream":
            norm = _parse_nonstream_body("".join(nonstream_lines), base)
            return {"content": norm["content"], "reasoning": norm["reasoning"],
                    "usage": norm["usage"], "timings": norm["timings"],
                    "ttft": None, "total": time.time() - t0,
                    "tool_calls": norm["tool_calls"],
                    "finish_reason": norm["finish_reason"]}
        if mode is None:
            raise RuntimeError(
                f"invalid non-stream response from {base}: <empty>")
    return {"content": "".join(content), "reasoning": "".join(reasoning),
            "usage": usage, "timings": timings, "ttft": ttft,
            "total": time.time() - t0, "tool_calls": [calls[k] for k in sorted(calls)],
            "finish_reason": finish}


NON_RETRYABLE_HTTP_CODES = {400, 401, 403, 404, 409, 422}
_HTTP_STATUS_RE = re.compile(r"\bHTTP\s+(\d{3})\b")


def _is_retryable_error(exc):
    """False for deterministic HTTP 4xx (bad request/auth/etc.); True for
    HTTP 408/429/5xx, timeouts, connection errors and other exceptions."""
    m = _HTTP_STATUS_RE.search(str(exc or ""))
    if m:
        return int(m.group(1)) not in NON_RETRYABLE_HTTP_CODES
    return True


def call_with_retry(base, key, model, messages, max_tokens, tools=None, extra=None,
                    retries=RETRIES):
    last = None
    for i in range(retries + 1):
        try:
            r = call(base, key, model, messages, max_tokens, tools=tools, extra=extra)
            r["retries"] = i
            return r
        except Exception as e:
            last = e
            if not _is_retryable_error(e):
                raise
            time.sleep(6)
    raise RuntimeError(f"request failed after {retries + 1} attempts: {last}")


def decode_tps_from_calls(results):
    """Aggregate pure decode rate across model call result dicts.

    For each result with usage.completion_tokens > 1, truthy ttft and
    total > ttft: sum (ct - 1) and (total - ttft). Return round(tok/dur, 2)
    if dur > 0 else None.
    """
    tok = 0
    dur = 0.0
    for r in results or []:
        if not isinstance(r, dict):
            continue
        usage = r.get("usage") or {}
        if not isinstance(usage, dict):
            continue
        ct = usage.get("completion_tokens")
        ttft = r.get("ttft")
        total = r.get("total")
        if not isinstance(ct, (int, float)) or isinstance(ct, bool) or ct <= 1:
            continue
        if not ttft or not isinstance(total, (int, float)) or total <= ttft:
            continue
        tok += ct - 1
        dur += total - ttft
    if dur > 0 and tok > 0:
        return round(tok / dur, 2)
    return None


def metric_row(test, kind, result):
    usage = result.get("usage") or {}
    timings = result.get("timings") or {}
    ttft = result.get("ttft")
    total = result.get("total", 0.0)
    rec = {"test": test, "kind": kind, "total_s": round(total, 2),
           "ttft_s": round(ttft, 3) if ttft else None,
           "completion_tokens": usage.get("completion_tokens"),
           "prompt_tokens": usage.get("prompt_tokens"),
           "timings": timings, "content_chars": len(result.get("content") or ""),
           "reasoning_chars": len(result.get("reasoning") or ""),
           "retries": result.get("retries", 0), "ts": time.strftime("%F %T")}
    cn = rec["completion_tokens"] or 0
    if ttft and total > ttft and cn > 1:
        rec["decode_tps"] = round((cn - 1) / (total - ttft), 2)
    if cn:
        rec["output_tps"] = round(cn / max(total or 0.0, 0.001), 2)
    pn = rec["prompt_tokens"] or 0
    if pn:
        if timings.get("prompt_ms"):
            rec["prefill_tps"] = round(pn / (timings["prompt_ms"] / 1000), 1)
        elif ttft:
            rec["prefill_tps_est"] = round(pn / max(ttft, 0.001), 1)
    return rec
