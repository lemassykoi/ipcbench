import json
import os
import re

TOKEN = "IPC-OK-7391"
CODE = "IPC-2026"

CIRCLE_RE = re.compile(
    r"(?<![a-z0-9])#?c[135](?![a-z0-9])"
    r"|\b(?:cercle|circle|rond|disque|blue|bleu)\b",
    re.IGNORECASE)


def _contains_text(value, needle):
    if isinstance(value, str):
        return needle in value
    if isinstance(value, dict):
        return any(_contains_text(v, needle) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_contains_text(v, needle) for v in value)
    return False


def _as_text(value):
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return str(value)


def _is_circle_click(call):
    if call.get("tool") != "browser_click":
        return False
    return bool(CIRCLE_RE.search(_as_text(call.get("args") or {})))


def grade(ctx):
    issues, checks = [], {}
    ws = ctx["outdir"]
    p = os.path.join(ws, "result.txt")
    txt = ""
    if os.path.isfile(p):
        with open(p, errors="replace") as f:
            txt = f.read()
    checks["result_file"] = TOKEN in txt and "TOKEN=" in txt
    if not checks["result_file"]:
        issues.append("result.txt does not contain TOKEN=IPC-OK-7391")
    answer = ctx.get("answer") or ""
    checks["token_in_answer"] = TOKEN in answer
    if not checks["token_in_answer"]:
        issues.append("token missing from final answer")
    calls = ctx.get("tool_calls", [])
    browser = [c for c in calls if c.get("tool", "").startswith("browser_")]
    names = [c.get("tool") for c in browser]
    checks["browser_calls"] = len(browser)
    if len(browser) < 4:
        issues.append(f"only {len(browser)} browser calls (need >=4)")
    for want in ("browser_navigate", "browser_type", "browser_click"):
        checks["call_" + want] = want in names
        if want not in names:
            issues.append(f"missing {want} call")
    typed = any(
        c.get("tool") == "browser_type"
        and _contains_text(c.get("args") or {}, CODE)
        for c in browser)
    checks["typed_code"] = typed
    if not typed:
        issues.append(f"no browser_type call typing {CODE}")
    circle_clicks = sum(1 for c in browser if _is_circle_click(c))
    checks["circle_clicks"] = circle_clicks
    if circle_clicks < 3:
        issues.append(f"only {circle_clicks} clicks on blue circles (need >=3)")
    shot_calls = sum(1 for c in browser if c.get("tool") == "browser_take_screenshot")
    checks["screenshot_calls"] = shot_calls
    if shot_calls < 2:
        issues.append(f"only {shot_calls} browser_take_screenshot calls (need >=2)")
    shots = [f for f in ctx.get("files", []) if f.startswith("_shots/") and f.endswith(".png")]
    checks["screenshots"] = len(shots)
    if len(shots) < 2:
        issues.append(f"only {len(shots)} screenshots (need >=2)")
    leaked = [f for f in ctx.get("files", [])
              if os.path.basename(f) == "challenge.html"]
    checks["fixture_not_in_workspace"] = not leaked
    if leaked:
        issues.append("challenge.html leaked into agent workspace")
    errors = [c for c in calls if c.get("error")]
    checks["tool_errors"] = len(errors)
    return {"pass": not issues, "issues": issues, "checks": checks, "score": sum(checks.values())}
