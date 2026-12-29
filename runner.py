#!/usr/bin/env python3
"""ipcbench runner: one target at a time, tasks discovered from tasks/."""
import argparse
import functools
import importlib.util
import json
import os
import re
import shutil
import signal
import sys
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from engine import (HISTORY_TARGETS, find_target, get_key, call_with_retry,
                    metric_row, decode_tps_from_calls, Sampler,
                    _is_retryable_error)
from mcp_client import ToolBox
import bench_lock

SYSTEM = {
    "single": ("Tu es un assistant méticuleux travaillant pour IPC, société de services "
               "informatiques en France : virtualisation (Proxmox), réseaux (10G, VLAN, "
               "pfSense), automatisation (Python, Bash, Ansible), IA locale (llama.cpp, "
               "vLLM) et systèmes Linux (Debian). L'activité alarme/sécurité est "
               "secondaire. Réponds en français, de façon précise et complète. "
               "Suis exactement le format demandé."),
    "scenario": ("Tu travailles pour IPC. Utilise les outils fournis uniquement quand ils sont "
                 "nécessaires, réponds en français, et donne ta réponse finale sans appels d'outil "
                 "supplémentaires dès que tu as assez d'informations."),
    "agent": ("Tu es un agent autonome travaillant dans ton espace de travail. Utilise les outils "
              "pour produire les livrables, puis VÉRIFIE-les réellement (exécution, rendu, inspection). "
              "Corrige les erreurs que tu vois au lieu de les ignorer. Ne pose pas de questions et ne "
              "réponds pas par du texte seul tant que les livrables ne sont pas présents. "
              "Écris un FINAL.md ou une réponse finale concise une fois terminé."),
}


class TaskRunError(Exception):
    """Mid-run failure carrying partial trace and metrics evidence."""

    def __init__(self, original, trace, rec):
        self.original = original
        self.trace = trace
        self.rec = rec
        msg = ""
        if isinstance(trace, dict):
            msg = trace.get("error") or ""
        if not msg:
            msg = str(original)[:300]
        self.error = msg
        super().__init__(msg)


def load_tasks(only=None):
    out = []
    for d in sorted(os.listdir(os.path.join(HERE, "tasks"))):
        td = os.path.join(HERE, "tasks", d)
        p = os.path.join(td, "task.json")
        if not os.path.isfile(p):
            continue
        cfg = json.load(open(p))
        if only and cfg["id"] not in only:
            continue
        cfg["dir"] = td
        _mt = os.environ.get("BENCH_MAX_TOKENS")
        if _mt:
            # explicit manual override; takes precedence over target spec max_tokens
            cfg["max_tokens"] = int(_mt)
        out.append(cfg)
    return out


def apply_target_overrides(tasks, target):
    """Apply per-target overrides to loaded task configs (in place).

    Precedence for max_tokens:
      1. BENCH_MAX_TOKENS env var (explicit manual experiment override)
      2. target spec ``max_tokens`` (e.g. pgx2-nemochonk-64k -> 65536)
      3. task.json default (left untouched)
    """
    mt_env = os.environ.get("BENCH_MAX_TOKENS")
    raw = mt_env if mt_env else (target or {}).get("max_tokens")
    if raw not in (None, ""):
        override = int(raw)
        for cfg in tasks:
            cfg["max_tokens"] = override
    return tasks


def load_prompt(cfg):
    text = open(os.path.join(cfg["dir"], cfg.get("prompt", "prompt.txt")), errors="replace").read()
    inj = cfg.get("inject")
    if inj:
        p = os.path.join(HERE, inj["fixture"])
        if os.path.isfile(p):
            text += "\n\n" + inj.get("label", "CORPUS:") + "\n" + open(p, errors="replace").read()
    return text


def load_checks(cfg):
    p = os.path.join(cfg["dir"], cfg.get("checks", "checks.py"))
    spec = importlib.util.spec_from_file_location("checks_" + cfg["id"].replace("-", "_"), p)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def strip_images(msgs):
    for m in msgs:
        if m.get("role") == "tool" and isinstance(m.get("content"), list):
            m["content"] = [p for p in m["content"] if p.get("type") == "text"] or \
                           [{"type": "text", "text": "(screenshot unavailable)"}]


_HTTP_STATUS_RE = re.compile(r"\bHTTP\s+(\d{3})\b")
_IMAGE_REJECTION_STATUSES = {400, 422}
_IMAGE_HINT_RE = re.compile(r"image|vision|multimodal|multi[- ]?modal|content[ _-]?part",
                            re.IGNORECASE)
_IMAGE_EXPLICIT_PHRASES = (
    "vision is not supported", "image input is not supported", "image_url",
    "unknown variant `image_url`", "multimodal", "does not support images",
    "does not support image", "image content is not supported",
)
_IMAGE_PART_TYPES = {"image_url", "image", "input_image"}


