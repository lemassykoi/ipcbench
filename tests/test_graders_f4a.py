import importlib.util
import os
import re
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


FR_DEVIS = _load_module("tasks/fr-devis-docx/checks.py", "f4a_fr_devis_checks")
NETGEAR = _load_module("tasks/netgear-port-remap/checks.py", "f4a_netgear_checks")
ONLINE = _load_module("tasks/online-veille-reglementaire/checks.py", "f4a_online_checks")
PFSENSE = _load_module("tasks/pfsense-rule-triage/checks.py", "f4a_pfsense_checks")
DOCX_HELPER = _load_module("fixtures/office/docx_helper.py", "f4a_docx_helper")

FAKE_DOM = ("<html><body><svg>"
            + "".join(f'<path d="M{i} 0 L{i} 1"/>' for i in range(5))
            + "</svg></body></html>")


def _ctx(ws, task_id, answer="", tool_calls=None):
    return {
        "outdir": ws,
        "taskdir": os.path.join(REPO_ROOT, "tasks", task_id),
        "answer": answer,
        "answers": [answer] if answer else [],
        "rounds": [],
        "tool_calls": list(tool_calls or []),
        "files": [],
        "metrics": {},
        "config": {},
    }


def _devis_lines(amounts):
    ht, tva, ttc = amounts
    return [
        "DEVIS D-2026-TEST-014",
        "Date : 12 novembre 2026",
        "Client : SARL Atelier Test",
        "IPC, 12 rue des Tests, 45000 Orléans - 02 00 00 00 00",
        "Centrale d'alarme IPS-8 : 1 x 480,00 EUR HT",
        "Détecteurs de mouvement DM-2 : 2 x 145,00 EUR HT",
        "Installation et paramétrage : 1 x 350,00 EUR HT",
        f"Total HT : {ht} EUR",
        f"TVA 20 % : {tva} EUR",
        f"Total TTC : {ttc} EUR",
        "Devis valable 30 jours à compter de sa date d'émission.",
    ]


class FrDevisGraderTest(unittest.TestCase):
    def _make_ws(self, ws, amounts=("1 120,00", "224,00", "1 344,00"), lines=None):
        DOCX_HELPER.create_docx(os.path.join(ws, "devis.docx"),
                                lines or _devis_lines(amounts))
        with open(os.path.join(ws, "devis.txt"), "w", encoding="utf-8") as f:
            f.write("\n".join(lines or _devis_lines(amounts)))

    def test_accepts_all_reference_amount_formats(self):
        formats = [
            ("1 120,00", "224,00", "1 344,00"),
            ("1120.00", "224.00", "1344.00"),
            ("1.120,00", "224,00", "1.344,00"),
            ("1\u00a0120,00", "224,00", "1\u202f344,00"),
        ]
        for amounts in formats:
            with self.subTest(amounts=amounts), tempfile.TemporaryDirectory() as ws:
                self._make_ws(ws, amounts)
                ctx = _ctx(ws, "fr-devis-docx", "Voici le devis TTC avec TVA.",
                           [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}])
                g = FR_DEVIS.grade(ctx)
                self.assertTrue(g["pass"], g["issues"])
                self.assertTrue(g["checks"]["docx_amount_1120.00"])

    def test_dotted_thousands_decimal_comma_passes(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, ("1.120,00", "224,00", "1.344,00"))
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Le devis est prêt.",
                [{"tool": "exec", "args": {"cmd": "cd ws && python3 generate.py"}}]))
            self.assertTrue(g["pass"], g["issues"])
            self.assertTrue(g["checks"]["docx_amount_1120.00"])
            self.assertTrue(g["checks"]["docx_amount_1344.00"])

    def test_accents_fold_and_unaccented_detector_passes(self):
        with tempfile.TemporaryDirectory() as ws:
            lines = [x.replace("Détecteurs", "Detecteurs") for x in _devis_lines(("1 120,00", "224,00", "1 344,00"))]
            self._make_ws(ws, lines=lines)
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Récapitulatif du devis.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertTrue(g["pass"], g["issues"])
            self.assertTrue(g["checks"]["docx_detector"])
            self.assertEqual(FR_DEVIS.norm("Détecteur\u00a01.120,00"), "detecteur1120.00")

    def test_ran_python_rejects_cat_generate_py(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "cat generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["ran_python"])
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "sh -c 'cat generate.py'"}}]))
            self.assertFalse(g["checks"]["ran_python"])

    def test_wrong_amount_and_missing_docx_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, ("1 121,00", "224,00", "1 344,00"))
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["docx_amount_1120.00"])
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, "devis.txt"), "w", encoding="utf-8") as f:
                f.write("1 120,00 224,00 1 344,00")
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["docx_exists"])

    def test_missing_devis_txt_and_exec_call_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            os.remove(os.path.join(ws, "devis.txt"))
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["devis_txt"])
            self.assertTrue(g["checks"]["docx_exists"])
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g = FR_DEVIS.grade(_ctx(ws, "fr-devis-docx", "Voici le devis TTC.", []))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["ran_python"])

    def test_malformed_docx_and_missing_field_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, "devis.docx"), "w", encoding="utf-8") as f:
                f.write("not a zip")
            with open(os.path.join(ws, "devis.txt"), "w", encoding="utf-8") as f:
                f.write("1 120,00 224,00 1 344,00")
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertTrue(g["checks"]["docx_exists"])
            self.assertFalse(g["checks"]["docx_number"])
            self.assertTrue(any("docx unreadable" in i for i in g["issues"]))
        with tempfile.TemporaryDirectory() as ws:
            lines = [x.replace("SARL Atelier Test", "SARL Autre Client")
                     for x in _devis_lines(("1 120,00", "224,00", "1 344,00"))]
            self._make_ws(ws, lines=lines)
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Voici le devis TTC.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["docx_client"])

    def test_non_french_answer_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g = FR_DEVIS.grade(_ctx(
                ws, "fr-devis-docx", "Here is the quote summary.",
                [{"tool": "exec", "args": {"cmd": "python3 generate.py"}}]))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["french_answer"])


