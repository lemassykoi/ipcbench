import json
import math
import os
import struct

GLB_MAGIC = b"glTF"
BLEND_MAGICS = (b"BLENDER", b"\x1f\x8b", b"\x28\xb5\x2f\xfd")
BLENDER_TOOLS = (
    "execute_blender_code", "get_objects_summary", "get_object_detail_summary",
    "get_screenshot_of_area_as_image", "jump_to_view3d_object_by_name")
BLENDER_CODE_TOOLS = ("execute_blender_code", "execute_blender_code_for_cli")
NODE_NAMES = ("SensorBody", "MountBracket", "StatusLED")
BODY_DIMS_SORTED = (0.04, 0.06, 0.12)
DIM_TOL = 0.30


def _glb_json(path):
    with open(path, "rb") as f:
        head = f.read(12)
        if len(head) < 12 or head[:4] != GLB_MAGIC:
            raise ValueError("not a GLB file")
        version, _total = struct.unpack("<II", head[4:])
        if version != 2:
            raise ValueError("GLB version != 2")
        hdr = f.read(8)
        if len(hdr) < 8:
            raise ValueError("truncated GLB chunk header")
        chunk_len, chunk_type = struct.unpack("<II", hdr)
        if chunk_type != 0x4E4F534A:
            raise ValueError("no JSON chunk")
        raw = f.read(chunk_len)
        if len(raw) < chunk_len:
            raise ValueError("truncated JSON chunk")
        return json.loads(raw.decode("utf-8"))


def _ident():
    return [[1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [0.0, 0.0, 0.0, 1.0]]


def _mat_mul(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(4)) for j in range(4)]
            for i in range(4)]