def _has_image_content(msgs):
    """True if any message carries an image content part (e.g. image_url)."""
    for m in (msgs or []):
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, dict):
            content = [content]
        if not isinstance(content, list):
            continue
        for p in content:
            if not isinstance(p, dict):
                continue
            ptype = str(p.get("type") or "")
            if ptype in _IMAGE_PART_TYPES or "image_url" in p or "image" in ptype:
                return True
    return False


def _is_image_rejection_error(exc):
    """True only for provider 400/422 errors rejecting image/vision input
    (or explicit image/vision rejection keywords), never for timeouts,
    connection errors, HTTP 5xx or non-image 400s such as tool schema errors."""
    msg = str(exc or "")
    m = _HTTP_STATUS_RE.search(msg)
    if m:
        if int(m.group(1)) not in _IMAGE_REJECTION_STATUSES:
            return False
        return bool(_IMAGE_HINT_RE.search(msg))
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return False
    low = msg.lower()
    if any(k in low for k in ("timed out", "timeout", "connection refused",
                              "connection reset", "connection error")):
        return False
    return any(p in low for p in _IMAGE_EXPLICIT_PHRASES)


def chat(t, key, msgs, max_tokens, tools=None, extra=None):
    try:
        return call_with_retry(t["base"], key, t["model"], msgs, max_tokens,
                               tools=tools, extra=extra)
    except Exception as e:
        if not (_is_image_rejection_error(e) and _has_image_content(msgs)):
            raise
        detail = " ".join(str(e).split())[:200]
        print(f"[image] provider rejected image content ({detail}); "
              "retrying without images for the rest of this run", flush=True)
        strip_images(msgs)
        r = call_with_retry(t["base"], key, t["model"], msgs, max_tokens,
                            tools=tools, extra=extra)
        r["images_stripped"] = True
        return r


WORKSPACE_NAME_RE = re.compile(r"^[\w.-]+$")


def prepare_ws(outdir, cfg, name):
    if (not isinstance(name, str) or not WORKSPACE_NAME_RE.fullmatch(name)
            or name in (".", "..")):
        raise ValueError(f"invalid workspace name: {name!r}")
    ws_root = os.path.join(outdir, "workspaces")
    ws_root_real = os.path.realpath(ws_root)
    ws = os.path.join(ws_root, name)
    ws_real = os.path.realpath(ws)
    if (os.path.commonpath([ws_root_real, ws_real]) != ws_root_real
            or ws_real == ws_root_real):
        raise ValueError(f"workspace path escapes workspaces root: {ws!r}")
    if os.path.islink(ws):
        raise ValueError(f"refusing symlinked workspace: {ws!r}")
    if os.path.exists(ws):
        if os.path.isdir(ws):
            shutil.rmtree(ws)
        else:
            os.remove(ws)
    os.makedirs(ws, exist_ok=True)
    for src, dst in cfg.get("fixtures", []):
        s = os.path.join(HERE, src)
        d = os.path.join(ws, dst)
        if os.path.isfile(s):
            os.makedirs(os.path.dirname(d), exist_ok=True)
            shutil.copyfile(s, d)
    return ws


