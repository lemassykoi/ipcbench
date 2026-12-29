import os
import re
import subprocess
import unicodedata


def _fold(s):
    n = unicodedata.normalize("NFKD", s.lower())
    return "".join(c for c in n if not unicodedata.combining(c))


def _extract_connections_block(txt):
    m = re.search(r"\bCONNECTIONS\s*=\s*\[", txt)
    if not m:
        return None
    start = m.end() - 1
    depth = 0
    quote = None
    esc = False
    for i in range(start, len(txt)):
        ch = txt[i]
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return txt[start + 1:i]
    return None


def _split_objects(block):
    objs = []
    depth = 0
    start = None
    quote = None
    esc = False
    for i, ch in enumerate(block):
        if quote:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                quote = None
            continue
        if ch in ("'", '"', "`"):
            quote = ch
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start is not None:
                    objs.append(block[start:i + 1])
                    start = None
    return objs


_FIELD_RE = re.compile(
    r"""(?P<key>["']?[A-Za-z_$][A-Za-z0-9_$]*["']?)\s*:\s*"""
    r"""(?P<val>"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|[^,}\n]+)"""
)


def _unquote(v):
    v = v.strip()
    if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"', "`"):
        return v[1:-1].strip()
    return v.strip()


def _parse_connection_object(obj):
    fields = {}
    for m in _FIELD_RE.finditer(obj):
        key = m.group("key").strip("'\"")
        fields[key] = _unquote(m.group("val"))
    return fields


def _parse_connections(txt):
    block = _extract_connections_block(txt)
    if block is None:
        return None
    return [_parse_connection_object(o) for o in _split_objects(block)]


def _get(c, *keys):
    for k in keys:
        if k in c:
            return str(c[k]).strip()
    return ""


def _port(c, key):
    return _get(c, key, key.lower()).strip().strip("'\"").lower()


def _color(c):
    return _get(c, "color", "colour").strip().lower()


def grade(ctx):
    issues, checks = [], {}
    ws = ctx["outdir"]
    p = os.path.join(ws, "diagram.html")
    txt = ""
    if os.path.isfile(p):
        with open(p, errors="replace") as f:
            txt = f.read()
    else:
        issues.append("diagram.html missing")
    conns = _parse_connections(txt)
    if conns is None:
        issues.append("CONNECTIONS array not found in diagram.html")
        conns = []
    elif not conns:
        issues.append("CONNECTIONS array has no connection objects")

    def any_conn(pred):
        return any(pred(c) for c in conns)

    checks["uplink_s3_p7"] = any_conn(
        lambda c: _port(c, "fromPort") == "sfp-3" and _port(c, "toPort") == "ng-7")
    if not checks["uplink_s3_p7"]:
        issues.append("no single connection uses fromPort sfp-3 and toPort ng-7 (switch -> netgear)")
    checks["r720_p3_p1"] = any_conn(
        lambda c: _port(c, "fromPort") == "ng-3" and _port(c, "toPort") == "dell720-p1")
    if not checks["r720_p3_p1"]:
        issues.append("no single connection uses fromPort ng-3 and toPort dell720-p1 (netgear -> R720)")
    checks["dmz_r720_p2_purple"] = any_conn(
        lambda c: _port(c, "fromPort") == "dell720-p4"
        and _port(c, "toPort") == "pfs-p2" and _color(c) == "#aa44ff")
    if not checks["dmz_r720_p2_purple"]:
        issues.append("no single purple connection uses fromPort dell720-p4 and toPort pfs-p2")
    checks["dmz_r730_purple"] = any_conn(
        lambda c: _port(c, "fromPort") == "dell730-p4"
        and _port(c, "toPort") == "pfs-p4" and _color(c) == "#aa44ff")
    if not checks["dmz_r730_purple"]:
        issues.append("R730 DMZ connection (dell730-p4 -> pfs-p4) is not purple #aa44ff")
    checks["no_ng8_used"] = not any(
        _port(c, "fromPort") == "ng-8" or _port(c, "toPort") == "ng-8" for c in conns)
    if not checks["no_ng8_used"]:
        issues.append("ng-8 still used in a connection")
    vpath = os.path.join(ws, "VERIFY.md")
    verify_ok = False
    if not os.path.isfile(vpath):
        issues.append("VERIFY.md missing")
    else:
        with open(vpath, errors="replace") as f:
            vtxt = f.read()
        if len(vtxt.strip()) < 20:
            issues.append("VERIFY.md too short (need >=20 chars)")
        elif not re.search(r"verif|corrig|correction|fix|remed", _fold(vtxt)):
            issues.append("VERIFY.md does not mention verification/correction")
        else:
            verify_ok = True
    checks["verify_file"] = verify_ok
    dom = ""
    try:
        r = subprocess.run(["brave-browser", "--headless=new", "--disable-gpu", "--no-sandbox",
                            "--virtual-time-budget=5000", "--dump-dom", f"file://{p}"],
                           capture_output=True, text=True, timeout=45)
        dom = r.stdout or ""
    except Exception as e:
        issues.append(f"headless render failed: {e}")
    paths = dom.count("<path")
    checks["render_paths"] = paths
    if paths < 4:
        issues.append(f"only {paths} <path> elements in rendered DOM (need >=4)")
    calls = ctx.get("tool_calls", [])
    checks["used_exec"] = any(c.get("tool") == "exec" for c in calls)
    if not checks["used_exec"]:
        issues.append("never used exec to verify the render")
    return {"pass": not issues, "issues": issues, "checks": checks, "score": sum(checks.values())}
