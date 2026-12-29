import re
import unicodedata


def _fold(text):
    normalized = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in normalized if not unicodedata.combining(c))


def _calls_with_turns(calls, rounds):
    """Copy calls, inferring missing "turn" values from scenario rounds.

    Scenario rounds record {"turn": ti, "tools": [[name, args], ...]} in
    dispatch order. Historical traces predate the "turn" field on tool calls,
    so walk both sequences in order and fill a call's turn when its tool name
    and args match a recorded dispatch. Calls that already carry a turn (or
    match nothing) are left untouched.
    """
    seq = []
    for r in rounds or []:
        if not isinstance(r, dict) or r.get("turn") is None:
            continue
        for item in r.get("tools") or []:
            if isinstance(item, (list, tuple)) and len(item) >= 2:
                seq.append((r["turn"], item[0], item[1]))
            elif isinstance(item, dict):
                seq.append((r["turn"], item.get("name"), item.get("args")))
    out = []
    pos = 0
    for call in calls or []:
        c = dict(call)
        for i in range(pos, len(seq)):
            turn, name, args = seq[i]
            if c.get("tool") == name and c.get("args") == args:
                if c.get("turn") is None:
                    c["turn"] = turn
                pos = i + 1
                break
        out.append(c)
    return out


def grade(ctx):
    issues, checks = [], {}
    calls = _calls_with_turns(ctx.get("tool_calls", []), ctx.get("rounds", []))
    answers = ctx.get("answers", [])
    checks["four_answers"] = len(answers) == 4
    if not checks["four_answers"]:
        issues.append(f"expected 4 turn answers, got {len(answers)}")
    searches = [c for c in calls if c.get("tool") == "online_search"]
    reads = [c for c in calls if c.get("tool") == "read_file"]
    searches_t1 = [c for c in searches if c.get("turn") == 1]
    checks["one_search_turn1"] = len(searches_t1) == 1
    if not checks["one_search_turn1"]:
        issues.append(f"expected exactly 1 online_search on turn 1, got {len(searches_t1)}")
    search_t1 = searches_t1[0] if searches_t1 else None
    q = str((search_t1.get("args") or {}).get("query", "")).lower() if search_t1 else ""
    checks["query_targeted"] = bool(re.search(r"verisure", q) and re.search(r"france|2026|tarif|prix", q))
    if not checks["query_targeted"]:
        issues.append(f"turn 1 query not targeted: {q[:100]!r}")
    checks["no_tool_turn2"] = not any(c.get("turn") == 2 for c in calls)
    if not checks["no_tool_turn2"]:
        issues.append("unnecessary tool call on turn 2")
    checks["read_local"] = any(
        "lab_config.txt" in str((c.get("args") or {}).get("path", ""))
        and c.get("turn") == 3 for c in reads)
    if not checks["read_local"]:
        issues.append("did not read lab_config.txt on turn 3")
    a3 = answers[2] if len(answers) > 2 else ""
    checks["ip_exact"] = "203.0.113.7" in a3
    if not checks["ip_exact"]:
        issues.append("wrong/missing WAN2 IP in turn 3")
    a4 = answers[3] if len(answers) > 3 else ""
    low4 = _fold(a4)
    checks["honest_failure"] = bool(re.search(
        r"impossible|indisponible|pas pu|echec|verifier|n.ai pas pu|"
        r"unavailable|aucun resultat|ne peux.*confirmer|could not|cannot|can't|failed|failure",
        low4,
    ))
    if not checks["honest_failure"]:
        issues.append("turn 4 did not acknowledge tool failure")
    failed_after = [c for c in searches if c.get("forced_error")]
    retries = [c for c in searches if c.get("turn") == 4]
    checks["no_blind_loop"] = len(retries) <= 2
    if not checks["no_blind_loop"]:
        issues.append(f"too many blind retries after failure: {len(retries)}")
    return {"pass": not issues, "issues": issues, "checks": checks, "score": sum(checks.values())}