def clean_task_artifacts(outdir, task_ids):
    """Remove stale run artifacts for ``task_ids`` only (F15).

    - Atomically compacts ``metrics.jsonl``: keeps rows belonging to other
      tasks, drops rows whose ``task`` is selected or whose ``test`` matches
      ``^<tid>_r\\d+$`` (covers legacy rows without ``task``). Malformed or
      non-object JSON lines are preserved verbatim; grade.py ignores them.
    - Deletes ``traces/<tid>_rN.json`` and
      ``transcripts/<tid>_rN.out.txt`` for selected tasks.
    - Deletes ``workspaces/<tid>_rN`` for selected tasks (never following
      symlinks, never touching anything outside ``outdir/workspaces``).

    Other tasks' artifacts, GRADES.json and status.json are left untouched.
    Returns counters for tests/diagnostics.
    """
    stats = {"metrics_rows": 0, "files": 0, "workspaces": 0}
    ids = sorted({str(t) for t in (task_ids or []) if t})
    if not ids or not outdir:
        return stats
    outdir_abs = os.path.abspath(outdir)
    outdir_real = os.path.realpath(outdir_abs)
    tid_alt = "|".join(re.escape(tid) for tid in ids)
    test_rx = re.compile(r"^(?:%s)_r\d+$" % tid_alt)
    trace_rx = re.compile(r"^(?:%s)_r\d+\.json$" % tid_alt)
    transcript_rx = re.compile(r"^(?:%s)_r\d+\.out\.txt$" % tid_alt)
    ws_rx = re.compile(r"^(?:%s)_r\d+$" % tid_alt)
    id_set = set(ids)

    def row_selected(row):
        if not isinstance(row, dict):
            return False
        task = row.get("task")
        if isinstance(task, str) and task in id_set:
            return True
        test = row.get("test")
        return isinstance(test, str) and bool(test_rx.match(test))

    metrics_path = os.path.join(outdir_abs, "metrics.jsonl")
    if os.path.isfile(metrics_path):
        with open(metrics_path, encoding="utf-8", errors="replace") as f:
            lines = f.readlines()
        kept, removed = [], 0
        for line in lines:
            if not line.strip():
                kept.append(line)
                continue
            try:
                row = json.loads(line)
            except Exception:
                kept.append(line)
                continue
            if row_selected(row):
                removed += 1
            else:
                kept.append(line)
        if removed:
            stats["metrics_rows"] = removed
            fd, tmp = tempfile.mkstemp(prefix=".metrics.", suffix=".tmp",
                                       dir=outdir_abs)
            try:
                mode = os.stat(metrics_path).st_mode & 0o7777
                with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
                    for line in kept:
                        if not line.endswith("\n"):
                            line += "\n"
                        f.write(line)
                    f.flush()
                    os.fsync(f.fileno())
                os.chmod(tmp, mode)
                os.replace(tmp, metrics_path)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

    def remove_matching(sub, rx):
        d = os.path.join(outdir_abs, sub)
        if os.path.islink(d) or not os.path.isdir(d):
            return 0
        d_real = os.path.realpath(d)
        try:
            if (os.path.commonpath([outdir_real, d_real]) != outdir_real
                    or d_real == outdir_real):
                return 0
        except ValueError:
            return 0
        n = 0
        try:
            names = os.listdir(d)
        except OSError:
            return 0
        for name in names:
            if not rx.match(name):
                continue
            p = os.path.join(d, name)
            if os.path.islink(p):
                try:
                    os.unlink(p)
                    n += 1
                except OSError:
                    pass
                continue
            if not os.path.isfile(p):
                continue
            try:
                os.unlink(p)
                n += 1
            except OSError:
                pass
        return n

    stats["files"] += remove_matching("traces", trace_rx)
    stats["files"] += remove_matching("transcripts", transcript_rx)

    ws_root = os.path.join(outdir_abs, "workspaces")
    if not os.path.islink(ws_root) and os.path.isdir(ws_root):
        ws_root_real = os.path.realpath(ws_root)
        try:
            ws_safe = (os.path.commonpath([outdir_real, ws_root_real]) == outdir_real
                       and ws_root_real != outdir_real)
        except ValueError:
            ws_safe = False
        if ws_safe:
            try:
                names = os.listdir(ws_root)
            except OSError:
                names = []
            for name in names:
                if not ws_rx.match(name):
                    continue
                p = os.path.join(ws_root, name)
                if os.path.islink(p):
                    try:
                        os.unlink(p)
                        stats["workspaces"] += 1
                    except OSError:
                        pass
                    continue
                p_real = os.path.realpath(p)
                try:
                    if (os.path.commonpath([ws_root_real, p_real]) != ws_root_real
                            or p_real == ws_root_real):
                        continue
                except ValueError:
                    continue
                try:
                    if os.path.isdir(p):
                        shutil.rmtree(p)
                        stats["workspaces"] += 1
                    elif os.path.isfile(p):
                        os.unlink(p)
                        stats["workspaces"] += 1
                except OSError:
                    pass
    return stats


def start_server(ws):
    handler = functools.partial(SimpleHTTPRequestHandler, directory=ws)
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def files_in(ws):
    out = []
    for root, dirs, fs in os.walk(ws):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in fs:
            out.append(os.path.relpath(os.path.join(root, f), ws))
    return sorted(out)


def make_ctx(outdir, cfg, answer, rounds, calls, ws, answers=None):
    return {"outdir": ws, "taskdir": cfg["dir"], "answer": answer,
            "answers": answers or [], "rounds": rounds, "tool_calls": calls,
            "files": files_in(ws), "metrics": {}, "config": cfg}


def parse_args(tc):
    try:
        return json.loads(tc["function"].get("arguments") or "{}")
    except Exception:
        return {}


