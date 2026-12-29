#!/usr/bin/env python3
"""Build REPORT.md from GRADES.json + metrics.jsonl (per-task pass/fail, tok/s, turns)."""
import json
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from engine import HISTORY_TARGETS, LABEL, TARGETS
from runner import load_tasks

TASKS = {c["id"]: c for c in load_tasks()}

# Canonical targets in display order: active configured lanes first, then
# historical baselines. Tests monkeypatch this list (or canonical_targets()).
TARGET_ORDER = ([t for t in TARGETS if t not in HISTORY_TARGETS]
                + [t for t in TARGETS if t in HISTORY_TARGETS])


def med(vals):
    vals = [v for v in vals if isinstance(v, (int, float))]
    return round(statistics.median(vals), 1) if vals else None


def output_tps_of(row):
    """Display throughput: output_tps when present, else legacy decode_tps.

    Legacy rows (before F17) stored end-to-end throughput in decode_tps for
    scenario/agent and ~= output for single, so decode_tps is the best fallback.
    """
    if not isinstance(row, dict):
        return None
    v = row.get("output_tps")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    v = row.get("decode_tps")
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return v
    return None


def results_path(*parts):
    return os.path.join(HERE, "results", *parts)


def read_json(path):
    if not os.path.isfile(path):
        return None
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return None


def valid_grades(grades):
    """A GRADES.json is usable only if it parses and has a non-empty tests map."""
    return (isinstance(grades, dict)
            and isinstance(grades.get("tests"), dict)
            and bool(grades["tests"]))


def disp(t):
    """Display name: configured LABEL, else an ad-hoc one-shot spec label."""
    if t in LABEL:
        return LABEL[t]
    spec = read_json(results_path(".adhoc", t + ".json"))
    if isinstance(spec, dict) and spec.get("label"):
        return spec["label"]
    return t


def load(target):
    d = results_path(target)
    rows = {}
    p = os.path.join(d, "metrics.jsonl")
    if os.path.isfile(p):
        for line in open(p):
            try:
                r = json.loads(line)
                rows[r["test"]] = r
            except Exception:
                pass
    g = read_json(os.path.join(d, "GRADES.json"))
    grades = g if valid_grades(g) else None
    return rows, grades


def result_dirs():
    root = results_path()
    if not os.path.isdir(root):
        return []
    return sorted(d for d in os.listdir(root)
                  if not d.startswith(".") and os.path.isdir(os.path.join(root, d)))


def canonical_targets():
    """Configured targets with a valid GRADES.json, in TARGET_ORDER."""
    return [t for t in TARGET_ORDER if load(t)[1] is not None]


def verdict(g):
    if not g:
        return "—"
    return {"pass": "✅", "partial": "⚠️", "fail": "❌"}.get(g.get("verdict"), "—")


def retry_markers(runs, rows=None):
    """Display markers for reempty-retried runs (empty string if none)."""
    rows = rows or {}
    markers = []
    for r in runs or []:
        if not r.get("re"):
            continue
        mode = r.get("re_mode")
        if not mode:
            row = rows.get(r.get("run")) or {}
            mode = row.get("re_mode")
        if mode in ("no_think", "reasoning"):
            m = "↻" + mode
        elif mode:
            m = "↻" + str(mode)
        else:
            m = "↻retry"
        if m not in markers:
            markers.append(m)
    return " · " + " ".join(markers) if markers else ""


def _is_full_suite(grades):
    test_ids = set(grades.get("tests") or {})
    task_ids = set(TASKS)
    return bool(task_ids) and test_ids >= task_ids


def _effort_from_extra(extra):
    if not isinstance(extra, dict):
        return ""
    if extra.get("reasoning_effort"):
        return str(extra["reasoning_effort"])
    ctk = extra.get("chat_template_kwargs")
    if isinstance(ctk, dict) and ctk.get("reasoning_effort"):
        return str(ctk["reasoning_effort"])
    return "custom" if extra else "default"


def _date_of(*values):
    for v in values:
        if isinstance(v, str) and len(v) >= 10:
            return v[:10]
    return "—"


