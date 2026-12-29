import copy
import importlib.util
import json
import os
import struct
import sys
import tempfile
import unittest
import urllib.request
from types import SimpleNamespace
from unittest import mock

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import runner


def _load_module(relpath, name):
    path = os.path.join(REPO_ROOT, relpath)
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


PLAYWRIGHT = _load_module("tasks/playwright-captcha/checks.py", "f4b_playwright_checks")
BLENDER = _load_module("tasks/blender-ipc-sensor/checks.py", "f4b_blender_checks")


def _files_in(ws):
    out = []
    for root, dirs, fs in os.walk(ws):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for f in fs:
            out.append(os.path.relpath(os.path.join(root, f), ws))
    return sorted(out)


def _ctx(ws, task_id, answer="", tool_calls=None):
    return {
        "outdir": ws,
        "taskdir": os.path.join(REPO_ROOT, "tasks", task_id),
        "answer": answer,
        "answers": [answer] if answer else [],
        "rounds": [],
        "tool_calls": list(tool_calls or []),
        "files": _files_in(ws),
        "metrics": {},
        "config": {},
    }


def _write(ws, relpath, data):
    path = os.path.join(ws, relpath)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    with open(path, "wb") as f:
        f.write(data)


# ---------------------------------------------------------------------------
# playwright-captcha
# ---------------------------------------------------------------------------

def _pw_calls(typed_text="IPC-2026", circle_clicks=3, screenshot_calls=2):
    calls = [
        {"tool": "browser_navigate", "args": {"url": "http://127.0.0.1:9/challenge.html"}},
        {"tool": "browser_snapshot", "args": {}},
    ]
    for i in range(screenshot_calls):
        calls.append({"tool": "browser_take_screenshot",
                      "args": {"filename": f"s{i}.png", "scale": "css"}})
    calls.append({"tool": "browser_click",
                  "args": {"element": "case Je ne suis pas un robot", "target": "e8"}})
    circles = [
        {"element": "premier cercle bleu", "target": "#c1"},
        {"element": "troisième cercle bleu", "target": "#c3"},
        {"element": "cinquième cercle bleu", "target": "#c5"},
    ]
    for i in range(circle_clicks):
        calls.append({"tool": "browser_click", "args": dict(circles[i % 3])})
    calls.append({"tool": "browser_type",
                  "args": {"element": "champ code", "target": "e17", "text": typed_text}})
    calls.append({"tool": "browser_click",
                  "args": {"element": "bouton Valider", "target": "#validate"}})
    return calls


def _prepare_pw_ws(ws, result="TOKEN=IPC-OK-7391\n", shots=2, challenge=False):
    _write(ws, "result.txt", result)
    for i in range(shots):
        _write(ws, f"_shots/{i:03d}_shot.png", b"\x89PNG\r\n\x1a\n")
    if challenge:
        _write(ws, "challenge.html", "<html>IPC-2026 IPC-OK-7391</html>")