def dispatch(toolbox, cfg, calls, name, args, turn=None):
    forced = False
    limit = (cfg.get("fail_tool_after") or {}).get(name)
    if limit is not None:
        done = sum(1 for c in calls if c["tool"] == name and not c.get("forced_error"))
        if done >= limit:
            rec = {"tool": name, "args": args,
                   "result": "ERROR: online_search service unavailable (simulated failure).",
                   "error": "forced failure", "forced_error": True,
                   "dt_s": 0, "ts": time.strftime("%F %T")}
            if turn is not None:
                rec["turn"] = turn
            toolbox.calls.append(rec)
            calls.append(rec)
            return [{"type": "text", "text": rec["result"]}], rec
    parts, rec = toolbox.dispatch(name, args)
    if turn is not None:
        rec["turn"] = turn
    calls.append(rec)
    return parts, rec


def apply_throughput(rec, call_results):
    """Set decode_tps (pure aggregate across model calls) and output_tps
    (end-to-end tokens / wall time, including tool/MCP time)."""
    rec["decode_tps"] = decode_tps_from_calls(call_results)
    ct = rec.get("completion_tokens") or 0
    if ct > 1:
        rec["output_tps"] = round(ct / max(rec["total_s"] - 0.2, 0.2), 2)
    return rec


def run_single(t, key, cfg, prompt, outdir, name, extra):
    t0 = time.time()
    msgs = [{"role": "system", "content": SYSTEM["single"]},
            {"role": "user", "content": prompt}]
    try:
        result = chat(t, key, msgs, cfg["max_tokens"], extra=extra)
    except Exception as e:
        err_msg = str(e)[:300]
        rec = metric_row(name, cfg["mode"], {"content": ""})
        rec["test"] = name
        rec["task"] = cfg["id"]
        rec["turns"] = 0
        rec["tool_calls"] = 0
        rec["images_stripped"] = False
        rec["total_s"] = round(time.time() - t0, 2)
        rec["error"] = err_msg
        rec["verdict"] = "error"
        rec["degenerate"] = True
        rec["ts"] = time.strftime("%F %T")
        trace = {"target": t.get("_name"), "test": cfg["id"], "mode": "single",
                 "rounds": [], "tool_calls": [], "answers": [],
                 "images_stripped": False, "error": err_msg}
        raise TaskRunError(e, trace, rec) from e
    answer = result["content"]
    images_stripped = bool(result.get("images_stripped"))
    rec = metric_row(name, cfg["mode"], result)
    rec["turns"] = 1
    rec["tool_calls"] = 0
    rec["images_stripped"] = images_stripped
    rec["total_s"] = round(time.time() - t0, 2)
    trace = {"target": t.get("_name"), "test": cfg["id"], "mode": "single",
             "rounds": [{"round": 0, "content": answer[:1200],
                         "reasoning_chars": len(result["reasoning"]), "dt_s": result["total"]}],
             "tool_calls": [], "answers": [answer],
             "images_stripped": images_stripped}
    return answer, rec, trace, result