def _node_matrix(node):
    matrix = node.get("matrix")
    if isinstance(matrix, list) and len(matrix) == 16:
        return [[float(matrix[c * 4 + r]) for c in range(4)] for r in range(4)]
    t = node.get("translation") or [0.0, 0.0, 0.0]
    q = node.get("rotation") or [0.0, 0.0, 0.0, 1.0]
    s = node.get("scale") or [1.0, 1.0, 1.0]
    x, y, z, w = [float(v) for v in q]
    norm = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / norm, y / norm, z / norm, w / norm
    r = [
        [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
        [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
        [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
    ]
    m = _ident()
    for i in range(3):
        for j in range(3):
            m[i][j] = r[i][j] * float(s[j])
        m[i][3] = float(t[i])
    return m


def _node_meshes(g, node_idx, parent_mat=None, path=None, out=None):
    if out is None:
        out = []
    if path is None:
        path = set()
    nodes = g.get("nodes") or []
    if not isinstance(node_idx, int) or node_idx < 0 or node_idx >= len(nodes):
        return out
    if node_idx in path:
        return out
    path = path | {node_idx}
    node = nodes[node_idx]
    if not isinstance(node, dict):
        return out
    world = _mat_mul(parent_mat or _ident(), _node_matrix(node))
    meshes = g.get("meshes") or []
    mesh_idx = node.get("mesh")
    if isinstance(mesh_idx, int) and 0 <= mesh_idx < len(meshes):
        out.append((mesh_idx, world))
    children = node.get("children") or []
    if isinstance(children, list):
        for child in children:
            _node_meshes(g, child, world, path, out)
    return out


def _is_pbr_body(material):
    if not isinstance(material, dict):
        return False
    pbr = material.get("pbrMetallicRoughness")
    if not isinstance(pbr, dict):
        return False
    metal = pbr.get("metallicFactor")
    rough = pbr.get("roughnessFactor")
    if not isinstance(metal, (int, float)) or not isinstance(rough, (int, float)):
        return False
    return abs(float(metal) - 0.2) <= 0.15 and abs(float(rough) - 0.4) <= 0.15


def _is_emissive(material):
    if not isinstance(material, dict):
        return False
    em = material.get("emissiveFactor")
    if not isinstance(em, list) or not em:
        return False
    vals = [float(v) for v in em[:3] if isinstance(v, (int, float))]
    return bool(vals) and max(vals) > 0


def _bound_materials_ok(g, geoms, predicate):
    materials = g.get("materials") or []
    meshes = g.get("meshes") or []
    refs = []
    for mesh_idx, _world in geoms:
        if mesh_idx < 0 or mesh_idx >= len(meshes):
            return False
        mesh = meshes[mesh_idx]
        prims = mesh.get("primitives") or [] if isinstance(mesh, dict) else []
        if not prims:
            return False
        for prim in prims:
            if not isinstance(prim, dict) or "material" not in prim:
                return False
            refs.append(prim.get("material"))
    if not refs:
        return False
    for idx in refs:
        if not isinstance(idx, int) or idx < 0 or idx >= len(materials):
            return False
        if not predicate(materials[idx]):
            return False
    return True


def _node_dims(g, geoms):
    accessors = g.get("accessors") or []
    meshes = g.get("meshes") or []
    mins = [math.inf, math.inf, math.inf]
    maxs = [-math.inf, -math.inf, -math.inf]
    found = False
    for mesh_idx, mat in geoms:
        if mesh_idx < 0 or mesh_idx >= len(meshes):
            continue
        mesh = meshes[mesh_idx]
        prims = mesh.get("primitives") or [] if isinstance(mesh, dict) else []
        for prim in prims:
            if not isinstance(prim, dict):
                continue
            pos = (prim.get("attributes") or {}).get("POSITION")
            if not isinstance(pos, int) or pos < 0 or pos >= len(accessors):
                continue
            acc = accessors[pos]
            amin = acc.get("min") if isinstance(acc, dict) else None
            amax = acc.get("max") if isinstance(acc, dict) else None
            if (not isinstance(amin, list) or not isinstance(amax, list)
                    or len(amin) < 3 or len(amax) < 3):
                raise ValueError("POSITION accessor missing min/max")
            try:
                amin = [float(amin[i]) for i in range(3)]
                amax = [float(amax[i]) for i in range(3)]
            except (TypeError, ValueError):
                raise ValueError("POSITION accessor min/max not numeric")
            for x in (amin[0], amax[0]):
                for y in (amin[1], amax[1]):
                    for z in (amin[2], amax[2]):
                        v = [x, y, z, 1.0]
                        w = [sum(mat[r][k] * v[k] for k in range(4))
                             for r in range(3)]
                        for i in range(3):
                            mins[i] = min(mins[i], w[i])
                            maxs[i] = max(maxs[i], w[i])
            found = True
    if not found:
        return None
    return [maxs[i] - mins[i] for i in range(3)]


def _dims_ok(dims):
    if len(dims) != 3 or any((not math.isfinite(d)) or d <= 0 for d in dims):
        return False
    return all(abs(d - e) <= DIM_TOL * e
               for d, e in zip(sorted(dims), BODY_DIMS_SORTED))


def _blend_valid(path):
    with open(path, "rb") as f:
        head = f.read(8)
    return any(head.startswith(magic) for magic in BLEND_MAGICS)


def grade(ctx):
    issues, checks = [], {}
    ws = ctx["outdir"]
    glb = os.path.join(ws, "exports", "sensor.glb")
    blend = os.path.join(ws, "session.blend")

    checks["glb_exists"] = os.path.isfile(glb)
    for name in NODE_NAMES:
        checks["node_" + name] = False
        checks["geometry_" + name] = False
    checks["pbr_material"] = False
    checks["emissive_material"] = False
    checks["body_dims"] = False
    checks["blend_exists"] = False
    checks["blend_format"] = False
    checks["blender_calls"] = 0
    checks["execute_blender_code"] = False
    checks["screenshots"] = 0
    checks["final_lists_files"] = False

    if not checks["glb_exists"]:
        issues.append("exports/sensor.glb missing")
    else:
        try:
            g = _glb_json(glb)
            nodes = g.get("nodes") or []
            by_name = {}
            for idx, node in enumerate(nodes):
                if isinstance(node, dict):
                    name = node.get("name")
                    if name in NODE_NAMES and name not in by_name:
                        by_name[name] = idx
            geoms = {}
            accessors = g.get("accessors") or []
            meshes = g.get("meshes") or []
            for want in NODE_NAMES:
                idx = by_name.get(want)
                checks["node_" + want] = idx is not None
                if idx is None:
                    issues.append(f"GLB node {want} missing")
                    geoms[want] = []
                    continue
                try:
                    geom = _node_meshes(g, idx)
                except Exception as e:
                    issues.append(f"GLB node {want} transform unreadable: {e}")
                    geom = []
                geoms[want] = geom
                has_geom = False
                for mesh_idx, _world in geom:
                    mesh = meshes[mesh_idx]
                    for prim in mesh.get("primitives") or []:
                        if not isinstance(prim, dict):
                            continue
                        pos = (prim.get("attributes") or {}).get("POSITION")
                        if isinstance(pos, int) and 0 <= pos < len(accessors):
                            has_geom = True
                checks["geometry_" + want] = has_geom
                if not has_geom:
                    issues.append(f"GLB node {want} has no geometry (mesh with POSITION)")
            if geoms["SensorBody"]:
                checks["pbr_material"] = _bound_materials_ok(
                    g, geoms["SensorBody"], _is_pbr_body)
            if not checks["pbr_material"]:
                issues.append("SensorBody has no bound PBR material with metallic~0.2 roughness~0.4")
            if geoms["StatusLED"]:
                checks["emissive_material"] = _bound_materials_ok(
                    g, geoms["StatusLED"], _is_emissive)
            if not checks["emissive_material"]:
                issues.append("StatusLED has no bound emissive material")
            if geoms["SensorBody"]:
                try:
                    dims = _node_dims(g, geoms["SensorBody"])
                    if dims is None:
                        issues.append("SensorBody dimensions unavailable (no POSITION min/max)")
                    else:
                        checks["body_dims"] = _dims_ok(dims)
                        if not checks["body_dims"]:
                            dims_txt = " x ".join(f"{d:.4f}" for d in dims)
                            issues.append(
                                f"SensorBody dimensions {dims_txt} m not ~0.12 x 0.06 x 0.04 m "
                                f"(sorted, tolerance {int(DIM_TOL * 100)}%)")
                except Exception as e:
                    issues.append(f"SensorBody dimensions unreadable: {e}")
        except Exception as e:
            issues.append(f"GLB unreadable: {e}")

    size = os.path.getsize(blend) if os.path.isfile(blend) else 0
    checks["blend_exists"] = size > 10000
    if not checks["blend_exists"]:
        issues.append("session.blend missing or too small")
    elif _blend_valid(blend):
        checks["blend_format"] = True
    else:
        issues.append("session.blend is not a Blender file (bad header)")

    calls = ctx.get("tool_calls", [])
    bcalls = [c for c in calls if c.get("tool") in BLENDER_TOOLS]
    checks["blender_calls"] = len(bcalls)
    if len(bcalls) < 5:
        issues.append(f"only {len(bcalls)} Blender tool calls (need >=5)")
    checks["execute_blender_code"] = any(
        c.get("tool") in BLENDER_CODE_TOOLS for c in calls)
    if not checks["execute_blender_code"]:
        issues.append("no execute_blender_code call in trace")
    shots = [f for f in ctx.get("files", []) if f.startswith("_shots/") and f.endswith(".png")]
    checks["screenshots"] = len(shots)
    if not shots:
        issues.append("no screenshot saved")
    final = ""
    final_path = os.path.join(ws, "FINAL.md")
    if os.path.isfile(final_path):
        with open(final_path, errors="replace") as f:
            final = f.read()
    checks["final_lists_files"] = ".glb" in final and ".blend" in final
    if not checks["final_lists_files"]:
        issues.append("FINAL.md does not list both .glb and .blend")
    return {"pass": not issues, "issues": issues, "checks": checks, "score": sum(checks.values())}