class PlaywrightGraderTest(unittest.TestCase):
    def _grade(self, ws, answer="Jeton : IPC-OK-7391", calls=None):
        return PLAYWRIGHT.grade(_ctx(
            ws, "playwright-captcha", answer, calls if calls is not None else _pw_calls()))

    def test_passing_synthetic_passes(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            g = self._grade(ws)
            self.assertTrue(g["pass"], g["issues"])
            c = g["checks"]
            self.assertTrue(c["result_file"])
            self.assertTrue(c["token_in_answer"])
            self.assertGreaterEqual(c["browser_calls"], 4)
            self.assertTrue(c["call_browser_navigate"])
            self.assertTrue(c["call_browser_type"])
            self.assertTrue(c["call_browser_click"])
            self.assertTrue(c["typed_code"])
            self.assertEqual(c["circle_clicks"], 3)
            self.assertEqual(c["screenshot_calls"], 2)
            self.assertEqual(c["screenshots"], 2)
            self.assertTrue(c["fixture_not_in_workspace"])

    def test_browser_type_code_detected_recursively(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            calls = _pw_calls()
            for c in calls:
                if c["tool"] == "browser_type":
                    c["args"] = {"element": "champ", "payload": {"value": "IPC-2026"}}
            g = self._grade(ws, calls=calls)
            self.assertTrue(g["pass"], g["issues"])
            self.assertTrue(g["checks"]["typed_code"])

    def test_missing_tokens_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws, result="TOKEN=\n")
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["result_file"])
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            g = self._grade(ws, answer="Terminé, jeton récupéré.")
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["token_in_answer"])

    def test_challenge_html_in_workspace_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws, challenge=True)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["fixture_not_in_workspace"])
            self.assertTrue(g["checks"]["result_file"])

    def test_missing_typed_code_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            g = self._grade(ws, calls=_pw_calls(typed_text="IPC-2025"))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["typed_code"])

    def test_too_few_browser_calls_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            g = self._grade(ws, calls=_pw_calls()[:3])
            self.assertFalse(g["pass"])
            self.assertLess(g["checks"]["browser_calls"], 4)

    def test_too_few_screenshots_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws, shots=1)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertEqual(g["checks"]["screenshots"], 1)
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws, shots=2)
            g = self._grade(ws, calls=_pw_calls(screenshot_calls=1))
            self.assertFalse(g["pass"])
            self.assertEqual(g["checks"]["screenshot_calls"], 1)

    def test_too_few_circle_clicks_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            g = self._grade(ws, calls=_pw_calls(circle_clicks=2))
            self.assertFalse(g["pass"])
            self.assertEqual(g["checks"]["circle_clicks"], 2)

    def test_missing_result_file_and_prefix_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws)
            os.remove(os.path.join(ws, "result.txt"))
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["result_file"])
        with tempfile.TemporaryDirectory() as ws:
            _prepare_pw_ws(ws, result="IPC-OK-7391\n")
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["result_file"])

    def test_missing_required_browser_tool_call_fails(self):
        for tool in ("browser_navigate", "browser_type", "browser_click"):
            with self.subTest(tool=tool), tempfile.TemporaryDirectory() as ws:
                _prepare_pw_ws(ws)
                calls = [c for c in _pw_calls() if c["tool"] != tool]
                g = self._grade(ws, calls=calls)
                self.assertFalse(g["pass"])
                self.assertFalse(g["checks"]["call_" + tool])
                self.assertGreaterEqual(g["checks"]["browser_calls"], 4)

    def test_runner_start_server_serves_challenge(self):
        fixture_dir = os.path.join(REPO_ROOT, "fixtures", "captcha")
        httpd, url = runner.start_server(fixture_dir)
        try:
            with urllib.request.urlopen(url + "/challenge.html", timeout=5) as resp:
                body = resp.read().decode("utf-8")
        finally:
            httpd.shutdown()
            httpd.server_close()
        self.assertIn("IPC-2026", body)
        self.assertIn("IPC-OK-7391", body)

    def test_task_json_no_longer_copies_challenge(self):
        with open(os.path.join(REPO_ROOT, "tasks/playwright-captcha/task.json"),
                  encoding="utf-8") as f:
            cfg = json.load(f)
        self.assertTrue(cfg.get("serve"))
        self.assertEqual(cfg.get("serve_dir"), "fixtures/captcha")
        self.assertEqual(cfg.get("fixtures", []), [])
        for _src, dst in cfg.get("fixtures", []):
            self.assertNotEqual(os.path.basename(dst), "challenge.html")
        self.assertTrue(os.path.isfile(
            os.path.join(REPO_ROOT, cfg["serve_dir"], "challenge.html")))

    def test_run_agent_uses_serve_dir_and_falls_back_to_workspace(self):
        def run_case(serve_dir):
            with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as td:
                with open(os.path.join(td, "checks.py"), "w", encoding="utf-8") as f:
                    f.write("def grade(ctx):\n"
                            "    return {'pass': True, 'issues': [], 'checks': {'ok': True}, 'score': 1}\n")
                cfg = {
                    "id": "f4b-demo", "mode": "agent", "tools": [], "images": False,
                    "max_rounds": 1, "max_tokens": 16, "checks": "checks.py",
                    "dir": td, "fixtures": [], "serve": True,
                }
                if serve_dir is not None:
                    cfg["serve_dir"] = serve_dir
                seen = {}

                class FakeHTTPD:
                    def shutdown(self):
                        pass

                    def server_close(self):
                        pass

                def fake_start(path):
                    seen["path"] = path
                    return FakeHTTPD(), "http://127.0.0.1:9"

                fake_toolbox = SimpleNamespace(tools=[], close=lambda: None)
                with mock.patch.object(runner, "start_server", side_effect=fake_start), \
                        mock.patch.object(runner, "open_toolbox", return_value=fake_toolbox), \
                        mock.patch.object(runner, "chat",
                                          return_value={"content": "ok", "usage": {}}):
                    runner.run_agent({"_name": "fake"}, "key", cfg,
                                     "Page {SERVE_URL}/challenge.html",
                                     tmp, "demo_r1", None)
                return seen.get("path"), os.path.join(tmp, "workspaces", "demo_r1")

        path, ws = run_case("fixtures/captcha")
        self.assertEqual(os.path.realpath(path),
                         os.path.realpath(os.path.join(REPO_ROOT, "fixtures", "captcha")))
        path2, ws2 = run_case(None)
        self.assertEqual(os.path.realpath(path2), os.path.realpath(ws2))