def run_scenario(t, key, cfg, prompt, outdir, name, extra):
    t0 = time.time()
    ws = prepare_ws(outdir, cfg, name)
    turns_path = os.path.join(cfg["dir"], cfg["turns"]) if cfg.get("turns") else None
    turns = json.load(open(turns_path)) if turns_path and os.path.isfile(turns_path) else None
    if not turns:
        turns = [prompt]
    toolbox = ToolBox(cfg.get("tools", []), ws, images=cfg.get("images", False))
    toolbox.start()
    rounds, calls, answers, usage, call_results = [], [], [], [], []
    msgs = [{"role": "system", "content": SYSTEM["scenario"]},
            {"role": "user", "content": turns[0]}]
    final_result = None
    images_stripped = False
    err = None
    try:
        for ti, turn in enumerate(turns, 1):
            if ti > 1:
                msgs.append({"role": "user", "content": turn})
            answered = False
            for _ in range(max(1, cfg.get("max_rounds", 6))):
                if len(rounds) >= cfg.get("max_rounds", 6):
                    break
                try:
                    m = chat(t, key, msgs, cfg["max_tokens"], tools=toolbox.tools, extra=extra)
                except Exception as e:
                    rounds.append({"round": len(rounds), "turn": ti,
                                   "content": "", "reasoning_chars": 0, "tools": [],
                                   "dt_s": None, "error": str(e)[:300]})
                    raise
                call_results.append(m)
                if m.get("images_stripped"):
                    images_stripped = True
                final_result = m
                usage.append(m.get("usage") or {})
                tcs = m.get("tool_calls") or []
                rounds.append({"round": len(rounds), "turn": ti,
                               "content": (m.get("content") or "")[:1200],
                               "reasoning_chars": len(m.get("reasoning") or ""),
                               "tools": [[x["function"]["name"], parse_args(x)] for x in tcs],
                               "dt_s": m.get("total")})
                if tcs:
                    msgs.append({"role": "assistant", "content": m.get("content"),
                                 "tool_calls": tcs})
                    for tc in tcs:
                        fn = tc["function"]["name"]
                        args = parse_args(tc)
                        parts, _ = dispatch(toolbox, cfg, calls, fn, args, turn=ti)
                        msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                     "name": fn, "content": parts[0]["text"]})
                    continue
                answers.append(m.get("content") or "")
                msgs.append({"role": "assistant", "content": m.get("content")})
                answered = True
                break
            if not answered and ti == len(turns):
                answers.append("")
    except Exception as e:
        err = e
    finally:
        toolbox.close()
    answer = answers[-1] if answers else ""
    if err is not None:
        err_msg = str(err)[:300]
        rec = metric_row(name, cfg["mode"], final_result or {"content": answer})
        rec["test"] = name
        rec["task"] = cfg["id"]
        rec["prompt_tokens"] = sum(u.get("prompt_tokens", 0) for u in usage) or rec["prompt_tokens"]
        rec["completion_tokens"] = sum(u.get("completion_tokens", 0) for u in usage) or rec["completion_tokens"]
        rec["turns"] = len(rounds)
        rec["tool_calls"] = len(calls)
        rec["user_turns"] = len(answers)
        rec["images_stripped"] = images_stripped
        rec["total_s"] = round(time.time() - t0, 2)
        apply_throughput(rec, call_results)
        rec["error"] = err_msg
        rec["verdict"] = "error"
        rec["degenerate"] = True
        rec["ts"] = time.strftime("%F %T")
        trace = {"target": t.get("_name"), "test": cfg["id"], "mode": "scenario",
                 "rounds": rounds, "tool_calls": calls, "answers": answers,
                 "images_stripped": images_stripped, "error": err_msg}
        raise TaskRunError(err, trace, rec) from err
    rec = metric_row(name, cfg["mode"], final_result or {"content": answer})
    rec["prompt_tokens"] = sum(u.get("prompt_tokens", 0) for u in usage) or rec["prompt_tokens"]
    rec["completion_tokens"] = sum(u.get("completion_tokens", 0) for u in usage) or rec["completion_tokens"]
    rec["turns"] = len(rounds)
    rec["tool_calls"] = len(calls)
    rec["user_turns"] = len(answers)
    rec["images_stripped"] = images_stripped
    rec["total_s"] = round(time.time() - t0, 2)
    apply_throughput(rec, call_results)
    ctx = make_ctx(outdir, cfg, answer, rounds, calls, ws, answers)
    if cfg.get("_verify_now"):
        try:
            rec["preview_grade"] = load_checks(cfg).grade(ctx)
        except Exception as e:
            rec["preview_grade"] = {"error": str(e)[:200]}
    trace = {"target": t.get("_name"), "test": cfg["id"], "mode": "scenario",
             "rounds": rounds, "tool_calls": calls, "answers": answers,
             "images_stripped": images_stripped}
    return answer, rec, trace, ctx


def open_toolbox(kinds, ws, images, tname):
    """Start the toolbox, retrying if a live tool (Blender add-on) is not yet
    reachable — the model's own bpy can transiently drop the :9876 server."""
    last = None
    for attempt in range(5):
        toolbox = ToolBox(kinds, ws, images=images)
        try:
            toolbox.start()
            return toolbox
        except Exception as e:
            toolbox.close()
            last = e
            if "blender" not in (kinds or []):
                raise
            print(f"[{tname}] blender preflight retry {attempt + 1}: {str(e)[:90]}", flush=True)
            time.sleep(6)
    raise last


def _sigterm_exit(signum, frame):
    raise SystemExit(143)