def _cell(value):
    return str(value).replace("|", "\\|").replace("\n", " ").strip() or "—"


def _experiment(target, grades, oneshot, spec):
    tests = grades["tests"]
    label = ((oneshot or {}).get("label") or (spec or {}).get("label")
             or target)
    model = (spec or {}).get("model") or (oneshot or {}).get("model") or ""
    endpoint = (spec or {}).get("base") or (oneshot or {}).get("endpoint") or ""
    model_ep = " @ ".join(x for x in (model, endpoint) if x) or "—"
    effort = (oneshot or {}).get("effort")
    if not effort or effort == "custom":
        effort = _effort_from_extra((spec or {}).get("extra")) or effort or "—"
    date = _date_of((spec or {}).get("ts"), (oneshot or {}).get("ts"))
    counts = {"pass": 0, "partial": 0, "fail": 0}
    runs = 0
    for t in tests.values():
        runs += len(t.get("runs") or [])
        v = t.get("verdict")
        if v in counts:
            counts[v] += 1
    return {"slug": target, "label": label, "model_ep": model_ep,
            "effort": effort, "runs": runs, "tasks": len(tests),
            "pass": counts["pass"], "partial": counts["partial"],
            "fail": counts["fail"], "date": date}


def collect_experiments(canonical):
    """Classify non-canonical result dirs into experiments / omitted buckets."""
    canon = set(canonical)
    experiments, omitted_incomplete, omitted_subset = [], [], []
    for d in result_dirs():
        if d in canon:
            continue
        _rows, grades = load(d)
        if not grades:
            omitted_incomplete.append(d)
            continue
        oneshot = read_json(results_path(d, "oneshot.json"))
        if not isinstance(oneshot, dict):
            oneshot = None
        failed = os.path.isfile(results_path(d, ".failed"))
        failed_step = oneshot.get("failed_step") if oneshot else None
        if failed or failed_step is not None:
            omitted_incomplete.append(d)
            continue
        complete = os.path.isfile(results_path(d, ".complete"))
        oneshot_ok = oneshot is not None and failed_step is None
        if not complete and not oneshot_ok:
            omitted_incomplete.append(d)
            continue
        if not _is_full_suite(grades):
            omitted_subset.append(d)
            continue
        spec = read_json(results_path(".adhoc", d + ".json"))
        if not isinstance(spec, dict):
            spec = None
        experiments.append(_experiment(d, grades, oneshot, spec))
    experiments.sort(key=lambda e: (e["date"], e["slug"]), reverse=True)
    return experiments, omitted_incomplete, omitted_subset


