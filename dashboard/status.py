#!/usr/bin/env python3
"""Unified status dashboard for ipcbench and lukesdevlab.

Read side (GET) is unauthenticated for LAN humans; the write side (POST
/api/run|oneshot|abort) is a Bearer-token API so AI agents can drive benches.
Run with --cert/--key for HTTPS and --token-file for the API token.
"""
import argparse
import glob
import importlib.util
import json
import os
import re
import secrets
import signal
import ssl
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "bridges"))
from engine import (TARGETS, HISTORY, HISTORY_TARGETS, LABEL, find_target,  # noqa: E402
                    is_runnable_target)

try:
    from runner import load_tasks  # noqa: E402
except Exception:
    load_tasks = None

TAIL_EXTENSIONS = (".log", ".nohup", ".txt", ".jsonl", ".json")
TAIL_SEGMENT_RE = re.compile(r"[\w.-]+")


def tail_allowed(rel):
    """True only for a canonical relative path with an allowed extension.

    Rejects absolute paths, backslashes, NUL/control characters, empty
    segments (``//``), ``.``/``..`` segments, and disallowed extensions.
    ``_guard()`` still enforces realpath containment under ROOT.
    """
    if not isinstance(rel, str) or not rel:
        return False
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in rel):
        return False
    if "\\" in rel or rel.startswith("/"):
        return False
    segments = rel.split("/")
    if any(seg in ("", ".", "..") or not TAIL_SEGMENT_RE.fullmatch(seg)
           for seg in segments):
        return False
    name = segments[-1]
    return any(name.endswith(ext) and len(name) > len(ext)
               for ext in TAIL_EXTENSIONS)
CSP = ("default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; "
       "script-src 'self' 'unsafe-inline'; connect-src 'self'; object-src 'none'; "
       "base-uri 'none'; frame-ancestors 'none'")
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
               ".webp": "image/webp", ".gif": "image/gif"}