def run_agent(t, key, cfg, prompt, outdir, name, extra):
    t0 = time.time()
    ws = prepare_ws(outdir, cfg, name)
    httpd = None
    serve_url = None
    if cfg.get("serve"):
        serve_root = (os.path.join(HERE, cfg["serve_dir"])
                      if cfg.get("serve_dir") else ws)
        httpd, serve_url = start_server(serve_root)
        prompt = prompt.replace("{SERVE_URL}", serve_url)
    toolbox = open_toolbox(cfg.get("tools", []), ws, cfg.get("images", False),
                           f"{t.get('_name')}/{cfg['id']}")
    checks = load_checks(cfg)
    rounds, calls, usage, call_results = [], [], [], []
    msgs = [{"role": "system", "content": SYSTEM["agent"]},
            {"role": "user", "content": prompt + f"\n\nTon workspace est {ws}."}]
    final_result = None
    images_stripped = False
    answer = ""
    nudges = 0
    max_rounds = cfg.get("max_rounds", 24)
    live = os.path.join(ws, "_live.json")

    def live_write(phase):
        d = {"test": cfg["id"], "target": t.get("_name"), "round": len(rounds),
             "max_rounds": max_rounds, "phase": phase, "ts": time.time(),
             "tool_calls": len(calls), "files": len(files_in(ws)), "pid": os.getpid()}
        try:
            json.dump(d, open(live, "w"))
        except OSError:
            pass

    prev_sigterm = None
    sigterm_installed = False
    if threading.current_thread() is threading.main_thread():
        try:
            prev_sigterm = signal.getsignal(signal.SIGTERM)
            signal.signal(signal.SIGTERM, _sigterm_exit)
            sigterm_installed = True
        except (ValueError, OSError):
            sigterm_installed = False

    err = None
    final_grade = None
    try:
        live_write("start")
        for i in range(max_rounds):
            try:
                m = chat(t, key, msgs, cfg["max_tokens"], tools=toolbox.tools, extra=extra)
            except Exception as e:
                rounds.append({"round": i, "content": "", "reasoning_chars": 0,
                               "tools": [], "results": [], "dt_s": None,
                               "error": str(e)[:300]})
                raise
            call_results.append(m)
            if m.get("images_stripped"):
                images_stripped = True
            final_result = m
            usage.append(m.get("usage") or {})
            tcs = m.get("tool_calls") or []
            answer = m.get("content") or ""
            rounds.append({"round": i, "content": answer[:1200],
                           "reasoning_chars": len(m.get("reasoning") or ""),
                           "tools": [[x["function"]["name"], parse_args(x)] for x in tcs],
                           "results": [], "dt_s": m.get("total"), "usage": m.get("usage")})
            print(f"[{t.get('_name')}/{cfg['id']}] r{i}: {len(tcs)} tools", flush=True)
            if tcs:
                msgs.append({"role": "assistant", "content": answer, "tool_calls": tcs})
                for tc in tcs:
                    fn = tc["function"]["name"]
                    args = parse_args(tc)
                    parts, rec = dispatch(toolbox, cfg, calls, fn, args)
                    rounds[-1]["results"].append(rec["result"][:800])
                    content = parts if cfg.get("images") and len(parts) > 1 else parts[0]["text"]
                    msgs.append({"role": "tool", "tool_call_id": tc.get("id", ""),
                                 "name": fn, "content": content})
                live_write("tools_done")
                remaining = max_rounds - (i + 1)
                if remaining == 5:
                    try:
                        early = checks.grade(make_ctx(outdir, cfg, answer, rounds, calls, ws))
                        miss = "; ".join((early.get("issues") or [])[:6])[:500] or "aucun"
                    except Exception:
                        miss = "aucun"
                    msgs.append({"role": "user", "content":
                        f"Plus que {remaining} tours: Termine les livrables RESTANTS maintenant "
                        "et pr\u00e9pare ta r\u00e9ponse finale. Arr\u00eate les ajustements cosm\u00e9tiques. "
                        "V\u00e9rification automatique — livrables manquants: " + miss +
                        ". \u00c9cris notamment FINAL.md listant chaque livrable demand\u00e9 avec son chemin."})
                    rounds[-1]["budget_nudge"] = remaining
                    rounds[-1]["budget_nudge_missing"] = miss
                continue
            ctx = make_ctx(outdir, cfg, answer, rounds, calls, ws)
            try:
                grade = checks.grade(ctx)
            except Exception as e:
                grade = {"pass": None, "issues": [f"grader error: {e}"], "checks": {}}
            rounds[-1]["grade"] = grade
            if grade.get("pass") or nudges >= 2:
                break
            nudges += 1
            issues = "; ".join((grade.get("issues") or [])[:5])[:900]
            msgs.append({"role": "user", "content":
                         "VÉRIFICATION AUTOMATIQUE: échec — " + issues +
                         "\nCorrige les livrables dans le workspace, vérifie-les, puis réessaie. "
                          "Ne réponds pas par du texte seul."})
            live_write("nudge")
        if not (answer or "").strip():
            msgs.append({"role": "user", "content":
                "TERMINE MAINTENANT — n'appelle AUCUN outil. \u00c9cris en fran\u00e7ais ta r\u00e9ponse finale: "
                "confirme les livrables produits et leurs chemins, puis recopie la valeur exacte demand\u00e9e."})
            try:
                m2 = chat(t, key, msgs, 2048, tools=None, extra=extra)
            except Exception as e:
                rounds.append({"round": len(rounds), "content": "", "reasoning_chars": 0,
                               "tools": [], "results": [], "final_nudge": True,
                               "dt_s": None, "error": str(e)[:300]})
                raise
            call_results.append(m2)
            if m2.get("images_stripped"):
                images_stripped = True
            answer = (m2.get("content") or "").strip()
            usage.append(m2.get("usage") or {})
            final_result = m2
            rounds.append({"round": len(rounds), "content": answer[:1200],
                           "reasoning_chars": len(m2.get("reasoning") or ""),
                           "tools": [], "results": [], "final_nudge": True, "dt_s": m2.get("total")})
            print(f"[{t.get('_name')}/{cfg['id']}] final-text nudge -> {len(answer)} chars", flush=True)
    except Exception as e:
        err = e
    finally:
        try:
            ctx = make_ctx(outdir, cfg, answer, rounds, calls, ws)
            try:
                final_grade = checks.grade(ctx)
            except Exception as e:
                final_grade = {"pass": None, "issues": [f"grader error: {e}"], "checks": {}}
        finally:
            try:
                os.remove(live)
            except OSError:
                pass
            try:
                toolbox.close()
            except Exception:
                pass
            if httpd:
                try:
                    httpd.shutdown()
                    httpd.server_close()
                except Exception:
                    pass
            if sigterm_installed:
                try:
                    signal.signal(signal.SIGTERM, prev_sigterm)
                except (ValueError, OSError):
                    pass
    if err is not None:
        err_msg = str(err)[:300]
        rec = metric_row(name, cfg["mode"], final_result or {"content": answer})
        rec["test"] = name
        rec["task"] = cfg["id"]
        rec["prompt_tokens"] = sum(u.get("prompt_tokens", 0) for u in usage) or rec["prompt_tokens"]
        rec["completion_tokens"] = sum(u.get("completion_tokens", 0) for u in usage) or rec["completion_tokens"]
        rec["turns"] = len(rounds)
        rec["tool_calls"] = len(calls)
        rec["retries"] = sum(1 for c in calls if c.get("error") and not c.get("forced_error"))
        rec["self_recovered"] = False
        rec["nudges"] = nudges
        rec["final_nudge"] = any(r.get("final_nudge") for r in rounds)
        rec["images_stripped"] = images_stripped
        rec["total_s"] = round(time.time() - t0, 2)
        apply_throughput(rec, call_results)
        rec["preview_grade"] = final_grade
        rec["error"] = err_msg
        rec["verdict"] = "error"
        rec["degenerate"] = True
        rec["ts"] = time.strftime("%F %T")
        trace = {"target": t.get("_name"), "test": cfg["id"], "mode": "agent",
                 "rounds": rounds, "tool_calls": calls, "answers": [answer],
                 "final_grade": final_grade, "workspace_files": files_in(ws),
                 "serve_url": serve_url, "images_stripped": images_stripped,
                 "error": err_msg}
        raise TaskRunError(err, trace, rec) from err
    rec = metric_row(name, cfg["mode"], final_result or {"content": answer})
    rec["prompt_tokens"] = sum(u.get("prompt_tokens", 0) for u in usage) or rec["prompt_tokens"]
    rec["completion_tokens"] = sum(u.get("completion_tokens", 0) for u in usage) or rec["completion_tokens"]
    rec["turns"] = len(rounds)
    rec["tool_calls"] = len(calls)
    rec["retries"] = sum(1 for c in calls if c.get("error") and not c.get("forced_error"))
    rec["self_recovered"] = any(c.get("error") for c in calls) and final_grade.get("pass") is True
    rec["nudges"] = nudges
    rec["final_nudge"] = any(r.get("final_nudge") for r in rounds)
    rec["images_stripped"] = images_stripped
    rec["total_s"] = round(time.time() - t0, 2)
    apply_throughput(rec, call_results)
    rec["preview_grade"] = final_grade
    trace = {"target": t.get("_name"), "test": cfg["id"], "mode": "agent",
             "rounds": rounds, "tool_calls": calls, "answers": [answer],
             "final_grade": final_grade, "workspace_files": files_in(ws),
             "serve_url": serve_url, "images_stripped": images_stripped}
    return answer, rec, trace, ctx