def main(argv=None):
    if argv is None:
        argv = sys.argv[1:]
    all_mode = "--all" in argv
    if all_mode:
        targets = result_dirs()
    else:
        targets = canonical_targets()
    data = {t: load(t) for t in targets}
    L = ["# ipcbench — real-work agent benchmark",
         f"_seed 42 · temp 0 · runs/task vary by target · {time.strftime('%F %H:%M')}_\n",
         "## Per-task results\n"]
    if targets:
        L += ["| Task | Category | " + " | ".join(_cell(disp(t)) for t in targets) + " |",
              "|---|---|" + "---|" * len(targets)]
        for tid, cfg in TASKS.items():
            cells = []
            for t in targets:
                rows, grades = data[t]
                g = grades["tests"].get(tid) if grades else None
                c = verdict(g)
                runs = g["runs"] if g else []
                tps = med([output_tps_of(r) for r in runs])
                turns = med([r["turns"] for r in runs])
                tools = med([r["tool_calls"] for r in runs])
                bad = any(r.get("degenerate") for r in runs)
                cells.append(f"{c} {tps or '—'} t/s · {turns or 0}r · {tools or 0} tools"
                             + (" · ⚠output" if bad else "")
                             + retry_markers(runs, rows))
            L.append(f"| `{tid}` | {cfg['category']} | " + " | ".join(cells) + " |")
    else:
        L.append("_No canonical targets with a valid `GRADES.json`._")
    L += ["\nLegend: ✅ all runs pass · ⚠️ mixed · ❌ all runs fail · ⚠output = empty/malformed output seen · ↻no_think / ↻reasoning / ↻retry = reempty retry with different effort (no_think first, else base reasoning) · t/s = output tokens/s (end-to-end, includes tool time for agent/scenario); decode_tps in metrics.jsonl is pure generation rate.",
          "\n## Summary\n"]
    if targets:
        L += ["| Target | Pass | Partial | Fail | Runs | Median output tok/s |",
              "|---|---|---|---|---|---|"]
        for t in targets:
            rows, grades = data[t]
            s = grades.get("summary", {}) if grades else {}
            graded_runs = [r for test in ((grades or {}).get("tests") or {}).values()
                           for r in (test.get("runs") or [])]
            tps = med([output_tps_of(r) for r in graded_runs])
            L.append(f"| {_cell(disp(t))} | {s.get('pass', 0)} | {s.get('partial', 0)} | "
                     f"{s.get('fail', 0)} | {len(rows)} | {tps or '—'} |")
    else:
        L.append("_No canonical targets._")

    if not all_mode:
        experiments, omitted_incomplete, omitted_subset = collect_experiments(targets)
        L += ["\n## Experiment runs (one-shot)\n"]
        if experiments:
            L += ["_Complete ad-hoc one-shot runs covering all tasks (not canonical targets)._\n",
                  "| Label | Model / endpoint | Effort | Runs / tasks | Pass / Partial / Fail | Date |",
                  "|---|---|---|---|---|---|"]
            for e in experiments:
                L.append(
                    f"| {_cell(e['label'])} | {_cell(e['model_ep'])} | "
                    f"{_cell(e['effort'])} | {e['runs']} / {e['tasks']} | "
                    f"{e['pass']} / {e['partial']} / {e['fail']} | {_cell(e['date'])} |")
        else:
            L.append("_No complete full-suite experiment runs._")
        L.append(f"\n_{len(omitted_incomplete)} incomplete/aborted dirs omitted "
                 f"(missing/invalid GRADES, failed run, or no completion marker)_ · "
                 f"_{len(omitted_subset)} subset/partial-suite experiment runs omitted "
                 f"(not all tasks)_")

    L += ["\n## Method\n",
          "- Shared task definitions, but runs/task vary by target (including one-shot subset targets) and engine settings are target-specific: reasoning-effort presets differ per engine, not one uniform production effort.\n",
          "- The per-task matrix and summary include only configured targets with a valid `GRADES.json` (active lanes first, then historical baselines); ad-hoc experiments are listed separately.\n",
          "- Empty/short single-mode outputs are retried by `reempty.py` with a different effort: `no_think` first, falling back to the engine's normal reasoning; retried cells are marked ↻ (↻no_think / ↻reasoning / ↻retry) and retries count in the verdict.\n",
          "- Verdicts: ✅ all runs pass · ⚠️ mixed · ❌ all runs fail.\n",
          "- Throughput: per-task t/s and the Summary's \"Median output tok/s\" are end-to-end output tokens/s (completion tokens / wall time; for agent/scenario this includes tool/MCP/Blender time). `decode_tps` in metrics.jsonl is the pure generation rate across model calls.\n",
          "- Objective graders only (`tasks/<id>/checks.py`), no LLM judge.\n"]
    digests = []
    for t in targets:
        _rows, grades = data[t]
        digest = ((grades or {}).get("grader") or {}).get("checks_digest")
        if digest:
            digests.append(digest)
    if targets and len(digests) == len(targets) and len(set(digests)) == 1:
        L.append(f"- Grader checks digest (canonical targets): `{digests[0][:16]}`.\n")
    L += ["- `online_search` uses the real Tavily MCP; Blender and Playwright use real MCP sessions.\n",
          "- Details, traces and screenshots are available in the shipped dashboard (`dashboard/`).\n"]
    open(os.path.join(HERE, "REPORT.md"), "w").write("\n".join(L) + "\n")
    print("\n".join(L))


if __name__ == "__main__":
    main()
