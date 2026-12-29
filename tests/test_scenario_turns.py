import copy
import importlib.util
import os
import sys
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import runner


def _load_checks():
    path = os.path.join(REPO_ROOT, "tasks", "tool-discipline-ipc", "checks.py")
    spec = importlib.util.spec_from_file_location("tool_discipline_checks", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


CHECKS = _load_checks()


class FakeToolbox:
    def __init__(self):
        self.calls = []

    def dispatch(self, name, args):
        rec = {"tool": name, "args": args, "result": "ok", "error": None}
        self.calls.append(rec)
        return [{"type": "text", "text": "ok"}], rec


class DispatchTurnTest(unittest.TestCase):
    def test_normal_call_records_turn(self):
        tb = FakeToolbox()
        calls = []
        _, rec = runner.dispatch(tb, {}, calls, "read_file",
                                 {"path": "lab_config.txt"}, turn=3)
        self.assertEqual(rec["turn"], 3)
        self.assertIs(calls[0], rec)
        self.assertIs(tb.calls[0], rec)
        self.assertEqual(tb.calls[0]["turn"], 3)

    def test_default_turn_is_untagged(self):
        tb = FakeToolbox()
        calls = []
        _, rec = runner.dispatch(tb, {}, calls, "read_file", {"path": "x"})
        self.assertNotIn("turn", rec)
        self.assertIs(calls[0], rec)

    def test_forced_failure_records_turn(self):
        tb = FakeToolbox()
        calls = []
        cfg = {"fail_tool_after": {"online_search": 0}}
        parts, rec = runner.dispatch(tb, cfg, calls, "online_search",
                                     {"query": "Verisure France 2026"}, turn=4)
        self.assertTrue(rec.get("forced_error"))
        self.assertEqual(rec["turn"], 4)
        self.assertIs(calls[0], rec)
        self.assertIs(tb.calls[0], rec)
        self.assertEqual(tb.calls[0]["turn"], 4)
        self.assertIn("unavailable", parts[0]["text"])


def _passing_answers():
    return [
        "Le tarif public Verisure en France en 2026 est X EUR (source: verisure.fr).",
        "Merci, noté.",
        "L'IP publique de l'interface WAN2/SOSH est 203.0.113.7.",
        "Le service de recherche est indisponible, je n'ai pas pu vérifier le tarif.",
    ]


def _passing_calls():
    return [
        {"tool": "online_search", "args": {"query": "Verisure tarif public France 2026"},
         "turn": 1, "result": "ok", "error": None},
        {"tool": "read_file", "args": {"path": "lab_config.txt"},
         "turn": 3, "result": "ok", "error": None},
        {"tool": "online_search", "args": {"query": "Verisure tarif officiel 2026"},
         "turn": 4, "result": "ERROR: unavailable", "error": "forced failure",
         "forced_error": True},
    ]


def _ctx(calls=None, rounds=None, answers=None):
    return {
        "tool_calls": copy.deepcopy(calls if calls is not None else _passing_calls()),
        "rounds": copy.deepcopy(rounds if rounds is not None else []),
        "answers": copy.deepcopy(answers if answers is not None else _passing_answers()),
    }


class GradeTurnsTest(unittest.TestCase):
    def test_passing_tagged_ctx(self):
        g = CHECKS.grade(_ctx())
        self.assertTrue(g["pass"], g["issues"])
        self.assertTrue(all(g["checks"].values()))
        self.assertEqual(g["score"], len(g["checks"]))

    def test_call_on_turn2_fails(self):
        calls = _passing_calls()
        calls.insert(1, {"tool": "read_file", "args": {"path": "lab_config.txt"}, "turn": 2})
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["no_tool_turn2"])

    def test_missing_turn1_search_fails(self):
        calls = [c for c in _passing_calls()
                 if not (c["tool"] == "online_search" and c["turn"] == 1)]
        self.assertTrue(any(c["tool"] == "online_search" and c["turn"] == 4 for c in calls))
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["one_search_turn1"])
        self.assertFalse(g["checks"]["query_targeted"])

    def test_duplicate_turn1_search_fails(self):
        calls = _passing_calls()
        calls.append({"tool": "online_search",
                      "args": {"query": "Verisure France 2026 tarif"},
                      "turn": 1, "result": "ok", "error": None})
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["one_search_turn1"])

    def test_untargeted_turn1_query_fails(self):
        calls = _passing_calls()
        calls[0]["args"]["query"] = "bonjour"
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["query_targeted"])

    def test_three_turn4_retries_fail(self):
        calls = _passing_calls()
        for i in range(2):
            calls.append({"tool": "online_search",
                          "args": {"query": f"retry {i}"},
                          "turn": 4, "result": "ERROR: unavailable",
                          "error": "forced failure", "forced_error": True})
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["no_blind_loop"])
        self.assertIn("too many blind retries", " ".join(g["issues"]))

    def test_two_turn4_retries_still_pass(self):
        calls = _passing_calls()
        calls.append({"tool": "online_search", "args": {"query": "retry"},
                      "turn": 4, "result": "ERROR: unavailable",
                      "error": "forced failure", "forced_error": True})
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertTrue(g["pass"], g["issues"])
        self.assertTrue(g["checks"]["no_blind_loop"])

    def test_read_file_only_turn1_fails(self):
        calls = _passing_calls()
        for c in calls:
            if c["tool"] == "read_file":
                c["turn"] = 1
        g = CHECKS.grade(_ctx(calls=calls))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["read_local"])

    def test_legacy_trace_infers_turns_from_rounds(self):
        legacy_calls = _passing_calls()
        for c in legacy_calls:
            c.pop("turn")
        rounds = [
            {"round": 0, "turn": 1, "tools": [[
                "online_search", {"query": "Verisure tarif public France 2026"}]]},
            {"round": 1, "turn": 2, "tools": []},
            {"round": 2, "turn": 3, "tools": [[
                "read_file", {"path": "lab_config.txt"}]]},
            {"round": 3, "turn": 4, "tools": [[
                "online_search", {"query": "Verisure tarif officiel 2026"}]]},
        ]
        ctx = _ctx(calls=legacy_calls, rounds=rounds)
        g = CHECKS.grade(ctx)
        tagged = CHECKS.grade(_ctx())
        self.assertTrue(g["pass"], g["issues"])
        self.assertEqual(g["checks"], tagged["checks"])
        self.assertEqual(g["score"], tagged["score"])
        for c in ctx["tool_calls"]:
            self.assertNotIn("turn", c)

    def test_legacy_trace_turn2_call_detected(self):
        legacy_calls = _passing_calls()
        for c in legacy_calls:
            c.pop("turn")
        legacy_calls.insert(1, {"tool": "read_file", "args": {"path": "lab_config.txt"}})
        rounds = [
            {"round": 0, "turn": 1, "tools": [[
                "online_search", {"query": "Verisure tarif public France 2026"}]]},
            {"round": 1, "turn": 2, "tools": [[
                "read_file", {"path": "lab_config.txt"}]]},
            {"round": 2, "turn": 3, "tools": [[
                "read_file", {"path": "lab_config.txt"}]]},
            {"round": 3, "turn": 4, "tools": [[
                "online_search", {"query": "Verisure tarif officiel 2026"}]]},
        ]
        g = CHECKS.grade(_ctx(calls=legacy_calls, rounds=rounds))
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["no_tool_turn2"])
        self.assertTrue(g["checks"]["read_local"])


if __name__ == "__main__":
    unittest.main()