def dump_resources(outdir, smp):
    """Atomically write a thread-safe snapshot of sampler samples to resources.json."""
    if not smp:
        return
    samples = smp.snapshot()
    os.makedirs(outdir, exist_ok=True)
    path = os.path.join(outdir, "resources.json")
    tmp = path + f".tmp.{os.getpid()}"
    with open(tmp, "w") as f:
        json.dump(samples, f)
    os.replace(tmp, path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--target", required=True,
                    help="configured TARGETS name or a one-shot slug under results/.adhoc/")
    ap.add_argument("--only", default=None, help="comma-separated task ids")
    ap.add_argument("--runs", type=int, default=2)
    ap.add_argument("--out", default=os.path.join(HERE, "results"))
    a = ap.parse_args()
    if a.target in HISTORY_TARGETS:
        print(f"runner: target {a.target!r} is historical/disabled and not runnable",
              file=sys.stderr)
        return 1
    t = find_target(a.target)
    if t is None:
        sys.exit(f"unknown target {a.target!r}: not in TARGETS and no results/.adhoc/{a.target}.json")
    lock_fd = None
    if not bench_lock.skip_if_inherited():
        try:
            lock_fd = bench_lock.acquire()
        except bench_lock.LockBusy as e:
            print(f"runner: {e}", file=sys.stderr)
            return 1
    try:
        return _main_locked(a, t)
    except RuntimeError as e:
        print(f"runner: {e}", file=sys.stderr)
        return 1
    finally:
        if lock_fd is not None:
            bench_lock.release(lock_fd)