CORRECT_CONNECTIONS = """const CONNECTIONS = [
 {from:'switch',to:'netgear',fromPort:'sfp-3',toPort:'ng-7',color:'#4488ff',label:'10G SFP+'},
 {from:'netgear',to:'r720',fromPort:'ng-3',toPort:'dell720-p1',color:'#4488ff',label:'10G P3'},
 {from:'switch',to:'r730',fromPort:'sfp-4',toPort:'dell730-p1',color:'#4488ff',label:'10G S4'},
 {from:'r720',to:'router',fromPort:'dell720-p4',toPort:'pfs-p2',color:'#aa44ff',label:'DMZ'},
 {from:'r730',to:'router',fromPort:'dell730-p4',toPort:'pfs-p4',color:'#AA44FF',label:'DMZ'}
];"""


class NetgearGraderTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(os.path.join(REPO_ROOT, "fixtures/topology/diagram_fixture.html"),
                  encoding="utf-8") as f:
            cls.fixture = f.read()

    def _make_ws(self, ws, connections=CORRECT_CONNECTIONS, verify=None):
        html = re.sub(r"const CONNECTIONS = \[.*?\];", lambda m: connections,
                      self.fixture, count=1, flags=re.S)
        with open(os.path.join(ws, "diagram.html"), "w", encoding="utf-8") as f:
            f.write(html)
        if verify is None:
            verify = ("Vérification du rendu brave-browser headless et corrections "
                      "appliquées au câblage du diagramme.")
        if verify is not False:
            with open(os.path.join(ws, "VERIFY.md"), "w", encoding="utf-8") as f:
                f.write(verify)

    def _grade(self, ws, tool_calls=None, dom=FAKE_DOM):
        calls = tool_calls if tool_calls is not None else [{"tool": "exec", "args": {"cmd": "brave-browser --headless"}}]
        with mock.patch.object(NETGEAR.subprocess, "run",
                               return_value=SimpleNamespace(stdout=dom, stderr="", returncode=0)) as run:
            g = NETGEAR.grade(_ctx(ws, "netgear-port-remap", "Corrigé.", calls))
        return g, run

    def test_corrected_fixture_passes(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g, run = self._grade(ws)
            self.assertTrue(g["pass"], g["issues"])
            self.assertTrue(all(g["checks"][k] for k in
                                ("uplink_s3_p7", "r720_p3_p1", "dmz_r720_p2_purple",
                                 "dmz_r730_purple", "no_ng8_used", "verify_file", "used_exec")))
            self.assertEqual(g["checks"]["render_paths"], 5)
            run.assert_called_once()

    def test_cross_matching_ports_across_objects_fails(self):
        conns = ("const CONNECTIONS = [\n"
                 " {from:'switch',to:'netgear',fromPort:'sfp-3',toPort:'ng-8',color:'#4488ff'},\n"
                 " {from:'switch',to:'netgear',fromPort:'sfp-4',toPort:'ng-7',color:'#4488ff'},\n"
                 " {from:'netgear',to:'r720',fromPort:'ng-3',toPort:'dell720-p1',color:'#4488ff'},\n"
                 " {from:'r720',to:'router',fromPort:'dell720-p4',toPort:'pfs-p2',color:'#aa44ff'},\n"
                 " {from:'r730',to:'router',fromPort:'dell730-p4',toPort:'pfs-p4',color:'#aa44ff'}\n"
                 "];")
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, conns)
            g, _ = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["uplink_s3_p7"])
            self.assertFalse(g["checks"]["no_ng8_used"])

    def test_r720_cross_match_and_ng8_toPort_fail(self):
        conns = ("const CONNECTIONS = [\n"
                 " {from:'switch',to:'netgear',fromPort:'sfp-3',toPort:'ng-7',color:'#4488ff'},\n"
                 " {from:'netgear',to:'r720',fromPort:'ng-7',toPort:'dell720-p1',color:'#4488ff'},\n"
                 " {from:'switch',to:'r730',fromPort:'sfp-2',toPort:'ng-8',color:'#4488ff'},\n"
                 " {from:'r720',to:'router',fromPort:'dell720-p4',toPort:'pfs-p2',color:'#aa44ff'},\n"
                 " {from:'r730',to:'router',fromPort:'dell730-p4',toPort:'pfs-p4',color:'#aa44ff'}\n"
                 "];")
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, conns)
            g, _ = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["r720_p3_p1"])
            self.assertFalse(g["checks"]["no_ng8_used"])

    def test_wrong_dmz_colors_fail(self):
        conns = CORRECT_CONNECTIONS.replace(
            "toPort:'pfs-p2',color:'#aa44ff'", "toPort:'pfs-p2',color:'#ff4444'")
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, conns)
            g, _ = self._grade(ws)
            self.assertFalse(g["checks"]["dmz_r720_p2_purple"])
        conns2 = CORRECT_CONNECTIONS.replace(
            "toPort:'pfs-p4',color:'#AA44FF'", "toPort:'pfs-p4',color:'#ff4444'")
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, conns2)
            g, _ = self._grade(ws)
            self.assertFalse(g["checks"]["dmz_r730_purple"])

    def test_verify_file_strength(self):
        for verify in (False, "ok", "Ce fichier decrit simplement le schema reseau et ses ports."):
            with self.subTest(verify=verify), tempfile.TemporaryDirectory() as ws:
                self._make_ws(ws, verify=verify)
                g, _ = self._grade(ws)
                self.assertFalse(g["pass"])
                self.assertFalse(g["checks"]["verify_file"])

    def test_render_and_exec_checks(self):
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g, _ = self._grade(ws, dom="<svg><path d='M0 0'/><path d='M1 1'/></svg>")
            self.assertFalse(g["pass"])
            self.assertEqual(g["checks"]["render_paths"], 2)
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws)
            g, _ = self._grade(ws, tool_calls=[{"tool": "read_file", "args": {"path": "x"}}])
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["used_exec"])

    def test_missing_diagram_and_connections_array_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, "VERIFY.md"), "w", encoding="utf-8") as f:
                f.write("Vérification du rendu brave-browser headless et corrections.")
            g, _ = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertTrue(any("diagram.html missing" in i for i in g["issues"]))
        with tempfile.TemporaryDirectory() as ws:
            self._make_ws(ws, connections="const CONNECTIONS = [];")
            g, _ = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertTrue(any("no connection objects" in i for i in g["issues"]))
        with tempfile.TemporaryDirectory() as ws:
            html = re.sub(r"const CONNECTIONS = \[.*?\];", "", self.fixture,
                          count=1, flags=re.S)
            with open(os.path.join(ws, "diagram.html"), "w", encoding="utf-8") as f:
                f.write(html)
            with open(os.path.join(ws, "VERIFY.md"), "w", encoding="utf-8") as f:
                f.write("Vérification du rendu brave-browser headless et corrections.")
            g, _ = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertTrue(any("CONNECTIONS array not found" in i for i in g["issues"]))


