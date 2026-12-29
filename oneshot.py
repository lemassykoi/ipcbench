#!/usr/bin/env python3
"""One-shot bench series against an arbitrary OpenAI-compatible endpoint.

Writes an ad-hoc target spec under results/.adhoc/<slug>.json (the API key is
NEVER stored — it is read from the environment variable named by --key-env)
and runs the standard chain: runner -> reempty -> grade -> report.
The run lands in results/<slug>/ so it shows up as a column in the dashboard
and REPORT.md like any configured target.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import bench_lock

# Engine-specific thinking-parameter presets (the body keys vLLM/Strata lanes expect)
# plus the OpenAI-standard form and a raw-JSON escape hatch.
EFFORT = {
    "xhigh": {"chat_template_kwargs": {"reasoning_effort": "xhigh"}},
    "high": {"chat_template_kwargs": {"reasoning_effort": "high"}},
    "no_think": {"chat_template_kwargs": {"reasoning_effort": "no_think"},
                 "reasoning_effort": "no_think"},
    "standard": {"reasoning_effort": "high"},
    "default": {},
    "custom": {},
}

SLUG_MAX_LEN = 128
SLUG_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")


def validate_slug(slug):
    """Return True iff slug is a safe results-dir name.

    Accepts 1..128 ASCII chars starting with an alphanumeric, followed by
    alphanumerics/dot/underscore/hyphen, and never containing ``..``.
    Rejects non-strings, path separators, whitespace, control chars, and
    leading dots/dashes/underscores.
    """
    if not isinstance(slug, str):
        return False
    if not slug or len(slug) > SLUG_MAX_LEN:
        return False
    if ".." in slug:
        return False
    return SLUG_RE.fullmatch(slug) is not None


def _safe_result_paths(base, slug):
    """Return (adhoc_dir, spec_path, result_dir) confined under base/results.

    Raises ValueError if slug is invalid or any resolved path escapes the
    results root (e.g. via '..' or a symlink).
    """
    if not validate_slug(slug):
        raise ValueError(f"invalid slug {slug!r}")
    results_root = os.path.realpath(os.path.join(base, "results"))
    adir = os.path.join(base, "results", ".adhoc")
    spec_path = os.path.join(adir, slug + ".json")
    result_dir = os.path.join(base, "results", slug)
    for path in (spec_path, result_dir):
        resolved = os.path.realpath(path)
        try:
            inside = (os.path.commonpath([results_root, resolved]) == results_root
                      and resolved != results_root)
        except ValueError:
            inside = False
        if not inside:
            raise ValueError(f"slug path escapes results dir: {slug!r}")
    return adir, spec_path, result_dir


def make_slug(label):
    base = re.sub(r"[^a-z0-9]+", "-", (label or "").lower()).strip("-")[:40]
    stamp = time.strftime("%m%d-%H%M")
    return f"{base}-{stamp}" if base else f"oneshot-{stamp}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--label", required=True, help="human name for this one-shot series")
    ap.add_argument("--endpoint", required=True, help="OpenAI-compatible base URL (…/v1)")
    ap.add_argument("--model", required=True)
    ap.add_argument("--key-env", default="IPC_ONESHOT_KEY",
                    help="environment variable holding the API key")
    ap.add_argument("--effort", choices=sorted(EFFORT), default="high")
    ap.add_argument("--extra-json", default=None,
                    help="raw JSON object merged into every request body")
    ap.add_argument("--tasks", default="all", help="comma-separated task ids or 'all'")
    ap.add_argument("--runs", type=int, default=2, choices=(1, 2, 3))
    ap.add_argument("--sample-host", default=None,
                    help="optional ssh host for GPU/RAM sampling")
    ap.add_argument("--slug", default=None, help="fix the results dir name (API-provided)")
    a = ap.parse_args()

    if not re.match(r"^https?://[\w.:@/\[\]-]+$", a.endpoint):
        sys.exit("invalid endpoint (must be http(s)://…, no spaces or shell metachars)")
    if not os.environ.get(a.key_env, "").strip():
        sys.exit(f"missing API key in env {a.key_env}")
    extra = dict(EFFORT[a.effort])
    if a.extra_json:
        try:
            obj = json.loads(a.extra_json)
            assert isinstance(obj, dict)
        except Exception as e:
            sys.exit(f"--extra-json must be a JSON object: {e}")
        extra.update(obj)

    slug = a.slug if a.slug is not None else make_slug(a.label)
    if not validate_slug(slug):
        sys.exit(f"invalid slug {slug!r}: must be 1-{SLUG_MAX_LEN} chars matching "
                 "[A-Za-z0-9][A-Za-z0-9._-]*, no '..'")
    try:
        _safe_result_paths(HERE, slug)
    except ValueError as e:
        sys.exit(f"invalid slug: {e}")
    lock_fd = None
    if not bench_lock.skip_if_inherited():
        try:
            lock_fd = bench_lock.acquire()
        except bench_lock.LockBusy as e:
            print(f"oneshot: {e}", file=sys.stderr)
            return 1
    try:
        return _run_locked(a, extra, slug)
    finally:
        if lock_fd is not None:
            bench_lock.release(lock_fd)


def _run_locked(a, extra, slug):
    try:
        adir, spec_path, d = _safe_result_paths(HERE, slug)
    except ValueError as e:
        sys.exit(f"invalid slug: {e}")
    os.makedirs(adir, exist_ok=True)
    spec = {"base": a.endpoint, "model": a.model, "key_env": a.key_env,
            "extra": extra, "sample_host": a.sample_host,
            "label": f"{a.label} — {a.model} (one-shot {time.strftime('%F %T')})",
            "ts": time.strftime("%F %T")}
    with open(spec_path, "w") as f:
        json.dump(spec, f, indent=1)

    os.makedirs(d, exist_ok=True)
    # A rerun of the same slug must never inherit a stale completion marker
    # from an earlier run; it is written again only if every step succeeds.
    for marker in (".complete", ".failed"):
        try:
            os.remove(os.path.join(d, marker))
        except FileNotFoundError:
            pass
    for sub in ("transcripts", "traces", "workspaces"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    runner_cmd = [sys.executable, "runner.py", "--target", slug, "--runs", str(a.runs)]
    if a.tasks and a.tasks != "all":
        runner_cmd += ["--only", a.tasks]
    steps = [("runner", runner_cmd),
             ("reempty", [sys.executable, "reempty.py", "--target", slug]),
             ("grade", [sys.executable, "grade.py", "--target", slug]),
             ("report", [sys.executable, "report.py"])]
    failed = None
    env = {**os.environ, "BENCH_LOCK_HELD": "1"}
    for name, cmd in steps:
        with open(os.path.join(d, name + ".log"), "w") as lg:
            r = subprocess.run(cmd, cwd=HERE, stdout=lg, stderr=subprocess.STDOUT,
                               env=env)
        if r.returncode:
            failed = name
            break

    with open(os.path.join(d, "oneshot.json"), "w") as f:
        json.dump({"slug": slug, "label": a.label, "endpoint": a.endpoint, "model": a.model,
                   "effort": a.effort, "runs": a.runs, "tasks": a.tasks, "failed_step": failed,
                   "ts": time.strftime("%F %T")},
                  f, indent=1)
    if failed is None:
        with open(os.path.join(d, ".complete"), "w") as f:
            f.write(f"RUN_COMPLETE {slug} {time.strftime('%F_%T')}\n")
    else:
        with open(os.path.join(d, ".failed"), "w") as f:
            json.dump({"slug": slug, "failed_step": failed,
                       "ts": time.strftime("%F %T")}, f, indent=1)
    print(slug, "ONESHOT_DONE" if not failed else f"ONESHOT_FAILED@{failed}", flush=True)
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