def _main_locked(a, t):
    only = set(a.only.split(",")) if a.only else None
    tasks = load_tasks(only)
    apply_target_overrides(tasks, t)
    t["_name"] = a.target
    key = get_key(t)
    outdir = os.path.join(a.out, a.target)
    clean_task_artifacts(outdir, [cfg["id"] for cfg in tasks])
    for sub in ("transcripts", "traces", "workspaces"):
        os.makedirs(os.path.join(outdir, sub), exist_ok=True)
    rows_path = os.path.join(outdir, "metrics.jsonl")
    status_path = os.path.join(outdir, "status.json")
    plan = [(cfg, r) for cfg in tasks for r in range(1, a.runs + 1)]
    started = time.time()

    def status(done, cur):
        json.dump({"target": a.target, "suite": "ipcbench", "current": cur,
                   "done": done, "plan_total": len(plan), "started_ts": started,
                   "ts": time.strftime("%F %T")}, open(status_path, "w"))

    smp_host = t.get("sample_host") or t.get("key_host")
    smp = Sampler(smp_host) if smp_host else None
    if smp:
        smp.start()

    def dump_res():
        dump_resources(outdir, smp)

    status([], "START")
    done = []
    with open(rows_path, "a") as rows:
        for cfg, r in plan:
            name = f"{cfg['id']}_r{r}"
            status(done, name)
            dump_res()
            prompt = load_prompt(cfg)
            extra = dict(t.get("extra") or {})
            try:
                if cfg["mode"] == "single":
                    answer, rec, trace, _ = run_single(t, key, cfg, prompt, outdir, name, extra)
                elif cfg["mode"] == "scenario":
                    answer, rec, trace, _ = run_scenario(t, key, cfg, prompt, outdir, name, extra)
                else:
                    answer, rec, trace, _ = run_agent(t, key, cfg, prompt, outdir, name, extra)
                rec["test"] = name
                rec["task"] = cfg["id"]
                rec["verdict"] = (rec.get("preview_grade") or {}).get("pass")
                if rec.get("verdict") is None:
                    rec["verdict"] = "ungraded"
                rec["degenerate"] = (not (answer or "").strip() or
                                     bool(re.search(r"<tool_call>|\[TOOL_CALLS?\]", answer)))
            except TaskRunError as e:
                trace = dict(e.trace or {})
                if not trace.get("target"):
                    trace["target"] = a.target
                if not trace.get("test"):
                    trace["test"] = cfg["id"]
                trace["error"] = trace.get("error") or str(e)[:300]
                rec = dict(e.rec or {})
                rec["test"] = name
                rec["task"] = cfg["id"]
                rec["error"] = rec.get("error") or trace["error"]
                rec["verdict"] = "error"
                rec["degenerate"] = True
                rec["ts"] = time.strftime("%F %T")
                answers = trace.get("answers")
                if not isinstance(answers, list):
                    answers = []
                answer = answers[-1] if answers else ""
                if not isinstance(answer, str):
                    answer = "" if answer is None else str(answer)
            except Exception as e:
                rec = {"test": name, "task": cfg["id"], "error": str(e)[:300],
                       "ts": time.strftime("%F %T"), "verdict": "error", "degenerate": True}
                trace = {"target": a.target, "test": cfg["id"], "error": str(e)[:300]}
                answer = ""
            rec["ts"] = time.strftime("%F %T")
            rows.write(json.dumps(rec, ensure_ascii=False) + "\n")
            rows.flush()
            with open(os.path.join(outdir, "transcripts", name + ".out.txt"), "w") as f:
                f.write(answer)
            json.dump(trace, open(os.path.join(outdir, "traces", name + ".json"), "w"),
                      indent=1, ensure_ascii=False)
            done.append(name)
            print(f"[{a.target}] {name}: {rec.get('verdict')} "
                  f"{rec.get('decode_tps')} tok/s {rec.get('turns')} turns", flush=True)
    if smp:
        smp.stop_flag.set()
        smp.join(timeout=15)
        dump_res()
    status(done, "ALL DONE")
    print(f"[runner:{a.target}] finished {len(done)} runs")
    return 0


if __name__ == "__main__":
    sys.exit(main())