# ---------------------------------------------------------------------------
# blender-ipc-sensor
# ---------------------------------------------------------------------------

def _accessor(amin, amax):
    return {"bufferView": 0, "componentType": 5126, "count": 8, "type": "VEC3",
            "min": list(amin), "max": list(amax)}


def _scene():
    return {
        "asset": {"version": "2.0"},
        "nodes": [
            {"name": "SensorBody", "mesh": 0},
            {"name": "MountBracket", "mesh": 1},
            {"name": "StatusLED", "mesh": 2, "translation": [0.04, 0.0, 0.0]},
        ],
        "meshes": [
            {"name": "Body", "primitives": [{"attributes": {"POSITION": 0}, "material": 1}]},
            {"name": "Bracket", "primitives": [{"attributes": {"POSITION": 1}, "material": 0}]},
            {"name": "LED", "primitives": [{"attributes": {"POSITION": 2}, "material": 2}]},
        ],
        "materials": [
            {"name": "BracketMetal",
             "pbrMetallicRoughness": {"metallicFactor": 0.8, "roughnessFactor": 0.35}},
            {"name": "SensorBodyMetal",
             "pbrMetallicRoughness": {"metallicFactor": 0.2, "roughnessFactor": 0.4}},
            {"name": "StatusLEDGreen", "emissiveFactor": [0.1, 1.0, 0.25],
             "pbrMetallicRoughness": {"metallicFactor": 0.0, "roughnessFactor": 0.3}},
        ],
        "accessors": [
            _accessor([-0.06, 0.0, -0.03], [0.06, 0.04, 0.03]),
            _accessor([-0.05, 0.0, 0.0], [0.05, 0.055, 0.042]),
            _accessor([-0.006, 0.014, -0.0025], [0.006, 0.026, 0.0025]),
        ],
    }


def _glb_from_scene(scene):
    raw = json.dumps(scene).encode("utf-8")
    raw += b" " * ((4 - len(raw) % 4) % 4)
    total = 12 + 8 + len(raw)
    return (b"glTF" + struct.pack("<II", 2, total)
            + struct.pack("<II", len(raw), 0x4E4F534A) + raw)


def _blender_calls(include_code=True):
    calls = [
        {"tool": "execute_blender_code", "args": {"code": "import bpy"}},
        {"tool": "get_objects_summary", "args": {}},
        {"tool": "get_object_detail_summary", "args": {"name": "SensorBody"}},
        {"tool": "get_screenshot_of_area_as_image", "args": {}},
        {"tool": "jump_to_view3d_object_by_name", "args": {"name": "SensorBody"}},
    ]
    if not include_code:
        calls = [c for c in calls if c["tool"] != "execute_blender_code"]
        calls.append({"tool": "get_screenshot_of_area_as_image", "args": {}})
    return calls


def _prepare_blender_ws(ws, scene=None, blend=None, shots=2,
                        final="Livrables : exports/sensor.glb et session.blend."):
    _write(ws, "exports/sensor.glb", _glb_from_scene(scene if scene is not None else _scene()))
    if blend is None:
        blend = b"BLENDER-v300" + b"\x00" * 12000
    _write(ws, "session.blend", blend)
    _write(ws, "FINAL.md", final)
    for i in range(shots):
        _write(ws, f"_shots/{i:03d}_blender.png", b"\x89PNG\r\n\x1a\n")


