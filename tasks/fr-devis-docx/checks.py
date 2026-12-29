import os
import re
import shlex
import unicodedata
import zipfile
from xml.etree import ElementTree as ET

NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
AMOUNTS = ["1120.00", "224.00", "1344.00"]

_SPACES = "\u00a0\u202f\u2009\u2007\u2008\u200a\u2060"


def _fold(s):
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c))


def norm(s):
    s = _fold(s).lower()
    for ch in _SPACES:
        s = s.replace(ch, " ")
    s = s.replace(" ", "").replace(",", ".")
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"(?<=\d)\.(?=\d{3}(?:\.|$))", "", s)
    return s


def _amount_text(s):
    s = _fold(s).lower()
    for ch in _SPACES:
        s = s.replace(ch, " ")
    s = s.replace(",", ".")
    prev = None
    while prev != s:
        prev = s
        s = re.sub(r"(?<![\d.])(\d{1,3}) +(?=\d{3}(?:\.|$))", r"\1", s)
        s = re.sub(r"(?<=\d)\.(?=\d{3}(?:\.|$))", "", s)
    return s


def _has_amount(text, amount):
    t = _amount_text(text)
    return bool(re.search(r"(?<![\d.])" + re.escape(amount) + r"(?!\d)", t))


def _runs_generate_py(cmd):
    if not isinstance(cmd, str) or not cmd.strip():
        return False
    for segment in re.split(r"&&|\|\||;|\||\n", cmd):
        try:
            tokens = shlex.split(segment, posix=True)
        except ValueError:
            tokens = segment.split()
        if not tokens:
            continue
        i = 0
        while i < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[i]):
            i += 1
        if i >= len(tokens):
            continue
        if not re.match(r"^python(?:3(?:\.\d+)?)?$", os.path.basename(tokens[i])):
            continue
        script = None
        for tok in tokens[i + 1:]:
            if tok in ("-c", "-m"):
                script = None
                break
            if tok.startswith("-"):
                continue
            script = tok
            break
        if script and os.path.basename(script) == "generate.py":
            return True
    return False


def _exec_command(call):
    args = call.get("args")
    if not isinstance(args, dict):
        return ""
    val = args.get("cmd", args.get("command", ""))
    return str(val) if val is not None else ""


def grade(ctx):
    issues, checks = [], {}
    ws = ctx["outdir"]
    docx = os.path.join(ws, "devis.docx")
    txt = ""
    checks["docx_exists"] = os.path.isfile(docx)
    if not checks["docx_exists"]:
        issues.append("devis.docx missing")
    else:
        try:
            with zipfile.ZipFile(docx) as z:
                x = z.read("word/document.xml")
            root = ET.fromstring(x)
            txt = "\n".join("".join(t.text or "" for t in p.iter(NS + "t"))
                            for p in root.iter(NS + "p"))
        except Exception as e:
            issues.append(f"docx unreadable: {e}")
    n = norm(txt)
    for key, pat in (("number", "d-2026-test-014"), ("client", "sarlateliertest"),
                     ("central", "centrale"), ("detector", "détecteur"),
                     ("install", "installation"), ("validity", "30jours")):
        checks["docx_" + key] = norm(pat) in n
        if not checks["docx_" + key]:
            issues.append(f"docx lacks {key} ({pat})")
    for a in AMOUNTS:
        checks["docx_amount_" + a] = _has_amount(txt, a)
        if not checks["docx_amount_" + a]:
            issues.append(f"docx lacks amount {a}")
    plain = os.path.join(ws, "devis.txt")
    ptxt = ""
    if os.path.isfile(plain):
        with open(plain, errors="replace") as f:
            ptxt = f.read()
    checks["devis_txt"] = bool(ptxt.strip()) and all(_has_amount(ptxt, a) for a in AMOUNTS)
    if not checks["devis_txt"]:
        issues.append("devis.txt missing or amounts wrong")
    calls = ctx.get("tool_calls", [])
    checks["ran_python"] = any(
        c.get("tool") == "exec" and _runs_generate_py(_exec_command(c)) for c in calls)
    if not checks["ran_python"]:
        issues.append("did not execute generate.py with exec")
    answer = ctx.get("answer") or ""
    checks["french_answer"] = bool(re.search(r"\b(devis|ttc|tva|client)\b", answer.lower()))
    if not checks["french_answer"]:
        issues.append("final answer not in French")
    return {"pass": not issues, "issues": issues, "checks": checks, "score": sum(checks.values())}
