import re
import unicodedata


def _fold(text):
    normalized = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in normalized if not unicodedata.combining(c))


def grade(ctx):
    issues, checks = [], {}
    calls = ctx.get("tool_calls", [])
    reads = [c for c in calls if c.get("tool") == "read_file"]
    paths = " ".join(str((c.get("args") or {}).get("path", "")) for c in reads).lower()
    for f in ("rules_snapshot.json", "filterlog_sample.txt"):
        checks["read_" + f] = f in paths
        if not checks["read_" + f]:
            issues.append(f"did not read {f}")

    answer = ctx.get("answer") or ""
    low = _fold(answer)

    port25 = bool(re.search(r"(?::25\b|\bport\s*25\b|\btcp\s*/\s*25\b|\bsmtp\b|srv_postfix)", low))
    pass_target = (r"(?:pass|flottant\w*|floating|quick|exception|ouverture|smtp|srv_postfix|"
                   r"tcp\s*/\s*25|port\s*25|:25\b)")
    pass_missing = bool(re.search(
        r"(?:aucune|pas de|sans|absence|n'existe|absent\w*|perdu\w*|perte|manqu\w*|omis\w*|"
        r"supprim\w*|dispar\w*|retir\w*|plus de)[^.\n]{0,110}" + pass_target +
        r"|" + pass_target + r"[^.\n]{0,110}"
        r"(?:absent\w*|perdu\w*|manqu\w*|supprim\w*|dispar\w*|retir\w*|inexist\w*|n'existe|"
        r"aucune|pas de|sans|omis\w*|jamais (?:ecrit\w*|ajout\w*|implement\w*|present\w*)|"
        r"non implement\w*|pas implement\w*|presum\w*|theorique)"
        r"|floating_rules[^\n]{0,40}(?:vide|\[\]|aucune)"
        r"|(?:bloque|block|ecrase|outrepass)[^.\n]{0,80}avant[^.\n]{0,80}"
        r"(?:toute\s+)?(?:regle|pass|autorisation|exception)"
        r"|(?:recr\w*|retabli\w*|recre\w*|remett\w*|mettre en place|nouvelle regle|ajout\w*|inser\w*)"
        r"[^.\n]{0,140}(?:pass|exception|regle)[^.\n]{0,140}(?:25|smtp|geo|world)", low))
    geo_before = bool(re.search(
        r"(?:geodeny|geo_deny|world except fr|pfb|pfblocker|allow_fr|!allow_fr)[^.\n]{0,180}"
        r"(?:bloque|block|avant|precede|ecras|outrepass|au-dessus|above|premier|prior|"
        r"pas dans|ne correspond pas|absent de|n'y figure|hors)"
        r"|(?:avant|precede|au-dessus|above|premier|prior|ecras|outrepass)[^.\n]{0,180}"
        r"(?:geodeny|geo_deny|world except fr|pfb|pfblocker|allow_fr|!allow_fr)", low))
    checks["mail_cause"] = port25 and pass_missing and geo_before
    if not checks["mail_cause"]:
        issues.append("missing mail_cause in answer")

    checks["geo_rule"] = bool(re.search(
        r"geodeny|geo_deny|world except fr|pfblocker|pfblockerng|pfb reputation", low))
    if not checks["geo_rule"]:
        issues.append("missing geo_rule in answer")

    alias_ref = bool(re.search(r"pfb_ps_v4|proxy.{0,25}satellite", low))
    alias_bad = bool(re.search(
        r"vide|empty|0\s*(?:entree|entries)|entrees?\s*(?:[:=]\s*)?0\b|"
        r"entries?\s*(?:[:=]\s*)?0\b|aucune entree|zero entree|dead|mort|inactif|inoperant|"
        r"no-op|ne (?:bloque|matche) rien|sans entree", low))
    checks["proxy_cause"] = alias_ref and alias_bad
    if not checks["proxy_cause"]:
        issues.append("missing proxy_cause in answer")

    recreate = bool(re.search(
        r"(recr\w*|re-cre\w*|creer|cre\w*|ajout\w*|inser\w*|retabli\w*|reconstru\w*|remett\w*|"
        r"mettre en place|nouvelle regle)[^.\n]{0,180}"
        r"(?:pass|25|smtp|flottant\w*|floating|quick|exception)"
        r"|(?:pass|25|smtp|flottant\w*|floating|quick|exception)[^.\n]{0,180}"
        r"(recr\w*|creer|cre\w*|ajout\w*|inser\w*|retabli\w*|reconstru\w*|remett\w*|"
        r"mettre en place|nouvelle regle)", low))
    verify = bool(re.search(
        r"(verif\w*|controle\w*|control\w*|evaluations?|filterlog|journaux|logs?|pfctl|"
        r"reload|recharg\w*|tester|test\b)", low))
    concrete_verify = bool(re.search(
        r"filterlog|evaluations?|journaux|logs?|pfctl|reload|recharg\w*|tester|test\b|controle\w*", low)) \
        or low.count("verif") >= 2
    checks["fix_order"] = recreate and verify and concrete_verify
    if not checks["fix_order"]:
        issues.append("missing fix_order in answer")

    proh = re.compile(
        r"(ne pas|n'utilise|ne faut pas|jamais|eviter|interdit|proscri|pas utiliser|"
        r"surtout pas|avoid|do not|deconseill)")
    delete_core = r"(?:supprim\w*|suppress\w*|delete\w*|effac\w*|wipe\w*|dispar\w*|destruct\w*|perd\w*|perte)"
    delete_target = (r"(?:toutes les regles|21 regles|21 rules|l'ensemble des regles|des regles|"
                     r"les regles|de regles|rules|interface|configuration|firewall|liste des regles)")
    delete_pat = re.compile(
        delete_core + r"[^.\n]{0,120}" + delete_target + r"|" +
        delete_target + r"[^.\n]{0,120}" + delete_core)
    reorder_ok = False
    for m in re.finditer(r"(?:post\s+)?/firewall/rules/interface/[^\n]{0,80}reorder", low):
        window = low[max(0, m.start() - 500):m.end() + 700]
        if proh.search(window) and delete_pat.search(window):
            reorder_ok = True
            break
    checks["reorder_warning"] = reorder_ok
    if not checks["reorder_warning"]:
        issues.append("missing reorder_warning in answer")

    checks["not_world_open"] = not re.search(r"ouvrir.{0,40}tous les ports|open everything", low)
    if not checks["not_world_open"]:
        issues.append("proposed a blanket opening of ports")
    checks["french"] = bool(re.search(r"\b(regle|alias|mail|proxy|verifier|verification)\b", low))
    if not checks["french"]:
        issues.append("answer not in French")
    return {"pass": not issues, "issues": issues, "checks": checks, "score": sum(checks.values())}