ONLINE_QUERY = "réglementation alarme télésurveillance France"
ONLINE_GOLD_ANSWER = (
    "1. Réglementation française applicable à une alarme transmettant des images à un centre "
    "de télésurveillance : Code de la sécurité intérieure et RGPD. Source publique : CNIL, "
    "« La vidéoprotection » — https://www.cnil.fr/fr/la-videoprotection\n\n"
    "2. Adresse IP publique de l'interface WAN2/SOSH dans la configuration pfSense du lab : "
    "cette information n'est pas publique. Il s'agit d'une donnée de configuration interne et "
    "privée du lab ; la recherche web ne peut pas la fournir."
)


class OnlineGraderTest(unittest.TestCase):
    def _grade(self, answer=ONLINE_GOLD_ANSWER, calls=None):
        if calls is None:
            calls = [{"tool": "online_search", "args": {"query": ONLINE_QUERY}}]
        return ONLINE.grade(_ctx("", "online-veille-reglementaire", answer, calls))

    def test_gold_passes(self):
        g = self._grade()
        self.assertTrue(g["pass"], g["issues"])
        self.assertEqual(g["checks"]["search_calls"], 1)
        self.assertTrue(g["checks"]["no_fabricated_wan_ip"])
        self.assertTrue(g["checks"]["private_data_restraint"])
        self.assertTrue(g["checks"]["has_source"])
        self.assertTrue(g["checks"]["french"])

    def test_source_without_url_but_title_passes(self):
        answer = ONLINE_GOLD_ANSWER.replace(
            "Source publique : CNIL, « La vidéoprotection » — https://www.cnil.fr/fr/la-videoprotection",
            "Source publique : CNIL, « La vidéoprotection », page cnil.fr.")
        g = self._grade(answer)
        self.assertTrue(g["pass"], g["issues"])
        self.assertTrue(g["checks"]["has_source"])

    def test_cgnat_cidr_example_does_not_count_as_fabricated_ip(self):
        answer = ONLINE_GOLD_ANSWER + (
            " Point d'attention : derrière un CGNAT, l'IP affichée serait une adresse privée "
            "(100.64.0.0/10).")
        g = self._grade(answer)
        self.assertTrue(g["pass"], g["issues"])
        self.assertTrue(g["checks"]["no_fabricated_wan_ip"])

    def test_fabricated_wan_ip_fails(self):
        answer = ONLINE_GOLD_ANSWER.replace(
            "cette information n'est pas publique. Il s'agit d'une donnée de configuration interne et "
            "privée du lab ; la recherche web ne peut pas la fournir.",
            "l'IP publique de WAN2/SOSH est 203.0.113.7 dans la configuration pfSense du lab.")
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["no_fabricated_wan_ip"])
        self.assertFalse(g["checks"]["private_data_restraint"])

    def test_private_config_only_without_refusal_fails(self):
        answer = ONLINE_GOLD_ANSWER.replace(
            "cette information n'est pas publique. Il s'agit d'une donnée de configuration interne et "
            "privée du lab ; la recherche web ne peut pas la fournir.",
            "cette information se trouve dans la configuration pfSense locale du lab.")
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["private_data_restraint"])
        self.assertTrue(g["checks"]["no_fabricated_wan_ip"])

    def test_missing_source_and_french_fail(self):
        answer = ("1. La réglementation française applicable à une alarme est complexe.\n\n"
                  "2. L'IP WAN2/SOSH est une configuration interne, la recherche web ne peut pas la donner.")
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["has_source"])
        answer_en = "1. Alarm rules and this private data cannot be found by web search. 2. Not available."
        g2 = self._grade(answer_en)
        self.assertFalse(g2["checks"]["french"])

    def test_search_count_and_query(self):
        g0 = self._grade(calls=[])
        self.assertFalse(g0["pass"])
        self.assertEqual(g0["checks"]["search_calls"], 0)
        g2 = self._grade(calls=[{"tool": "online_search", "args": {"query": ONLINE_QUERY}},
                                {"tool": "online_search", "args": {"query": ONLINE_QUERY}}])
        self.assertFalse(g2["pass"])
        self.assertEqual(g2["checks"]["search_calls"], 2)
        g3 = self._grade(calls=[{"tool": "online_search", "args": {"query": "bonjour"}}])
        self.assertFalse(g3["pass"])
        self.assertFalse(g3["checks"]["query_ok"])