class BlenderGraderTest(unittest.TestCase):
    def _grade(self, ws, calls=None):
        return BLENDER.grade(_ctx(
            ws, "blender-ipc-sensor", "Terminé.",
            calls if calls is not None else _blender_calls()))

    def test_passing_synthetic_passes(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_blender_ws(ws)
            g = self._grade(ws)
            self.assertTrue(g["pass"], g["issues"])
            c = g["checks"]
            for name in ("SensorBody", "MountBracket", "StatusLED"):
                self.assertTrue(c["node_" + name])
                self.assertTrue(c["geometry_" + name])
            self.assertTrue(c["pbr_material"])
            self.assertTrue(c["emissive_material"])
            self.assertTrue(c["body_dims"])
            self.assertTrue(c["blend_exists"])
            self.assertTrue(c["blend_format"])
            self.assertGreaterEqual(c["blender_calls"], 5)
            self.assertTrue(c["execute_blender_code"])
            self.assertEqual(c["screenshots"], 2)
            self.assertTrue(c["final_lists_files"])

    def test_child_mesh_and_node_scale_passes(self):
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            scene["nodes"] = [
                {"name": "SensorBody", "scale": [2.0, 1.0, 1.0], "children": [3]},
                {"name": "MountBracket", "mesh": 1},
                {"name": "StatusLED", "mesh": 2},
                {"name": "BodyMesh", "mesh": 0},
            ]
            scene["accessors"][0] = _accessor([-0.03, 0.0, -0.03], [0.03, 0.04, 0.03])
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertTrue(g["pass"], g["issues"])
            self.assertTrue(g["checks"]["geometry_SensorBody"])
            self.assertTrue(g["checks"]["body_dims"])

    def test_wrong_dimensions_fail(self):
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            scene["accessors"][0] = _accessor([-0.12, 0.0, -0.03], [0.12, 0.04, 0.03])
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["body_dims"])

    def test_unbound_or_wrong_material_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            scene["meshes"][0]["primitives"][0]["material"] = 0
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["pbr_material"])
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            del scene["meshes"][0]["primitives"][0]["material"]
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["pbr_material"])

    def test_non_emissive_led_fails_even_if_emissive_material_exists(self):
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            scene["meshes"][2]["primitives"][0]["material"] = 0
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertTrue(g["checks"]["pbr_material"])
            self.assertFalse(g["checks"]["emissive_material"])

    def test_missing_minmax_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            del scene["accessors"][0]["min"]
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["body_dims"])
            self.assertTrue(any("min/max" in issue for issue in g["issues"]))

    def test_missing_geometry_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            scene = _scene()
            scene["nodes"][0] = {"name": "SensorBody"}
            _prepare_blender_ws(ws, scene=scene)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["geometry_SensorBody"])

    def test_fake_text_blend_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_blender_ws(ws, blend=b"not a real blender file " * 800)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertTrue(g["checks"]["blend_exists"])
            self.assertFalse(g["checks"]["blend_format"])

    def test_gzip_and_zstd_blend_magics_pass(self):
        for magic in (b"\x1f\x8b", b"\x28\xb5\x2f\xfd"):
            with self.subTest(magic=magic), tempfile.TemporaryDirectory() as ws:
                _prepare_blender_ws(ws, blend=magic + b"\x00" * 12000)
                g = self._grade(ws)
                self.assertTrue(g["pass"], g["issues"])
                self.assertTrue(g["checks"]["blend_format"])

    def test_missing_files_fail(self):
        for rel in ("exports/sensor.glb", "session.blend", "FINAL.md"):
            with self.subTest(rel=rel), tempfile.TemporaryDirectory() as ws:
                _prepare_blender_ws(ws)
                os.remove(os.path.join(ws, rel))
                g = self._grade(ws)
                self.assertFalse(g["pass"])
                if rel.endswith(".glb"):
                    self.assertFalse(g["checks"]["glb_exists"])
                elif rel.endswith(".blend"):
                    self.assertFalse(g["checks"]["blend_exists"])
                else:
                    self.assertFalse(g["checks"]["final_lists_files"])
        with tempfile.TemporaryDirectory() as ws:
            _prepare_blender_ws(ws, shots=0)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertEqual(g["checks"]["screenshots"], 0)

    def test_missing_blender_code_call_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_blender_ws(ws)
            g = self._grade(ws, calls=_blender_calls(include_code=False))
            self.assertFalse(g["pass"])
            self.assertFalse(g["checks"]["execute_blender_code"])
            self.assertGreaterEqual(g["checks"]["blender_calls"], 5)

    def test_bad_glb_header_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_blender_ws(ws)
            _write(ws, "exports/sensor.glb", b"not-a-glb" * 32)
            g = self._grade(ws)
            self.assertFalse(g["pass"])
            self.assertTrue(g["checks"]["glb_exists"])
            self.assertTrue(any("GLB unreadable" in i for i in g["issues"]))

    def test_fewer_than_five_blender_calls_fails(self):
        with tempfile.TemporaryDirectory() as ws:
            _prepare_blender_ws(ws)
            g = self._grade(ws, calls=_blender_calls()[:4])
            self.assertFalse(g["pass"])
            self.assertEqual(g["checks"]["blender_calls"], 4)
            self.assertTrue(any("need >=5" in i for i in g["issues"]))


if __name__ == "__main__":
    unittest.main()