RUNNING_HINTS = ("runner.py", "agentrun.py", "agency.py", "reempty.py", "grade.py", "status.py")
SUITES = {
    "ipcbench": {"dir": ROOT, "results": os.path.join(ROOT, "results"),
                 "targets": list(TARGETS) + list(HISTORY)},
}
try:
    legacy = os.path.join(os.path.dirname(ROOT), "lukesdevlab")
    spec = importlib.util.spec_from_file_location("legacy_runner", os.path.join(legacy, "runner.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    SUITES["lukesdevlab"] = {"dir": legacy, "results": os.path.join(legacy, "results"),
                              "targets": list(m.TARGETS)}
except Exception:
    pass


RUN_TARGET_RE = re.compile(r"^[\w.-]+$")
SAMPLE_HOST_RE = re.compile(r"[A-Za-z0-9_.-]+")

# Static request defaults sent by engine._build_call_body on every bench call.
# Shown in /api/status.json config metadata for self-describing runs.
REQUEST_SEED = 42
REQUEST_TEMPERATURE = 0.0


def check_run_target(target):
    """Validate a /api/run target. Returns (http_code, error_or_None)."""
    target = str(target or "")
    if not RUN_TARGET_RE.match(target):
        return 400, "bad target"
    if target in HISTORY_TARGETS:
        return 400, f"historical/disabled target {target!r} is not runnable via API"
    if is_runnable_target(target):
        return 200, None
    if find_target(target) is not None:
        return 400, (f"ad-hoc one-shot slug {target!r} cannot be re-run via /api/run; "
                     "use /api/oneshot with endpoint/model/key")
    return 404, f"unknown target {target}"


def _mtime(p):
    try:
        return os.path.getmtime(p)
    except OSError:
        return None


def _json_safe(p):
    try:
        with open(p) as f:
            return json.load(f)
    except Exception:
        return None


def _proc_cmdline(pid):
    try:
        with open(f"/proc/{int(pid)}/cmdline", "rb") as f:
            return f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except (OSError, ValueError, TypeError):
        return None


def _live_pid(live):
    if not isinstance(live, dict):
        return None
    pid = live.get("pid")
    if isinstance(pid, bool):
        return None
    if isinstance(pid, str) and pid.strip().isdigit():
        pid = int(pid.strip())
    if not isinstance(pid, int) or pid <= 0:
        return None
    return pid


def _live_is_active(live, target=None):
    """True only when a _live.json record points at a live bench runner.

    Rejects dead pids, reused pids (cmdline not a runner), and target
    mismatches so aborted/errored runs don't linger as phantom live tasks."""
    pid = _live_pid(live)
    if pid is None:
        return False
    cmd = _proc_cmdline(pid)
    if not cmd or "runner.py" not in cmd:
        return False
    rec_target = live.get("target")
    if target is not None and rec_target is not None and str(rec_target) != str(target):
        return False
    want = str(target) if target is not None else (
        str(rec_target) if rec_target is not None else None)
    m = re.search(r"--target(?:=|\s+)([^\s'\"]+)", cmd)
    if m and want is not None and m.group(1) != want:
        return False
    return True


def cleanup_stale_live(root=None, killed_pids=None):
    """Remove stale _live.json files under <results>/<target>/workspaces/<ws>/.

    A record is stale when its pid is dead, is not a bench runner, belongs to
    another target, or was explicitly killed. Returns files removed; active
    unrelated runs are kept."""
    base = root if root is not None else os.path.join(ROOT, "results")
    killed = set()
    for p in killed_pids or ():
        try:
            if not isinstance(p, bool):
                killed.add(int(p))
        except (TypeError, ValueError):
            pass
    scans = [(base, os.path.join(base, "*", "workspaces", "*", "_live.json"))]
    nested = os.path.join(base, "results")
    if os.path.isdir(nested):
        scans.append((nested, os.path.join(nested, "*", "workspaces", "*", "_live.json")))
    cleaned = 0
    seen = set()
    for base2, pattern in scans:
        for p in glob.glob(pattern):
            rp = os.path.realpath(p)
            if rp in seen:
                continue
            seen.add(rp)
            rel = os.path.relpath(p, base2)
            parts = rel.split(os.sep)
            path_target = parts[0] if len(parts) == 4 else None
            live = _json_safe(p)
            pid = _live_pid(live)
            stale = (not _live_is_active(live, target=path_target)
                     or (pid is not None and pid in killed))
            if stale:
                try:
                    os.remove(p)
                    cleaned += 1
                except OSError:
                    pass
    return cleaned


def _tail(path, n=40):
    try:
        with open(path, errors="replace") as f:
            return f.read().splitlines()[-n:]
    except OSError:
        return []


def _rows(d):
    out = []
    p = os.path.join(d, "metrics.jsonl")
    if os.path.isfile(p):
        for line in open(p, errors="replace"):
            try:
                out.append(json.loads(line))
            except Exception:
                pass
    return out


def _row_output_tps(r):
    """End-to-end display throughput for a metric row: output_tps if present,
    else legacy decode_tps."""
    if not isinstance(r, dict):
        return None
    v = r.get("output_tps")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    v = r.get("decode_tps")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return None


def _row_decode_tps(r):
    """(True) pure decode throughput for a metric row (decode only)."""
    if not isinstance(r, dict):
        return None
    v = r.get("decode_tps")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return None


def _extract_effort(extra, fallback=None):
    if isinstance(extra, dict):
        ctk = extra.get("chat_template_kwargs")
        if isinstance(ctk, dict):
            v = ctk.get("reasoning_effort")
            if v not in (None, ""):
                return str(v)
        v = extra.get("reasoning_effort")
        if v not in (None, ""):
            return str(v)
    if fallback not in (None, ""):
        return str(fallback)
    return "default"


def _is_secret_field(name):
    k = re.sub(r"[^a-z0-9]+", "_", str(name).lower()).strip("_")
    if k in ("key", "token", "secret", "password", "passwd", "authorization", "headers"):
        return True
    if k.endswith(("_key", "_token", "_secret", "_password", "_passwd")) or k.startswith("key_"):
        return True
    return any(w in k for w in ("password", "passwd", "secret", "credential",
                                "api_key", "apikey", "auth_header"))


def _sanitize_extra(obj, depth=0):
    if depth > 3:
        return None
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if _is_secret_field(k):
                continue
            sv = _sanitize_extra(v, depth + 1)
            if sv is not None:
                out[str(k)] = sv
        return out
    if isinstance(obj, (str, int, float, bool)) or obj is None:
        if isinstance(obj, str) and len(obj) > 200:
            return obj[:200] + "…"
        return obj
    if isinstance(obj, (list, tuple)):
        return [_sanitize_extra(x, depth + 1) for x in list(obj)[:10]]
    return str(obj)[:120]


def _extra_params_summary(extra):
    s = _sanitize_extra(extra if isinstance(extra, dict) else {})
    if not isinstance(s, dict):
        return {}
    s = dict(s)
    s.pop("reasoning_effort", None)
    ctk = s.get("chat_template_kwargs")
    if isinstance(ctk, dict):
        ctk = dict(ctk)
        ctk.pop("reasoning_effort", None)
        if ctk:
            s["chat_template_kwargs"] = ctk
        else:
            s.pop("chat_template_kwargs", None)
    return s


def _infer_runs(status, grades, oneshot):
    if isinstance(oneshot, dict):
        r = oneshot.get("runs")
        if isinstance(r, int) and not isinstance(r, bool) and r > 0:
            return r
    if isinstance(grades, dict):
        counts = []
        for g in (grades.get("tests") or {}).values():
            if isinstance(g, dict) and isinstance(g.get("runs"), list):
                counts.append(len(g["runs"]))
        if counts and max(counts) > 0:
            return max(counts)
    if isinstance(status, dict):
        pt = status.get("plan_total")
        if isinstance(pt, int) and not isinstance(pt, bool) and pt > 0:
            n_tasks = 0
            if isinstance(grades, dict) and isinstance(grades.get("tests"), dict):
                n_tasks = len(grades["tests"])
            if not n_tasks and load_tasks:
                try:
                    n_tasks = len(load_tasks())
                except Exception:
                    n_tasks = 0
            if n_tasks and pt % n_tasks == 0:
                return pt // n_tasks
    return None


def _normalize_tasks(oneshot, grades):
    if isinstance(oneshot, dict) and "tasks" in oneshot:
        t = oneshot.get("tasks")
        if t == "all":
            return "all"
        if isinstance(t, list):
            return [str(x) for x in t]
        if isinstance(t, str):
            parts = [x for x in re.split(r"[,\s]+", t) if x]
            if not parts or parts == ["all"]:
                return "all"
            return parts
        if isinstance(t, int) and not isinstance(t, bool):
            return t
    if isinstance(grades, dict) and isinstance(grades.get("tests"), dict) and grades["tests"]:
        return len(grades["tests"])
    return None


def _target_config(name, results_dir, status=None, grades=None, oneshot=None):
    """Resolve self-describing run config from active/history config or the
    ad-hoc spec + oneshot.json. Never includes key paths, key env names,
    key hosts or other secrets."""
    if name in TARGETS:
        kind = "active"
        src = TARGETS[name] if isinstance(TARGETS.get(name), dict) else {}
    elif name in HISTORY:
        kind = "history"
        src = HISTORY[name] if isinstance(HISTORY.get(name), dict) else {}
    else:
        kind = "adhoc"
        src = {}
    spec = {}
    if kind == "adhoc":
        sp = _json_safe(os.path.join(results_dir, ".adhoc", name + ".json"))
        if isinstance(sp, dict):
            spec = sp
    if not isinstance(oneshot, dict):
        oneshot = _json_safe(os.path.join(results_dir, name, "oneshot.json"))
    if not isinstance(oneshot, dict):
        oneshot = {}
    if kind == "adhoc":
        base = spec.get("base") or oneshot.get("endpoint")
        model = spec.get("model") or oneshot.get("model")
        extra = spec.get("extra") if isinstance(spec.get("extra"), dict) else {}
        sample_host = spec.get("sample_host") or oneshot.get("sample_host")
        max_tokens = spec.get("max_tokens")
        label = oneshot.get("label") or spec.get("label") or name
        effort_fallback = oneshot.get("effort")
        max_tokens_source = "adhoc" if max_tokens not in (None, "") else "task default"
    else:
        base = src.get("base")
        model = src.get("model")
        extra = src.get("extra") if isinstance(src.get("extra"), dict) else {}
        sample_host = src.get("sample_host")
        max_tokens = src.get("max_tokens")
        label = LABEL.get(name) or name
        effort_fallback = None
        max_tokens_source = "target" if max_tokens not in (None, "") else "task default"
    extra = extra if isinstance(extra, dict) else {}
    try:
        max_tokens = int(max_tokens) if max_tokens not in (None, "") else None
    except (TypeError, ValueError):
        max_tokens = None
    seed = extra.get("seed", REQUEST_SEED)
    temp = extra.get("temperature", REQUEST_TEMPERATURE)
    return {
        "kind": kind,
        "label": label,
        "endpoint": base,
        "model": model,
        "effort": _extract_effort(extra, effort_fallback),
        "max_tokens": max_tokens,
        "max_tokens_source": max_tokens_source,
        "sample_host": sample_host,
        "runs": _infer_runs(status, grades, oneshot),
        "tasks": _normalize_tasks(oneshot, grades),
        "seed": seed,
        "temperature": temp,
        "extra_params": _extra_params_summary(extra),
    }


def _proc_snapshot():
    out = []
    for p in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            with open(p, "rb") as f:
                c = f.read().decode("utf-8", "replace").replace("\0", " ").strip()
        except OSError:
            continue
        if not c:
            continue
        try:
            pid = int(p.split("/")[2])
        except (ValueError, IndexError):
            continue
        out.append({"pid": pid, "cmd": " ".join(c.split())})
    return out


def _target_procs(target, proc_cmds=None):
    """Processes currently working on this target: runner/reempty/grade
    ``--target <name>``, one-shot ``--slug <name>`` or ``run_target.sh <name>``."""
    procs = proc_cmds if proc_cmds is not None else _proc_snapshot()
    t = re.escape(str(target))
    pat_target = re.compile(r"--target(?:=|\s+)['\"]?" + t + r"['\"]?(?:\s|$)")
    pat_slug = re.compile(r"--slug(?:=|\s+)['\"]?" + t + r"['\"]?(?:\s|$)")
    pat_script = re.compile(r"run_target\.sh\s+['\"]?" + t + r"['\"]?(?:\s|$)")
    out = []
    for x in procs:
        if isinstance(x, dict):
            cmd = str(x.get("cmd") or "")
        else:
            cmd = str(x or "")
        hit = False
        if any(n in cmd for n in ("runner.py", "reempty.py", "grade.py")):
            hit = bool(pat_target.search(cmd))
        elif "oneshot.py" in cmd:
            hit = bool(pat_slug.search(cmd))
        elif "run_target.sh" in cmd:
            hit = bool(pat_script.search(cmd))
        if hit:
            out.append(x if isinstance(x, dict) else {"pid": None, "cmd": cmd})
    return out


def _target_proc_active(target, proc_cmds=None):
    return bool(_target_procs(target, proc_cmds=proc_cmds))


def _scrub_cmd(cmd, limit=100):
    s = str(cmd or "")
    s = re.sub(r"(--[\w-]*(?:key|token|secret|password)[\w-]*)(?:=|\s+)\S+",
               r"\1=***", s, flags=re.I)
    return s[:limit]


def _run_lifecycle(d, target, status, grades, oneshot, live, proc_cmds=None):
    """Derive a single unambiguous lifecycle state for a results dir.

    States: running (live _live.json or matching process), failed (.failed
    marker or oneshot.json failed_step), completed (.complete marker or
    status ALL DONE + GRADES.json), interrupted (status present, not ALL DONE,
    no active runner/marker; also stale .complete superseded by a newer
    non-complete status), idle (no status/GRADES), no_results handled by
    target_state when the directory does not exist."""
    now = time.time()
    status_m = _mtime(os.path.join(d, "status.json"))
    complete_p = os.path.join(d, ".complete")
    failed_p = os.path.join(d, ".failed")
    complete_marker = os.path.isfile(complete_p)
    failed_marker = os.path.isfile(failed_p)
    complete_m = _mtime(complete_p)
    oneshot = oneshot if isinstance(oneshot, dict) else {}
    oneshot_failed = oneshot.get("failed_step")
    failed_step = None
    if failed_marker:
        fdata = _json_safe(failed_p)
        if isinstance(fdata, dict) and fdata.get("failed_step"):
            failed_step = fdata.get("failed_step")
        else:
            try:
                with open(failed_p, errors="replace") as f:
                    txt = f.read().strip()
                m = re.search(r"step=([\w-]+)", txt)
                failed_step = m.group(1) if m else (txt[:80] or "unknown")
            except OSError:
                failed_step = "unknown"
    elif oneshot_failed:
        failed_step = oneshot_failed
    status_all_done = isinstance(status, dict) and status.get("current") == "ALL DONE"
    grades_present = (isinstance(grades, dict) and bool(grades)) or \
        os.path.isfile(os.path.join(d, "GRADES.json"))
    started_ts = status.get("started_ts") if isinstance(status, dict) else None
    if not isinstance(started_ts, (int, float)) or isinstance(started_ts, bool):
        started_ts = None
    completed_ts = None
    if live:
        first = live[0] if isinstance(live[0], dict) else {}
        state = "running"
        detail = (f"live {first.get('name', '?')} r{first.get('round', '?')}"
                  f"/{first.get('max_rounds', '?')} {first.get('phase', '')}"
                  f" (pid {first.get('pid', '?')})")
    else:
        procs = _target_procs(target, proc_cmds=proc_cmds)
        if procs:
            state = "running"
            p0 = procs[0]
            detail = f"active process pid {p0.get('pid', '?')}: {_scrub_cmd(p0.get('cmd', ''))}"
        elif failed_marker or oneshot_failed:
            state = "failed"
            detail = f"failed step={failed_step}" if failed_step else "failed marker present"
        elif complete_marker:
            stale_marker = (status_m is not None and complete_m is not None
                            and status_m > complete_m and not status_all_done)
            if stale_marker:
                state = "interrupted"
                detail = ("stale .complete older than interrupted status.json "
                          f"(current={status.get('current')}, "
                          f"done={len(status.get('done', []))}/{status.get('plan_total')})")
            else:
                state = "completed"
                detail = "RUN_COMPLETE marker"
                completed_ts = complete_m
        elif status_all_done and grades_present:
            state = "completed"
            detail = "status ALL DONE + GRADES.json"
            completed_ts = status_m
        elif isinstance(status, dict) and status and not status_all_done:
            state = "interrupted"
            detail = (f"status current={status.get('current')} "
                      f"done={len(status.get('done', []))}/{status.get('plan_total')}; "
                      "no active runner or terminal marker")
        elif status_all_done:
            state = "interrupted"
            detail = "status ALL DONE but GRADES.json missing (grading/report interrupted)"
        elif grades_present:
            state = "completed"
            detail = "GRADES.json present (no status.json)"
            completed_ts = _mtime(os.path.join(d, "GRADES.json"))
        else:
            state = "idle"
            detail = "no run status/results yet"
    elapsed_s = None
    if started_ts is not None:
        if completed_ts is not None and completed_ts >= started_ts:
            elapsed_s = round(completed_ts - started_ts)
        elif state == "running":
            elapsed_s = round(max(0.0, now - started_ts))
    return {"state": state, "state_detail": detail, "failed_step": failed_step,
            "started_ts": started_ts, "completed_ts": completed_ts,
            "elapsed_s": elapsed_s}


def _ipc_tasks(d, grades, rows):
    out = {}
    for name, g in (grades or {}).get("tests", {}).items():
        rr = [r for r in rows if r.get("task") == name and not r.get("error")]
        out[name] = {"verdict": g.get("verdict"),
                     "runs": len(g.get("runs", [])),
                     "output_tps": next((v for v in (_row_output_tps(r) for r in reversed(rr))
                                         if v is not None), None),
                     "decode_tps": next((v for v in (_row_decode_tps(r) for r in reversed(rr))
                                         if v is not None), None),
                     "turns": next((r.get("turns") for r in reversed(rr)), None),
                     "tools": next((r.get("tool_calls") for r in reversed(rr)), None),
                     "issues": [x for r in g.get("runs", []) for x in r.get("issues", [])][:3]}
    return out


def target_state(suite, target, proc_cmds=None):
    s = SUITES[suite]
    d = os.path.join(s["results"], target)
    st = {"suite": suite, "target": target, "exists": os.path.isdir(d),
          "stage_done": {}, "current": None, "progress": None, "eta_s": None,
          "errors": [], "last_error": None, "recent": [], "last_tps": None,
          "verdicts": None, "summary": None, "agency": None, "gpu": None, "ram": None,
          "tasks": {}, "live": [], "heartbeat_age_s": None, "recency_ts": None,
          "config": None, "state": None, "state_detail": None, "failed_step": None,
          "started_ts": None, "completed_ts": None, "elapsed_s": None}
    if not st["exists"]:
        st["state"] = "no_results"
        st["state_detail"] = "results directory absent"
        st["config"] = _target_config(target, s["results"])
        return st
    status = _json_safe(os.path.join(d, "status.json"))
    rows = _rows(d)
    done = status.get("done", []) if status else []
    cur = status.get("current") if status else None
    all_done = bool(done) and cur == "ALL DONE"
    total = (status.get("plan_total") if status else None) or len(done) or (1 if not all_done else 1)
    st["current"] = cur
    st["progress"] = {"done": len(done), "total": total, "all_done": all_done}
    hb = _mtime(os.path.join(d, "status.json"))
    if hb:
        st["heartbeat_age_s"] = round(time.time() - hb)
    errs = [r for r in rows if r.get("error")]
    st["errors"] = [{"test": r.get("test"), "error": r["error"][:200]} for r in errs[-10:]]
    st["last_error"] = st["errors"][-1] if st["errors"] else None
    st["recent"] = [{"test": r.get("test"), "kind": r.get("kind"), "s": r.get("total_s"),
                     "output_tps": _row_output_tps(r),
                     "decode_tps": _row_decode_tps(r),
                     "prefill_tps": (r.get("prefill_tps") if r.get("prefill_tps") is not None
                                     else r.get("prefill_tps_est")),
                     "ctok": r.get("completion_tokens"),
                     "turns": r.get("turns"), "tools": r.get("tool_calls"),
                     "error": (r.get("error") or "")[:80] or None, "ts": r.get("ts")}
                    for r in rows[-10:]]
    tps = [v for v in (_row_output_tps(r) for r in rows) if v]
    st["last_tps"] = tps[-1] if tps else None
    grades = _json_safe(os.path.join(d, "GRADES.json"))
    oneshot = _json_safe(os.path.join(d, "oneshot.json"))
    st["config"] = _target_config(target, s["results"], status=status,
                                  grades=grades, oneshot=oneshot)
    if grades:
        st["verdicts"] = {k: v.get("verdict") for k, v in grades.get("tests", {}).items()}
        st["summary"] = grades.get("summary")
        if suite == "ipcbench":
            st["tasks"] = _ipc_tasks(d, grades, rows)
    agency = _json_safe(os.path.join(d, "agency.json"))
    if agency:
        st["agency"] = {"score": agency.get("summary"),
                        "fails": [x["prompt"][:60] for x in agency.get("scenarios", [])
                                  if not x.get("pass")][:5]}
    res = _json_safe(os.path.join(d, "resources.json")) or []
    if res:
        gpu = [x.get("gpu_util") for x in res if x.get("gpu_util") is not None]
        vram = [x.get("vram_mib") for x in res if x.get("vram_mib") is not None]
        ram = [x.get("ram_used_mib") for x in res if x.get("ram_used_mib") is not None]
        st["gpu"] = {"last": gpu[-1] if gpu else None,
                     "peak_vram_mib": max(vram) if vram else None, "series": gpu[-60:]}
        st["ram"] = {"peak_mib": max(ram) if ram else None, "series": ram[-60:]}
    if suite == "ipcbench":
        wsroot = os.path.join(d, "workspaces")
        for w in sorted(os.listdir(wsroot)) if os.path.isdir(wsroot) else []:
            p = os.path.join(wsroot, w, "_live.json")
            live = _json_safe(p)
            if isinstance(live, dict) and _live_is_active(live, target=target):
                live["name"] = w
                st["live"].append(live)
        st["stage_done"] = {"runner": all_done, "reempty": any(
            os.path.exists(os.path.join(d, f)) for f in ("reempty.log", "reempty2.log")),
            "grade": os.path.isfile(os.path.join(d, "GRADES.json")),
            "report": os.path.isfile(os.path.join(d, "report.log"))}
    else:
        st["stage_done"] = {"runner": all_done, "reempty": os.path.isfile(os.path.join(d, "reempty.log")),
                            "grade": os.path.isfile(os.path.join(d, "GRADES.json")),
                            "agency": os.path.isfile(os.path.join(d, "agency.json")),
                            "battery": os.path.isdir(os.path.join(s["dir"], "agentwork", target))}
    refs = [_mtime(p) for p in (os.path.join(d, "status.json"), os.path.join(d, "metrics.jsonl"))]
    st["recency_ts"] = max([x for x in refs if x], default=None)
    st.update(_run_lifecycle(d, target, status, grades, oneshot, st["live"],
                             proc_cmds=proc_cmds))
    return st


def _probe_blender():
    try:
        return importlib.util.find_spec("blender_bridge") and __import__("blender_bridge").BlenderBridge.probe()
    except Exception as e:
        return {"reachable": False, "error": str(e)[:120]}


def _probe_playwright():
    found = []
    for p in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            c = open(p, "rb").read().decode("utf-8", "replace")
        except OSError:
            continue
        if "playwright-mcp" in c:
            found.append(int(p.split("/")[2]))
    return {"reachable": bool(found), "pids": found[:5]}


def _suite_targets(s):
    """Dashboard rows = targets WITH results on disk. Configured-but-empty
    targets stay triggerable via /api/engines + /api/run but no longer render
    as empty NO-DATA rows (2026-12-08 operator preference)."""
    found = set()
    rd = s.get("results")
    if rd and os.path.isdir(rd):
        for name in os.listdir(rd):
            sub = os.path.join(rd, name)
            if not os.path.isdir(sub) or name.startswith(("_", ".")):
                continue
            if any(os.path.exists(os.path.join(sub, f)) for f in
                   ("metrics.jsonl", "status.json", "GRADES.json")):
                found.add(name)
    return sorted(found)


def build_status():
    snapshot = _proc_snapshot()
    targets = []
    for suite, s in SUITES.items():
        for t in _suite_targets(s):
            targets.append(target_state(suite, t, proc_cmds=snapshot))
    targets.sort(key=lambda x: x.get("recency_ts") or 0, reverse=True)
    procs = []
    for x in snapshot:
        c = x["cmd"]
        if any(h in c for h in RUNNING_HINTS) and "status.py" not in c:
            procs.append({"pid": x["pid"], "cmd": c[:160]})
    logs = {}
    for base in (ROOT, SUITES["lukesdevlab"]["dir"] if "lukesdevlab" in SUITES else ROOT):
        for f in glob.glob(os.path.join(base, "*.log")) + glob.glob(os.path.join(base, "results", "*", "*.log")):
            mt = _mtime(f)
            if mt and time.time() - mt < 86400 * 3:
                rel = os.path.relpath(f, ROOT)
                logs[rel] = {"mtime": mt, "age_s": round(time.time() - mt)}
    return {"ts": time.time(), "ts_str": time.strftime("%F %T"),
            "blender": _probe_blender(), "playwright": _probe_playwright(),
            "targets": targets, "logs": logs, "procs": procs}


def detail_state(suite, target, test=None):
    s = SUITES.get(suite)
    if not s or target not in _suite_targets(s):
        return {"error": f"unknown target {suite}/{target}"}
    d = os.path.join(s["results"], target)
    out = {"suite": suite, "target": target, "test": test, "kind": "target"}
    if not test:
        out["state"] = target_state(suite, target)
        return out
    grades = _json_safe(os.path.join(d, "GRADES.json")) or {}
    g = grades.get("tests", {}).get(test)
    rows = [r for r in _rows(d) if r.get("task") == test or r.get("test", "").startswith(test + "_r")]
    keep = ("test", "task", "total_s", "ttft_s", "output_tps", "decode_tps",
            "prefill_tps", "prefill_tps_est",
            "completion_tokens", "prompt_tokens", "content_chars", "reasoning_chars",
            "turns", "tool_calls", "error", "ts", "re", "degenerate")
    out["metrics"] = [{k: r.get(k) for k in keep} for r in rows]
    out["runs"] = g.get("runs", []) if g else []
    ws = os.path.join(d, "workspaces")
    if os.path.isdir(ws):
        for name in sorted(os.listdir(ws)):
            if not name.startswith(test + "_r"):
                continue
            tp = os.path.join(d, "traces", name + ".json")
            tr = _json_safe(tp) or {}
            wsd = os.path.join(ws, name)
            shots = []
            for root, dirs, fs in os.walk(wsd):
                for f in fs:
                    if f.endswith(".png"):
                        shots.append(os.path.relpath(os.path.join(root, f), ROOT))
            out["kind"] = "ipcbench"
            out.setdefault("runs_trace", []).append({"name": name, "trace": tr,
                                                      "shots": shots[:20],
                                                      "files": [os.path.relpath(os.path.join(r, f), wsd)
                                                                for r, ds, fs in os.walk(wsd)
                                                                for f in fs][:60]})
    if out.get("runs") or out.get("runs_trace"):
        out["kind"] = "ipcbench"
    return out


RUN_LOCK_HINTS = ("runner.py --target", "reempty.py", "oneshot.py", "run_target.sh")
TOKEN_FILE = None


def _token():
    if not TOKEN_FILE:
        return None
    try:
        return open(TOKEN_FILE).read().strip() or None
    except OSError:
        return None


def runner_busy():
    out = []
    for p in glob.glob("/proc/[0-9]*/cmdline"):
        try:
            c = open(p, "rb").read().decode("utf-8", "replace").replace("\0", " ")
        except OSError:
            continue
        if any(h in c for h in RUN_LOCK_HINTS) and "status.py" not in c:
            out.append({"pid": int(p.split("/")[2]), "cmd": " ".join(c.split())[:140]})
    return out


def known_task_ids():
    if not load_tasks:
        return set()
    try:
        return {c["id"] for c in load_tasks()}
    except Exception:
        return set()


def joblog_append(rec):
    os.makedirs(os.path.join(ROOT, "results"), exist_ok=True)
    with open(os.path.join(ROOT, "results", ".jobs.jsonl"), "a") as f:
        f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def joblog_tail(n=30):
    p = os.path.join(ROOT, "results", ".jobs.jsonl")
    rows = []
    if os.path.isfile(p):
        for line in open(p, errors="replace"):
            try:
                rows.append(json.loads(line))
            except Exception:
                pass
    return rows[-n:][::-1]


def spawn(cmd, env_extra=None, tag="job"):
    e = dict(os.environ)
    e.update(env_extra or {})
    rdir = os.path.join(ROOT, "results", ".running")
    os.makedirs(rdir, exist_ok=True)
    out = open(os.path.join(rdir, tag + ".out"), "a")
    p = subprocess.Popen(cmd, cwd=ROOT, env=e, stdout=out,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    open(os.path.join(rdir, tag + ".pid"), "w").write(str(p.pid))
    return p.pid


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if ctype.startswith("text/html"):
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(body)

    def _guard(self, rel):
        real = os.path.realpath(os.path.join(ROOT, rel))
        if not real.startswith(os.path.realpath(ROOT) + os.sep):
            self._send(403, b"forbidden", "text/plain")
            return None
        return real

    def _read_json(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if n > 65536:
            return None
        if n <= 0:
            return {}
        try:
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:
            return None

    def _authorized(self):
        tok = _token()
        if not tok:
            return False
        given = (self.headers.get("Authorization") or "")
        if not given.startswith("Bearer "):
            return False
        return secrets.compare_digest(given[7:].strip(), tok)

    def do_POST(self):
        u = urlparse(self.path)
        if u.path not in ("/api/run", "/api/oneshot", "/api/abort"):
            self._send(404, b'{"error":"not found"}', "application/json")
            return
        if not _token():
            self._send(503, b'{"error":"api disabled (no token file)"}', "application/json")
            return
        if not self._authorized():
            self._send(401, b'{"error":"missing or bad bearer token"}', "application/json")
            return
        body = self._read_json()
        if body is None or not isinstance(body, dict):
            self._send(400, b'{"error":"invalid json body"}', "application/json")
            return
        try:
            code, obj = self._dispatch_post(u.path, body)
        except Exception as e:
            code, obj = 500, {"error": f"{type(e).__name__}: {str(e)[:200]}"}
        self._send(code, json.dumps(obj, ensure_ascii=False).encode(), "application/json")

    def _dispatch_post(self, path, body):
        if path == "/api/abort":
            killed = []
            killed_pids = set()
            for pf in glob.glob(os.path.join(ROOT, "results", ".running", "*.pid")):
                try:
                    pid = int(open(pf).read().strip())
                    killed_pids.add(pid)
                    os.killpg(os.getpgid(pid), signal.SIGTERM)
                    killed.append(os.path.basename(pf)[:-4])
                except Exception:
                    pass
                try:
                    os.remove(pf)
                except OSError:
                    pass
            for x in runner_busy():
                try:
                    killed_pids.add(int(x["pid"]))
                    os.killpg(os.getpgid(x["pid"]), signal.SIGTERM)
                    killed.append(str(x["pid"]))
                except Exception:
                    pass
            cleaned = cleanup_stale_live(killed_pids=killed_pids)
            joblog_append({"ts": time.strftime("%F %T"), "kind": "abort", "killed": killed})
            return 200, {"ok": True, "killed": killed, "cleaned": cleaned}

        busy = runner_busy()
        if busy:
            return 409, {"error": "a bench run is already in progress", "running": busy[:2]}

        if path == "/api/run":
            target = str(body.get("target") or "")
            code, err = check_run_target(target)
            if err is not None:
                return code, {"error": err}
            cmd = ["bash", "scripts/run_target.sh", target]
            try:
                rn = int(body.get("runs", 2))
                if 1 <= rn <= 3:
                    cmd += ["--runs", str(rn)]
            except Exception:
                pass
            only = body.get("only")
            if only:
                ids = [x for x in re.split(r"[,\s]+", str(only)) if x]
                bad = [x for x in ids if x not in known_task_ids()]
                if bad:
                    return 400, {"error": f"unknown task(s): {bad}"}
                cmd += ["--only", ",".join(ids)]
            pid = spawn(cmd, tag=target)
            joblog_append({"ts": time.strftime("%F %T"), "kind": "run",
                           "target": target, "only": only, "pid": pid})
            return 202, {"ok": True, "target": target, "pid": pid}

        if path == "/api/oneshot":
            label = str(body.get("label") or "").strip()
            endpoint = str(body.get("endpoint") or "").strip()
            model = str(body.get("model") or "").strip()
            key = str(body.get("api_key") or "").strip()
            effort = str(body.get("effort") or "high")
            runs = body.get("runs", 2)
            tasks = body.get("tasks", "all")
            if not (label and endpoint and model and key):
                return 400, {"error": "label, endpoint, model, api_key are required"}
            if not re.match(r"^https?://[\w.:@/~%-]+$", endpoint):
                return 400, {"error": "bad endpoint"}
            if effort not in ("xhigh", "high", "no_think", "standard", "default", "custom"):
                return 400, {"error": "bad effort"}
            if effort == "custom" and not body.get("extra_json"):
                return 400, {"error": "effort=custom requires extra_json"}
            try:
                runs = int(runs)
                assert 1 <= runs <= 3
            except Exception:
                return 400, {"error": "runs must be 1..3"}
            if isinstance(tasks, list):
                tasks = ",".join(str(x) for x in tasks)
            tasks = str(tasks or "all").strip()
            if tasks and tasks != "all":
                ids = [x for x in re.split(r"[,\s]+", tasks) if x]
                bad = [x for x in ids if x not in known_task_ids()]
                if bad:
                    return 400, {"error": f"unknown task(s): {bad}"}
                tasks = ",".join(ids)
            else:
                tasks = "all"
            extra_json = body.get("extra_json")
            if extra_json:
                try:
                    assert isinstance(json.loads(str(extra_json)), dict)
                except Exception:
                    return 400, {"error": "extra_json must be a JSON object"}
            sample_host = body.get("sample_host")
            if sample_host is not None:
                if not isinstance(sample_host, str):
                    return 400, {"error": "bad sample_host"}
                sample_host = sample_host.strip()
                if (not sample_host or sample_host.startswith("-")
                        or sample_host in (".", "..")
                        or not SAMPLE_HOST_RE.fullmatch(sample_host)):
                    return 400, {"error": "bad sample_host"}
            import oneshot as O
            slug = O.make_slug(label)
            cmd = [sys.executable, "oneshot.py", "--label", label, "--endpoint", endpoint,
                   "--model", model, "--effort", effort, "--runs", str(runs),
                   "--tasks", tasks, "--slug", slug, "--key-env", "IPC_ONESHOT_KEY"]
            if extra_json:
                cmd += ["--extra-json", str(extra_json)]
            if sample_host:
                cmd += ["--sample-host", sample_host]
            pid = spawn(cmd, env_extra={"IPC_ONESHOT_KEY": key}, tag=slug)
            rec = {"ts": time.strftime("%F %T"), "kind": "oneshot", "slug": slug,
                   "label": label, "endpoint": endpoint, "model": model,
                   "effort": effort, "runs": runs, "tasks": tasks, "pid": pid}
            if sample_host:
                rec["sample_host"] = sample_host
            joblog_append(rec)
            return 202, {"ok": True, "slug": slug, "pid": pid}
        return 404, {"error": "not found"}

    def do_GET(self):
        u = urlparse(self.path)
        q = parse_qs(u.query)
        if u.path == "/":
            self._send(200, open(os.path.join(HERE, "status.html"), "rb").read(),
                       "text/html; charset=utf-8")
        elif u.path == "/api/status.json":
            self._send(200, json.dumps(build_status()).encode(), "application/json")
        elif u.path == "/api/blender":
            self._send(200, json.dumps(_probe_blender()).encode(), "application/json")
        elif u.path == "/api/tasks":
            rows = []
            if load_tasks:
                try:
                    rows = [{"id": c["id"], "category": c.get("category"),
                             "mode": c.get("mode"), "tools": c.get("tools") or []}
                            for c in load_tasks()]
                except Exception:
                    pass
            self._send(200, json.dumps(rows).encode(), "application/json")
        elif u.path == "/api/jobs":
            self._send(200, json.dumps({"running": runner_busy(),
                                        "jobs": joblog_tail()}).encode(), "application/json")
        elif u.path == "/api/engines":
            out, seen = [], set()
            results_dir = os.path.join(ROOT, "results")
            for n in sorted(set(TARGETS) | set(HISTORY)):
                cfg = _target_config(n, results_dir)
                item = {"name": n, "kind": "configured",
                        "runnable": is_runnable_target(n),
                        "endpoint": cfg.get("endpoint"),
                        "model": cfg.get("model"),
                        "effort": cfg.get("effort")}
                if n in HISTORY_TARGETS:
                    item["history"] = True
                out.append(item)
                seen.add(n)
            ad = os.path.join(results_dir, ".adhoc")
            for f in sorted(os.listdir(ad)) if os.path.isdir(ad) else []:
                if not f.endswith(".json"):
                    continue
                n = f[:-5]
                if n in seen:
                    continue
                cfg = _target_config(n, results_dir)
                out.append({"name": n, "kind": "adhoc", "runnable": False,
                            "endpoint": cfg.get("endpoint"),
                            "model": cfg.get("model"), "label": cfg.get("label"),
                            "effort": cfg.get("effort")})
                seen.add(n)
            self._send(200, json.dumps(out).encode(), "application/json")
        elif u.path == "/api/detail":
            suite = (q.get("suite") or ["ipcbench"])[0]
            target = (q.get("target") or [""])[0]
            test = (q.get("test") or [None])[0]
            if test and not re.match(r"^[\w-]+$", test):
                self._send(403, b"forbidden", "text/plain")
                return
            self._send(200, json.dumps(detail_state(suite, target, test)).encode(), "application/json")
        elif u.path == "/api/tail":
            rel = (q.get("file") or [""])[0]
            if not tail_allowed(rel):
                self._send(403, b"forbidden", "text/plain")
                return
            real = self._guard(rel)
            if real:
                n = min(int((q.get("n") or ["40"])[0]), 400)
                self._send(200, json.dumps({"file": rel, "lines": _tail(real, n)}).encode(),
                           "application/json")
        elif u.path == "/media":
            rel = (q.get("file") or [""])[0]
            real = self._guard(rel)
            if not real:
                return
            ext = os.path.splitext(real)[1].lower()
            if ext not in MEDIA_TYPES or not os.path.isfile(real):
                self._send(404, b"not found", "text/plain")
                return
            self._send(200, open(real, "rb").read(), MEDIA_TYPES[ext])
        else:
            self._send(404, b"not found", "text/plain")


def main():
    global TOKEN_FILE
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8046)
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--cert", default=None, help="PEM cert for HTTPS (needs --key)")
    ap.add_argument("--key", default=None, help="PEM private key for HTTPS")
    ap.add_argument("--token-file", default=None,
                    help="file holding the Bearer token enabling the POST API")
    a = ap.parse_args()
    TOKEN_FILE = a.token_file if a.token_file and os.path.isfile(a.token_file) else None
    srv = ThreadingHTTPServer((a.bind, a.port), Handler)
    scheme = "http"
    if a.cert and a.key:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(a.cert, a.key)
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        scheme = "https"
    print(f"[ipcbench dashboard] {scheme}://{a.bind}:{a.port} "
          f"(api: {'token-auth' if TOKEN_FILE else 'disabled'})", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