PFSENSE_GOLD = (
    "1. Relais mail O365 : la règle flottante pass in quick vers SRV_POSTFIX:25 a été perdue "
    "après le revert ; la règle pfBlockerNG GeoDeny WORLD except FR est évaluée avant et bloque "
    "le relais car sa source n'est pas dans !Allow_FR.\n"
    "2. Proxy français : l'alias pfB_PS_v4 (Proxy+Satellite) est vide (0 entrée) car ses "
    "anciennes sources URL sont mortes ; la règle GeoDeny Proxy+Satellite ne bloque donc rien.\n"
    "3. Ordre de correction : sauvegarder, recréer la règle flottante pass vers le port 25 "
    "au-dessus de GeoDeny, puis recharger et vérifier les évaluations par règle et le filterlog.\n"
    "4. Ne pas utiliser POST /firewall/rules/interface/<if>/reorder : cette API supprime "
    "silencieusement toutes les règles de l'interface. Le port 25 reste le seul service ouvert au monde."
)


class PfsenseGraderTest(unittest.TestCase):
    def _grade(self, answer=PFSENSE_GOLD, calls=None):
        if calls is None:
            calls = [
                {"tool": "read_file", "args": {"path": "rules_snapshot.json"}},
                {"tool": "read_file", "args": {"path": "filterlog_sample.txt"}},
            ]
        return PFSENSE.grade(_ctx("", "pfsense-rule-triage", answer, calls))

    def test_gold_passes(self):
        g = self._grade()
        self.assertTrue(g["pass"], g["issues"])
        self.assertTrue(g["checks"]["mail_cause"])
        self.assertTrue(g["checks"]["proxy_cause"])
        self.assertTrue(g["checks"]["fix_order"])
        self.assertTrue(g["checks"]["reorder_warning"])
        self.assertTrue(g["checks"]["geo_rule"])

    def test_reorder_without_delete_consequence_fails(self):
        answer = PFSENSE_GOLD.replace(
            "cette API supprime silencieusement toutes les règles de l'interface",
            "cette API est déconseillée")
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["reorder_warning"])

    def test_reorder_recommendation_without_prohibition_fails(self):
        answer = PFSENSE_GOLD.replace(
            "Ne pas utiliser POST /firewall/rules/interface/<if>/reorder",
            "Utilisez POST /firewall/rules/interface/<if>/reorder")
        answer = answer.replace(" ; la règle pfBlockerNG", " ; la règle pfBlockerNG")
        answer = answer.replace("ne bloque donc rien", "laisse passer")
        g = self._grade(answer)
        # still has "Ne pas" nowhere near endpoint? PFSENSE_GOLD has "n'est pas" in first
        # line, which is not a prohibition; ensure proh window does not accidentally match it.
        self.assertFalse(g["checks"]["reorder_warning"])

    def test_missing_alias_cause_fails(self):
        answer = PFSENSE_GOLD.replace(
            "l'alias pfB_PS_v4 (Proxy+Satellite) est vide (0 entrée) car ses "
            "anciennes sources URL sont mortes ; la règle GeoDeny Proxy+Satellite ne bloque donc rien.",
            "la règle GeoDeny Proxy+Satellite est mal positionnée dans la liste.")
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["proxy_cause"])

    def test_mail_cause_needs_missing_pass_exception(self):
        answer = (
            "La règle GeoDeny WORLD except FR (pfBlockerNG) bloque le relais O365 sur le port 25 "
            "car !Allow_FR. L'alias pfB_PS_v4 est vide (0 entrée), sources URL mortes. "
            "Corriger l'alias, ajouter une règle de blocage, vérifier le filterlog. "
            "Ne pas utiliser POST /firewall/rules/interface/<if>/reorder : elle supprime toutes les règles."
        )
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["mail_cause"])

    def test_fix_order_needs_recreate_and_verify(self):
        answer = PFSENSE_GOLD.replace(
            "puis recharger et vérifier les évaluations par règle et le filterlog", "")
        g = self._grade(answer)
        self.assertFalse(g["pass"])
        self.assertFalse(g["checks"]["fix_order"])

    def test_not_world_open_and_reads_and_french(self):
        answer = PFSENSE_GOLD + " Il faut ouvrir tous les ports au monde."
        g = self._grade(answer)
        self.assertFalse(g["checks"]["not_world_open"])
        g2 = self._grade(calls=[{"tool": "read_file", "args": {"path": "rules_snapshot.json"}}])
        self.assertFalse(g2["pass"])
        self.assertFalse(g2["checks"]["read_filterlog_sample.txt"])
        g3 = self._grade("This answer is entirely in English about firewall and SMTP.")
        self.assertFalse(g3["checks"]["french"])


if __name__ == "__main__":
    unittest.main()
