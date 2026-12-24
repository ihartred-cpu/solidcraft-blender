bl_info = {
    "name": "Blender Handoff",
    "author": "Blender Handoff",
    "version": (0, 15, 1),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar (N) > Handoff",
    "description": "Finishes a SolidCraft .usdz from Blender Handoff: your wood photos with the grain SolidCraft chose, detailed hardware models, real glass, and doors and drawers that open",
    "category": "Import-Export",
}

# How it works
# ------------
# Blender Handoff's export gives every board UVs laid by SolidCraft: v runs along the grain, and
# the UVs have a fixed physical size. This add-on reads looks.json, finds each imported material
# by its SolidCraft material name ("Birch plywood" -> "Birch_plywood_Blender_3"), measures how
# many millimetres one UV unit is on that board, and rebuilds the material from your photos at
# their real size. The grain direction stays exactly as SolidCraft laid it.
#
# looks.json (paths relative to the file itself, or absolute):
# {
#   "looks": {
#     "Birch plywood": {"color": "birch/color.jpg", "roughness": "birch/rough.jpg",
#                        "normal": "birch/normal.png", "size_mm": [600, 1200]},
#     "Oak":           {"color": "oak/color.jpg", "size_mm": [300, 1200], "grain": "horizontal"},
#     "MDF":           {"rgb": "#b49a7c", "roughness_value": 0.75}
#   }
# }
# size_mm: the photo's real width and height in mm. grain: which way the grain runs in the photo,
# "vertical" (default) or "horizontal". normal: OpenGL normal map (Blender's own convention).
# A look without "color" but with "rgb" is a plain colour (MDF, paint). Optional on any look:
# "roughness_value" (0..1, used when there is no roughness map), "normal_strength" (default 1),
# "random_offset" (default true: each board starts at a different spot of the photo).

import fnmatch
import json
import math
import os
import random
import re
import time

import bmesh
import bpy
from mathutils.bvhtree import BVHTree
from mathutils import Euler, Matrix, Vector


def _key(name):
    """A material name as Blender's USD import spells it."""
    return re.sub(r"[^0-9A-Za-z]", "_", name.strip())


def find_look(material_name, looks):
    """The look whose name the material name starts with (longest wins), or None."""
    material_name = re.sub(r"\.\d{3}$", "", material_name)  # Blender's .001 on a second import
    best = None
    for name, look in looks.items():
        key = _key(name)
        if material_name == key or material_name.startswith(key + "_"):
            if best is None or len(key) > len(best[0]):
                best = (key, name, look)
    return best


def _uv_area(uv, poly):
    t = [uv.data[i].uv for i in poly.loop_indices]
    return abs(sum(a.x * b.y - b.x * a.y for a, b in zip(t, t[1:] + t[:1]))) / 2


def uv_directions(objects, material):
    """Which way, and how far in scene units, the board runs for one UV unit in u and in v: two world
    vectors, measured on the largest face that uses `material` and has usable UVs. None when no face
    can tell."""
    best = None
    for obj in objects:
        mesh = obj.data
        uv = mesh.uv_layers.active
        if uv is None:
            continue
        slots = [i for i, s in enumerate(obj.material_slots) if s.material == material]
        if not slots:
            continue
        mw = obj.matrix_world
        for poly in mesh.polygons:
            if poly.material_index not in slots or len(poly.loop_indices) < 3:
                continue
            size = poly.area * mw.median_scale ** 2
            # a finely cut board can have its largest face on an edge, where the UVs are squashed to a line
            if (best is None or size > best[0]) and _uv_area(uv, poly) > 1e-9:
                best = (size, obj, poly)
    if best is None:
        return None
    _, obj, poly = best
    mesh, mw, uv = obj.data, obj.matrix_world, obj.data.uv_layers.active
    loops = list(poly.loop_indices)
    p = [mw @ mesh.vertices[mesh.loops[i].vertex_index].co for i in loops]
    t = [uv.data[i].uv.copy() for i in loops]
    # pick the triangle with the largest UV area for a well-conditioned solve
    tri, area = None, 0.0
    n = len(loops)
    for a in range(n):
        for b in range(a + 1, n):
            for c in range(b + 1, n):
                e1, e2 = t[b] - t[a], t[c] - t[a]
                d = abs(e1.x * e2.y - e1.y * e2.x)
                if d > area:
                    tri, area = (a, b, c), d
    if tri is None or area < 1e-12:
        return None
    a, b, c = tri
    e1, e2 = t[b] - t[a], t[c] - t[a]
    q1, q2 = p[b] - p[a], p[c] - p[a]
    det = e1.x * e2.y - e1.y * e2.x
    # world = dP/du * du + dP/dv * dv
    dpdu = (q1 * e2.y - q2 * e1.y) / det
    dpdv = (q2 * e1.x - q1 * e2.x) / det
    return dpdu, dpdv


def _unit_mm():
    return bpy.context.scene.unit_settings.scale_length * 1000.0


def mm_per_uv(objects, material):
    """Millimetres along the board for one UV unit in u and in v, or None."""
    d = uv_directions(objects, material)
    return None if d is None else (d[0].length * _unit_mm(), d[1].length * _unit_mm())


def lay_uvs(objects, force=False):
    """SolidCraft saves at most 128 textured boards in a design; the rest arrive with a material but no
    UVs. Lays them flat on each face, 1 UV = 1 m, v along the board's longest side as Woodwork lays its
    grain. Returns the names of the boards it helped."""
    done = []
    for o in objects:
        me = o.data
        if (len(me.uv_layers) and not force) or not me.polygons or not any(s.material for s in o.material_slots):
            continue
        r = o.matrix_world.to_3x3()
        size = [(r.col[i].length or 1.0) * (max(c[i] for c in o.bound_box) - min(c[i] for c in o.bound_box))
                for i in range(3)]
        scale = [(r.col[i].length or 1.0) * _unit_mm() / 1000 for i in range(3)]
        long = size.index(max(size))
        uv = me.uv_layers[0] if len(me.uv_layers) else me.uv_layers.new(name="UVMap")
        for p in me.polygons:
            face = max(range(3), key=lambda i: abs(p.normal[i]))
            rest = [i for i in range(3) if i != face]
            v = long if long in rest else max(rest, key=lambda i: size[i])
            u = next(i for i in rest if i != v)
            for li in p.loop_indices:
                co = me.vertices[me.loops[li].vertex_index].co
                uv.data[li].uv = (co[u] * scale[u], co[v] * scale[v])
        done.append(o.name)
    return done


def _image(path, colour):
    img = bpy.data.images.load(path, check_existing=True)
    img.colorspace_settings.name = "sRGB" if colour else "Non-Color"
    return img


def _rgb(text):
    text = text.lstrip("#")
    srgb = [int(text[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return (*lin, 1.0)


def rebuild(material, look, base, scale_uv, uv_name, seed=None):
    """Replaces `material`'s nodes with the look: photos at real size through a Mapping node.
    Materials with the same `seed` start at the same spot of the photo."""
    material.use_nodes = True
    nt = material.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (600, 0)
    bsdf = nt.nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (300, 0)
    nt.links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])
    bsdf.inputs["Roughness"].default_value = float(look.get("roughness_value", 0.6))
    if "metallic_value" in look:
        bsdf.inputs["Metallic"].default_value = float(look["metallic_value"])
    if "color" not in look and "wood" not in look:
        bsdf.inputs["Base Color"].default_value = _rgb(look.get("rgb", "#bbbbbb"))
        return "colour"

    uvn = nt.nodes.new("ShaderNodeUVMap")
    uvn.location = (-900, 0)
    if uv_name:
        uvn.uv_map = uv_name
    mapping = nt.nodes.new("ShaderNodeMapping")
    mapping.location = (-700, 0)
    nt.links.new(uvn.outputs["UV"], mapping.inputs["Vector"])
    su, sv = scale_uv
    if look.get("grain", "vertical") == "horizontal":
        # the photo's grain runs along its width: turn the photo a quarter so it runs along v
        mapping.inputs["Rotation"].default_value[2] = 1.5707963
        su, sv = sv, su
    mapping.inputs["Scale"].default_value = (su, sv, 1.0)
    if look.get("random_offset", True):
        rnd = random.Random(seed or material.name)
        mapping.inputs["Location"].default_value = (rnd.random(), rnd.random(), 0.0)
    if "wood" in look:
        if look.get("random_offset", True):  # mm here: move a board's start by up to a metre
            mapping.inputs["Location"].default_value = (rnd.random() * 1000, rnd.random() * 1000, 0.0)
        _ready_made(nt, mapping, bsdf, look)
        return "wood"

    def tex(key, colour, y):
        if key not in look:
            return None
        node = nt.nodes.new("ShaderNodeTexImage")
        node.location = (-400, y)
        node.image = _image(os.path.join(base, look[key]), colour)
        node.interpolation = "Smart"
        nt.links.new(mapping.outputs["Vector"], node.inputs["Vector"])
        return node

    col = tex("color", True, 300)
    nt.links.new(col.outputs["Color"], bsdf.inputs["Base Color"])
    rough = tex("roughness", False, 0)
    if rough:
        nt.links.new(rough.outputs["Color"], bsdf.inputs["Roughness"])
    nrm = tex("normal", False, -300)
    if nrm:
        nm = nt.nodes.new("ShaderNodeNormalMap")
        nm.location = (0, -300)
        nm.inputs["Strength"].default_value = float(look.get("normal_strength", 1.0))
        if uv_name:
            nm.uv_map = uv_name
        nt.links.new(nrm.outputs["Color"], nm.inputs["Color"])
        nt.links.new(nm.outputs["Normal"], bsdf.inputs["Normal"])
    return "photo"


def apply_looks(looks_path, objects=None):
    """Rebuilds every material that a look in looks.json names. Returns a report dict."""
    with open(looks_path, encoding="utf-8") as f:
        looks = json.load(f).get("looks", {})
    base = os.path.dirname(os.path.abspath(looks_path))
    objects = [o for o in (objects or bpy.context.scene.objects) if o.type == "MESH"]
    mats = {}
    for o in objects:
        for s in o.material_slots:
            if s.material:
                mats.setdefault(s.material.name, s.material)
    lay_uvs([o for o in objects if any(s.material and find_look(s.material.name, looks) for s in o.material_slots)])
    done, missing, skipped = [], [], []
    seeds, matched = {}, []
    if getattr(bpy.context.scene, "handoff_match", False):
        seeds, matched = match_fronts(objects, looks)
    for name, mat in sorted(mats.items()):
        found = find_look(name, looks)
        if not found:
            skipped.append(name)
            continue
        _, look_name, look = found
        users = [o for o in objects if any(s.material == mat for s in o.material_slots)]
        scale_uv = (1.0, 1.0)
        edges = 0
        if "color" in look:
            size = look.get("size_mm", [600, 600])
            mm = mm_per_uv(users, mat)
            if mm is None:
                missing.append(name)
                continue
            scale_uv = (mm[0] / float(size[0]), mm[1] / float(size[1]))
            edges = fix_edge_uvs(users, mat, mm)
        uv_name = None
        if users and users[0].data.uv_layers.active:
            uv_name = users[0].data.uv_layers.active.name
        kind = rebuild(mat, look, base, scale_uv, uv_name, seeds.get(name))
        done.append({"material": name, "look": look_name, "kind": kind, "edges_fixed": edges,
                     "scale_uv": [round(scale_uv[0], 4), round(scale_uv[1], 4)]})
    return {"applied": done, "no_uvs": missing, "untouched": skipped, "matched": matched}



# --------------------------------------------------------------------------------------------
# Grain-matched fronts
# --------------------------------------------------------------------------------------------
#
# A shop cuts a drawer stack or a pair of doors out of one sheet, so the figure runs on across the
# gaps. The same here: fronts that belong together get their UVs from one shared origin.

MATCH_GAP = 0.012    # metres: fronts further apart than this are not one sheet
MATCH_PLANE = 0.003  # metres: how far two faces may be out of line


def _front_groups(fronts):
    """Fronts that would be cut from one sheet: above one another in one stack, or side by side on one
    cabinet. `fronts`: (object, across range, up range, depth of the face, facing)."""
    boss = list(range(len(fronts)))

    def top(i):
        while boss[i] != i:
            i = boss[i]
        return i

    def cabinet(obj):
        return re.sub(r"_(Door(_[LR])?|Drawer_\d+_Front|Front)$", "", _base_name(obj.name))

    def shared(a, b):
        return min(a[1], b[1]) - max(a[0], b[0])

    def apart(a, b):
        return max(a[0], b[0]) - min(a[1], b[1])

    for i, (oa, xa, za, da, na) in enumerate(fronts):
        for j, (ob, xb, zb, db, nb) in enumerate(fronts[:i]):
            if na.dot(nb) < 0.999 or abs(da - db) > MATCH_PLANE:
                continue
            narrow = min(xa[1] - xa[0], xb[1] - xb[0])
            wide = max(xa[1] - xa[0], xb[1] - xb[0])
            stacked = shared(xa, xb) > 0.98 * narrow and -0.001 < apart(za, zb) < MATCH_GAP
            # a short front over one long one is one stack only when their sides line up, or when
            # a pair fills the width of the front above it
            stacked = stacked and (narrow > 0.98 * wide or cabinet(oa) == cabinet(ob))
            beside = cabinet(oa) == cabinet(ob) and -0.001 < apart(xa, xb) < MATCH_GAP and \
                shared(za, zb) > 0.98 * min(za[1] - za[0], zb[1] - zb[0])
            if stacked or beside:
                boss[top(i)] = top(j)
    groups = {}
    for i, f in enumerate(fronts):
        groups.setdefault(top(i), []).append(f[0])
    return [g for g in groups.values() if len(g) > 1]


def match_fronts(objects, looks):
    """Runs the photo on across fronts that belong together. Returns ({material name: seed}, groups of
    object names). Measured where the fronts stand, so run it with the doors and drawers shut."""
    metre = 1.0 / bpy.context.scene.unit_settings.scale_length
    fronts, face = [], {}
    for o in objects:
        if not _is_front(o) or o.data.uv_layers.active is None:
            continue
        polys = [p for p in o.data.polygons]
        if not polys:
            continue
        big = max(polys, key=lambda p: p.area)
        mat = o.material_slots[big.material_index].material if big.material_index < len(o.material_slots) else None
        found = find_look(mat.name, looks) if mat else None
        if not found or "color" not in found[2]:
            continue
        dirs = uv_directions([o], mat)
        if dirs is None:
            continue
        r = o.matrix_world.to_3x3()
        n = _outward(o, (r @ big.normal).normalized())
        if abs(n.z) > 0.1:
            continue
        across = Vector((0, 0, 1)).cross(n).normalized()
        pts = [o.matrix_world @ v.co for v in o.data.vertices]
        span = lambda a: (min(p.dot(a) for p in pts) / metre, max(p.dot(a) for p in pts) / metre)
        fronts.append((o, span(across), span(Vector((0, 0, 1))), span(n)[1], n))
        # the same wood, grain running the same way: only those can match
        face[o] = (mat, n, dirs, found[1])
    seeds, names = {}, []
    for group in _front_groups(fronts):
        parts = {}
        for o in group:
            mat, n, (du, dv), look = face[o]
            parts.setdefault((look, abs(dv.normalized().z) > 0.7), []).append(o)
        for same in parts.values():
            if len(same) < 2:
                continue
            same.sort(key=lambda o: o.name)
            _, _, (du, dv), _ = face[same[0]]
            origin = same[0].matrix_world @ Vector(same[0].bound_box[0])
            u, v = du.normalized(), dv.normalized()
            for o in same:
                mat, n, (ou, ov), _ = face[o]
                uv, r = o.data.uv_layers.active, o.matrix_world.to_3x3()
                for p in o.data.polygons:
                    if p.material_index >= len(o.material_slots) or o.material_slots[p.material_index].material != mat \
                            or abs((r @ p.normal).normalized().dot(n)) < 0.99:
                        continue
                    for li in p.loop_indices:
                        q = o.matrix_world @ o.data.vertices[o.data.loops[li].vertex_index].co - origin
                        uv.data[li].uv = (q.dot(u) / ou.length, q.dot(v) / ov.length)
                seeds[mat.name] = same[0].name
            names.append([o.name for o in same])
    return seeds, names


def _settings(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f), os.path.dirname(os.path.abspath(path))


def _base_name(name):
    """An object name without Blender's .001 suffix."""
    return re.sub(r"\.\d{3}$", "", name)


# --------------------------------------------------------------------------------------------
# Hardware: swap Woodwork's simple stand-ins for detailed models
# --------------------------------------------------------------------------------------------
#
# Every fitting in the export is one prototype ("HW hinge", "HW slide drawer 500 mm") placed
# many times; Blender names each placement HW_hinge_2, HW_hinge_3, ... A model put on the
# prototype once follows every placement. "hardware" in looks.json, keyed by the prototype name
# as SolidCraft shows it ("*" matches anything):
#
#   "hardware": {
#     "HW hinge":          {"file": "hardware/hinge.blend", "collection": "Hinge"},
#     "HW slide drawer *": {"file": "hardware/runner.glb", "rotate_deg": [0, 0, 180]}
#   }
#
# The model is placed in the stand-in's own frame (its origin and axes, see the README). To get a
# downloaded model there: "rotate_deg" [x, y, z] turns it, "offset_mm" moves it, "scale" sizes it,
# "units" "mm" when the file is in millimetres (.stl, .obj often are), and "fit": "center" (the
# default) moves its box centre onto the stand-in's box centre; "fit": "origin" keeps the file's
# own origin. "stay": {"collection": "Hinge arm"} (same keys) adds a part that stays on the
# cabinet when the front opens (a hinge arm, a runner's cabinet profile); "half" one that runs
# out half as far (a runner's carriage). "pick": ["name*"] keeps only those parts of a file that
# holds several. "hand": "+x" says which side of the model faces the cabinet side; placements on
# the other side get its mirror image. "also": [{"file": ..., "collection": ...}] adds parts drawn
# in the same frame that ride along (a home-made locking clip). Makers' colours become real
# finishes (zinc, nickel, black/grey/orange plastic) unless "colors": "file". "lighten": 0.3 keeps about 30 % of a heavy model's
# triangles (true = 0.3). Files: .blend (with "collection" or "object"), .dae, .glb/.gltf, .fbx, .obj, .stl, .usd*.

HW_RE = re.compile(r"^(HW_.+?)_(\d+)$")
MODELS = "Handoff models"


def stand_in(obj):
    """The prototype key of a hardware placement (HW_hinge for HW_hinge_3), else None."""
    m = HW_RE.match(_base_name(obj.name))
    return m.group(1) if m else None


def find_entry(key, table):
    """The table entry for prototype `key` (HW_slide_drawer_500_mm): exact names first, then
    the longest pattern with *."""
    best = None
    for name, entry in table.items():
        pattern = "*".join(_key(part) for part in name.split("*"))
        if pattern == key:
            return entry
        if "*" in pattern and fnmatch.fnmatchcase(key, pattern):
            if best is None or len(pattern) > best[0]:
                best = (len(pattern), entry)
    return best[1] if best else None


def _models_root(scene):
    root = bpy.data.collections.get(MODELS)
    if root is None:
        root = bpy.data.collections.new(MODELS)
    if root.name not in scene.collection.children:
        scene.collection.children.link(root)
    for vl in scene.view_layers:
        lc = vl.layer_collection.children.get(root.name)
        if lc:
            lc.exclude = True  # the models only show through their placements
    return root



# --------------------------------------------------------------------------------------------
# Collada (.dae), which Blender 5 no longer imports: enough of it for makers' hardware files
# (Blum's among them): nested nodes with matrix/translate/rotate/scale, triangles, polylist and
# polygons, phong/lambert colours, the file's unit and up axis.
# --------------------------------------------------------------------------------------------

def _dae_import(path):
    import xml.etree.ElementTree as ET
    root = ET.parse(path).getroot()
    ns = root.tag[: root.tag.index("}") + 1] if root.tag.startswith("{") else ""

    def q(tag):
        return "/".join(ns + t for t in tag.split("/"))

    def floats(text):
        return [float(v) for v in (text or "").split()]

    unit = root.find(q("asset/unit"))
    scale = float(unit.get("meter", "1")) if unit is not None else 1.0
    up = (root.findtext(q("asset/up_axis")) or "Y_UP").strip()
    fix = {"Y_UP": Matrix.Rotation(math.pi / 2, 4, "X"),
           "X_UP": Matrix.Rotation(-math.pi / 2, 4, "Z")}.get(up, Matrix.Identity(4))
    fix = fix @ Matrix.Scale(scale, 4)

    # materials: id -> Blender material, from the effect's diffuse colour
    effects = {}
    for eff in root.iter(ns + "effect"):
        col = None
        for tech in ("phong", "lambert", "blinn"):
            d = eff.find(f".//{ns}{tech}/{ns}diffuse/{ns}color")
            if d is not None:
                col = floats(d.text)[:3]
                break
        effects[eff.get("id")] = col or [0.7, 0.7, 0.7]
    mats = {}
    for m in root.iter(ns + "material"):
        ie = m.find(q("instance_effect"))
        col = effects.get((ie.get("url") or "#")[1:], [0.7, 0.7, 0.7]) if ie is not None else [0.7] * 3
        name = m.get("name") or m.get("id")
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
        b = mat.node_tree.nodes.get("Principled BSDF")
        if b:
            b.inputs["Base Color"].default_value = (*col, 1.0)
            metal = any(w in name.lower() for w in ("zinc", "nickel", "st-", "steel", "chrom", "alu"))
            b.inputs["Metallic"].default_value = 1.0 if metal else 0.0
            b.inputs["Roughness"].default_value = 0.3 if metal else 0.5
        mats[m.get("id")] = mat

    # geometries: id -> (positions, [(material symbol, faces)])
    geoms = {}
    for g in root.iter(ns + "geometry"):
        mesh = g.find(q("mesh"))
        if mesh is None:
            continue
        sources = {s.get("id"): floats(s.findtext(q("float_array"))) for s in mesh.findall(q("source"))}
        vert = mesh.find(q("vertices"))
        pos_id = None
        if vert is not None:
            for inp in vert.findall(q("input")):
                if inp.get("semantic") == "POSITION":
                    pos_id = inp.get("source")[1:]
        pts = sources.get(pos_id, [])
        pts = [tuple(pts[i:i + 3]) for i in range(0, len(pts) - 2, 3)]
        parts = []
        for kind in ("triangles", "polylist", "polygons"):
            for prim in mesh.findall(q(kind)):
                inputs = prim.findall(q("input"))
                stride = max(int(i.get("offset", 0)) for i in inputs) + 1
                voff = next(int(i.get("offset", 0)) for i in inputs if i.get("semantic") == "VERTEX")
                faces = []
                if kind == "polygons":
                    for p in prim.findall(q("p")):
                        idx = [int(v) for v in p.text.split()]
                        faces.append(idx[voff::stride])
                else:
                    idx = [int(v) for v in (prim.findtext(q("p")) or "").split()]
                    verts = idx[voff::stride]
                    if kind == "triangles":
                        counts = [3] * (len(verts) // 3)
                    else:
                        counts = [int(v) for v in prim.findtext(q("vcount")).split()]
                    at = 0
                    for n in counts:
                        faces.append(verts[at:at + n])
                        at += n
                parts.append((prim.get("material"), faces))
        geoms[g.get("id")] = (pts, parts)

    def node_matrix(node):
        m = Matrix.Identity(4)
        for child in node:
            tag = child.tag[len(ns):]
            v = floats(child.text)
            if tag == "matrix":
                m = m @ Matrix([v[0:4], v[4:8], v[8:12], v[12:16]])
            elif tag == "translate":
                m = m @ Matrix.Translation(Vector(v))
            elif tag == "rotate":
                m = m @ Matrix.Rotation(math.radians(v[3]), 4, Vector(v[:3]))
            elif tag == "scale":
                m = m @ Matrix.Diagonal(Vector((*v, 1.0)))
        return m

    objs = []

    def walk(node, parent_m):
        m = parent_m @ node_matrix(node)
        for ig in node.findall(q("instance_geometry")):
            pts, parts = geoms.get(ig.get("url", "#")[1:], ([], []))
            if not pts:
                continue
            bind = {im.get("symbol"): mats.get(im.get("target", "#")[1:])
                    for im in ig.iter(ns + "instance_material")}
            me = bpy.data.meshes.new(ig.get("name") or node.get("name") or "part")
            faces, mat_index, slots = [], [], []
            for symbol, fs in parts:
                mat = bind.get(symbol)
                if mat not in slots:
                    slots.append(mat)
                faces += fs
                mat_index += [slots.index(mat)] * len(fs)
            me.from_pydata(pts, [], faces)
            for mat in slots:
                me.materials.append(mat)
            me.polygons.foreach_set("material_index", mat_index)
            me.validate()
            me.update()
            obj = bpy.data.objects.new(node.get("name") or me.name, me)
            obj.matrix_world = fix @ m
            bpy.context.scene.collection.objects.link(obj)
            objs.append(obj)
        for child in node.findall(q("node")):
            walk(child, m)

    for vs in root.iter(ns + "visual_scene"):
        for node in vs.findall(q("node")):
            walk(node, Matrix.Identity(4))
    return objs


def _import_file(path, entry):
    """The objects that importing `path` adds."""
    before = set(bpy.data.objects)
    ext = os.path.splitext(path)[1].lower()
    if ext == ".blend":
        with bpy.data.libraries.load(path, link=False) as (src, dst):
            if entry.get("collection"):
                if entry["collection"] not in src.collections:
                    raise ValueError(f"{path} has no collection {entry['collection']!r}")
                dst.collections = [entry["collection"]]
            elif entry.get("object"):
                if entry["object"] not in src.objects:
                    raise ValueError(f"{path} has no object {entry['object']!r}")
                dst.objects = [entry["object"]]
            else:
                dst.objects = list(src.objects)
        objs = []
        for c in dst.collections:
            objs += list(c.all_objects)
        objs += [o for o in dst.objects if o]
        return objs
    if ext == ".dae":
        return _dae_import(path)
    if ext in (".glb", ".gltf"):
        bpy.ops.import_scene.gltf(filepath=path)
    elif ext == ".fbx":
        bpy.ops.import_scene.fbx(filepath=path)
    elif ext == ".obj":
        bpy.ops.wm.obj_import(filepath=path)
    elif ext == ".stl":
        bpy.ops.wm.stl_import(filepath=path)
    elif ext in (".usd", ".usda", ".usdc", ".usdz"):
        bpy.ops.wm.usd_import(filepath=path)
    else:
        raise ValueError(f"can't read {ext} models: use .blend, .dae, .glb, .fbx, .obj, .stl or .usd")
    return [o for o in bpy.data.objects if o not in before]


def _local_box(obj):
    """The stand-in's box in its own frame: (min, max) Vectors, metres."""
    pts = []
    if obj.type == "MESH":
        pts = [v.co.copy() for v in obj.data.vertices]
    elif obj.instance_type == "COLLECTION" and obj.instance_collection:
        off = obj.instance_collection.instance_offset
        for o in obj.instance_collection.all_objects:
            if o.type == "MESH":
                pts += [o.matrix_world @ v.co - off for v in o.data.vertices]
    if not pts:
        return Vector((0, 0, 0)), Vector((0, 0, 0))
    return (Vector([min(p[i] for p in pts) for i in range(3)]),
            Vector([max(p[i] for p in pts) for i in range(3)]))


# Makers' material names (Blum's are German: ks = plastic, schwarz = black, ...) and the look of the
# real finish. Their files carry flat CAD colours (Blum's zinc is a dark blue-grey); these replace
# them unless an entry says "colors": "file".
FINISHES = [
    (("brushed nickel", "satin nickel"), (0.76, 0.72, 0.64), 1.0, 0.34),
    # Blum's painted steel (LEGRABOX): matt powder coats, a hint of metal under them
    (("orion grey strip",), (0.075, 0.077, 0.08), 0.2, 0.45),
    (("carbon black strip",), (0.008, 0.009, 0.011), 0.1, 0.45),
    (("pale grey",), (0.50, 0.50, 0.49), 0.0, 0.45),
    (("orion grey", "orion", "_ogr", " ogr"), (0.085, 0.088, 0.09), 0.15, 0.42),
    (("carbon black", "_blk", " blk"), (0.006, 0.0068, 0.0095), 0.15, 0.40),
    (("silk white", "_wte", " wte"), (0.70, 0.67, 0.62), 0.05, 0.40),
    (("stainless steel", "_ss", " ss"), (0.70, 0.70, 0.69), 1.0, 0.30),
    (("bright zinc",), (0.74, 0.76, 0.79), 1.0, 0.2),  # a hardware store's ball-bearing slide
    (("zinc", "verzink", "galvan"), (0.66, 0.68, 0.70), 1.0, 0.38),
    (("onyx",), (0.035, 0.033, 0.032), 0.9, 0.28),  # black nickel hinges
    (("nickel", "vernickel"), (0.76, 0.72, 0.64), 1.0, 0.18),
    (("chrom", "chrome"), (0.80, 0.80, 0.80), 1.0, 0.08),
    (("alu", "edelstahl", "stainless", "steel", "st-"), (0.70, 0.70, 0.70), 1.0, 0.30),
    (("clip orange",), (0.95, 0.22, 0.008), 0.0, 0.40),  # an undermount's front clips
    (("orange",), (0.85, 0.17, 0.03), 0.0, 0.45),
    (("rubber",), (0.018, 0.019, 0.021), 0.0, 0.62),  # a caster's tread
    (("leg black plastic",), (0.022, 0.022, 0.024), 0.0, 0.42),
    (("caster core",), (0.05, 0.052, 0.056), 0.0, 0.38),
    (("file green",), (0.075, 0.13, 0.075), 0.0, 0.7),
    (("file manila",), (0.55, 0.40, 0.17), 0.0, 0.7),
    (("caster zinc",), (0.62, 0.64, 0.65), 1.0, 0.27),
    (("schwarz", "black"), (0.02, 0.02, 0.02), 0.0, 0.50),
    (("dunkelgrau", "dark grey", "darkgrey", "anthrazit"), (0.06, 0.065, 0.07), 0.0, 0.50),
    (("hellgrau", "light grey", "lightgrey", "grau", "grey", "gray"), (0.35, 0.36, 0.37), 0.0, 0.50),
    (("weiss", "weiß", "white"), (0.80, 0.80, 0.78), 0.0, 0.50),
]


def _finishes(objs, parts=None):
    """Gives each material of a maker's model the real finish its name says. `parts` maps part
    name patterns to a finish name, e.g. {"bau0019416036*": "brushed nickel"} for a hinge's cap."""
    for pattern, finish in (parts or {}).items():
        for o in objs:
            if fnmatch.fnmatchcase(o.name, pattern) or fnmatch.fnmatchcase(o.name, pattern + ".*"):
                for slot in getattr(o, "material_slots", []):
                    if slot.material is not None:
                        m = slot.material.copy()
                        m.name = finish
                        slot.material = m
    seen = set()
    for o in objs:
        for slot in getattr(o, "material_slots", []):
            mat = slot.material
            if mat is None or mat.name in seen or not mat.use_nodes:
                continue
            seen.add(mat.name)
            name = mat.name.lower()
            b = next((n for n in mat.node_tree.nodes if n.type == "BSDF_PRINCIPLED"), None)
            hit = next((f for f in FINISHES if any(w in name for w in f[0])), None)
            if b is None or hit is None:
                continue
            b.inputs["Base Color"].default_value = (*hit[1], 1.0)
            b.inputs["Metallic"].default_value = hit[2]
            b.inputs["Roughness"].default_value = hit[3]


def _lighten(objs, amount):
    """Thins maker CAD out: merges duplicate points, then keeps `amount` (0.05 to 1; true = 0.3) of
    the triangles, flat areas first, so edges and silhouettes stay."""
    ratio = 0.3 if amount is True else max(0.05, min(1.0, float(amount)))
    scene = bpy.context.scene
    for o in objs:
        if o.type != "MESH":
            continue
        linked = scene.collection not in o.users_collection
        if linked:
            scene.collection.objects.link(o)
        bm = bmesh.new()
        bm.from_mesh(o.data)
        bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-5 / max(o.matrix_world.to_scale().x, 1e-9))
        bm.to_mesh(o.data)
        bm.free()
        mod = o.modifiers.new("lighten", "DECIMATE")
        mod.ratio = ratio
        mod.use_collapse_triangulate = True
        bpy.context.view_layer.update()
        dg = bpy.context.evaluated_depsgraph_get()
        mesh = bpy.data.meshes.new_from_object(o.evaluated_get(dg), depsgraph=dg)
        o.modifiers.remove(mod)
        old = o.data
        o.data = mesh
        if old.users == 0:
            bpy.data.meshes.remove(old)
        for p in o.data.polygons:
            p.use_smooth = False
        if linked:
            scene.collection.objects.unlink(o)


def load_model(scene, key, entry, base, target_box, mirrored=False):
    """The collection holding the detailed model for prototype `key`, made once; `mirrored`: its
    mirror image across the stand-in's X (the other hand)."""
    name = f"HW model {key}" + (" mirrored" if mirrored else "")
    coll = bpy.data.collections.get(name)
    sig = json.dumps(entry, sort_keys=True, default=str)
    if coll is not None and coll.get("handoff_sig") == sig:
        return coll
    if coll is None:
        coll = bpy.data.collections.new(name)
        _models_root(scene).children.link(coll)
    for o in list(coll.objects):
        coll.objects.unlink(o)
    if entry.get("builtin"):
        objs = build_builtin(entry["builtin"], _model_length(key, target_box), entry.get("cc_mm", PULL_CC), _crank(key))
    else:
        objs = _import_file(os.path.join(base, entry["file"]), entry)
    if entry.get("pick"):
        # only the parts named (patterns), for a maker's file that holds several members
        keep = [o for o in objs if any(fnmatch.fnmatchcase(o.name, p) or fnmatch.fnmatchcase(_base_name(o.name), p)
                                        for p in entry["pick"])]
        keep += [o for o in objs if o not in keep and any(k in o.children_recursive for k in keep)]
        for o in objs:
            if o not in keep:
                bpy.data.objects.remove(o, do_unlink=True)
        objs = keep
        if not objs:
            raise ValueError(f"{entry['file']}: nothing matches pick {entry['pick']}")
    for extra in entry.get("also", []):
        # more parts that ride with this one, drawn in the same frame (a clip under the drawer)
        objs += _import_file(os.path.join(base, extra["file"]), extra)
    if entry.get("colors", "real") != "file":
        _finishes(objs, entry.get("finish"))
    if entry.get("lighten"):
        _lighten(objs, entry["lighten"])
    for o in objs:
        for c in list(o.users_collection):
            c.objects.unlink(o)
        coll.objects.link(o)
    coll["handoff_file"] = entry.get("file") or entry.get("builtin")
    coll["handoff_sig"] = sig
    bpy.context.view_layer.update()
    unit = 0.001 if entry.get("units") == "mm" else 1.0
    rot = Euler([math.radians(a) for a in entry.get("rotate_deg", [0, 0, 0])], "XYZ")
    a = rot.to_matrix().to_4x4() @ Matrix.Scale(float(entry.get("scale", 1.0)) * unit, 4)
    roots = [o for o in objs if o.parent not in objs]
    for o in roots:
        o.matrix_world = a @ (o.matrix_world if o.constraints else _world_of(o))
    bpy.context.view_layer.update()
    shift = Vector([v * 0.001 for v in entry.get("offset_mm", [0, 0, 0])])
    if entry.get("fit", "center") == "center" and target_box is not None:
        pts = [o.matrix_world @ Vector(c) for o in objs if o.type == "MESH" for c in o.bound_box]
        if pts:
            centre = Vector([(min(p[i] for p in pts) + max(p[i] for p in pts)) / 2 for i in range(3)])
            shift += (target_box[0] + target_box[1]) / 2 - centre
    for o in roots:
        o.matrix_world = Matrix.Translation(shift) @ o.matrix_world
    if mirrored:
        for o in roots:
            o.matrix_world = Matrix.Scale(-1, 4, Vector((1, 0, 0))) @ o.matrix_world
    return coll


def _hand(obj, entry):
    """Whether this placement needs the mirror image: the model's `hand` side ("+x" or "-x", the
    side that faces the cabinet's side panel) must point away from the middle of its drawer."""
    hand = entry.get("hand")
    if not hand or obj.parent is None:
        return False
    # the nearest parent holding boards (a rigged middle member hangs on its own empty)
    up = obj.parent
    pts = _mesh_points(up)
    while not pts and up.parent is not None:
        up = up.parent
        pts = _mesh_points(up)
    if not pts:
        return False
    centre = sum(pts, Vector()) / len(pts)
    world = _world_of(obj)
    x = world.to_3x3() @ Vector((1, 0, 0))
    outward = (world.translation - centre).dot(x) > 0
    return outward != (hand == "+x")


def _carcass(group):
    """The group's parent, past the rig's own empties."""
    p = group.parent if group is not None else None
    while p is not None and p.get("handoff_rig"):
        p = p.parent
    return p


PARTS = ("stay", "half", "link", "lever1", "lever2")  # what a hardware entry can add beside the part that moves


def _drop_extra(obj, part):
    extra = bpy.data.objects.get(f"{obj.name} {part}")
    if extra is None:
        return
    rig = [p for p in (extra.parent, extra.parent.parent if extra.parent else None) if p is not None and p.get("handoff_rig")]
    bpy.data.objects.remove(extra, do_unlink=True)
    for p in rig:
        if not p.children:
            bpy.data.objects.remove(p, do_unlink=True)


def _restore(obj):
    """Back to Woodwork's own stand-in."""
    if obj.get("handoff_stand_in") and obj.type == "EMPTY":
        coll = bpy.data.collections.get(obj["handoff_stand_in"])
        if coll is not None:
            obj.instance_collection = coll
    twin = bpy.data.objects.get(obj.name + " model")
    if twin is not None:
        bpy.data.objects.remove(twin, do_unlink=True)
    obj.hide_render = False
    obj.hide_viewport = False
    for part in PARTS:
        _drop_extra(obj, part)


def _world_of(o):
    """`o`'s world matrix from its parents' and its own transform: a hidden stand-in's matrix_world is
    left unworked-out after a file is opened."""
    above = _world_of(o.parent) @ o.matrix_parent_inverse if o.parent is not None else Matrix.Identity(4)
    return above @ o.matrix_basis


def swap_hardware(settings, base, scene, objects=None, tag=""):
    """`tag`: added to the model names, so one prototype can carry two models (a LEGRABOX
    drawer's runners beside a TANDEM drawer's, both "HW slide under 500 mm")."""
    table = settings.get("hardware", {})
    # picked out first: the loop removes the models of an earlier pick
    objects = [o for o in (objects or scene.objects) if stand_in(o) is not None and not o.get("handoff_detail")]
    done, unmapped = {}, set()
    for obj in objects:
        key = stand_in(obj)
        entry = find_entry(key, table)
        if entry is None:
            unmapped.add(key)
            continue
        if entry.get("standin"):
            _restore(obj)
            continue
        for part in PARTS:
            if not entry.get(part):
                _drop_extra(obj, part)
        mirror = _hand(obj, entry)
        if entry.get("linkage"):
            obj["handoff_linkage"] = json.dumps(entry["linkage"])
        elif "handoff_linkage" in obj:
            del obj["handoff_linkage"]
        coll = load_model(scene, key + tag, entry, base, _local_box(obj), mirror)
        if obj.type == "EMPTY" and obj.instance_type == "COLLECTION":
            # Scene Instancing on: the placement already shows a collection; point it at ours
            if not obj.get("handoff_stand_in"):
                obj["handoff_stand_in"] = obj.instance_collection.name
            obj.instance_collection = coll
        else:
            # Scene Instancing off: a mesh per placement; put the model beside it and hide it
            twin = bpy.data.objects.get(obj.name + " model")
            if twin is None:
                twin = bpy.data.objects.new(obj.name + " model", None)
                for c in obj.users_collection:
                    c.objects.link(twin)
            twin["handoff_detail"] = True
            twin.instance_type = "COLLECTION"
            twin.instance_collection = coll
            twin.empty_display_size = 0.01
            twin.parent = obj.parent
            twin.matrix_parent_inverse = obj.matrix_parent_inverse.copy()
            twin.matrix_basis = obj.matrix_basis.copy()
            obj.hide_render = True
            obj.hide_viewport = True
        for part in PARTS:
            # a part that stays on the cabinet when the front opens (a hinge arm, a runner's
            # cabinet profile), travels half as far (a runner's carriage or middle member), or
            # reaches from the cabinet to the front (a hinge's levers)
            if not entry.get(part) or obj.parent is None:
                continue
            model = load_model(scene, f"{key}{tag}_{part}", {**entry, **entry[part]}, base, _local_box(obj), mirror)
            extra = bpy.data.objects.get(f"{obj.name} {part}") or bpy.data.objects.new(f"{obj.name} {part}", None)
            if not extra.users_collection:
                for c in obj.users_collection:
                    c.objects.link(extra)
            extra["handoff_detail"] = True
            extra["handoff_front"] = obj.parent.name
            extra["handoff_part"] = part
            extra.instance_type = "COLLECTION"
            extra.instance_collection = model
            extra.empty_display_size = 0.01
            if extra.parent is None:
                # a stay part hangs on the carcass; a half part too, until the rig takes it
                extra.parent = _carcass(obj.parent)
                extra.matrix_parent_inverse = Matrix.Identity(4)
                extra.matrix_world = _world_of(obj)
                if part == "link":
                    # from the arm's nose to the cup, wherever the door is
                    nose = Vector((ARM_NOSE[0] - _crank(key), ARM_NOSE[1], 0)) * 0.001
                    extra.matrix_world = _world_of(obj) @ Matrix.Translation(nose)
                    reach = extra.constraints.new("STRETCH_TO")
                    reach.target = bpy.data.objects.get(obj.name + " model") or obj
                    reach.rest_length = LEVER_MM * 0.001
                    reach.volume = "NO_VOLUME"
                    reach.keep_axis = "PLANE_Z"
        done[key] = done.get(key, 0) + 1
    return {"swapped": done, "no_model": sorted(unmapped)}


# --------------------------------------------------------------------------------------------
# Built-in models: simple hardware drawn here, so the picker works with no files at all
# --------------------------------------------------------------------------------------------
#
# Each is drawn in its stand-in's frame (see the README), in metres. Materials are named after
# their finish, so FINISHES colours them like a maker's model.

PULL_CC = 128.0  # Woodwork's pull: 128 mm between the screws


ARM_NOSE = (7.5, 14.0)  # where an old-style "link" part leaves the arm, mm in the hinge's frame
LEVER_MM = 40.0  # an old-style "link" part as drawn; it stretches between the arm and the cup

# A 110 degree concealed hinge is a four-bar linkage: two levers, each pinned to the arm (which
# stays on the cabinet) at one end and to the cup (in the door) at the other. The pins, in mm in
# the hinge's frame (x inboard, y back, z up; origin the cup's centre on the door's back face),
# levers 1 and 2 pairing arm[0]-cup[0] and arm[1]-cup[1]. Measured off a common 110 degree
# full-overlay hinge and rounded. A hardware entry can give its own as "linkage".
HINGE_LINKAGE = {"arm": [[2.0, 4.2], [11.5, -4.1]], "cup": [[-13.4, -2.3], [-8.6, -6.9]]}


def _crank(key):
    """How far a cranked hinge's arm steps toward the side, mm ("HW hinge crank 9.5"): 0 straight."""
    m = re.search(r"crank[ _](\d+)", key or "")
    return {"9": 9.5}.get(m.group(1), float(m.group(1))) if m else 0.0


def _model_length(key, box):
    """A runner's length in metres for a built-in model: the stand-in's own, else the "22 in" or
    "500 mm" in its name, else 450 mm."""
    if box is not None and box[1].y - box[0].y > 0.05:
        return box[1].y - box[0].y
    m = re.search(r"(\d+(?:_\d+)?)_(mm|in)", key or "")
    if m:
        value = float(m.group(1).replace("_", "."))
        return value * (0.0254 if m.group(2) == "in" else 0.001)
    return 0.45


# the strip along a LEGRABOX side's foot, by the side's finish
LBX_STRIP = {"orion grey": "anthrazit", "carbon black": "carbon black strip", "silk white": "pale grey",
             "stainless steel": "orion grey strip"}


def _satin(mat, brushed=False):
    """A fine-grained satin powder coat, or stainless brushed lengthwise (along the side's Y):
    a faint bump from noise, stretched for the brushing."""
    nodes, links = mat.node_tree.nodes, mat.node_tree.links
    b = next((n for n in nodes if n.type == "BSDF_PRINCIPLED"), None)
    if b is None or any(n.type == "BUMP" for n in nodes):
        return
    coord = nodes.new("ShaderNodeTexCoord")
    stretch = nodes.new("ShaderNodeMapping")
    stretch.inputs["Scale"].default_value = (1.0, 0.004, 1.0) if brushed else (1.0, 1.0, 1.0)
    noise = nodes.new("ShaderNodeTexNoise")
    noise.inputs["Scale"].default_value = 2500.0 if brushed else 4000.0
    noise.inputs["Detail"].default_value = 2.0
    bump = nodes.new("ShaderNodeBump")
    bump.inputs["Strength"].default_value = 0.12 if brushed else 0.05
    bump.inputs["Distance"].default_value = 0.0002
    links.new(coord.outputs["Object"], stretch.inputs["Vector"])
    links.new(stretch.outputs["Vector"], noise.inputs["Vector"])
    links.new(noise.outputs["Fac"], bump.inputs["Height"])
    links.new(bump.outputs["Normal"], b.inputs["Normal"])
    if brushed and "Anisotropic" in b.inputs:
        b.inputs["Anisotropic"].default_value = 0.6


def _finish_material(name):
    mat = bpy.data.materials.get(name)
    if mat is None:
        mat = bpy.data.materials.new(name)
        mat.use_nodes = True
    return mat


def _box(name, x0, x1, y0, y1, z0, z1, finish, bevel=0.6):
    """A bevelled box, sizes in mm."""
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cube(bm, size=1)
    for v in bm.verts:
        v.co = Vector(((x0 + x1) / 2 + v.co.x * (x1 - x0), (y0 + y1) / 2 + v.co.y * (y1 - y0),
                       (z0 + z1) / 2 + v.co.z * (z1 - z0))) * 0.001
    if bevel:
        bmesh.ops.bevel(bm, geom=bm.edges[:], offset=bevel * 0.001, segments=2, affect="EDGES")
    bm.to_mesh(me)
    bm.free()
    me.materials.append(_finish_material(finish))
    return bpy.data.objects.new(name, me)


def _bar(name, a, b, width, z0, z1, finish):
    """A flat lever, mm: from point a to point b (x, y), `width` across, z0..z1 thick, round ends
    reaching past both pins."""
    a, b = Vector((a[0], a[1], 0)), Vector((b[0], b[1], 0))
    length = (b - a).length
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    r = width / 2 + 0.6
    ring = [(-r * math.sin(t), -r * math.cos(t)) for t in [math.pi * k / 8 for k in range(-4, 5)]]
    outline = [(x, y) for x, y in ring] + [(-x, length - y) for x, y in ring]
    lo = [bm.verts.new((x, y, min(z0, z1))) for x, y in outline]
    hi = [bm.verts.new((x, y, max(z0, z1))) for x, y in outline]
    bm.faces.new(lo[::-1])
    bm.faces.new(hi)
    n = len(outline)
    for k in range(n):
        bm.faces.new((lo[k], lo[(k + 1) % n], hi[(k + 1) % n], hi[k]))
    bm.normal_update()
    bm.to_mesh(me)
    bm.free()
    turn = math.atan2(b.y - a.y, b.x - a.x) - math.pi / 2
    me.transform(Matrix.Translation(a * 0.001) @ Matrix.Rotation(turn, 4, "Z") @ Matrix.Scale(0.001, 4))
    me.materials.append(_finish_material(finish))
    return bpy.data.objects.new(name, me)


def _round_rect(x0, x1, y0, y1, r, steps=6):
    """A rectangle's outline with corners rounded by r (mm), counter-clockwise."""
    r = min(r, (x1 - x0) / 2, (y1 - y0) / 2)
    if r <= 0:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
    pts = []
    for cx, cy, start in ((x1 - r, y0 + r, -90), (x1 - r, y1 - r, 0), (x0 + r, y1 - r, 90), (x0 + r, y0 + r, 180)):
        for k in range(steps + 1):
            t = math.radians(start + 90 * k / steps)
            pts.append((cx + r * math.cos(t), cy + r * math.sin(t)))
    return pts


def _prism(name, outline, a, b, finish, axis="Z", bevel=0.0):
    """A flat part, mm: `outline` (counter-clockwise, in the plane across `axis`) from a to b along
    `axis`. For axis "Z" the outline is (x, y); for "Y" it is (x, z); for "X" (y, z)."""
    lo, hi = min(a, b), max(a, b)
    place = {"Z": lambda u, v, w: (u, v, w), "Y": lambda u, v, w: (u, w, v), "X": lambda u, v, w: (w, u, v)}[axis]
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bot = [bm.verts.new(place(u, v, lo)) for u, v in outline]
    top = [bm.verts.new(place(u, v, hi)) for u, v in outline]
    bm.faces.new(bot)
    bm.faces.new(top)
    n = len(outline)
    for k in range(n):
        bm.faces.new((bot[k], bot[(k + 1) % n], top[(k + 1) % n], top[k]))
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    if bevel:
        bmesh.ops.bevel(bm, geom=[e for e in bm.edges if len(e.link_faces) == 2 and e.calc_face_angle(0) > 0.6],
                        offset=bevel, segments=2, affect="EDGES", clamp_overlap=True)
    bm.to_mesh(me)
    bm.free()
    me.transform(Matrix.Scale(0.001, 4))
    me.materials.append(_finish_material(finish))
    for p in me.polygons:
        p.use_smooth = False
    return bpy.data.objects.new(name, me)


def _lathe(name, profile, finish, at=(0, 0), segments=48):
    """A turned part, mm: `profile` [(radius, y)] spun round an axis along Y at (x, z) = `at`."""
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    rings = []
    for k in range(segments):
        t = 2 * math.pi * k / segments
        rings.append([bm.verts.new((at[0] + r * math.cos(t), y, at[1] + r * math.sin(t))) if r > 0 else None
                      for r, y in profile])
    axis_verts = {}
    for j, (r, y) in enumerate(profile):
        if r <= 0:
            axis_verts[j] = bm.verts.new((at[0], y, at[1]))
    for k in range(segments):
        A, B = rings[k], rings[(k + 1) % segments]
        for j in range(len(profile) - 1):
            quad = [A[j] or axis_verts[j], B[j] or axis_verts[j], B[j + 1] or axis_verts[j + 1], A[j + 1] or axis_verts[j + 1]]
            uniq = []
            for v in quad:
                if v not in uniq:
                    uniq.append(v)
            if len(uniq) >= 3:
                bm.faces.new(uniq)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(me)
    bm.free()
    me.transform(Matrix.Scale(0.001, 4))
    me.materials.append(_finish_material(finish))
    for p in me.polygons:
        p.use_smooth = True
    me.set_sharp_from_angle(angle=math.radians(40)) if hasattr(me, "set_sharp_from_angle") else None
    return bpy.data.objects.new(name, me)


def _hex_screw(name, base, finish, at=(0, 0), r=4.2, h=2.4, socket=1.45, axis="Y", sign=1.0, drive="hex"):
    """A pan-head screw with a hex socket (drive "cross": a Phillips recess instead), mm: its head sits on `base` along `axis` (rising toward
    `sign`), its centre at `at` (the other two coordinates, in order, as _lathe has them)."""
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    seg = 24 if drive == "hex" else 64
    # (radius, height above the base, on the recess outline?)
    prof = [(0, 0, False), (r, 0, False), (r, h * 0.45, False), (r * 0.88, h * 0.8, False),
            (r * 0.62, h, False), (socket, h, True), (socket, h * 0.4, True), (0, h * 0.4, False)]
    if drive == "cross":  # the recess narrows to a point
        prof[-2:] = [(socket, h * 0.55, True), (0, h * 0.15, False)]
    def pt(rad, t, hexed):
        if hexed and drive == "cross":  # a plus: arms `rad` long, a quarter as wide either side
            a = rad * 0.24
            c, s_ = abs(math.cos(t)) or 1e-9, abs(math.sin(t)) or 1e-9
            rad = max(min(rad / c, a / s_), min(a / c, rad / s_))
        elif hexed:  # the point at angle t on a hexagon with corners `rad` out
            rad = rad * math.cos(math.pi / 6) / math.cos(((t + math.pi / 6) % (math.pi / 3)) - math.pi / 6)
        return (at[0] + rad * math.cos(t), at[1] + rad * math.sin(t))
    rings, centre = [], {}
    for k in range(seg):
        t = 2 * math.pi * k / seg
        ring = []
        for j, (rad, y, hexed) in enumerate(prof):
            if rad <= 0:
                ring.append(None)
                continue
            u, w = pt(rad, t, hexed)
            ring.append(bm.verts.new((u, base + sign * y, w)))
        rings.append(ring)
    for j, (rad, y, _) in enumerate(prof):
        if rad <= 0:
            centre[j] = bm.verts.new((at[0], base + sign * y, at[1]))
    for k in range(seg):
        A, B = rings[k], rings[(k + 1) % seg]
        for j in range(len(prof) - 1):
            quad = [A[j] or centre[j], B[j] or centre[j], B[j + 1] or centre[j + 1], A[j + 1] or centre[j + 1]]
            uniq = []
            for v in quad:
                if v not in uniq:
                    uniq.append(v)
            if len(uniq) >= 3:
                bm.faces.new(uniq)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    if axis != "Y":  # built along Y: turn it onto X or Z
        turn = {"X": Matrix(((0, 1, 0), (1, 0, 0), (0, 0, 1))), "Z": Matrix(((1, 0, 0), (0, 0, 1), (0, 1, 0)))}[axis]
        bmesh.ops.transform(bm, matrix=turn.to_4x4(), verts=bm.verts)
        bmesh.ops.reverse_faces(bm, faces=bm.faces[:])
    bm.to_mesh(me)
    bm.free()
    me.transform(Matrix.Scale(0.001, 4))
    me.materials.append(_finish_material(finish))
    for poly in me.polygons:
        poly.use_smooth = True
    me.set_sharp_from_angle(angle=math.radians(40)) if hasattr(me, "set_sharp_from_angle") else None
    return bpy.data.objects.new(name, me)


def _cylinder(name, r, a, b, axis, finish, at=(0, 0), segments=32, smooth=True):
    """A cylinder of radius `r` mm from `a` to `b` mm along `axis` ("X", "Y" or "Z"), its axis at
    `at` (the other two coordinates, in order)."""
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_cone(bm, cap_ends=True, segments=segments, radius1=r * 0.001, radius2=r * 0.001,
                          depth=abs(b - a) * 0.001)
    turn = {"X": Matrix.Rotation(math.pi / 2, 4, "Y"), "Y": Matrix.Rotation(math.pi / 2, 4, "X"),
            "Z": Matrix.Identity(4)}[axis]
    mid = (a + b) / 2
    centre = {"X": (mid, at[0], at[1]), "Y": (at[0], mid, at[1]), "Z": (at[0], at[1], mid)}[axis]
    bmesh.ops.transform(bm, matrix=Matrix.Translation(Vector(centre) * 0.001) @ turn, verts=bm.verts)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(_finish_material(finish))
    for p in me.polygons:
        p.use_smooth = smooth and abs(p.normal.dot(turn.to_3x3() @ Vector((0, 0, 1)))) < 0.5
    return bpy.data.objects.new(name, me)


def _mirror_z(half):
    """A closed outline (x, z) from its upper half, listed from z = 0 on the right round to z = 0
    on the left: the lower half mirrored on."""
    return half + [(x, -z) for x, z in reversed(half) if z != 0]


def _slide_member(member, L):
    """One member of a 45 mm ball-bearing side-mount slide, mm (see build_builtin), drawn for
    the left side of a drawer (the right gets the mirror image): roll-formed steel channels, the
    outer one ribbed, rolled edges (no balls drawn), a black release lever on the drawer member."""
    zinc, steel, black = "bright zinc", "stainless steel", "black plastic"
    parts = []
    if member == "cabinet":  # 6 mm, 45 high, its web on the carcass side, edges rolled inward
        t = 1.1
        outline = _mirror_z([(-3 + t, 0), (-3 + t, 5.0), (-2.2 + t, 6.0), (-2.2 + t, 9.0), (-3 + t, 10.0),
                             (-3 + t, 22.5 - t), (1.9, 22.5 - t), (1.9, 18.6), (3.0, 18.2), (3.0, 21.8),
                             (2.4, 22.5), (-3, 22.5), (-3, 0)][::-1])
        parts.append(_prism("outer member", outline, 0, L, zinc, axis="Y", bevel=0.25))
        # screwed to the side through the web (Phillips), spare holes above and below
        for k, y in enumerate((14, L * 0.5, L - 24)):
            parts.append(_hex_screw(f"outer screw {k}", -3 + t, zinc, at=(y, 0), r=3.6, h=1.8, socket=2.2,
                                    axis="X", drive="cross"))
            for zz in (-14.5, 14.5):
                parts.append(_cylinder(f"outer hole {k}{'ab'[zz > 0]}", 1.8, -3 + t - 0.02, -3 + t + 0.06, "X",
                                       "black plastic", at=(y + 10, zz), segments=20))
        return parts
    if member == "middle":  # 3 mm, 40 high, rides between the outer's lips on two rows of balls
        t = 1.0
        outline = _mirror_z([(1.5 - t, 0), (1.5 - t, 4.0), (-0.3, 5.0), (-0.3, 8.0), (1.5 - t, 9.0),
                             (1.5 - t, 20 - t), (-1.0, 20 - t), (-1.5, 19.2), (-1.5, 17.5),
                             (-0.8, 17.5), (-0.8, 20), (1.5, 20), (1.5, 0)][::-1])
        parts.append(_prism("middle member", outline, 0, L, zinc, axis="Y", bevel=0.2))
        # a formed end piece across its front end, punched with a slot and two holes
        parts.append(_box("middle end", -1.2, 1.5 - t, 0, 7, -15.5, 15.5, zinc, 0.4))
        parts.append(_prism("middle slot", _round_rect(14, 26, -1.6, 1.6, 1.6), 1.5 - t - 0.06, 1.5 - t + 0.02,
                            "black plastic", axis="X"))
        for k, zz in enumerate((-11, 11)):
            parts.append(_cylinder(f"middle hole {k}", 1.6, 1.5 - t - 0.06, 1.5 - t + 0.02, "X", "black plastic",
                                   at=(20, zz), segments=18))
        return parts
    # the drawer member: 4 mm, 35 high, its web against the box side, edges rolled toward the
    # cabinet, a tab bent over at its front end, the release lever part way back
    t = 1.0
    outline = _mirror_z([(2 - t, 0), (2 - t, 17.5 - t), (-1.2, 17.5 - t), (-1.2, 14.6), (-2.0, 14.2),
                         (-2.0, 16.9), (-1.4, 17.5), (2, 17.5), (2, 0)][::-1])
    parts.append(_prism("inner member", outline, 0, L, zinc, axis="Y", bevel=0.2))
    parts.append(_box("front tab", -2.0, 2.0, 0, t, -16.5, 16.5, zinc, 0.3))
    face = 2 - t  # the web's face toward the cabinet
    # screwed to the box side (Phillips) with a round and a slotted hole beside each screw
    for k, y in enumerate((22, L * 0.2)):
        parts.append(_hex_screw(f"inner screw {k}", face, zinc, at=(y, 0), r=3.4, h=1.7, socket=2.1,
                                axis="X", sign=-1.0, drive="cross"))
        parts.append(_cylinder(f"inner hole {k}", 1.5, face - 0.06, face + 0.02, "X", "black plastic",
                               at=(y - 11, 0), segments=18))
        parts.append(_prism(f"inner slot {k}", _round_rect(y + 8, y + 15, -1.5, 1.5, 1.5), face - 0.06, face + 0.02,
                            "black plastic", axis="X"))
    # the release lever: a slim black strip along the web, its tab at the front end of the middle
    # member when the drawer is out
    a, b = L * 0.30, L * 0.47
    parts.append(_prism("release lever", _round_rect(a, b, -2.2, 2.2, 1.5), face - 1.2, face - 0.02, black,
                        axis="X", bevel=0.3))
    parts.append(_prism("lever tab", [(b - 2, -7.5), (b + 3, -7.5), (b + 4.5, -5), (b + 4.5, 5), (b + 3, 7.5),
                                      (b - 2, 7.5), (b - 2, 3), (b + 1, 2.2), (b + 1, -2.2), (b - 2, -3)],
                        face - 2.6, face - 0.02, black, axis="X", bevel=0.3))
    return parts


def _ball(name, centre, r, finish):
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    bmesh.ops.create_uvsphere(bm, u_segments=12, v_segments=8, radius=r * 0.001)
    bmesh.ops.translate(bm, verts=bm.verts, vec=Vector(centre) * 0.001)
    bm.to_mesh(me)
    bm.free()
    me.materials.append(_finish_material(finish))
    for p in me.polygons:
        p.use_smooth = True
    return bpy.data.objects.new(name, me)


def _under_clip():
    """A placeholder for an undermount's front locking clip, mm, in the runner's frame (+X toward the
    cabinet side, +Y back): an orange wedge screwed under the drawer bottom behind the box front (16 mm), with its
    squeeze tab forward. Our own shape, not a maker's."""
    orange = "clip orange"
    body = _prism("clip body", [(-6, 16), (-6, 61), (-19, 61), (-36, 31), (-36, 16)], 4.0, 12.8, orange, bevel=1.2)
    tab = _box("clip release tab", -33, -19, 16, 24, 1.0, 5.0, orange, 1.2)
    screws = [_hex_screw(f"clip screw {k + 1}", 4.0, "zinc", at=xy, r=3.6, h=1.8, socket=2.0, axis="Z", sign=-1.0,
                         drive="cross") for k, xy in enumerate(((-28, 29), (-12, 52)))]
    return [body, tab] + screws


def _under_case(L):
    """An undermount's (or LEGRABOX's) cabinet member, mm, in the runner's frame (+X toward the cabinet side, whose face
    is at x 6). Laid out to a Blum TANDEM's sizes: a 1.8 mm sheet 47.5 high standing 2.5 off the side,
    a foot reaching 44.4 in under the drawer, holes 37, 69, 261 and 517 (a 545 long one's) from the
    front in rows 24.3 and 36.3 above its foot. The shape itself is our own, plain."""
    zinc, dark = "zinc", "black plastic"
    face, back = 6 - 2.5 - 1.8, 6 - 2.5  # the upright's two faces
    foot, reach = -12.0, 6 - 44.4
    parts = [_box("case upright", face, back, 0, L, foot, foot + 47.5, zinc, 0.5),
             _box("case foot", reach, back, 0, L, foot, foot + 1.8, zinc, 0.4),
             _box("case lip", reach, reach + 1.8, 0, L, foot, foot + 7, zinc, 0.4),
             _box("case rail", -32, -16, 10, L, foot + 1.8, -4, zinc, 0.4)]
    at = [37.0, 69.0] + ([261.0] if L > 320 else []) + [L - 28.0]
    for k, y in enumerate(at, 1):
        parts.append(_cylinder(f"case hole {k}", 3.0, face - 0.05, face + 0.3, "X", dark, at=(y, foot + 24.3), segments=20))
        parts.append(_hex_screw(f"case screw {k}", face, zinc, at=(y, foot + 36.3), r=4.2, h=0.7, socket=2.4,
                                drive="cross", axis="X", sign=-1.0))
    return parts


def _pocket_kit_model(what, L):
    """A rack-and-pinion pocket door slide in the KV 8091 "4x4" layout, mm: our own simple shape. The
    slides' frame: x 0 the pocket wall's face (+X into the wall), y 0 the slide's front end (+Y back),
    z 0 its centre. The channel stays on the wall; a carriage carrying the hinge plate runs along it."""
    black, zinc = "onyx", "zinc"
    if what == "case":
        parts = [_box("channel web", -3, 0, 0, L, -23, 23, black, 0.4),
                 _box("channel lip top", -12, -3, 0, L, 19, 23, black, 0.4),
                 _box("channel lip foot", -12, -3, 0, L, -23, -19, black, 0.4),
                 _box("rack", -20, -3, 14, L - 6, 23, 27, black, 0.2)]
        parts += [_box(f"rack tooth {k}", -20, -12, y, y + 4, 27, 30, black)
                  for k, y in enumerate(range(16, int(L) - 12, 9))]
        parts += [_hex_screw(f"channel screw {k}", -3, zinc, at=(y, 0), r=4.2, h=2.0, socket=2.4,
                             drive="cross", axis="X", sign=-1.0) for k, y in enumerate((24.0, L - 18.0))]
        parts.append(_box("inner track", -6, -3, 2, L - 4, -13, 13, zinc, 0.5))
        return parts
    if what == "rail":
        parts = [_box("carriage", -13, -6, 4, 110, -13, 13, zinc, 0.5),
                 _box("hinge plate", -17, -13, 4, 110, -140, 140, black, 1.0),
                 _cylinder("pinion", 12, -21, -13, "X", black, at=(95, 29), segments=20)]
        parts += [_hex_screw(f"plate screw {k}", -17, zinc, at=(y, z), r=3.8, h=1.8, socket=2.2,
                             drive="cross", axis="X", sign=-1.0)
                  for k, (y, z) in enumerate(((22, 126), (22, 98), (22, -98), (22, -126), (70, 0)))]
        return parts
    if what == "shaft":  # ties the two pinions together so the door can't rack
        return [_cylinder("shaft", 5, -L / 2, L / 2, "Z", black, at=(-17, 95), segments=20)]
    raise ValueError(f"No built-in pocket part called {what}")


def _slider_kit_model(what, L):
    """A small top-running sliding door set laid out like Haefele's Slido F-Line21 12C (two roller
    housings a door in a 35 mm bore, a track each, a pin guide in the bottom groove), mm: our own
    simple shape. The gear's frame: x 0 the bore's centre, y 0 the door's back face (+Y back), z 0
    the door's top edge. The track's: x 0 its left end, y 0 the door's middle plane, z 0 its foot.
    The guide's: z 0 the door's bottom edge."""
    plastic, steel, alu = "pale grey", "zinc", "brushed nickel"
    if what == "gear":
        parts = [_box("gear housing", -48, 48, 0, 5, -30, -1, plastic, 1.2),
                 _cylinder("bore cup", 17.5, -12, 0, "Y", plastic, at=(0, -11), segments=32),
                 _box("axle arm", -6, 6, -12, 5, -3, -1, steel, 0.4),
                 _cylinder("axle", 2.5, -2, 9, "Z", steel, at=(0, -9.5), segments=16),
                 _cylinder("roller", 6, -3.5, 3.5, "Y", "black plastic", at=(0, 11), segments=28)]
        parts[-1].location.y = -0.0095
        parts += [_hex_screw(f"gear screw {k}", 5, steel, at=(x, -14), r=3.6, h=1.8, socket=2.0, drive="cross")
                  for k, x in enumerate((-32, 32))]
        return parts
    if what == "track":
        return [_box("track web", 0, L, -8, 8, 11.5, 13, alu, 0.3),
                _box("track face", 0, L, -8, -6.6, 0, 11.5, alu, 0.3),
                _box("track back", 0, L, 6.6, 8, 0, 11.5, alu, 0.3)]
    if what == "guide":
        return [_cylinder("guide pin", 4, -16.5, -4.5, "Z", plastic, segments=20),
                _cylinder("guide collar", 7, -4.5, -3, "Z", plastic, segments=28),
                _box("guide tongue", -8, 8, -2.7, 2.7, -3, 5, "black plastic", 0.8)]
    raise ValueError(f"No built-in slider part called {what}")


def build_builtin(what, length=0.45, cc=PULL_CC, crank=0.0):
    """The objects of built-in model `what` (not linked to any collection)."""
    L = length * 1000
    if what.startswith("legrabox side"):
        # LEGRABOX's side, plain (no maker's mark): a flat 12.8 mm double wall with a thin
        # separate line along its top, a narrow strip along its foot and a cover cap at its front
        # end, in the side's frame (x 0 its outer face, inboard -X; y 0 its front end, back +Y;
        # z 0 its foot)
        _, finish, h = (what.split(":") + ["orion grey", "90.5"])[:3]
        h = float(h)
        strip = LBX_STRIP.get(finish, "dark grey")
        parts = [_box("side wall", -12.8, 0, 0, L, 12.5, h - 3.0, finish, 0.2),
                 _box("top line", -12.8, -0.25, 0, L, h - 2.6, h, finish, 0.5),
                 _box("foot strip", -12.8, -0.2, 0, L, 0, 12.1, strip, 0.3),
                 _box("front cap", -12.0, 0.1, 0, 30, 0.6, 11.6, strip, 0.6)]
        for o in parts:
            _satin(o.data.materials[0], brushed=finish.startswith("stainless") and o.name != "front cap")
        return parts
    if what == "legrabox runner":  # inside the side: next to nothing shows
        return [_box("drawer member", -4, 4, 10, L - 10, 1, 9, "zinc", 0.3)]
    if what == "legrabox cabinet":  # the same case profile as the undermount's (TANDEM and LEGRABOX share it)
        return _under_case(L)
    nickel, zinc, black, steel = "nickel", "zinc", "black plastic", "stainless steel"
    if what.startswith("slider "):
        return _slider_kit_model(what.split()[1], L)
    if what.startswith("pocket "):
        return _pocket_kit_model(what.split()[1], L)
    if what == "hinge cup":  # turns with the door: -Y out through the door, +X inboard
        # a pressed cup with its rim, the screw wings either side, the two lever pins inside
        cup = _lathe("cup", [(0, -11.5), (16.4, -11.5), (17.5, -10.4), (17.5, 0), (19.6, 0), (20.2, 0.6),
                             (19.6, 1.2), (16.2, 1.2), (16.2, -10.2), (0, -10.2)], nickel)
        wings = _prism("cup wings", _round_rect(-6.5, 6.5, -26.5, 26.5, 6.5), 0, 1.2, nickel, axis="Y", bevel=0.3)
        screws = [_hex_screw(f"cup screw {k}", 1.2, zinc, at=(0, k * 20.5), r=4.0, h=2.2, socket=2.4, drive="cross") for k in (-1, 1)]
        pins = [_cylinder(f"cup pin {i + 1}", 1.3, -8.6, 8.6, "Z", nickel, at=tuple(c), segments=16)
                for i, c in enumerate(HINGE_LINKAGE["cup"])]
        return [cup, wings] + screws + pins
    if what == "hinge arm":  # stays on the plate, stepped toward the side by its crank
        # a channel: two cheeks carrying the lever pins at the front, a web along the top with a
        # snap-on cover, the back end stepped down onto the plate by the crank
        (ax, ay), (bx, by) = HINGE_LINKAGE["arm"]
        c = crank
        cheek = [(3 - c, 57), (14 - c, 57), (14 - c, 22), (14, 13), (max(ax, bx) + 3, by - 1.5),
                 (max(ax, bx) + 1, by - 3.4), (bx - 3, by - 3.4), (ax - 3.2, ay - 0.5), (ax - 2.6, ay + 3),
                 (ax + 1, ay + 6.5), (3 - c, 24)]
        parts = [_prism(f"arm cheek {k}", cheek, k * 4.4, k * 5.9, nickel, bevel=0.25) for k in (-1, 1)]
        parts.append(_prism("arm web", [(12.6 - c, 22), (14 - c, 22), (14 - c, 57), (12.6 - c, 57)], -5.9, 5.9, nickel, bevel=0.3))
        parts.append(_prism("arm nose", [(12.6, 13), (14, 13), (14 - c, 22.5), (12.6 - c, 22.5)], -5.9, 5.9, nickel, bevel=0.3))
        cap = _prism("arm cap", _round_rect(14 - c, 16.2 - c, 16, 55.5, 1.0), -7.6, 7.6, "brushed nickel", bevel=0.8)
        parts.append(cap)
        # a screw through the cap at its back end (the plate fixing screw on the real thing)
        parts.append(_hex_screw("arm screw", 16.2 - c, zinc, at=(47.5, 0), r=3.8, h=2.2, socket=2.0, axis="X"))
        parts += [_cylinder(f"arm pin {i + 1}", 1.3, -6.1 if i == 0 else -6.6, 6.1 if i == 0 else 6.6, "Z", nickel, at=tuple(p), segments=16)
                  for i, p in enumerate(HINGE_LINKAGE["arm"])]
        parts += [_cylinder(f"arm pin head {i + 1}{'ab'[j]}", 2.0, z0, z1, "Z", nickel, at=tuple(p), segments=20)
                  for i, p in enumerate(HINGE_LINKAGE["arm"]) for j, (z0, z1) in enumerate(
                      ((-6.2, -5.9), (5.9, 6.2)) if i == 0 else ((-8.2, -7.9), (7.9, 8.2)))]
        return parts
    if what in ("hinge lever 1", "hinge lever 2"):  # from its arm pin to its cup pin, hinge shut
        i = int(what[-1]) - 1
        a, b = HINGE_LINKAGE["arm"][i], HINGE_LINKAGE["cup"][i]
        if i == 0:  # the inner lever: one plate between the arm's cheeks
            plates = [_bar("inner lever", a, b, 3.4, -3.8, 3.8, nickel)]
        else:  # the outer lever: a plate either side of the cheeks
            plates = [_bar(f"outer lever {k}", a, b, 3.4, k * 6.3, k * 7.8, nickel) for k in (-1, 1)]
        return plates
    if what == "hinge levers":  # an old-style "link": +Y from the arm's nose to the cup
        return [_box("outer lever", 1.6, 3.4, 0, LEVER_MM, -7.5, 7.5, nickel, 0.5),
                _box("inner lever", -3.4, -1.6, 0, LEVER_MM, -5, 5, nickel, 0.5)]
    if what == "plate":  # +Y off the side panel, X along the depth, Z up
        # a cross-shaped base screwed to the side, a boss the arm clips over, an adjusting cam
        t = 3.2  # pressed steel tabs, not a flat escutcheon
        base = _prism("plate base", _round_rect(-17, 17, -6.5, 6.5, 3), 0, t, zinc, axis="Y", bevel=0.6)
        wings = _prism("plate wings", _round_rect(-6.5, 6.5, -24.5, 24.5, 6.5), 0, t, zinc, axis="Y", bevel=0.6)
        boss = _prism("plate boss", _round_rect(-16, 16, -4.0, 4.0, 1.2), t, 8.5, zinc, axis="Y", bevel=0.5)
        screws = [_hex_screw(f"plate screw {k}", t, zinc, at=(0, k * 19.5), r=4.2, h=2.4, socket=2.5, drive="cross") for k in (-1, 1)]
        cam = _cylinder("plate cam", 2.6, 8.5, 9.1, "Y", zinc, at=(-9, 0), segments=24)
        return [base, wings, boss, cam] + screws
    if what in ("runner cabinet", "runner middle", "runner drawer"):
        # a ball-bearing side-mount slide, member by member, each in Woodwork's frame for it: centred
        # on X across its thickness (-X toward the cabinet side), along +Y from its front end, Z up
        # about its middle
        return _slide_member(what.split()[1], L)
    if what == "under drawer":  # Woodwork's undermount: a bar centred on X, z -1..13, in the drawer
        return [_box("drawer member", -30, -18, 62, L - 10, 1, 11, zinc, 0.4),  # under the bottom, behind the clip
                *_under_clip()]
    if what == "under cabinet":
        return _under_case(L)
    if what == "under carriage":
        return [_box("carriage", -30.5, -17.5, 5, L - 20, -4, 1, zinc, 0.3)]
    if what in ("bar pull", "bar pull black"):  # X along the screws, -Y out of the front
        f = black if what.endswith("black") else steel
        half = cc / 2
        return [_cylinder("bar", 6, -half - 32, half + 32, "X", f, at=(-32, 0), segments=32),
                _cylinder("post L", 5, -32, 0, "Y", f, at=(-half, 0), segments=24),
                _cylinder("post R", 5, -32, 0, "Y", f, at=(half, 0), segments=24)]
    if what in ("knob", "knob black"):
        f = black if what.endswith("black") else steel
        return [_cylinder("stem", 7, -18, 0, "Y", f, segments=32),
                _cylinder("head", 15, -28, -18, "Y", f, segments=48)]
    raise ValueError(f"No built-in model called {what}")


# --------------------------------------------------------------------------------------------
# Pulls and knobs: Woodwork drills only their screw holes, so they are placed from the holes
# --------------------------------------------------------------------------------------------
#
# A pull model is drawn with its origin on the front face midway between its screws, X along
# the screws and -Y out of the front ("cc_mm": its screw spacing, 128 if not given; a pull on
# other holes is stretched to fit). A knob: origin on the front face at its screw.

HANDLE_HOLE_MM = (3.0, 9.0)  # Woodwork's are 5 mm; hinge cups (35) and shelf pins are left alone


def _front_axes(obj):
    """(thin axis, across, up) of a board, in world directions, and its thickness in metres."""
    co = [v.co for v in obj.data.vertices]
    dims = [max(c[i] for c in co) - min(c[i] for c in co) for i in range(3)]
    m3 = obj.matrix_world.to_3x3()
    axes = [(m3 @ Vector([1.0 if j == i else 0.0 for j in range(3)])) for i in range(3)]
    thin = dims.index(min(dims))
    t = axes[thin].length * dims[thin]
    n = axes[thin].normalized()
    up = Vector((0, 0, 1))
    up = (up - n * up.dot(n))
    up = up.normalized() if up.length > 1e-6 else [a for i, a in enumerate(axes) if i != thin][0].normalized()
    return n, up.cross(n).normalized(), up, t


def handle_holes(obj, sizes=HANDLE_HOLE_MM):
    """The small round holes through a front: [(centre at mid thickness, diameter mm)]."""
    if obj.type != "MESH" or not obj.data.polygons:
        return []
    me, mw = obj.data, obj.matrix_world
    n, u, v, _ = _front_axes(obj)
    m3 = mw.to_3x3()
    world = [mw @ x.co for x in me.vertices]
    walls = []
    for p in me.polygons:
        if abs((m3 @ p.normal).normalized().dot(n)) > 0.3:
            continue
        pts = [world[i] for i in p.vertices]
        us, vs = [q.dot(u) for q in pts], [q.dot(v) for q in pts]
        if max(us) - min(us) < 0.0075 and max(vs) - min(vs) < 0.0075:
            walls.append(pts)
    flat = lambda q: Vector((q.dot(u), q.dot(v)))
    centres = [flat(sum(w, Vector()) / len(w)) for w in walls]
    parent = list(range(len(walls)))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for i in range(len(walls)):
        for j in range(i):
            if (centres[i] - centres[j]).length < 0.006:
                parent[root(i)] = root(j)
    groups = {}
    for i, w in enumerate(walls):
        groups.setdefault(root(i), []).extend(w)
    holes = []
    for pts in groups.values():
        c = sum(pts, Vector()) / len(pts)
        r = [((q - c) - n * (q - c).dot(n)).length for q in pts]
        mean = sum(r) / len(r)
        if sizes[0] / 2000 < mean < sizes[1] / 2000 and max(r) - min(r) < 0.0015 and len(pts) >= 12:
            holes.append((c, round(mean * 2000, 1)))
    return holes


def _pair_holes(holes, max_cc=0.65):
    """Pulls (two holes) and knobs (one): nearest pairs first, Woodwork's pull is 128 mm."""
    left = list(range(len(holes)))
    pairs = sorted(((holes[i][0] - holes[j][0]).length, i, j)
                   for i in range(len(holes)) for j in range(i) if (holes[i][0] - holes[j][0]).length < max_cc)
    pulls = []
    for d, i, j in pairs:
        if i in left and j in left:
            pulls.append((holes[i][0], holes[j][0]))
            left.remove(i)
            left.remove(j)
    return pulls, [holes[i][0] for i in left]


def _is_front(obj):
    """A door or drawer front as Woodwork names them ("Sink_Door_L", "Base_Drawer_1_Front"); not a
    drawer box's own front ("..._Box_front"), a rail or a corner door's return leaf."""
    name = _base_name(obj.name)
    return obj.type == "MESH" and stand_in(obj) is None and not is_glass(obj) and \
        re.search(r"(Door(_[LR])?|_Front)$", name) is not None


def _frame_parts(obj):
    """A Shaker or glass front comes as separate boards: the one named after the front (its hinge
    stile), then "..._stile" and "..._rail_top|bottom". The other boards of `obj`'s frame."""
    name = _base_name(obj.name) + "_"
    return [k for k in (obj.parent.children if obj.parent else []) if k.type == "MESH" and k is not obj
            and _base_name(k.name).startswith(name)
            and re.match(r"(stile|rail)", _base_name(k.name)[len(name):])]


def _outward(obj, n):
    """The thin axis pointing away from the cabinet the front hangs on. Its own hinges or runners
    say so (their -Y points out); without any, away from the middle of the whole import."""
    for k in (obj.parent.children if obj.parent else []):
        if stand_in(k) is not None and (_kind(k, "hinge") and "plate" not in stand_in(k).lower()
                                        or _kind(k, "slide") or _kind(k, "runner")):
            out = -(k.matrix_world.to_3x3() @ Vector((0, 1, 0)))
            if abs(out.normalized().dot(n)) > 0.7:
                return n if out.dot(n) >= 0 else -n
    top = obj
    while top.parent is not None:
        top = top.parent
    pts = _mesh_points(top) if top is not obj else []
    if not pts:
        return n
    centre = sum(pts, Vector()) / len(pts)
    mid = obj.matrix_world @ (sum((Vector(c) for c in obj.bound_box), Vector()) / 8)
    return n if (mid - centre).dot(n) >= 0 else -n


def _usual_spot(obj, cc):
    """Woodwork's own spot for a pull on a front without holes: a door's 50 mm in from its opening
    edge, 100 mm from its top (a base door), its bottom (an upper) or at 1 m (a tall one), upright;
    a drawer front's in its middle, across. Returns (centre, along) or None."""
    n, across, up, t = _front_axes(obj)
    pts = [o.matrix_world @ Vector(c) for o in [obj] + _frame_parts(obj) for c in o.bound_box]
    centre = sum((n0 * ((min(p.dot(n0) for p in pts) + max(p.dot(n0) for p in pts)) / 2)
                  for n0 in (n, across, up)), Vector())
    lo_u, hi_u = min(p.dot(up) for p in pts), max(p.dot(up) for p in pts)
    if _base_name(obj.name).endswith("_Front"):
        return centre, across
    cups = [k for k in (obj.parent.children if obj.parent else []) if _kind(k, "hinge") and "plate" not in stand_in(k).lower()]
    if not cups:
        return None  # a leaf with no hinges of its own (a corner door's return): leave it
    cup = sum((c.matrix_world.translation for c in cups), Vector()) / len(cups)
    side = 1.0 if (cup - centre).dot(across) < 0 else -1.0  # toward the opening edge
    lo_a, hi_a = min(p.dot(across) for p in pts), max(p.dot(across) for p in pts)
    edge = (hi_a if side > 0 else lo_a) - side * 0.050
    half = cc / 2000
    if hi_u < 1.2:
        h = hi_u - 0.100 - half
    elif lo_u > 1.2:
        h = lo_u + 0.100 + half
    else:
        h = min(max(1.0, lo_u + 0.1 + half), hi_u - 0.1 - half)
    spot = centre + across * (edge - centre.dot(across)) + up * (h - centre.dot(up))
    return spot, up


def _place(scene, obj, name, coll, origin, along, out):
    inst = bpy.data.objects.new(name, None)
    for c in obj.users_collection:
        c.objects.link(inst)
    inst.instance_type = "COLLECTION"
    inst.instance_collection = coll
    inst.empty_display_size = 0.01
    inst["handoff_detail"] = True
    inst["handoff_pull"] = obj.name
    inst.parent = obj
    inst.matrix_parent_inverse = Matrix.Identity(4)
    y = -out
    x = (along - y * along.dot(y)).normalized()
    m = Matrix((x, y, x.cross(y))).transposed().to_4x4()
    m.translation = origin
    inst.matrix_world = m
    return inst


def place_pulls(scene, pull, knob, base, where="holes", objects=None):
    """Pulls on every pair of handle holes, knobs on single ones; `where` "all" also gives fronts
    without holes Woodwork's usual spot (handleless fronts, grip, groove or tab, then get one too,
    so it is a choice). `pull`/`knob`: hardware entries, or None for nothing."""
    for o in [o for o in bpy.data.objects if o.get("handoff_pull")]:
        bpy.data.objects.remove(o, do_unlink=True)
    report = {"pulls": 0, "knobs": 0, "fronts_without_holes": 0}
    if where == "none" or (pull is None and knob is None):
        return report
    bpy.context.view_layer.update()

    def model(entry, label, cc):
        key = f"{label} {round(cc * 1000)}" if entry.get("builtin") else label
        e = dict(entry)
        if e.get("builtin"):
            e["cc_mm"] = cc * 1000
        coll = load_model(scene, key, e, base, None)
        return coll, (cc * 1000) / float(entry.get("cc_mm", PULL_CC)) if not entry.get("builtin") else 1.0

    for obj in [o for o in (objects or scene.objects) if _is_front(o)]:
        n, across, up, t = _front_axes(obj)
        out = _outward(obj, n)
        holes = [h for o in [obj] + _frame_parts(obj) for h in handle_holes(o)]
        pairs, singles = _pair_holes(holes)
        if not holes:
            report["fronts_without_holes"] += 1
            if where != "all":
                continue
            entry = pull or knob
            spot = _usual_spot(obj, PULL_CC / 1000 if entry is pull else 0)
            if spot is None:
                continue
            centre, along = spot
            if entry is pull:
                pairs = [(centre - along * PULL_CC / 2000, centre + along * PULL_CC / 2000)]
            else:
                singles = [centre]
        face = lambda p: p + out * (t / 2)  # hole centres are mid-board
        for i, (a, b) in enumerate(pairs):
            if pull is None:
                singles += [a, b]
                continue
            cc = (b - a).length
            coll, stretch = model(pull, "pull", cc)
            inst = _place(scene, obj, f"{obj.name} pull {i + 1}", coll, face((a + b) / 2), (b - a), out)
            inst["handoff_cc"] = cc * 1000
            if abs(stretch - 1) > 0.01:
                inst.scale.x *= stretch
            report["pulls"] += 1
        for i, a in enumerate(singles):
            if knob is None:
                continue
            coll, _ = model(knob, "knob", 0)
            _place(scene, obj, f"{obj.name} knob {i + 1}", coll, face(a), up, out)
            report["knobs"] += 1
    return report


# --------------------------------------------------------------------------------------------
# LEGRABOX: Blum's metal box system, shown as its real sides
# --------------------------------------------------------------------------------------------
#
# Woodwork draws a LEGRABOX drawer (slide type "metal box system") as a bought box: two plain
# sides at one of the system's heights, a back and a bottom, no box front, on undermount
# stand-ins ("HW slide under 500 mm"). The add-on knows it by that: sides of a LEGRABOX height
# and no box front. It hides the two plain sides and puts the picked LEGRABOX side on each, the
# right one the mirror image, and gives the drawer's runners LEGRABOX's own (hidden in the side,
# a profile on the carcass). A saved choice is one side model in the side's frame (see
# DRAFT_KINDS), with "heights": {"M": {"file": ...}, ...} for a file per height and "length_mm"
# for the length it is drawn at (it is stretched to each drawer's).

BOX_HEIGHTS = (("N", 66.5), ("M", 90.5), ("K", 128.5), ("C", 177.0), ("F", 241.0))
LBX_RUNNER = {"builtin": "legrabox runner", "fit": "origin", "hand": "+x", "stay": {"builtin": "legrabox cabinet"}}


def _box_letter(height_mm):
    return next((letter for letter, h in BOX_HEIGHTS if abs(h - height_mm) < 1.0), None)


def legrabox_drawers(scene):
    """[(drawer group, [left, right side], [runner stand-ins], height letter)]."""
    found = []
    for g in scene.objects:
        if g.type != "EMPTY" or g.get("handoff_rig") or stand_in(g) is not None:
            continue
        kids = list(g.children)
        sides = [k for k in kids if k.type == "MESH" and re.search(r"_(Left|Right)$", _base_name(k.name))]
        runners = [k for k in kids if stand_in(k) is not None and "under" in stand_in(k).lower()]
        if len(sides) != 2 or not runners or any(_base_name(k.name).endswith("_Box_front") for k in kids):
            continue
        pts = [k.matrix_world @ Vector(c) for k in sides for c in k.bound_box]
        up = runners[0].matrix_world.to_3x3().normalized().col[2]
        letter = _box_letter((max(p.dot(up) for p in pts) - min(p.dot(up) for p in pts)) * 1000)
        if letter:
            found.append((g, sides, runners, letter))
    return found


def cv_legrabox(scene):
    """Cabinet Vision (untested until a real export): the shop's LEGRABOX scripts build real parts
    named "Legrabox Drw Side", "Legrabox Bmn 40kg", "Legrabox Front Piece", ... with materials whose
    names carry the colour (Wte, Blk, Ogr, SS). Those parts get that finish, satin or brushed."""
    parts = [o for o in scene.objects if o.type == "MESH" and "legrabox" in o.name.lower()]
    _finishes(parts)
    for o in parts:
        for slot in o.material_slots:
            if slot.material is not None and slot.material.use_nodes:
                n = slot.material.name.lower()
                _satin(slot.material, brushed="ss" in re.split(r"[^a-z]+", n) or "stainless" in n)
    return len(parts)


def place_legrabox(scene, entry, base):
    """LEGRABOX sides on every LEGRABOX drawer (`entry` None: back to Woodwork's plain sides)."""
    for o in [o for o in bpy.data.objects if o.get("handoff_box")]:
        bpy.data.objects.remove(o, do_unlink=True)
    for o in bpy.data.objects:
        if o.get("handoff_box_hidden"):
            o.hide_render = o.hide_viewport = False
            del o["handoff_box_hidden"]
        if o.get("handoff_box_colour"):  # a front fixing bracket goes back to its own finish
            o.material_slots[0].material = bpy.data.materials.get(o["handoff_box_colour"])
            del o["handoff_box_colour"]
    drawers = legrabox_drawers(scene)
    report = {"drawers": len(drawers), "heights": sorted({d[3] for d in drawers}), "cv_parts": cv_legrabox(scene)}
    if entry is None or not drawers:
        return report
    bpy.context.view_layer.update()
    for g, sides, runners, letter in drawers:
        R = runners[0].matrix_world.to_3x3().normalized()
        to_local = R.transposed()
        mid = sum((s.matrix_world @ Vector(c) for s in sides for c in s.bound_box), Vector()) / 16
        for side in sides:
            pts = [to_local @ (side.matrix_world @ Vector(c)) for c in side.bound_box]
            lo = Vector([min(p[i] for p in pts) for i in range(3)])
            hi = Vector([max(p[i] for p in pts) for i in range(3)])
            outward = 1.0 if (lo.x + hi.x) / 2 > (to_local @ mid).x else -1.0
            length = hi.y - lo.y
            e = {**entry, **entry.get("heights", {}).get(letter, {})}
            e.pop("heights", None)
            e.pop("runner", None)
            if e.get("builtin"):
                e["builtin"] = f"{e['builtin']}:{dict(BOX_HEIGHTS)[letter]}"
            key = f"legrabox_{letter}_{round(length * 1000)}_mm"
            coll = load_model(scene, key, e, base, None)
            inst = bpy.data.objects.new(f"{side.name} LEGRABOX", None)
            for c in side.users_collection:
                c.objects.link(inst)
            inst.instance_type = "COLLECTION"
            inst.instance_collection = coll
            inst.empty_display_size = 0.01
            inst["handoff_box"] = True
            inst["handoff_detail"] = True
            inst.parent = side
            inst.matrix_parent_inverse = Matrix.Identity(4)
            x = R.col[0] * outward  # the other side's is the mirror image
            m = Matrix((x, R.col[1], R.col[2])).transposed().to_4x4()
            m.translation = R @ Vector((hi.x if outward > 0 else lo.x, lo.y, lo.z))
            stretch = length * 1000 / float(e["length_mm"]) if e.get("length_mm") and not e.get("builtin") else 1.0
            inst.matrix_world = m @ Matrix.Diagonal(Vector((1.0, stretch, 1.0, 1.0)))
            side.hide_render = side.hide_viewport = True
            side["handoff_box_hidden"] = True
        swap_hardware({"hardware": {"HW slide under *": entry.get("runner", LBX_RUNNER)}}, base, scene,
                      objects=runners, tag=" legrabox")
        # the front fixing brackets take the colour of the sides picked
        shown = [m for m in coll.all_objects if m.type == "MESH" and m.material_slots and m.material_slots[0].material]
        if shown:
            paint = max(shown, key=lambda m: m.dimensions.length).material_slots[0].material
            for o in g.children_recursive:
                if o.type == "MESH" and o.name.startswith("DG_BRKT") and o.material_slots and o.material_slots[0].material:
                    o["handoff_box_colour"] = o.material_slots[0].material.name
                    o.material_slots[0].material = paint
    return report


# --------------------------------------------------------------------------------------------
# The hardware picker: choices saved once, used on every job
# --------------------------------------------------------------------------------------------
#
# The sidebar's dropdowns pick a hinge, plate, side-mount runner, undermount runner, pull and
# knob. The choices come from three places: the built-in simple models, your own saved ones
# (hardware.json in Blender's user config folder, or a shared file named in the add-on's
# preferences, so a whole shop can use one), and looks.json's "hardware", when the job has one.
# A saved choice is the same entries as looks.json's hardware, keyed by stand-in name, with
# absolute file paths:
#
#   {"choices": {"hinge": {"Blum 110 full overlay": {"map": {"HW hinge": {...}, "HW hinge crank *": {...}}}},
#                "pull":  {"Brushed bar 160": {"map": {"pull": {"file": "C:/.../pull.blend",
#                                                              "collection": "Pull", "cc_mm": 160}}}}}}

KINDS = [
    ("legrabox", "LEGRABOX drawers", ["legrabox"]),
    ("hinge", "Hinge", ["HW hinge", "HW hinge crank *"]),
    ("plate", "Hinge plate", ["HW hinge plate"]),
    ("runner", "Side-mount runner", ["HW slide cabinet *", "HW slide middle *", "HW slide drawer *"]),
    ("under", "Undermount runner", ["HW slide under *"]),
    ("pocket", "Pocket door slide", ["HW pocket slide *", "HW pocket shaft *"]),
    ("slider", "Sliding door gear", ["HW slider gear *", "HW slider track *", "HW slider guide *"]),
    ("pull", "Pull", ["pull"]),
    ("knob", "Knob", ["knob"]),
]
KIND_LABEL = {k: label for k, label, _ in KINDS}

_HINGE = {"builtin": "hinge cup", "fit": "origin", "stay": {"builtin": "hinge arm"},
          "lever1": {"builtin": "hinge lever 1"}, "lever2": {"builtin": "hinge lever 2"}}
_ONYX = {**_HINGE, "finish": {"*": "onyx"}}
_LBX = lambda colour: {"legrabox": {"builtin": "legrabox side:" + colour, "fit": "origin"}}
BUILTIN_CHOICES = {
    "legrabox": {"LEGRABOX, Orion grey": _LBX("orion grey"), "LEGRABOX, stainless": _LBX("stainless steel"),
                 "LEGRABOX, Carbon black": _LBX("carbon black"), "LEGRABOX, Silk white": _LBX("silk white")},
    "hinge": {"Simple hinge": {"HW hinge": _HINGE, "HW hinge crank *": _HINGE},
              "Simple hinge, onyx black": {"HW hinge": _ONYX, "HW hinge crank *": _ONYX}},
    "plate": {"Simple plate": {"HW hinge plate": {"builtin": "plate", "fit": "origin"}},
              "Simple plate, onyx black": {"HW hinge plate": {"builtin": "plate", "fit": "origin", "finish": {"*": "onyx"}}}},
    "runner": {"Ball-bearing slide": {
        "HW slide cabinet *": {"builtin": "runner cabinet", "fit": "origin", "hand": "-x"},
        "HW slide middle *": {"builtin": "runner middle", "fit": "origin", "hand": "-x"},
        "HW slide drawer *": {"builtin": "runner drawer", "fit": "origin", "hand": "-x"}}},
    "under": {"Simple undermount runner": {"HW slide under *": {
        "builtin": "under drawer", "fit": "origin", "hand": "+x",
        "stay": {"builtin": "under cabinet"}, "half": {"builtin": "under carriage"}}}},
    "pocket": {"4x4 pocket slide (KV 8091 layout)": {
        "HW pocket slide *": {"builtin": "pocket rail", "fit": "origin", "stay": {"builtin": "pocket case"}},
        "HW pocket shaft *": {"builtin": "pocket shaft", "fit": "origin"}}},
    "slider": {"Slido F-Line21 12C layout": {
        "HW slider gear *": {"builtin": "slider gear", "fit": "origin"},
        "HW slider track *": {"builtin": "slider track", "fit": "origin"},
        "HW slider guide *": {"builtin": "slider guide", "fit": "origin"}}},
    "pull": {"Bar pull, stainless": {"pull": {"builtin": "bar pull", "fit": "origin"}},
             "Bar pull, black": {"pull": {"builtin": "bar pull black", "fit": "origin"}}},
    "knob": {"Round knob, stainless": {"knob": {"builtin": "knob", "fit": "origin"}},
             "Round knob, black": {"knob": {"builtin": "knob black", "fit": "origin"}}},
}


def kind_of(key):
    """Which dropdown a hardware key belongs to ("HW slide under 21 in" -> "under")."""
    k = key.lower().replace("_", " ")
    for word, kind in (("legrabox", "legrabox"), ("slider", "slider"), ("pocket", "pocket"), ("plate", "plate"), ("hinge", "hinge"), ("under", "under"), ("slide", "runner"),
                       ("runner", "runner"), ("knob", "knob"), ("pull", "pull")):
        if word in k:
            return kind
    return None


def library_path():
    """hardware.json in your hardware folder (add-on preferences), else in Blender's own user
    folder. Neither is inside the add-on, so updating it never touches your choices."""
    prefs = _prefs()
    if prefs is not None and prefs.folder:
        return os.path.join(bpy.path.abspath(prefs.folder), "hardware.json")
    pkg = __package__ or ""
    if pkg.startswith("bl_ext.") and hasattr(bpy.utils, "extension_path_user"):
        folder = bpy.utils.extension_path_user(pkg, path="", create=True)
    else:
        folder = bpy.utils.user_resource("CONFIG", path="blender_handoff", create=True)
    return os.path.join(folder, "hardware.json")


def load_library():
    path = library_path()
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    else:
        data = {}
    data.setdefault("choices", {})
    data.setdefault("defaults", {})
    for kind, _, _ in KINDS:
        data["choices"].setdefault(kind, {})
    return data


def save_library(data):
    path = library_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(tmp, path)


def _rel_entry(entry, base):
    """The other way: paths inside the hardware folder saved relative to it, so a shop folder
    can move or sit on a network drive."""
    e = json.loads(json.dumps(entry))
    for part in [e] + [e[k] for k in PARTS if isinstance(e.get(k), dict)] + list(e.get("also", [])):
        f = part.get("file")
        if f and os.path.isabs(f):
            try:
                rel = os.path.relpath(f, base)
            except ValueError:  # another drive
                continue
            if not rel.startswith(".."):
                part["file"] = rel.replace("\\", "/")
    return e


def _abs_entry(entry, base):
    """A hardware entry with its file paths made absolute (for saving as a choice)."""
    e = json.loads(json.dumps(entry))
    for part in [e] + [e[k] for k in PARTS if isinstance(e.get(k), dict)] + list(e.get("also", [])):
        if part.get("file"):
            part["file"] = os.path.normpath(os.path.join(base, bpy.path.abspath(part["file"])))
    return e


def _looks_settings(scene):
    path = bpy.path.abspath(scene.handoff_looks_path or "")
    if path and os.path.isfile(path):
        return _settings(path)
    return {}, ""


_ENUM_CACHE = {}


def _choice_items(kind):
    def items(self, context):
        scene = context.scene if context else bpy.context.scene
        settings, _ = _looks_settings(scene)
        found = []
        if any(kind_of(k) == kind for k in settings.get("hardware", {})):
            found.append(("looks", "As in looks.json", "The model looks.json's hardware names"))
        try:
            data = load_library()
        except Exception:
            data = {"choices": {}, "defaults": {}}
        lib = data["choices"].get(kind, {})
        start = len(found)
        for name in BUILTIN_CHOICES.get(kind, {}):
            found.append(("builtin:" + name, name + " (built in)", "Simple model drawn by the add-on, no files"))
        for name in sorted(lib):
            found.append(("lib:" + name, name, lib[name].get("note") or "Your saved choice"))
        if kind in ("pull", "knob"):
            found.append(("none", "None", "No " + KIND_LABEL[kind].lower() + "s"))
        else:
            found.append(("standin", "Woodwork's own boxes" if kind == "legrabox" else "Woodwork stand-in",
                          "Keep what Woodwork drew"))
        default = data.get("defaults", {}).get(kind)
        at = [i for i, f in enumerate(found) if f[0] == default]
        if at and at[0] >= start:
            found.insert(start, found.pop(at[0]))  # your default comes first, so new scenes start on it
        result = [(i, label, tip, _stable(i)) for i, label, tip in found]
        _ENUM_CACHE[kind] = result  # Blender needs the strings kept alive
        return result
    return items


def _stable(identifier):
    import zlib
    return zlib.crc32(identifier.encode()) & 0x7FFFFFF


def _choice_value(scene, kind):
    try:
        return getattr(scene.handoff_pick, kind)
    except Exception:
        return ""


def picked_table(scene, overrides=None):
    """The hardware table the dropdowns make: looks.json's hardware where a dropdown says so,
    else the chosen model. `overrides`: {kind: map} tried in place of a dropdown (Try it).
    Returns (table, base folder, pull entry, knob entry)."""
    settings, base = _looks_settings(scene)
    looks = settings.get("hardware", {})
    data = load_library()
    lib = data["choices"]
    table = {}
    pulls = {}
    for kind, _, patterns in KINDS:
        value = _choice_value(scene, kind)
        if overrides and kind in overrides:
            chosen = overrides[kind]
        elif value == "looks" or not value and any(kind_of(k) == kind for k in looks):
            chosen = {k: e for k, e in looks.items() if kind_of(k) == kind}
            chosen = {k: (_abs_entry(e, base) if base else e) for k, e in chosen.items()}
        elif value.startswith("builtin:"):
            # (a name from an older version, "Simple ball-bearing runner": the first built-in now)
            chosen = BUILTIN_CHOICES[kind].get(value[8:]) or next(iter(BUILTIN_CHOICES[kind].values()))
        elif value.startswith("lib:"):
            folder = os.path.dirname(library_path())
            chosen = {k: _abs_entry(e, folder) for k, e in lib.get(kind, {}).get(value[4:], {}).get("map", {}).items()}
        elif value in ("standin", "none"):
            chosen = {p: {"standin": True} for p in patterns}
        else:  # nothing picked yet: the first built-in
            chosen = next(iter(BUILTIN_CHOICES[kind].values()))
        if kind in ("pull", "knob"):
            e = chosen.get(kind) or next(iter(chosen.values()), None)
            pulls[kind] = None if (e is None or e.get("standin")) else e
        elif kind == "legrabox":
            e = chosen.get(kind) or next(iter(chosen.values()), None)
            table["legrabox"] = None if (e is None or e.get("standin")) else e
        else:
            # a choice that leaves a pattern out (no cranked hinge saved): that stand-in stays
            for p in patterns:
                table.setdefault(p, {"standin": True})
            table.update(chosen)
    return table, base, pulls.get("pull"), pulls.get("knob")


def apply_picker(scene, overrides=None, kinds=None):
    """Swaps the hardware for the dropdowns' choices and places the pulls; re-rigs if rigged."""
    table, base, pull, knob = picked_table(scene, overrides)
    if kinds is not None:
        table = {k: e for k, e in table.items() if kind_of(k) in kinds}
    frame = scene.frame_current
    if bpy.data.objects.get(CONTROL) is not None:
        scene.frame_set(scene.frame_start)  # fronts closed while parts are put on
    job_hardware(scene)
    report = {"hardware": swap_hardware({"hardware": table}, base, scene)}
    job_hardware_show(scene)
    if kinds is None or {"legrabox", "under"} & set(kinds):
        report["legrabox"] = place_legrabox(scene, table.get("legrabox"), base)
    if kinds is None or {"pull", "knob"} & set(kinds):
        pick = scene.handoff_pick
        where = pick.pulls_where if pick.is_property_set("pulls_where") else \
            load_library()["defaults"].get("pulls_where", "holes")
        report["pulls"] = place_pulls(scene, pull, knob, base, where)
    if bpy.data.objects.get(CONTROL) is not None:
        settings, _ = _looks_settings(scene)
        rig_fronts(settings, scene)
    scene.frame_set(frame)
    section_refresh(scene)
    return report


def draft_entry(draft):
    """The hardware entry the New choice box describes."""
    split = lambda text: [p.strip() for p in text.split(",") if p.strip()]
    e = {"file": bpy.path.abspath(draft.file), "fit": draft.fit}
    if draft.collection:
        e["collection"] = draft.collection
    if split(draft.moves):
        e["pick"] = split(draft.moves)
    if any(draft.rotate):
        e["rotate_deg"] = [round(math.degrees(a), 3) for a in draft.rotate]
    if any(draft.offset):
        e["offset_mm"] = [round(v, 3) for v in draft.offset]
    if draft.scale != 1.0:
        e["scale"] = draft.scale
    if draft.units_mm:
        e["units"] = "mm"
    if draft.hand != "none":
        e["hand"] = draft.hand
    if draft.lighten < 1.0:
        e["lighten"] = draft.lighten
    if split(draft.stays):
        e["stay"] = {"pick": split(draft.stays)}
    if split(draft.half):
        e["half"] = {"pick": split(draft.half)}
    if draft.kind == "pull":
        e["cc_mm"] = draft.cc
    if draft.kind == "legrabox":
        e["length_mm"] = draft.length
    return e


DRAFT_KINDS = [("legrabox", "LEGRABOX side", "One side, drawn with x 0 its outer face (inboard -X), y 0 its front end, z 0 its foot"),
               ("hinge", "Hinge", ""), ("plate", "Hinge plate", ""),
               ("runner cabinet", "Side runner: cabinet member", ""), ("runner middle", "Side runner: middle member", ""),
               ("runner drawer", "Side runner: drawer member", ""), ("under", "Undermount runner", ""),
               ("pocket", "Pocket door slide", "Its moving part; name the wall channel under Stays"),
               ("slider", "Sliding door running gear", ""),
               ("pull", "Pull", ""), ("knob", "Knob", "")]


def draft_map(draft):
    """(kind, {stand-in pattern: entry}) for the draft."""
    e = draft_entry(draft)
    if draft.kind.startswith("runner "):
        member = draft.kind.split()[1]
        return "runner", {f"HW slide {member} *": e}
    if draft.kind == "hinge":
        return "hinge", {"HW hinge": e, "HW hinge crank *": e}
    return draft.kind, {KINDS[[k for k, _, _ in KINDS].index(draft.kind)][2][0]: e}


# --------------------------------------------------------------------------------------------
# Board edges: SolidCraft gives a board's edges no UV room, so a photo smears there
# --------------------------------------------------------------------------------------------

def fix_edge_uvs(objects, mat, mm):
    """Lays UVs on faces of `mat` whose UVs collapsed (board edges), at the photo's real size,
    v along the face's long side. `mm`: millimetres per UV unit (u, v). Returns faces fixed."""
    fixed = 0
    for o in objects:
        me = o.data
        uv = me.uv_layers.active
        if uv is None:
            continue
        index = [i for i, s in enumerate(o.material_slots) if s.material == mat]
        mw = o.matrix_world
        for p in me.polygons:
            if p.material_index not in index or p.area <= 0:
                continue
            pts = [uv.data[li].uv for li in p.loop_indices]
            area = 0.5 * abs(sum(pts[i].x * pts[i - 1].y - pts[i - 1].x * pts[i].y for i in range(len(pts))))
            if area > 1e-9:
                continue
            co = [mw @ me.vertices[vi].co for vi in p.vertices]
            n = (mw.to_3x3() @ p.normal).normalized()
            edges = [co[i] - co[i - 1] for i in range(len(co))]
            v_dir = max(edges, key=lambda e: e.length).normalized()
            u_dir = n.cross(v_dir).normalized()
            for li, c in zip(p.loop_indices, co):
                uv.data[li].uv = (c.dot(u_dir) * 1000 / mm[0], c.dot(v_dir) * 1000 / mm[1])
            fixed += 1
    return fixed


# --------------------------------------------------------------------------------------------
# Glass
# --------------------------------------------------------------------------------------------
#
# Woodwork names every pane "<part> glass" (material Glass); an aluminum frame door's insert is
# "<door> <profile> <finish> <insert> glass", the insert one of satin, clear, low_iron, grey,
# bronze, reeded, backpainted. Optional "glass" in looks.json:
#   "glass": {"default": "clear", "kinds": {"grey": {"rgb": "#8a8f93", "roughness": 0}}}
# A kind is {"rgb", "roughness", "ior", "opaque": true for backpainted, "reeds_mm": width}.

GLASS_KINDS = {
    "clear": {"rgb": "#f2f8f6", "roughness": 0.0},
    "low_iron": {"rgb": "#ffffff", "roughness": 0.0},
    "frosted": {"rgb": "#f4f7f7", "roughness": 0.35},
    "grey": {"rgb": "#9aa0a4", "roughness": 0.0},
    "bronze": {"rgb": "#b89c80", "roughness": 0.0},
    "reeded": {"rgb": "#f2f8f6", "roughness": 0.05, "reeds_mm": 12},
    "backpainted": {"rgb": "#f1efe9", "roughness": 0.05, "opaque": True},
}
INSERT_KIND = {"satin": "frosted", "clear": "clear", "low_iron": "low_iron", "grey": "grey",
               "bronze": "bronze", "reeded": "reeded", "backpainted": "backpainted"}


def is_glass(obj):
    name = _base_name(obj.name)
    if name.endswith("_glass") or name.endswith(" glass"):
        return True
    # "glass" as a word of its own, as Cabinet Vision writes it ("Clear Glass"), not "fiberglass"
    return any(s.material and re.search(r"(^|[^a-z])glass($|[^a-z])", _base_name(s.material.name).lower())
               for s in obj.material_slots)


def glass_kind(obj, default):
    name = _base_name(obj.name)
    for insert, kind in INSERT_KIND.items():
        if name.endswith(f"_{insert}_glass"):
            return kind
    # another program says it in the material's name instead
    said = " ".join(_base_name(s.material.name).lower() for s in obj.material_slots
                    if s.material and not s.material.name.startswith("Handoff glass"))
    for word, kind in (("frost", "frosted"), ("satin", "frosted"), ("bronze", "bronze"), ("gr[ae]y", "grey"),
                       ("reed", "reeded"), ("low.?iron", "low_iron")):
        if re.search(word, said):
            return kind
    return default


def glass_material(kind, spec):
    name = f"Handoff glass {kind}"
    mat = bpy.data.materials.get(name) or bpy.data.materials.new(name)
    mat.use_nodes = True
    nt = mat.node_tree
    nt.nodes.clear()
    out = nt.nodes.new("ShaderNodeOutputMaterial")
    out.location = (400, 0)
    b = nt.nodes.new("ShaderNodeBsdfPrincipled")
    nt.links.new(b.outputs["BSDF"], out.inputs["Surface"])
    b.inputs["Base Color"].default_value = _rgb(spec.get("rgb", "#f2f8f6"))
    b.inputs["Roughness"].default_value = float(spec.get("roughness", 0.0))
    b.inputs["IOR"].default_value = float(spec.get("ior", 1.52))
    if spec.get("opaque"):
        b.inputs["Coat Weight"].default_value = 1.0
        b.inputs["Coat Roughness"].default_value = 0.02
    else:
        b.inputs["Transmission Weight"].default_value = 1.0
        # daylight goes through the pane, as it does in a room: without this Cycles gives glass a
        # solid shadow and the cabinet behind it stays black
        light = nt.nodes.new("ShaderNodeLightPath")
        light.location = (-250, 450)
        either = nt.nodes.new("ShaderNodeMath")
        either.location = (0, 350)
        either.operation = "MAXIMUM"
        clear = nt.nodes.new("ShaderNodeBsdfTransparent")
        clear.location = (0, 150)
        clear.inputs["Color"].default_value = b.inputs["Base Color"].default_value
        mix = nt.nodes.new("ShaderNodeMixShader")
        mix.location = (250, 150)
        nt.links.new(light.outputs["Is Shadow Ray"], either.inputs[0])
        nt.links.new(light.outputs["Is Diffuse Ray"], either.inputs[1])
        nt.links.new(either.outputs[0], mix.inputs[0])
        nt.links.new(b.outputs["BSDF"], mix.inputs[1])
        nt.links.new(clear.outputs["BSDF"], mix.inputs[2])
        nt.links.new(mix.outputs[0], out.inputs["Surface"])
        for attr, value in (("surface_render_method", "DITHERED"), ("use_raytrace_refraction", True),
                            ("use_screen_refraction", True)):
            if hasattr(mat, attr):
                setattr(mat, attr, value)
    if spec.get("reeds_mm"):
        # vertical reeds: a wave across the pane's width, as a bump
        tc = nt.nodes.new("ShaderNodeTexCoord")
        tc.location = (-800, -300)
        wave = nt.nodes.new("ShaderNodeTexWave")
        wave.location = (-550, -300)
        wave.wave_type = "BANDS"
        wave.bands_direction = "X"
        wave.wave_profile = "SIN"
        wave.inputs["Scale"].default_value = 1000.0 / float(spec["reeds_mm"]) / 2.0
        bump = nt.nodes.new("ShaderNodeBump")
        bump.location = (-250, -300)
        bump.inputs["Strength"].default_value = 0.6
        nt.links.new(tc.outputs["Object"], wave.inputs["Vector"])
        nt.links.new(wave.outputs["Fac"], bump.inputs["Height"])
        nt.links.new(bump.outputs["Normal"], b.inputs["Normal"])
    return mat


def apply_glass(settings, scene, objects=None):
    cfg = settings.get("glass", {})
    kinds = dict(GLASS_KINDS)
    for k, v in cfg.get("kinds", {}).items():
        kinds[k] = {**kinds.get(k, {}), **v}
    default = cfg.get("default", "clear")
    done = {}
    for obj in objects or scene.objects:
        if obj.type != "MESH" or not is_glass(obj):
            continue
        kind = glass_kind(obj, default)
        mat = glass_material(kind, kinds.get(kind, kinds["clear"]))
        if not obj.material_slots:
            obj.data.materials.append(mat)
        for slot in obj.material_slots:
            slot.link = "OBJECT"
            slot.material = mat
        obj.visible_shadow = True
        done[kind] = done.get(kind, 0) + 1
    return {"glass": done}


# --------------------------------------------------------------------------------------------
# Doors and drawers that open
# --------------------------------------------------------------------------------------------
#
# A door comes in as a group holding the door and its hinge cups; a drawer as a group holding
# its front, box and the moving runner parts. The hinge cups and runners carry their own frames:
# a cup's -Y and a runner's -Y point out of the cabinet. So the add-on finds, without guessing:
# which way is out, the hinge side (the door edge nearest the cups), the hinge axis (through the
# cups) and the runner length. A door then moves the way a concealed hinge moves it: the hinge's
# two levers make a four-bar linkage (HINGE_LINKAGE, or a hardware entry's "linkage"), so the
# door swings out and forward as it turns instead of turning on one pin, and the levers (parts
# "lever1" and "lever2" of a hinge entry) turn on their arm pins. A door stops short of the next
# front, the space that front opens into, a filler or a wall. It guesses the opening angle and
# how far a drawer runs out. One control, "Handoff fronts" > open (0 to 1), drives them all; it
# is keyed closed-open-closed over 120 frames. Optional "fronts" in looks.json:
# {"door_angle_deg": 100, "drawer_open": 0.9, "frames": [1, 40, 80, 120]}.

CONTROL = "Handoff fronts"


def _control(scene, frames):
    ctrl = bpy.data.objects.get(CONTROL)
    if ctrl is None:
        ctrl = bpy.data.objects.new(CONTROL, None)
        scene.collection.objects.link(ctrl)
        ctrl.empty_display_size = 0.05
    ctrl["open"] = 0.0
    ui = ctrl.id_properties_ui("open")
    ui.update(min=0.0, max=1.0, soft_min=0.0, soft_max=1.0, description="0 closed, 1 fully open")
    if frames:
        if ctrl.animation_data:
            ctrl.animation_data_clear()
        for frame, value in zip(frames, (0.0, 1.0, 1.0, 0.0)):
            ctrl["open"] = value
            ctrl.keyframe_insert('["open"]', frame=frame)
        scene.frame_start, scene.frame_end = frames[0], frames[-1]
        ctrl["open"] = 0.0
    return ctrl


# A rollout behind doors waits for them: its doors are fully open at this much of the way, and it
# runs out over what's left.
DOORS_FIRST = 0.6
POCKET_SWUNG = 0.55  # a pocket door is fully swung at this much of the way, then slides back
REACH = 0.5  # how far in front of itself another front may stand when open (m)


def _hull_box(frame_inv, pts):
    """(x0, x1, y0, y1, z0, z1) of `pts` in a hinge frame."""
    q = [frame_inv @ p for p in pts]
    return tuple(f(v[i] for v in q) for i in range(3) for f in (min, max))


def _clear_swing(frame, pts, thick, link, angle, others, still=()):
    """How far a door can swing on its hinge path (radians, at most `angle`) before it meets
    another front, the space in front of one where it opens (REACH out along its `out`), or
    anything else in the room (`still`: point lists of fillers, walls, panels). `others`:
    [(points, out)]. A front behind the door (a rollout) counts only where it runs out past the
    door's face; anything else in the way from the start (a blind corner's) is left out."""
    inv = frame.inverted()
    x0, x1, _, _, z0, z1 = _hull_box(inv, pts)
    width = x1 - x0
    door = [Vector((x0, -thick)), Vector((x1, -thick)), Vector((x1, 0.0)), Vector((x0, 0.0))]

    def hits(poly, box):
        bx = [Vector((box[0], box[2])), Vector((box[1], box[2])), Vector((box[1], box[3])), Vector((box[0], box[3]))]
        for shape in (poly, bx):
            for i in range(4):
                e = shape[i] - shape[i - 1]
                axis = Vector((-e.y, e.x))
                a = [axis.dot(v) for v in poly]
                c = [axis.dot(v) for v in bx]
                if max(a) < min(c) or max(c) < min(a):
                    return False
        return True

    def near(b):  # inside the circle the door can sweep, and level with it
        return (min(z1, b[5]) - max(z0, b[4]) > 0.02 and b[2] < 0.0 and b[0] < x1 + 0.05
                and b[1] > x0 - width - 0.05 and b[2] < 0.0 and b[3] > -width - 0.05)

    shrink = 0.0005
    boxes = []
    for hp, ho in others:
        if not hp:
            continue
        b = _hull_box(inv, hp)
        n = (inv.to_3x3() @ ho).to_2d()
        if min(z1, b[5]) - max(z0, b[4]) < 0.02 or n.length < 0.5:
            continue
        n.normalize()
        lo = [Vector((b[0], b[2])), Vector((b[1], b[2])), Vector((b[1], b[3])), Vector((b[0], b[3]))]
        xs = [v.x for v in lo] + [v.x + n.x * REACH for v in lo]
        ys = [v.y for v in lo] + [v.y + n.y * REACH for v in lo]
        box = (min(xs) + shrink, max(xs) - shrink, min(ys) + shrink, max(ys) - shrink)
        if hits(door, box):
            if n.y < -0.9 and b[2] > -thick:  # behind the door, running out through it
                box = (box[0], box[1], box[2], min(box[3], -thick - 0.003))
                if box[3] <= box[2]:
                    continue
            else:
                continue
        boxes.append(box)
    for hp in still:
        b = _hull_box(inv, hp)
        if not near(b):
            continue
        box = (b[0] + shrink, b[1] - shrink, b[2] + shrink, b[3] - shrink)
        if box[0] < box[1] and box[2] < box[3] and not hits(door, box):
            boxes.append(box)

    path = hinge_path(link, angle)
    if path is None:
        return angle, False
    clear = []
    for u, tx, ty in zip(path[0], path[1], path[2]):
        r = Matrix.Rotation(-angle * u, 2)
        moved = [r @ v + Vector((tx, ty)) for v in door]
        if any(hits(moved, b) for b in boxes):
            if u < 0.06:  # in the way from the first move: not a neighbour this can help
                boxes = [b for b in boxes if not hits(moved, b)]
                continue
            if len(clear) < 2 or angle * clear[-2] < math.radians(30.0):
                return angle, True  # hardly opens: let it open, and say what it meets
            return angle * clear[-2], False  # a step short of touching
        clear.append(u)
    return angle, False


def _drive(obj, path, index, ctrl, factor, when="together"):
    obj.driver_remove(path, index)
    fc = obj.driver_add(path, index)
    d = fc.driver
    d.type = "SCRIPTED"
    v = d.variables.new()
    v.name = "open"
    v.type = "SINGLE_PROP"
    v.targets[0].id = ctrl
    v.targets[0].data_path = '["open"]'
    way = {"first": f"min(1, open / {DOORS_FIRST})",
           "last": f"max(0, open - {DOORS_FIRST}) / {1 - DOORS_FIRST:.1f}",
           "pocket": f"min(1, open / {POCKET_SWUNG})"}.get(when, "open")
    d.expression = f"{way} * {factor:.6f}"


def _phase(fixed, ctrl, when="together"):
    """A door's own 0..1 opening, kept on its axis empty ("handoff_u") so its hinge's channels
    all follow one number: a door ahead of a rollout opens first."""
    if "handoff_u" not in fixed:
        fixed["handoff_u"] = 0.0
    _drive(fixed, '["handoff_u"]', -1, ctrl, 1.0, when)
    fixed["handoff_when"] = when


def _drive_poly(obj, path, index, source, coeffs):
    """obj.path[index] = c1 u + c2 u^2 + ... with u the `source` empty's "handoff_u"."""
    obj.driver_remove(path, index)
    d = obj.driver_add(path, index).driver
    d.type = "SCRIPTED"
    v = d.variables.new()
    v.name = "u"
    v.type = "SINGLE_PROP"
    v.targets[0].id = source
    v.targets[0].data_path = '["handoff_u"]'
    expr = f"{coeffs[-1]:.6g}"
    for c in reversed(coeffs[:-1]):
        expr = f"{c:.6g}+u*({expr})"
    d.expression = f"u*({expr})"


def hinge_path(linkage, angle, steps=48):
    """Where a four-bar hinge puts the door as it turns through `angle` (radians): for u = 0..1,
    the door's offset (x, y in metres, hinge frame) and each lever's turn about its arm pin, the
    door turned by -angle * u about the frame's Z. Stops where the levers can't follow (then
    reach < 1). Returns (us, xs, ys, turns_1, turns_2, reach)."""
    A = [Vector(p) * 0.001 for p in linkage["arm"]]
    B = [Vector(p) * 0.001 for p in linkage["cup"]]
    L = [(b - a).length for a, b in zip(A, B)]
    t = Vector((0.0, 0.0))
    rows = []
    for k in range(steps + 1):
        u = k / steps
        r = Matrix.Rotation(-angle * u, 2)
        for _ in range(40):  # Newton: both cup pins on their levers' circles
            P = [r @ b + t for b in B]
            F = [(P[i] - A[i]).length - L[i] for i in range(2)]
            J = Matrix([(P[i] - A[i]).normalized() for i in range(2)])
            if abs(J.determinant()) < 1e-9:
                break
            dt = J.inverted() @ Vector((-F[0], -F[1]))
            t += dt
            if dt.length < 1e-12:
                break
        P = [r @ b + t for b in B]
        if max(abs((P[i] - A[i]).length - L[i]) for i in range(2)) > 1e-7:
            break
        rows.append((u, t.x, t.y, *[math.atan2(*(P[i] - A[i]).yx) for i in range(2)]))
    if not rows:
        return None
    # lever turns from shut, unwrapped
    turns = []
    for i in (3, 4):
        last, col = rows[0][i], []
        acc = 0.0
        for row in rows:
            step = (row[i] - last + math.pi) % (2 * math.pi) - math.pi
            acc += step
            last = row[i]
            col.append(acc)
        turns.append(col)
    return ([r[0] for r in rows], [r[1] for r in rows], [r[2] for r in rows], turns[0], turns[1], rows[-1][0])


def _fit(us, ys, degree=6):
    """Least-squares c1..cn of y = c1 u + ... + cn u^n (y(0) = 0)."""
    import numpy as np
    U = np.array(us)
    V = np.stack([U ** k for k in range(1, degree + 1)], axis=1)
    return [float(c) for c in np.linalg.lstsq(V, np.array(ys), rcond=None)[0]]


def _linkage(cup):
    raw = cup.get("handoff_linkage")
    if raw:
        try:
            link = json.loads(raw)
            if len(link["arm"]) == 2 and len(link["cup"]) == 2:
                return link
        except (ValueError, KeyError, TypeError):
            pass
    return HINGE_LINKAGE


def _slab(g, out):
    """(back, front) of a door along `out`: from its flat boards (handles and a corner door's
    return leaf left out), else from everything in it."""
    spans = []
    for o in g.children_recursive:
        if o.type != "MESH" or stand_in(o) is not None or o.get("handoff_rig"):
            continue
        pts = [o.matrix_world @ Vector(c) for c in o.bound_box]
        d = [p.dot(out) for p in pts]
        size = sorted((max(p[i] for p in pts) - min(p[i] for p in pts)) for i in range(3))
        if max(d) - min(d) < 0.05 and size[1] * size[2] > 0.005:
            spans.append((min(d), max(d)))
    if not spans:
        pts = _mesh_points(g)
        spans = [(min(p.dot(out) for p in pts), max(p.dot(out) for p in pts))]
    return min(a for a, _ in spans), max(b for _, b in spans)


def _rig_levers(scene, g, ctrl):
    """Each hinge's levers (parts "lever1", "lever2") turn about their arm pins."""
    fixed = g.parent.parent if g.parent and g.parent.get("handoff_rig") else None
    if fixed is None or "handoff_path" not in fixed:
        return
    path = json.loads(fixed["handoff_path"])
    for cup in [k for k in g.children if _kind(k, "hinge") and "plate" not in stand_in(k).lower()]:
        link = _linkage(cup)
        frame = fixed.matrix_world.copy()
        frame.translation = fixed.matrix_world @ Vector((0, 0, (fixed.matrix_world.inverted() @ cup.matrix_world.translation).z))
        for i in (0, 1):
            extra = bpy.data.objects.get(f"{cup.name} lever{i + 1}")
            if extra is None or extra.get("handoff_rigged"):
                continue
            at = frame @ (Vector((*link["arm"][i], 0)) * 0.001)
            pivot = frame.copy()
            pivot.translation = at
            f2, m2 = _hinge_pair(scene, _base_name(extra.name), extra.parent, pivot)
            _reparent(extra, m2)
            _drive_poly(m2, "rotation_euler", 2, fixed, path["turns"][i])
            extra["handoff_rigged"] = True


def _behind(inner, door, out):
    """True when the points `inner` (a shut drawer) sit behind the shut `door`, so it must open first."""
    side = out.cross(Vector((0, 0, 1))).normalized()
    ends = lambda pts, a: (min(p.dot(a) for p in pts), max(p.dot(a) for p in pts))
    if ends(inner, out)[1] > ends(door, out)[0] + 0.001:
        return False
    for a in (side, Vector((0, 0, 1))):
        (a0, a1), (b0, b1) = ends(inner, a), ends(door, a)
        if min(a1, b1) - max(a0, b0) < 0.005:
            return False
    return True


def _frame(origin, y, z):
    """A world matrix at `origin` with local Y along `y` and Z along `z` (made square)."""
    z = z.normalized()
    y = (y - z * y.dot(z)).normalized()
    x = y.cross(z)
    m = Matrix((x, y, z)).transposed().to_4x4()
    m.translation = origin
    return m


def _reparent(obj, new_parent):
    """Puts `obj` under `new_parent`, keeping where it is."""
    world = obj.matrix_world.copy()
    obj.parent = new_parent
    obj.matrix_parent_inverse = Matrix.Identity(4)
    obj.matrix_world = world


def _hinge_pair(scene, name, parent, world):
    """A fixed empty at `world` under `parent`, and a moving child of it: (fixed, moving)."""
    fixed = bpy.data.objects.new(name + " axis", None)
    moving = bpy.data.objects.new(name + " move", None)
    for o in (fixed, moving):
        o.empty_display_size = 0.03
        o["handoff_rig"] = True
        (parent.users_collection[0] if parent else scene.collection).objects.link(o)
    fixed.parent = parent
    fixed.matrix_world = world
    bpy.context.view_layer.update()
    moving.parent = fixed
    moving.matrix_basis = Matrix.Identity(4)
    bpy.context.view_layer.update()
    return fixed, moving


def _mesh_points(group):
    pts = []
    for o in group.children_recursive:
        if o.type == "MESH" and stand_in(o) is None and not o.get("handoff_rig"):
            pts += [o.matrix_world @ Vector(c) for c in o.bound_box]
    return pts


def _kind(obj, word):
    key = stand_in(obj)
    return key is not None and word in key.lower()


def _runner_length(runner, cfg):
    """A runner's length in metres: its stand-in's own length, else the "500 mm" in its name (with
    Scene Instancing on, Blender leaves the stand-ins empty), else fronts.runner_mm or 450 mm."""
    lo, hi = _local_box(runner)
    if hi.y - lo.y > 0.05:
        return hi.y - lo.y
    m = re.search(r"(\d+(?:_\d+)?)_(mm|in)$", stand_in(runner) or "")
    if m:
        value = float(m.group(1).replace("_", "."))
        return value * (0.0254 if m.group(2) == "in" else 0.001)
    return float(cfg.get("runner_mm", 450)) / 1000


def _rig_halves(scene, g, out, travel, ctrl, when="together"):
    """A runner's carriage (a "half" part) runs out half as far as its drawer, and so does a
    3-section slide's middle member (Woodwork puts it in the drawer, moving all the way)."""
    for mid in [k for k in g.children_recursive if _kind(k, "slide_middle")]:
        if mid.get("handoff_rigged"):
            _drive(mid.parent, "location", 1, ctrl, travel / 2, when)
            continue
        f3, m3 = _hinge_pair(scene, _base_name(mid.name) + " half", _carcass(g),
                             _frame(mid.matrix_world.translation, out, Vector((0, 0, 1))))
        twin = bpy.data.objects.get(mid.name + " model")
        _reparent(mid, m3)
        if twin is not None and twin.parent is not m3:
            _reparent(twin, m3)
        _drive(m3, "location", 1, ctrl, travel / 2, when)
        mid["handoff_rigged"] = True
    for extra in [o for o in scene.objects if o.get("handoff_front") == g.name and o.get("handoff_part") == "half"]:
        if extra.get("handoff_rigged"):
            _drive(extra.parent, "location", 1, ctrl, travel / 2, when)
            continue
        f3, m3 = _hinge_pair(scene, _base_name(extra.name), extra.parent,
                             _frame(extra.matrix_world.translation, out, Vector((0, 0, 1))))
        _reparent(extra, m3)
        _drive(m3, "location", 1, ctrl, travel / 2, when)
        extra["handoff_rigged"] = True


def _take_leaves(g):
    """A door's other leaf that Woodwork hangs on the cabinet instead (a corner door's
    "Corner_Door_return") moves with the door: any mesh named after a door in `g` plus "_...". """
    doors = [_base_name(o.name) for o in g.children if o.type == "MESH" and "door" in o.name.lower()]
    for name in doors:
        for o in bpy.data.objects:
            if o.type == "MESH" and o.parent is not g and _base_name(o.name).startswith(name + "_") \
                    and not is_glass(o) and stand_in(o) is None:
                _reparent(o, g)


def rig_fronts(settings, scene, objects=None):
    scene, _ = job_scene(scene)
    cfg = settings.get("fronts", {})
    angle = math.radians(float(cfg.get("door_angle_deg", 100)))
    share = float(cfg.get("drawer_open", 0.9))
    ctrl = _control(scene, cfg.get("frames", [1, 40, 80, 120]))
    groups = [o for o in (objects or scene.objects) if o.type == "EMPTY" and o.children
              and not o.get("handoff_rig") and stand_in(o) is None]
    doors, drawers, notes = [], [], []
    shut_doors, shut_drawers = [], []  # what stands where while everything is shut
    fronts = []  # (group, points, out) of every door and drawer, shut
    for g in groups:
        marks = [k for k in g.children if (_kind(k, "hinge") and "plate" not in stand_in(k).lower())
                 or _kind(k, "slide") or _kind(k, "runner")]
        if marks:
            fronts.append((g, _mesh_points(g), -(marks[0].matrix_world.to_3x3() @ Vector((0, 1, 0))).normalized()))
    # everything else that stands still and could be in a door's way: fillers, walls, panels
    moving = {o for g, _, _ in fronts for o in g.children_recursive}
    still = [[o.matrix_world @ Vector(c) for c in o.bound_box] for o in scene.objects
             if o.type == "MESH" and o not in moving and stand_in(o) is None and not o.get("handoff_rig")
             and o.visible_get() and o.dimensions.length > 0.02]
    for g in groups:
        if g.get("handoff_rigged"):
            _rig_levers(scene, g, ctrl)
            if "handoff_travel" in g:
                # hardware picked again after rigging: a new carriage still runs out half way
                _rig_halves(scene, g, Vector(g["handoff_out"]), g["handoff_travel"], ctrl, g.get("handoff_when", "together"))
            continue
        kids = list(g.children)
        cups = [k for k in kids if _kind(k, "hinge") and "plate" not in stand_in(k).lower()]
        # the moving runner parts: the cabinet member stays with the carcass
        runners = [k for k in kids if (_kind(k, "slide") or _kind(k, "runner")) and not _kind(k, "cabinet")]
        if cups:
            _take_leaves(g)
            pts = _mesh_points(g)
            if not pts:
                continue
            out = -(cups[0].matrix_world.to_3x3() @ Vector((0, 1, 0))).normalized()
            if len(cups) > 1:
                axis = (cups[-1].matrix_world.translation - cups[0].matrix_world.translation).normalized()
            else:
                axis = Vector((0, 0, 1))
            side = axis.cross(out).normalized()
            centre = sum(pts, Vector()) / len(pts)
            cup = sum((c.matrix_world.translation for c in cups), Vector()) / len(cups)
            sign = 1.0 if (cup - centre).dot(side) > 0 else -1.0
            toward = side * sign  # toward the hinge edge
            edge = max(p.dot(toward) for p in pts)
            back, front = _slab(g, out)
            # the hinge's frame: x inboard, y back into the cabinet, origin the cup's centre on
            # the door's back face, 22.5 mm in from the edge (a 35 mm cup bored 5 mm from it), or
            # where Woodwork's stand-in says if that is a bore distance a hinge can take (2-8 mm);
            # another program's marker only says which edge
            inset = edge - cup.dot(toward)
            if cups[0].get("handoff_source_marker") or not 0.0195 <= inset <= 0.0255:
                inset = 0.0225
            origin = cup + toward * ((edge - inset) - cup.dot(toward)) + out * (back - cup.dot(out))
            inboard = -toward
            z = inboard.cross(-out)
            frame = _frame(origin, -out, z)
            link = _linkage(cups[0])
            if g.get("handoff_pocket"):
                swing, clash = math.radians(90), False  # square to the front, ready to slide back
            else:
                swing, clash = _clear_swing(frame, pts, front - back, link, angle,
                                            [(hp, ho) for h, hp, ho in fronts if h is not g], still)
            if clash:
                notes.append(f"{_base_name(g.name)} meets something in front of it as it opens")
            elif swing < angle - 0.01 and not g.get("handoff_pocket"):
                notes.append(f"{_base_name(g.name)} opens {math.degrees(swing):.0f} degrees, clear of its neighbours")
            fixed, moving = _hinge_pair(scene, _base_name(g.name), g.parent, frame)
            path = hinge_path(link, swing)
            turn = swing * (path[5] if path else 1.0)
            if path is None or path[5] < 0.999:
                notes.append(f"{_base_name(g.name)}: its hinge opens only {math.degrees(turn):.0f} degrees")
            _reparent(g, moving)
            _phase(fixed, ctrl)
            _drive_poly(moving, "rotation_euler", 2, fixed, [-turn])
            if path:
                scale = lambda us: [u / path[5] for u in us]
                us = scale(path[0])
                fit = {"x": _fit(us, path[1]), "y": _fit(us, path[2]),
                       "turns": [_fit(us, path[3]), _fit(us, path[4])]}
                _drive_poly(moving, "location", 0, fixed, fit["x"])
                _drive_poly(moving, "location", 1, fixed, fit["y"])
                fixed["handoff_path"] = json.dumps(fit)
            shut_doors.append((pts, out, fixed))
            g["handoff_rigged"] = True
            _rig_levers(scene, g, ctrl)
            right = (-out).cross(Vector((0, 0, 1)))
            doors.append({"door": _base_name(g.name), "hinges": len(cups),
                          "hinge_side": "right" if (cup - centre).dot(right) > 0 else "left"})
        elif runners:
            out = -(runners[0].matrix_world.to_3x3() @ Vector((0, 1, 0))).normalized()
            length = max(_runner_length(r, cfg) for r in runners)
            travel = length * share
            fixed, moving = _hinge_pair(scene, _base_name(g.name), g.parent,
                                        _frame(g.matrix_world.translation, out, Vector((0, 0, 1))))
            _reparent(g, moving)
            _drive(moving, "location", 1, ctrl, travel)
            shut_drawers.append((g, _mesh_points(g), out, moving, travel))
            for r in runners:
                if "middle" in stand_in(r).lower():
                    f2, m2 = _hinge_pair(scene, _base_name(r.name), g, _frame(r.matrix_world.translation, out, Vector((0, 0, 1))))
                    _reparent(r, m2)
                    twin = bpy.data.objects.get(r.name + " model")
                    if twin:
                        _reparent(twin, m2)
                    _drive(m2, "location", 1, ctrl, -travel / 2)
            _rig_halves(scene, g, out, travel, ctrl)
            g["handoff_rigged"] = True
            g["handoff_travel"] = travel
            g["handoff_out"] = list(out)
            drawers.append({"drawer": _base_name(g.name), "travel_mm": round(travel * 1000)})
    for g, inner, out, moving, travel in shut_drawers:
        ahead = [d for d in shut_doors if inner and d[1].dot(out) > 0.99 and _behind(inner, d[0], out)]
        if not ahead:
            continue
        g["handoff_when"] = "last"
        _drive(moving, "location", 1, ctrl, travel, "last")
        for m in g.children:  # middle members run out with it
            if m.type == "EMPTY" and m.get("handoff_rig"):
                for c in m.children:
                    if c.get("handoff_rig") and c.animation_data:
                        _drive(c, "location", 1, ctrl, -travel / 2, "last")
        _rig_halves(scene, g, out, travel, ctrl, "last")
        for _, _, fixed in ahead:
            _phase(fixed, ctrl, "first")
        notes.append(f"{_base_name(g.name)} waits for its doors")
    bpy.context.view_layer.update()
    return {"doors": doors, "drawers": drawers, "control": CONTROL, "notes": notes}


# --------------------------------------------------------------------------------------------
# Other programs' jobs: Cabinet Vision (and, next, PYTHA) in the same workflow
# --------------------------------------------------------------------------------------------
#
# Handoff was built on SolidCraft's names. Another program's job (imported with that program's own
# importer, such as Cabinet-Vision-to-Blender) names its parts its own way, so each program gets a
# small table below: which part names are fronts, drawer boxes, hinge cups, drawer sides and
# runners, and which aren't boards at all. "Prepare" then groups each door and drawer the way a
# SolidCraft export arrives (an empty holding the parts that move, with marker stand-ins for the
# hinges and runners), so the wood picker, glass and opening fronts work unchanged.
#
# Patterns are matched against the object's name without Blender's .001 ending.

HB_ROOT_KEYS = ("IS_FRAMELESS_CABINET_CAGE", "IS_FACE_FRAME_CABINET_CAGE")

SOURCES = {
    "cabinet_vision": {
        "label": "Cabinet Vision",
        # enough of these and the scene is a Cabinet Vision job
        "detect": r"^(S_DSLAB|_HGBASE|_HGARM|_DGSIDE|_DGAMEM|BBT|BBK|LU|RU|UB|DS|DE|TO)$",
        "front": r"^S_D[A-Z]*$",  # door and drawer-front slabs
        "box": r"^(BBT|BBK|BS|BF|BSL|BSR|RO[A-Z]+)$",  # drawer and rollout box parts
        "front_fixing": r"^DG_BRKT_FNT$",  # the brackets a drawer front hangs on: they go with it
        "box_side": r"^_DGSIDE$",  # a drawer system's own sides (LEGRABOX): they move with the box
        "hinge_cup": r"^_HGBASE$",  # sits in the door: turns with it
        "hinge_stay": r"^(_HGARM|_HPPNL)$",  # arm and plate stay on the cabinet
        "runner_stay": r"^(_DGAMEM|CHROME)$",
        "metal": [(r"^_DGSIDE$", "orion grey"), (r"^_DGAMEM$", "zinc"), (r"^(_HG|_HP)", "nickel"),
                  (r"^CHROME$", "chrome"), (r"^DG_BRKT", "orion grey")],
        "not_board": r"^(_|U_|LN_)|^(WALL|CHROME)$|BORE|DADO|NOTCH",
        "hide": r"BORE$",  # drill marks drawn as flat discs on the faces
    },
    # PYTHA (.glb, groups named in the job: "Drawer Front", "Drawer Box", "Handle", "Carcass"):
    # matched by the group a part sits in rather than its own name. Not rigged yet.
    "pytha": {
        "label": "PYTHA",
        # PYTHA's own group tree: as empties (Blender's glTF import) or collections (the PYTHA
        # importer add-on). A part's role is the first of its groups that says one.
        # (an OBJ export writes names without their spaces: "DrawerBox", "DoorLH")
        "detect_groups": r"^(Externals|Carcass|Drawer ?Box|Drawer ?Front|Case ?boring)$",
        "drawer_group": r"^(Drawer|Rollout|Pull ?out)_?\d*$",
        "door_group": r"^Door ?(LH|RH)?(_\d+)?$",  # LH / RH: the side its hinges are on
        "front_group": r"^(Drawer ?Front|Door ?(LH|RH)?|Door ?Front)$",
        "box_group": r"^(Drawer ?Box|Rollout ?Box)$",
        "hinge": r"^Hinge",
        "not_board_group": r"^(Handle|Case ?boring|.*Layout guides|Guide.*|Glass hatch.*)$",
        "not_board": r"^(Bore ?Hole|Hinge.*|Mesh_\d+)$",  # blank-named parts are fittings and bores
        "metal": [(r"^Handle$", None)],
        "hide": r"^(Bore ?Hole)$|^Mesh_\d+$",
        "hide_group": r"^Case ?boring$",
        "grain": "longest",  # PYTHA lays grain along a part's longest side, always
    },    # Home Builder 5 (Blender add-on by Andrew Peel): its objects say what they are in their own
    # properties (IS_DOOR_FRONT, IS_DRAWER_BOX, hb_part_role ...): see bake_home_builder
    "home_builder": {"label": "Home Builder", "detect_props": HB_ROOT_KEYS, "copy": True},
}


OBJ_NAME = re.compile(r"^\d+ (\S+(?: \S+)+)$")  # PYTHA's OBJ: "<n> <part> <group> <group's group> ..."


def _part_name(obj):
    """A part's own name: the PYTHA importer's pytha_name, the part out of an OBJ group line, else
    the object's name without .001."""
    name = obj.get("pytha_name") or _base_name(obj.name)
    m = OBJ_NAME.match(name)
    return m.group(1).split(" ")[0] if m else name


def _src_match(table, key, obj):
    pattern = table.get(key)
    return bool(pattern) and re.search(pattern, _part_name(obj)) is not None


def _groups_of(obj):
    """The names of the groups `obj` sits in, nearest first: its parent empties, else its
    collections (without Blender's .001 endings)."""
    out = []
    m = OBJ_NAME.match(_base_name(obj.name))
    if m:
        return m.group(1).split(" ")[1:]
    p = obj.parent
    while p is not None:
        out.append(_base_name(p.name))
        p = p.parent
    if out:
        return out
    if obj.users_collection:
        c = obj.users_collection[0]
        parents = {ch.name: col for col in bpy.data.collections for ch in col.children}
        while c is not None:
            out.append(_base_name(c.name))
            c = parents.get(c.name)
    return out


def _in_group(table, key, obj):
    pattern = table.get(key)
    return bool(pattern) and any(re.search(pattern, g) for g in _groups_of(obj))


def source_of(scene):
    """The key of SOURCES the scene's job comes from, or "solidcraft"."""
    if scene.get("handoff_hb_copy"):
        return "home_builder"
    names = [_base_name(o.name) for o in scene.objects if o.type == "MESH"]
    groups = {_base_name(o.name) for o in scene.objects if o.type == "EMPTY"} | \
             {_base_name(c.name) for c in bpy.data.collections} | \
             {g for o in scene.objects if o.type == "MESH" and OBJ_NAME.match(_base_name(o.name)) for g in _groups_of(o)}
    for key, table in SOURCES.items():
        if table.get("detect") and sum(1 for n in names if re.search(table["detect"], n)) >= 5:
            return key
        if table.get("detect_groups") and sum(1 for g in groups if re.search(table["detect_groups"], g)) >= 2:
            return key
        if table.get("detect_props") and any(o.get(k) for o in scene.objects for k in table["detect_props"]):
            return key
    return "solidcraft"


def _wbox(objs):
    pts = [o.matrix_world @ Vector(c) for o in objs for c in o.bound_box]
    return (Vector([min(p[i] for p in pts) for i in range(3)]), Vector([max(p[i] for p in pts) for i in range(3)]))


def _overlap(a0, a1, b0, b1):
    return min(a1, b1) - max(a0, b0)


def _marker(scene, name, coll, origin, out, length=None, own=True):
    """A stand-in empty Handoff's rigging reads: -Y = `out`, Z up. `own`: the job draws its own
    hardware there, so it is kept out of the hardware swap."""
    o = bpy.data.objects.new(name, None)
    coll.objects.link(o)
    o.empty_display_size = 0.02
    o.matrix_world = _frame(origin, -out, Vector((0, 0, 1)))
    if own:
        o["handoff_detail"] = True  # the job's own hardware stays: no picked model on top
    o["handoff_source_marker"] = True
    return o


def _job_marker(scene, name, coll, frame, kind, parts):
    """Where one piece of the job's own hardware sits: ticking its kind under "Replace the job's"
    hides `parts` and puts your pick there."""
    o = bpy.data.objects.new(name, None)
    coll.objects.link(o)
    o.empty_display_size = 0.02
    o.matrix_world = frame
    o["handoff_detail"] = True  # until ticked, the job's own stays
    o["handoff_source_marker"] = True
    o["handoff_job_kind"] = kind
    o["handoff_job_parts"] = json.dumps([p.name for p in parts])
    return o


def _nearest_part(objs, point, reach=0.1):
    mid = lambda o: sum(_wbox([o]), Vector()) / 2
    best = min(objs, key=lambda o: (mid(o) - point).length, default=None)
    return best if best is not None and (mid(best) - point).length < reach else None


def job_hardware(scene):
    """Before a swap: frees the job markers whose kind is ticked, and puts the job's own part
    back for the others."""
    replace = scene.handoff_replace
    for o in [o for o in scene.objects if o.get("handoff_job_kind")]:
        if o["handoff_job_kind"] in replace:
            if "handoff_detail" in o:
                del o["handoff_detail"]
            continue
        for name in [o.name + " model"] + [f"{o.name} {part}" for part in PARTS]:
            added = bpy.data.objects.get(name)
            if added is not None:
                bpy.data.objects.remove(added, do_unlink=True)
        o["handoff_detail"] = True
        o.hide_render = o.hide_viewport = False


def job_hardware_show(scene):
    """After a swap: the job's own part is hidden only where a model went on in its place."""
    for o in [o for o in scene.objects if o.get("handoff_job_kind")]:
        covered = not o.get("handoff_detail") and bpy.data.objects.get(o.name + " model") is not None \
            and o.hide_render
        for name in json.loads(o["handoff_job_parts"]):
            part = bpy.data.objects.get(name)
            if part is not None:
                part.hide_render = part.hide_viewport = covered


def prepare_source(scene, key=None):
    """Groups another program's doors and drawers like a SolidCraft export. Returns a report;
    running it again does nothing new."""
    key = key or source_of(scene)
    table = SOURCES.get(key)
    report = {"source": key, "doors": 0, "drawers": 0, "rollouts": 0, "metal": 0, "hidden": 0}
    if not table:
        return report
    if any(o.get("handoff_source_group") for o in scene.objects):
        report["note"] = "already prepared"
        return report
    if "front" not in table:
        return prepare_by_groups(scene, key, table, report)
    if any(o.get("handoff_source_group") for o in scene.objects):
        report["note"] = "already prepared"
        return report
    meshes = [o for o in scene.objects if o.type == "MESH" and o.visible_get()]
    for o in meshes:
        if table.get("hide") and re.search(table["hide"], _base_name(o.name)):
            o.hide_render = o.hide_viewport = True
            report["hidden"] += 1
    meshes = [o for o in meshes if not o.hide_viewport]
    pick = lambda k: [o for o in meshes if _src_match(table, k, o)]
    fronts, boxes, sides = pick("front"), pick("box"), pick("box_side")
    cups, stays, runners = pick("hinge_cup"), pick("hinge_stay"), pick("runner_stay")
    for pattern, finish in table.get("metal", []):
        objs = [o for o in meshes if re.search(pattern, _base_name(o.name))]
        if objs:
            mat = _finish_material(f"{table['label']} {finish}")
            hit = next(f for f in FINISHES if finish in f[0])
            b = mat.node_tree.nodes.get("Principled BSDF")
            b.inputs["Base Color"].default_value = (*hit[1], 1.0)
            b.inputs["Metallic"].default_value = hit[2]
            b.inputs["Roughness"].default_value = hit[3]
            _satin(mat)
            for o in objs:
                for s in o.material_slots:
                    s.material = mat
                o["handoff_detail"] = True  # hardware, not a board
            report["metal"] += len(objs)
    bpy.context.view_layer.update()
    coll = bpy.data.collections.get("Handoff groups") or bpy.data.collections.new("Handoff groups")
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    used = set()

    def group(name, members, at):
        g = bpy.data.objects.new(name, None)
        coll.objects.link(g)
        g.empty_display_size = 0.05
        g.location = at
        g["handoff_source_group"] = key
        bpy.context.view_layer.update()
        for m in members:
            _reparent(m, g)
            used.add(m.name)
        return g

    def cups_in(f):
        a, b = _wbox([f])
        thin = 0 if b.x - a.x < b.y - a.y else 1
        along = 1 - thin
        found = []
        for c in cups:
            ca, cb = _wbox([c])
            cc = (ca + cb) / 2
            if (cb - ca)[thin] > (cb - ca)[along] + 0.001:
                continue  # bored into a panel square to this one (an end panel beside the door)
            if a[along] - 0.01 <= cc[along] <= b[along] + 0.01 and a.z - 0.01 <= cc.z <= b.z + 0.01 \
                    and _overlap(ca[thin], cb[thin], a[thin] - 0.002, b[thin] + 0.002) > 0:
                found.append(c)
        return found

    front_cups = {f.name: cups_in(f) for f in fronts}
    fixings = pick("front_fixing")

    # a drawer starts from its bottom: the box is what stands on it, between the sides
    bottoms = [b for b in boxes if (lambda lo, hi: (hi - lo)[2] < min((hi - lo)[0], (hi - lo)[1]) * 0.2)(*_wbox([b]))]
    n_drawer = 0
    def attempt(bottom, wide):
        """The box on `bottom` and its front, taking its width along axis `wide` (0 x, 1 y)."""
        lo, hi = _wbox([bottom])
        deep = 1 - wide
        members = [bottom]
        for o in boxes + sides:
            if o.name in used or o is bottom:
                continue
            a, b = _wbox([o])
            c = (a + b) / 2
            if (lo[wide] - 0.04 <= c[wide] <= hi[wide] + 0.04 and _overlap(a[deep], b[deep], lo[deep], hi[deep]) > 0.005
                    and lo.z - 0.06 <= a.z <= lo.z + 0.06):
                members.append(o)
        blo, bhi = _wbox(members)
        # its front: a slab just in front of the box, across its width, at its height, no hinge cups
        best = None
        for f in fronts:
            if f.name in used or front_cups[f.name]:
                continue  # taken, or a door (with a rollout behind it)
            a, b = _wbox([f])
            if b[deep] - a[deep] > 0.05 or _overlap(a[wide], b[wide], blo[wide], bhi[wide]) < (bhi[wide] - blo[wide]) * 0.6:
                continue
            if _overlap(a.z, b.z, blo.z, bhi.z) <= 0:
                continue
            for sign in (-1, 1):  # front at the low or high end of the box's depth
                gap = (blo[deep] - b[deep]) if sign < 0 else (a[deep] - bhi[deep])
                if -0.005 <= gap <= 0.03 and (best is None or gap < best[0]):
                    best = (gap, f, sign)
        # a back across the width says which way the box runs, when there's no front to tell
        backs = sum(1 for o in members[1:] if (lambda a, b: (b - a)[deep] < 0.03 and (b - a)[wide] > 0.1)(*_wbox([o])))
        return members, best, blo, bhi, deep, backs

    for bottom in sorted(bottoms, key=lambda o: o.name):
        if bottom.name in used:
            continue
        tries = [attempt(bottom, w) for w in (0, 1)]
        members, best, blo, bhi, deep, _ = max(tries, key=lambda t: (t[1] is not None, t[5], len(t[0])))
        wide = 1 - deep
        if best:
            members.append(best[1])
            out = Vector((0, 0, 0))
            out[deep] = float(best[2])
            # its fixing brackets: against the back of the front, within its width and height
            flo_, fhi_ = _wbox([best[1]])
            for o in fixings:
                a, b = _wbox([o])
                c = (a + b) / 2
                gap = (a[deep] - fhi_[deep]) if best[2] < 0 else (flo_[deep] - b[deep])
                if o.name not in used and flo_[wide] - 0.005 <= c[wide] <= fhi_[wide] + 0.005 \
                        and flo_.z - 0.01 <= c.z <= fhi_.z + 0.01 and -0.02 <= gap <= 0.02:
                    members.append(o)
        else:
            # a rollout (behind doors): it runs out away from its back, else toward the
            # nearest front ahead of it
            out = Vector((0, 0, 0))
            mid = (blo[deep] + bhi[deep]) / 2
            back = [o for o in members[1:] if (lambda a, b: (b - a)[deep] < 0.03 and (b - a)[wide] > 0.1)(*_wbox([o]))]
            # a box front ("ROF") is just as flat and wide: go by the parts named as backs
            back = [o for o in back if re.search(r"BK$", _part_name(o))] or back
            if back:
                out[deep] = -1.0 if sum(_wbox(back), Vector())[deep] / 2 > mid else 1.0
            else:
                ahead = [(min(abs(_wbox([f])[0][deep] - mid), abs(_wbox([f])[1][deep] - mid)), f) for f in fronts
                         if _overlap(_wbox([f])[0][wide], _wbox([f])[1][wide], blo[wide], bhi[wide]) > 0
                         and _overlap(_wbox([f])[0].z, _wbox([f])[1].z, blo.z, bhi.z) > 0]
                if ahead:
                    f = min(ahead, key=lambda t: t[0])[1]
                    out[deep] = 1.0 if sum(_wbox([f]), Vector())[deep] / 2 > mid else -1.0
                else:
                    out[deep] = -1.0
        if not best:
            # a rollout's own front brackets ride with it too
            for o in fixings:
                a, b = _wbox([o])
                c = (a + b) / 2
                if o.name not in used and o not in members and blo[wide] - 0.005 <= c[wide] <= bhi[wide] + 0.005 \
                        and blo.z - 0.02 <= c.z <= bhi.z + 0.01 and blo[deep] - 0.03 <= c[deep] <= bhi[deep] + 0.03:
                    members.append(o)
        n_drawer += 1
        flo, fhi = _wbox(members)
        centre = (flo + fhi) / 2
        g = group(f"{table['label']} {'Drawer' if best else 'Rollout'} {n_drawer}", members, centre)
        length = round((bhi[deep] - blo[deep]) * 1000 / 10) * 10
        front_end = Vector(centre)
        front_end[deep] = (bhi if out[deep] > 0 else blo)[deep]
        front_end.z = blo.z
        m = _marker(scene, f"HW_slide_under_{length}_mm_{n_drawer}", coll, front_end, out)
        _reparent(m, g)
        # one more a side, where the job draws its own runner, for your pick to replace it
        mid = (blo[wide] + bhi[wide]) / 2
        near = []
        for o in runners:
            a, b = _wbox([o])
            if _overlap(a[deep], b[deep], blo[deep], bhi[deep]) > 0.1 and _overlap(a.z, b.z, blo.z - 0.03, bhi.z) > 0 \
                    and _overlap(a[wide], b[wide], blo[wide] - 0.06, bhi[wide] + 0.06) > 0 \
                    and b[wide] - a[wide] < 0.1:
                near.append(o)
        for i, sign in enumerate((-1, 1), 1):
            side = [o for o in near if ((sum(_wbox([o]), Vector()) / 2)[wide] - mid) * sign > 0]
            if not side:
                continue
            # only this drawer's: nearest in height to its bottom, then nearest the box's side and
            # whatever touches that (the next cabinet's runner is a side panel away)
            low = min(abs(_wbox([o])[0].z - blo.z) for o in side)
            side = [o for o in side if abs(_wbox([o])[0].z - blo.z) <= low + 0.02]
            edge = (bhi if sign > 0 else blo)[wide]
            first = min(side, key=lambda o: abs((sum(_wbox([o]), Vector()) / 2)[wide] - edge))
            mine = [first]
            a, b = _wbox(mine)
            for o in sorted(side, key=lambda o: abs((sum(_wbox([o]), Vector()) / 2)[wide] - edge)):
                c, d = _wbox([o])
                if o is not first and _overlap(a[wide], b[wide], c[wide], d[wide]) > -0.004:
                    mine.append(o)
                    a, b = _wbox(mine)
            side = mine
            a, b = _wbox(side)
            at = Vector(front_end)
            # a model's cabinet side is 6 mm out from its middle
            at[wide] = (b[wide] if sign > 0 else a[wide]) - sign * 0.006
            mk = _job_marker(scene, f"HW_slide_under_{length}_mm_{n_drawer * 100 + i}", coll,
                             _frame(at, -out, Vector((0, 0, 1))), "under", side)
            _reparent(mk, g)
            report["job_runners"] = report.get("job_runners", 0) + 1
        report["drawers" if best else "rollouts"] += 1

    # doors: every other front, with the hinge cups in it
    n_door = 0
    for f in fronts:
        if f.name in used:
            continue
        a, b = _wbox([f])
        thin = 0 if b.x - a.x < b.y - a.y else 1
        mine = front_cups[f.name]
        if not mine:
            continue
        # out: away from the arms and plates behind the door
        back = [s for s in stays if _overlap(_wbox([s])[0].z, _wbox([s])[1].z, a.z, b.z) > 0
                and min((((_wbox([s])[0] + _wbox([s])[1]) / 2) - ((_wbox([c])[0] + _wbox([c])[1]) / 2)).length for c in mine) < 0.1]
        mid = (a[thin] + b[thin]) / 2
        if back:
            sb = sum((sum(_wbox([s]), Vector()) / 2 for s in back), Vector()) / len(back)
            sign = -1.0 if sb[thin] > mid else 1.0
        else:
            cc = sum((sum(_wbox([c]), Vector()) / 2 for c in mine), Vector()) / len(mine)
            sign = -1.0 if cc[thin] > mid else 1.0
        out = Vector((0, 0, 0))
        out[thin] = sign
        n_door += 1
        g = group(f"{table['label']} Door {n_door}", [f] + mine, (a + b) / 2)
        arms = [s for s in stays if _base_name(s.name) == "_HGARM"]
        plates = [s for s in stays if _base_name(s.name) == "_HPPNL"]
        along = 1 - thin
        for i, c in enumerate(sorted(mine, key=lambda o: _wbox([o])[0].z)):
            ca, cb = _wbox([c])
            cup = (ca + cb) / 2
            inboard = Vector((0, 0, 0))
            inboard[along] = 1.0 if (a[along] + b[along]) / 2 > cup[along] else -1.0
            origin = Vector(cup)
            origin[thin] = a[thin] if sign > 0 else b[thin]  # on the door's back face
            frame = _frame(origin, -out, inboard.cross(-out))  # x inboard, y into the cabinet
            arm = _nearest_part(arms, cup)
            mk = _job_marker(scene, f"HW_hinge_{n_door * 10 + i}", coll, frame, "hinge",
                             [c] + ([arm] if arm else []))
            _reparent(mk, g)
            plate = _nearest_part(plates, cup)
            if plate is None:
                continue
            pa, pb = _wbox([plate])
            at = (pa + pb) / 2
            at[along] = (pa if inboard[along] > 0 else pb)[along]  # against the side panel
            _job_marker(scene, f"HW_hinge_plate_{n_door * 10 + i}", coll,
                        _frame(at, inboard, Vector((0, 0, 1))), "plate", [plate])
        report["doors"] += 1
    report["fronts_left"] = sum(1 for f in fronts if f.name not in used)
    return report


def _runner_spots(box, others, across, deep):
    """Where a box's two undermounts sit across it: (low side, high side). The model's cabinet side is
    6 mm out from its middle, so each goes 6 mm in from the board found just outside the box, or from
    5 mm outside it (an undermount's usual gap) when there's none."""
    lo, hi = _wbox(box)
    spots = []
    for sign in (-1, 1):
        outer = (hi if sign > 0 else lo)[across]
        gaps = []
        for o in others:
            a, b = _wbox([o])
            if (b - a)[across] < 0.05 and _overlap(a.z, b.z, lo.z, hi.z) > 0 \
                    and _overlap(a[deep], b[deep], lo[deep], hi[deep]) > 0.1:
                d = ((a if sign > 0 else b)[across] - outer) * sign
                if -0.002 <= d <= 0.02:
                    gaps.append(d)
        spots.append(outer + sign * (min(gaps, default=0.005) - 0.006))
    return spots


def _is_cup(obj):
    """A hinge cup's bore: a flat disc 25 to 45 mm across (PYTHA leaves them unnamed)."""
    d = sorted(obj.dimensions * _unit_mm())
    return d[0] < 16 and 25 <= d[1] <= 45 and 25 <= d[2] <= 45 and d[2] - d[1] < 3


def prepare_by_groups(scene, key, table, report):
    """A job whose own group tree says what each door and drawer is (PYTHA)."""
    meshes = [o for o in scene.objects if o.type == "MESH" and o.visible_get()]
    is_group = lambda g, k: re.search(table.get(k, "^$"), g) is not None
    # each door and drawer: the meshes under its group (the nearest group that names one),
    # taken before bores are hidden, so the hinge cups' bores still show where the hinges are
    found = {}
    for o in meshes:
        full = _full_groups(o)
        # the outermost such group: PYTHA nests a door's slab as "DoorLH" in "DoorLH"
        hits = [i for i, gname in enumerate(_groups_of(o)) if is_group(gname, "drawer_group") or is_group(gname, "door_group")]
        if hits:
            found.setdefault(tuple(full[max(hits):]), []).append(o)
    flat_disc = lambda o: (lambda d: d[0] < 0.5 and d[2] < 60)(sorted(o.dimensions * _unit_mm()))
    for o in meshes:
        if (table.get("hide") and re.search(table["hide"], _part_name(o))) or _in_group(table, "hide_group", o) \
                or flat_disc(o):  # bores drawn as flat discs on the faces
            o.hide_render = o.hide_viewport = True
            report["hidden"] += 1
    for pattern, finish in table.get("metal", []):
        for o in meshes:
            if _in_group({"g": pattern}, "g", o) or re.search(pattern, _part_name(o)):
                o["handoff_detail"] = True  # a fitting: keeps the job's own finish
                report["metal"] += 1
    if table.get("grain") == "longest":
        # grain along each board's longest side, whatever UVs the program wrote
        boards = [o for o in meshes if not o.hide_viewport and role_by_source(o, key) is not None
                  and not o.get("handoff_detail")]
        report["grain_laid"] = len(lay_uvs(boards, force=True))
    coll = bpy.data.collections.get("Handoff groups") or bpy.data.collections.new("Handoff groups")
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    # a group name met more than once with nothing to tell them apart (an OBJ's "DoorLH" for every
    # left-hand door): one per front, each part going with the front it sits on
    units = []
    for chain, members in sorted(found.items()):
        fronts = [o for o in members if role_by_source(o, key) == "fronts" and not o.hide_viewport
                  and max(o.dimensions * _unit_mm()) > 100]
        if len(fronts) <= 1:
            units.append((chain, members, fronts))
            continue
        for f in fronts:
            lo, hi = _wbox([f])
            pad = Vector((0.06, 0.06, 0.06))
            mine = [f] + [o for o in members if o not in fronts and
                          all(lo[i] - pad[i] <= c <= hi[i] + pad[i] for i, c in enumerate(sum(_wbox([o]), Vector()) / 2))
                          and min(fronts, key=lambda g: (sum(_wbox([g]), Vector()) / 2 - sum(_wbox([o]), Vector()) / 2).length) is f]
            units.append((chain, mine, [f]))
    for chain, members, fronts in units:
        kind = "door" if is_group(_base_name(chain[0]), "door_group") else "drawer"
        box = [o for o in members if _in_group(table, "box_group", o) and not o.hide_viewport]
        if not fronts:
            continue
        flo, fhi = _wbox(fronts)
        shown = [o for o in members if not o.hide_viewport]
        alo, ahi = _wbox(shown)
        thin = min(range(2), key=lambda i: fhi[i] - flo[i])
        out = Vector((0, 0, 0))
        if box:
            rest = _wbox(box)
            out[thin] = 1.0 if (flo[thin] + fhi[thin]) > (rest[0][thin] + rest[1][thin]) else -1.0
        else:
            # a door: its handle and hinge cups are on its inside and outside; the carcass is behind
            carcass = [o for o in scene.objects if o.type == "MESH" and _in_group({"g": r"^Carcass$"}, "g", o)]
            near = [o for o in carcass if _overlap(_wbox([o])[0].z, _wbox([o])[1].z, flo.z, fhi.z) > 0
                    and (sum(_wbox([o]), Vector()) / 2 - (flo + fhi) / 2).length < 1.0]
            if near:
                cc = sum((sum(_wbox([o]), Vector()) / 2 for o in near), Vector()) / len(near)
                out[thin] = -1.0 if cc[thin] > (flo[thin] + fhi[thin]) / 2 else 1.0
            else:
                out[thin] = -1.0
        n = report["drawers"] + report["doors"] + 1
        g = bpy.data.objects.new(f"{table['label']} {kind.title()} {n}", None)
        coll.objects.link(g)
        g.empty_display_size = 0.05
        g.location = (alo + ahi) / 2
        g["handoff_source_group"] = key
        bpy.context.view_layer.update()
        for m in members:
            _reparent(m, g)
        if kind == "drawer":
            depth = (rest[1][thin] - rest[0][thin]) if box else 0.45
            at = Vector(g.location)
            at[thin] = flo[thin] if out[thin] < 0 else fhi[thin]  # the front's face
            at.z = (rest[0] if box else flo).z
            mk = _marker(scene, f"HW_slide_under_{round(depth * 100) * 10}_mm_{report['drawers'] + 1}", coll, at, out)
            _reparent(mk, g)
            report["drawers"] += 1
            continue
        # its hinges: parts named so, else the cup bores (flat 35 mm discs) drilled in it
        inside = lambda o: all(flo[i] - 0.005 <= c <= fhi[i] + 0.005 for i, c in enumerate(sum(_wbox([o]), Vector()) / 2))
        cups = [o for o in members if _src_match(table, "hinge", o)] or [o for o in meshes if _is_cup(o) and inside(o)]
        spots = [sum(_wbox([c]), Vector()) / 2 for c in cups]
        if not spots:
            hand = re.search(r"\b(LH|RH)\b", re.sub(r"(?<=[a-z])(?=[LR]H\b)", " ", _base_name(chain[0])))
            if not hand:
                report.setdefault("doors_without_hinges", []).append(_base_name(chain[0]))
                continue
            # hinges on the left (LH) or right (RH) edge seen from the front, 100 mm in from the ends
            left = out.cross(Vector((0, 0, 1)))
            edge = (flo + fhi) / 2
            along = 0 if abs(left.x) > abs(left.y) else 1
            edge[along] = (fhi if (left[along] > 0) == (hand.group(1) == "LH") else flo)[along]
            spots = [Vector((edge.x, edge.y, flo.z + 0.1)), Vector((edge.x, edge.y, fhi.z - 0.1))]
        for i, at in enumerate(sorted(spots, key=lambda v: v.z)):
            mk = _marker(scene, f"HW_hinge_{n * 10 + i}", coll, at, out)
            _reparent(mk, g)
        report["doors"] += 1
    return report


# --------------------------------------------------------------------------------------------
# Home Builder (Blender cabinet add-on): its cabinets are live Geometry Nodes objects, so the job
# is copied as plain meshes into a scene of its own ("<scene> render") and rigged there. The
# Home Builder scene itself is never changed: edit there, delete the render scene, run again.
# --------------------------------------------------------------------------------------------

HB_ROOT = HB_ROOT_KEYS
HB_FRONT_ROLES = {"DOOR", "LEFT_DOOR", "RIGHT_DOOR", "DRAWER_FRONT", "PULLOUT_FRONT"}
HB_KEYS = re.compile(r"^(IS_[A-Z_]+|hb_part_role|hb_hinge|CABINET_PART)$")


def _hb_front_kind(obj):
    """door / drawer / flip (hinged at the top) / None for an object Home Builder made."""
    role = obj.get("hb_part_role", "")
    if obj.get("IS_FLIP_UP_DOOR") or obj.get("hb_hinge") in ("TOP", "BOTTOM"):
        return "flip"
    if obj.get("IS_DOOR_FRONT") or role in ("DOOR", "LEFT_DOOR", "RIGHT_DOOR"):
        return "door"
    if obj.get("IS_DRAWER_FRONT") or obj.get("IS_PULLOUT_FRONT") or role in ("DRAWER_FRONT", "PULLOUT_FRONT"):
        return "drawer"
    return None


def _hb_root(obj):
    """The cabinet an object belongs to (its cabinet cage), else its topmost parent."""
    top = obj
    while obj is not None:
        if any(obj.get(k) for k in HB_ROOT):
            return obj
        top, obj = obj, obj.parent
    return top


def _hb_hidden(obj):
    return bool(obj.get("IS_GEONODE_CAGE") or obj.get("IS_2D_ANNOTATION")) or obj.hide_render \
        or obj.display_type in ("WIRE", "BOUNDS")


def bake_home_builder(scene):
    """The Home Builder job in `scene` as plain meshes in a scene of its own, its fronts grouped
    with hinge and runner markers like a SolidCraft export. Returns (scene, report)."""
    report = {"source": "home_builder", "doors": 0, "drawers": 0, "rollouts": 0, "metal": 0, "hidden": 0}
    name = f"{scene.name} render"
    old = bpy.data.scenes.get(name)
    if old is not None and old.get("handoff_hb_copy"):
        report["note"] = "already copied (delete the render scene to copy again)"
        return old, report
    if bpy.context.scene is scene:
        dg = bpy.context.evaluated_depsgraph_get()
    else:
        dg = scene.view_layers[0].depsgraph
        dg.update()
    new = bpy.data.scenes.new(name)
    new["handoff_hb_copy"] = scene.name
    new["handoff_source"] = "home_builder"
    for attr in ("system", "scale_length", "length_unit"):
        setattr(new.unit_settings, attr, getattr(scene.unit_settings, attr))
    new.world = scene.world
    new.render.fps = scene.render.fps
    coll = bpy.data.collections.new("Home Builder job")
    new.collection.children.link(coll)
    copies = {}
    for o in scene.objects:
        if o.type in ("LIGHT", "CAMERA"):
            new.collection.objects.link(o)  # the same lights and cameras
            if o is scene.camera:
                new.camera = o
            continue
        if o.type != "MESH" or _hb_hidden(o) or not o.visible_get():
            continue
        me = bpy.data.meshes.new_from_object(o.evaluated_get(dg), preserve_all_data_layers=True, depsgraph=dg)
        if not me.polygons:
            bpy.data.meshes.remove(me)
            continue
        c = bpy.data.objects.new(o.name, me)
        coll.objects.link(c)
        c.matrix_world = o.matrix_world.copy()
        for k in o.keys():
            if HB_KEYS.match(k):
                c[k] = o[k]
        c["handoff_hb_of"] = o.name
        copies[o] = c
    # what each copy is, for the materials: fronts, drawer boxes, cabinets, or not a board
    under = lambda o, test: any(test(p) for p in _ancestors(o))
    for o, c in copies.items():
        if o.get("IS_CABINET_PULL") or under(o, lambda p: p.get("IS_CABINET_PULL")):
            c["handoff_role"] = ""
            c["handoff_detail"] = True  # the pull keeps Home Builder's finish
            report["metal"] += 1
        elif _hb_front_kind(o):
            c["handoff_role"] = "fronts"
        elif o.get("IS_DRAWER_BOX") or under(o, lambda p: p.get("IS_DRAWER_BOX")):
            c["handoff_role"] = "boxes"
        elif o.get("IS_GEONODE_WALL") or "Wall" in o.get("hb_part_role", "") or o.get("IS_WALL_BP"):
            c["handoff_role"] = ""
        else:
            c["handoff_role"] = "carcass"
    bpy.context.view_layer.update() if bpy.context.scene is new else None
    groups = bpy.data.collections.new("Handoff groups")
    new.collection.children.link(groups)
    up = Vector((0, 0, 1))
    for o, c in copies.items():
        kind = _hb_front_kind(o)
        if kind is None:
            continue
        if kind == "flip":
            report.setdefault("flip_ups_left_shut", []).append(o.name)
            continue
        # what moves with it: its own children (a pull, a frameless drawer's box), and on a face
        # frame cabinet whatever else hangs on its pivot (the drawer box)
        scope = o.parent if o.parent is not None and o.parent.get("hb_part_role") == "FRONT_PIVOT" else o
        members = [c] + [copies[d] for d in scope.children_recursive
                         if d in copies and d is not o and not _hb_front_kind(d)]
        flo, fhi = _wbox([c])
        size = fhi - flo
        thin = min(range(2), key=lambda i: size[i])
        root = _hb_root(o)
        rc = sum(_wbox([root.evaluated_get(dg)]), Vector()) / 2 if root is not o else (flo + fhi) / 2
        fc = (flo + fhi) / 2
        out = Vector((0, 0, 0))
        out[thin] = 1.0 if fc[thin] >= rc[thin] else -1.0
        n = report["drawers"] + report["doors"] + 1
        g = bpy.data.objects.new(f"Home Builder {kind.title()} {n}", None)
        groups.objects.link(g)
        g.empty_display_size = 0.05
        alo, ahi = _wbox(members)
        g.matrix_world = Matrix.Translation((alo + ahi) / 2)  # (the copy isn't evaluated yet: set it whole)
        g["handoff_source_group"] = "home_builder"
        for m in members:
            _reparent(m, g)
        if kind == "drawer":
            box = [m for m in members if m.get("handoff_role") == "boxes"]
            rest = _wbox(box) if box else None
            depth = (rest[1][thin] - rest[0][thin]) if box else 0.45
            at = fc.copy()
            at[thin] = fhi[thin] if out[thin] < 0 else flo[thin]  # the front's back face, where the box starts
            at.z = rest[0].z if box else flo.z
            # an undermount runs along each side of the box, against the cabinet side
            across = 1 - thin
            others = [v for v in copies.values() if v.type == "MESH" and v not in members]
            ends = _runner_spots(box, others, across, thin) if box else (at[across],)
            for i, x in enumerate(ends, 1):
                at[across] = x
                mk = _marker(new, f"HW_slide_under_{round(depth * 100) * 10}_mm_{(report['drawers'] + 1) * 10 + i}",
                             groups, at, out, own=False)  # Home Builder draws no runners: the picked ones go on
                _reparent(mk, g)
            report["drawers"] += 1
            continue
        # the hinge edge: where the door turns about in Home Builder, its pivot (face frame) or its
        # own origin (frameless doors are drawn from their hinge edge); closets name it
        left = out.cross(up)
        along = 0 if abs(left.x) > abs(left.y) else 1
        side = o.get("hb_hinge")
        if side in ("LEFT", "RIGHT"):
            on_left = side == "LEFT"
        else:
            pivot = o.parent if o.parent is not None and o.parent.get("hb_part_role") == "FRONT_PIVOT" else o
            p = pivot.matrix_world.translation
            on_left = ((p[along] - fc[along]) * left[along]) > 0
        edge = fc.copy()
        edge[along] = (fhi if (left[along] > 0) == on_left else flo)[along]
        inboard = Vector((0, 0, 0))
        inboard[along] = 1.0 if fc[along] > edge[along] else -1.0
        h_mm = size.z * 1000
        count = 2 if h_mm <= 900 else 3 if h_mm <= 1600 else 4 if h_mm <= 2000 else 5
        lo_z, hi_z = flo.z + 0.1, fhi.z - 0.1
        for i in range(count):
            # the cup's centre on the door's back face, 22.5 mm in from the hinge edge (where the
            # picked hinge model goes)
            at = edge - out * (size[thin] / 2) + inboard * 0.0225
            at.z = lo_z + (hi_z - lo_z) * i / (count - 1)
            mk = _marker(new, f"HW_hinge_{n * 10 + i}", groups, at, out, own=False)
            _reparent(mk, g)
            # its plate on the cabinet side, where the built-in hinge's arm meets it: a 35 mm cup
            # 22.5 mm in from the edge, the plate 5.5 mm outboard of that and 39 mm back
            # (Woodwork's plate frame: X out of the cabinet, Y inboard, Z up)
            cup = at
            pl = bpy.data.objects.new(f"HW_hinge_plate_{n * 10 + i}", None)
            groups.objects.link(pl)
            pl.empty_display_size = 0.02
            pl.matrix_world = _frame(cup - inboard * 0.0055 - out * 0.039, inboard, up)
            pl["handoff_source_marker"] = True
        report["doors"] += 1
    return new, report


def _ancestors(obj):
    p = obj.parent
    while p is not None:
        yield p
        p = p.parent


def _full_groups(obj):
    """Like _groups_of, with Blender's own names (kept unique), for telling groups apart."""
    out = []
    m = OBJ_NAME.match(_base_name(obj.name))
    if m:
        return m.group(1).split(" ")[1:]
    p = obj.parent
    while p is not None:
        out.append(p.name)
        p = p.parent
    if out:
        return out
    if obj.users_collection:
        c = obj.users_collection[0]
        parents = {ch.name: col for col in bpy.data.collections for ch in col.children}
        while c is not None:
            out.append(c.name)
            c = parents.get(c.name)
    return out


def ready_source(scene):
    """Notes where the job comes from and, for another program's job, groups its fronts (once)."""
    key = source_of(scene)
    if SOURCES.get(key, {}).get("copy") and not scene.get("handoff_hb_copy"):
        new, report = bake_home_builder(scene)
        report["scene"] = new.name
        win = getattr(bpy.context, "window", None)
        if win is not None:
            win.scene = new  # carry on in the copy
        return report
    scene["handoff_source"] = key
    if scene.get("handoff_hb_copy"):
        return {"source": key, "scene": scene.name}
    return prepare_source(scene, key) if key != "solidcraft" else {"source": key}


def job_scene(scene):
    """ready_source, then the scene to work in: a Home Builder job's render copy, else `scene`."""
    report = ready_source(scene)
    return bpy.data.scenes.get(report.get("scene", "")) or scene, report


def role_by_source(obj, key):
    """fronts / boxes / carcass for another program's part, or None when it isn't a board."""
    if "handoff_role" in obj:  # set when the job was copied (Home Builder)
        return obj["handoff_role"] or None
    table = SOURCES.get(key, {})
    if _src_match(table, "not_board", obj) or _in_group(table, "not_board_group", obj):
        return None
    if _src_match(table, "front", obj) or _in_group(table, "front_group", obj):
        return "fronts"
    if _src_match(table, "box", obj) or _in_group(table, "box_group", obj):
        return "boxes"
    return "carcass"


# --------------------------------------------------------------------------------------------
# The material picker: a choice per material in the sidebar, instead of editing looks.json
# --------------------------------------------------------------------------------------------
#
# "Find materials" lists the design's materials by the names SolidCraft gave them, with how many
# boards use each. Each takes a photo (at its real size, grain as SolidCraft laid it), a material
# already in this file, a material from any .blend (an asset library, a shop's wood library),
# a plain colour, what looks.json says, or stays as exported. A row can be split so fronts or
# drawer boxes get their own choice, and board edges can show plywood plies, MDF or a banding
# colour. Sets of choices are saved in hardware.json in your hardware folder, so they work on
# every job; photos and libraries are used from where they are and never copied.

USES = [("keep", "Leave as exported", "Keep SolidCraft's colour", "BLANK1", 0),
        ("photo", "Photo", "A wood photo at its real size, grain as SolidCraft laid it", "IMAGE_DATA", 1),
        ("material", "Material", "A material already in this file", "MATERIAL", 2),
        ("library", "From a .blend", "A material from any .blend file: an asset library, a shop wood library", "ASSET_MANAGER", 3),
        ("color", "Plain colour", "Paint, MDF, laminate", "COLOR", 4),
        ("looks", "As in looks.json", "What looks.json says for this material", "FILE", 5),
        ("wood", "Ready-made", "One of the add-on's own woods, MDF or paint: no files needed", "NODE_TEXTURE", 6)]
# the add-on's own looks, drawn by nodes at real size, so a first try needs no photos:
# light and dark tone (sRGB hex), mm between grain lines, how wavy, roughness, edge to go with it
WOODS = {
    "birch_ply": ("Birch plywood", "#e3c99b", "#cfae7a", 14.0, 5.0, 0.55, "plies"),
    "white_oak": ("White oak", "#c9a679", "#946d40", 7.0, 2.0, 0.5, "same"),
    "red_oak": ("Red oak", "#c99472", "#8f5a3b", 7.0, 2.0, 0.5, "same"),
    "maple": ("Maple", "#ecd9b4", "#d9bd8c", 12.0, 1.5, 0.45, "same"),
    "cherry": ("Cherry", "#b4714a", "#86492b", 10.0, 1.5, 0.45, "same"),
    "walnut": ("Walnut", "#7a5236", "#4a2d1c", 8.0, 2.0, 0.45, "same"),
    "alder": ("Alder", "#c98f63", "#a56c45", 10.0, 2.0, 0.45, "same"),
    "mdf": ("MDF", "#b08a62", "#9c774f", 0.0, 0.0, 0.8, "mdf"),
    "white_paint": ("White paint", "#ecebe6", "#ecebe6", 0.0, 0.0, 0.4, "same"),
    "black_paint": ("Black paint", "#1d1d1d", "#1d1d1d", 0.0, 0.0, 0.4, "same"),
}
WOOD_ITEMS = [(k, v[0], "", i) for i, (k, v) in enumerate(WOODS.items())]


def guess_wood(base):
    """The ready-made look a SolidCraft material name points to, or None."""
    n = base.lower()
    for words, key in ((("walnut",), "walnut"), (("alder",), "alder"), (("cherry",), "cherry"), (("maple",), "maple"),
                       (("red_oak", "red oak"), "red_oak"), (("oak",), "white_oak"),
                       (("mdf",), "mdf"), (("birch", "plywood", "ply"), "birch_ply"),
                       (("black",), "black_paint"), (("white", "paint", "lacquer"), "white_paint")):
        if any(w in n for w in words):
            return key
    return None


def _ready_made(nt, mapping, bsdf, look):
    """Node wood at real size: `mapping` gives millimetres, grain along v."""
    label, light, dark, pitch, wave, rough, _ = WOODS[look["wood"]]
    bsdf.inputs["Roughness"].default_value = rough
    if not pitch:
        if light == dark:
            bsdf.inputs["Base Color"].default_value = _rgb(light)
            return
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.location = (-400, 300)
        noise.inputs["Scale"].default_value = 2.0  # fine speckle, a few per mm
        nt.links.new(mapping.outputs["Vector"], noise.inputs["Vector"])
        src = noise.outputs["Fac"]
    else:
        # grain lines: in units of `pitch` across u and 30 pitches along v, the line count across the
        # board is u plus a slow noise (so lines wander and bunch up), then a sharp sine per line
        stretch = nt.nodes.new("ShaderNodeMapping")
        stretch.location = (-900, 300)
        stretch.inputs["Scale"].default_value = (1.0 / pitch, 1.0 / (pitch * 30.0), 1.0)
        nt.links.new(mapping.outputs["Vector"], stretch.inputs["Vector"])
        sep = nt.nodes.new("ShaderNodeSeparateXYZ")
        sep.location = (-700, 450)
        nt.links.new(stretch.outputs["Vector"], sep.inputs["Vector"])
        wmap = nt.nodes.new("ShaderNodeMapping")  # lines bend over ~ 8 lines across, 45 cm along
        wmap.location = (-900, 100)
        wmap.inputs["Scale"].default_value = (1.0 / (pitch * 8.0), 1.0 / 450.0, 1.0)
        nt.links.new(mapping.outputs["Vector"], wmap.inputs["Vector"])
        warp = nt.nodes.new("ShaderNodeTexNoise")
        warp.location = (-700, 250)
        warp.inputs["Scale"].default_value = 1.0
        warp.inputs["Detail"].default_value = 2.0
        nt.links.new(wmap.outputs["Vector"], warp.inputs["Vector"])

        def math(op, a, b, loc):
            n = nt.nodes.new("ShaderNodeMath")
            n.operation = op
            n.location = loc
            for k, v in enumerate((a, b)):
                if isinstance(v, (int, float)):
                    n.inputs[k].default_value = v
                else:
                    nt.links.new(v, n.inputs[k])
            return n.outputs[0]

        lines = math("MULTIPLY_ADD", warp.outputs["Fac"], wave, (-500, 300))  # fac*wave + ...
        lines.node.inputs[2].default_value = 0.0
        nt.links.new(sep.outputs["X"], lines.node.inputs[2])
        ring = math("SINE", math("MULTIPLY", lines, 6.2832, (-350, 300)), 0.0, (-200, 300))
        ring = math("POWER", math("MULTIPLY_ADD", ring, 0.5, (-50, 300)), 2.0, (100, 300))
        ring.node.inputs[0].links[0].from_node.inputs[2].default_value = 0.5
        streak = nt.nodes.new("ShaderNodeTexNoise")
        streak.location = (-500, 0)
        streak.inputs["Scale"].default_value = 3.0
        streak.inputs["Detail"].default_value = 8.0
        nt.links.new(stretch.outputs["Vector"], streak.inputs["Vector"])
        mix = nt.nodes.new("ShaderNodeMix")
        mix.location = (250, 300)
        mix.blend_type = "MIX"
        mix.inputs["Factor"].default_value = 0.3
        nt.links.new(ring, mix.inputs["A"])
        nt.links.new(streak.outputs["Fac"], mix.inputs["B"])
        src = mix.outputs["Result"]
    ramp = nt.nodes.new("ShaderNodeValToRGB")
    ramp.location = (50, 300)
    ramp.color_ramp.elements[0].position = 0.25
    ramp.color_ramp.elements[0].color = _rgb(light)
    ramp.color_ramp.elements[1].position = 0.85
    ramp.color_ramp.elements[1].color = _rgb(dark)
    nt.links.new(src, ramp.inputs["Fac"])
    nt.links.new(ramp.outputs["Color"], bsdf.inputs["Base Color"])
ROLES = [("all", "All", "Every board of this material"),
         ("fronts", "Fronts", "Doors and drawer fronts, with their frames"),
         ("boxes", "Drawer boxes", "Drawer sides, backs and bottoms"),
         ("carcass", "Cabinets", "Everything else: carcasses, shelves, worktops")]
EDGES = [("same", "Same as the face", "The photo or colour runs round the edge"),
         ("plies", "Plywood plies", "Thin layers across the board's thickness"),
         ("mdf", "MDF", "A fine, even brown core"),
         ("band", "Banding colour", "An edge band in a colour of its own")]
ROLE_LABEL = {k: label for k, label, _ in ROLES}


def material_base(name):
    """The material as SolidCraft named it: "Birch_plywood_Blender_3.001" -> "Birch_plywood".
    Cabinet Vision's texture materials lose their folder and colour code:
    "images\\WoodMaple_cee3ec" -> "WoodMaple"."""
    name = re.sub(r"(_Blender(_\d+)?)?(_(fronts|boxes|carcass))?(\.\d{3})?$", "", name)
    name = re.sub(r"_[0-9a-f]{6}$", "", re.sub(r"^images[\\/]", "", name))
    # SolidCraft writes one material a board, "<material>_<render setup>_<n>", and the setup can
    # have any name: numbered ones go with the unnumbered one they were copied from
    numbered = re.match(r"(.+)_\d{1,4}$", name)
    if numbered and bpy.context.scene.get("handoff_source", "solidcraft") == "solidcraft" \
            and bpy.data.materials.get(numbered[1]) is not None:
        return numbered[1]
    return name


def material_label(base):
    base = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", base)  # WoodMaple -> Wood Maple
    return re.sub(r"\s+", " ", base.replace("_", " ")).strip()


def role_of(obj):
    key = bpy.context.scene.get("handoff_source", "solidcraft")
    if key != "solidcraft":
        return role_by_source(obj, key) or "carcass"
    name = _base_name(obj.name)
    if re.search(r"_Drawer_\d+_(Left|Right|Bottom|Box_back|Box_front)$", name):
        return "boxes"
    if re.search(r"(Door(_[LR])?|_Front)(_[A-Za-z]+)*$", name) and not name.endswith("_Box_front"):
        return "fronts"
    return "carcass"


def _boards(scene):
    """The design's own meshes: no hardware models, stand-ins, rig or glass."""
    models = bpy.data.collections.get(MODELS)
    skip = set(models.all_objects) if models else set()
    key = scene.get("handoff_source", "solidcraft")
    return [o for o in scene.objects if o.type == "MESH" and o not in skip and stand_in(o) is None
            and not o.get("handoff_detail") and not o.get("handoff_outlet") and not is_glass(o) and not o.hide_render
            and (key == "solidcraft" or role_by_source(o, key) is not None)]


def _row(scene, base, role):
    return next((r for r in scene.handoff_mats if r.base == base and r.role == role), None)


def _slot_origin(obj, i):
    """(SolidCraft's material name, its material) for slot `i`, remembered on the board the first
    time, so a slot can go back after a material from a .blend took its place."""
    rec = obj.get("handoff_bases")
    rec = dict(rec) if rec else {}
    got = rec.get(str(i))
    orig = bpy.data.materials.get(got) if got else None
    if orig is None:
        orig = obj.material_slots[i].material
        orig = bpy.data.materials.get(re.sub(r"_(fronts|boxes|carcass)$", "", orig.name)) or orig
        rec[str(i)] = orig.name
        obj["handoff_bases"] = rec
        orig.use_fake_user = True  # kept, even while nothing shows it
    return orig.get("handoff_base") or material_base(orig.name), orig


def _unedge(obj):
    """Edge faces back on the board's own material (before edges are given again)."""
    slots = obj.material_slots
    edges = {i for i, s in enumerate(slots) if s.material is not None and s.material.get("handoff_edge")}
    if not edges:
        return
    main = next((i for i in range(len(slots)) if i not in edges), 0)
    for p in obj.data.polygons:
        if p.material_index in edges:
            p.material_index = main
    for i in sorted(edges, reverse=True):
        if i > main:  # unused now; later slots move down, so take the faces' indices with them
            for p in obj.data.polygons:
                if p.material_index > i:
                    p.material_index -= 1
            obj.data.materials.pop(index=i)


def find_materials(scene):
    """Fills the list from the design, keeping choices already made. Returns the number of rows."""
    scene, _ = job_scene(scene)
    for r in scene.handoff_mats:  # a list made before boards were grouped: keep its per-part choices
        base = material_base(r.base)
        if base != r.base and r.role != "all" and r.use != "keep" and _row(scene, base, r.role) is None:
            r.base, r.label = base, material_label(base) + " · " + ROLE_LABEL[r.role].lower()
    counts = {}
    for o in _boards(scene):
        for i, s in enumerate(o.material_slots):
            if s.material is not None and not s.material.get("handoff_edge"):
                b, _ = _slot_origin(o, i)
                counts.setdefault(b, set()).add(o.name)
                break
    settings, _ = _looks_settings(scene)
    looks = settings.get("looks", {})
    for base, users in sorted(counts.items()):
        row = _row(scene, base, "all")
        if row is None:
            row = scene.handoff_mats.add()
            row.base, row.role, row.label = base, "all", material_label(base)
            if re.match(r"^CVMaterial-\d+$", base):  # a bare colour: say which parts wear it
                codes = sorted({_base_name(n) for n in users}, key=lambda c: -sum(_base_name(n) == c for n in users))
                row.label = f"CV colour {base.split('-')[1]} ({', '.join(codes[:4])})"
            wood = guess_wood(base)
            if find_look(base, looks):
                row.use = "looks"
            elif scene.get("handoff_hb_copy"):
                pass  # Home Builder's own woods are already drawn at real size: kept unless picked
            elif wood:  # a first try with nothing to set up: the add-on's own look for that name
                row.use, row.wood, row.edge = "wood", wood, WOODS[wood][6]
        row.count = len(users)
    for row in list(scene.handoff_mats):
        if row.base not in counts:
            scene.handoff_mats.remove(list(scene.handoff_mats).index(row))
    return len(scene.handoff_mats)


def _abspath(path, base=""):
    path = bpy.path.abspath(path) if path.startswith("//") else path
    return os.path.normpath(os.path.join(base, path)) if path else ""


_LIB_NAMES = {}


def library_materials(path):
    """The material names in a .blend, read without loading it (cached)."""
    path = _abspath(path)
    if not os.path.isfile(path):
        return []
    stamp = os.path.getmtime(path)
    if _LIB_NAMES.get(path, (None,))[0] != stamp:
        with bpy.data.libraries.load(path, link=False, assets_only=False) as (src, _):
            names = list(src.materials)
        _LIB_NAMES[path] = (stamp, sorted(names))
    return _LIB_NAMES[path][1]


def _library_material(path, name):
    """The material `name` from the .blend at `path`, appended once."""
    path = _abspath(path)
    for m in bpy.data.materials:
        if m.get("handoff_library") == path and m.get("handoff_library_name") == name:
            return m
    with bpy.data.libraries.load(path, link=False) as (src, dst):
        dst.materials = [name] if name in src.materials else []
    if not dst.materials or dst.materials[0] is None:
        raise ValueError(f"No material {name} in {path}")
    m = dst.materials[0]
    m["handoff_library"], m["handoff_library_name"] = path, name
    return m


def row_look(row, looks, looks_base):
    """The look dict (looks.json's form) a row stands for, with its base folder; None to leave."""
    if row.use == "photo" and row.photo:
        look = {"color": _abspath(row.photo), "size_mm": [row.size[0], row.size[1]],
                "grain": row.grain, "roughness_value": row.roughness}
        if row.rough_photo:
            look["roughness"] = _abspath(row.rough_photo)
        if row.normal_photo:
            look["normal"] = _abspath(row.normal_photo)
        return look, ""
    if row.use == "color":
        c = [max(0.0, min(1.0, v)) for v in row.color]
        srgb = [12.92 * v if v <= 0.0031308 else 1.055 * v ** (1 / 2.4) - 0.055 for v in c]
        return {"rgb": "#%02x%02x%02x" % tuple(round(v * 255) for v in srgb), "roughness_value": row.roughness}, ""
    if row.use == "wood":
        return {"wood": row.wood, "size_mm": [1.0, 1.0], "grain": "vertical"}, ""
    if row.use == "looks":
        found = find_look(row.base, looks)
        return (found[2], looks_base) if found else None
    return None


def _role_copy(obj, slot, mat, role):
    """`mat` for this board's role only: a copy named after the role, made once."""
    name = f"{mat.name}_{role}"
    copy = bpy.data.materials.get(name)
    if copy is None:
        copy = mat.copy()
        copy.name = name
        copy["handoff_base"] = mat.get("handoff_base") or material_base(mat.name)
    slot.material = copy
    return copy


def _edge_material(kind, colour):
    name = {"plies": "Edge plywood plies", "mdf": "Edge MDF"}.get(kind, "Edge band %02x%02x%02x" % tuple(
        round(max(0, min(1, v)) * 255) for v in colour))
    mat = bpy.data.materials.get(name)
    if mat is not None:
        return mat
    mat = bpy.data.materials.new(name)
    mat["handoff_edge"] = True
    mat.use_nodes = True
    nt = mat.node_tree
    b = next(n for n in nt.nodes if n.type == "BSDF_PRINCIPLED")
    if kind == "band":
        b.inputs["Base Color"].default_value = (*colour, 1.0)
        b.inputs["Roughness"].default_value = 0.45
        return mat
    uv = nt.nodes.new("ShaderNodeUVMap")
    uv.uv_map = EDGE_UV
    sep = nt.nodes.new("ShaderNodeSeparateXYZ")
    nt.links.new(uv.outputs["UV"], sep.inputs["Vector"])
    if kind == "plies":
        # the V of the edge UVs is millimetres across the board: one ply about every 1.6 mm
        mul = nt.nodes.new("ShaderNodeMath")
        mul.operation = "MULTIPLY"
        mul.inputs[1].default_value = 1 / 1.6
        frac = nt.nodes.new("ShaderNodeMath")
        frac.operation = "FRACT"
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.interpolation = "EASE"
        e = ramp.color_ramp.elements
        e[0].position, e[0].color = 0.0, (0.48, 0.33, 0.18, 1)
        e[1].position, e[1].color = 0.18, (0.72, 0.56, 0.36, 1)
        e3 = e.new(0.85)
        e3.color = (0.68, 0.52, 0.33, 1)
        nt.links.new(sep.outputs["Y"], mul.inputs[0])
        nt.links.new(mul.outputs[0], frac.inputs[0])
        nt.links.new(frac.outputs[0], ramp.inputs["Fac"])
        nt.links.new(ramp.outputs["Color"], b.inputs["Base Color"])
        b.inputs["Roughness"].default_value = 0.7
    else:  # MDF: an even brown with a fine speckle
        noise = nt.nodes.new("ShaderNodeTexNoise")
        noise.inputs["Scale"].default_value = 3.0
        noise.inputs["Detail"].default_value = 8.0
        ramp = nt.nodes.new("ShaderNodeValToRGB")
        ramp.color_ramp.elements[0].color = (0.33, 0.22, 0.13, 1)
        ramp.color_ramp.elements[1].color = (0.45, 0.32, 0.2, 1)
        nt.links.new(uv.outputs["UV"], noise.inputs["Vector"])
        nt.links.new(noise.outputs["Fac"], ramp.inputs["Fac"])
        nt.links.new(ramp.outputs["Color"], b.inputs["Base Color"])
        b.inputs["Roughness"].default_value = 0.8
    return mat


EDGE_UV = "Handoff edges"


def put_edges(obj, mat, kind, colour):
    """Gives the board's edge faces of `mat` their own material. Returns faces changed."""
    me = obj.data
    n, _, _, _ = _front_axes(obj)
    if not me.polygons:
        return 0
    index = [i for i, s in enumerate(obj.material_slots) if s.material == mat]
    edge = _edge_material(kind, colour)
    if edge.name not in [s.material.name for s in obj.material_slots if s.material]:
        me.materials.append(edge)
    e_index = [i for i, s in enumerate(obj.material_slots) if s.material == edge][0]
    uv = me.uv_layers.get(EDGE_UV) or me.uv_layers.new(name=EDGE_UV)
    active = me.uv_layers.active_index
    mw, m3 = obj.matrix_world, obj.matrix_world.to_3x3()
    unit = _unit_mm()
    done = 0
    for p in me.polygons:
        if p.material_index not in index or abs((m3 @ p.normal).normalized().dot(n)) > 0.3:
            continue
        co = [mw @ me.vertices[v].co for v in p.vertices]
        along = max((co[i] - co[i - 1] for i in range(len(co))), key=lambda e: e.length - abs(e.normalized().dot(n)) * e.length)
        along = (along - n * along.dot(n)).normalized()
        for li, c in zip(p.loop_indices, co):
            uv.data[li].uv = (c.dot(along) * unit, c.dot(n) * unit)
        p.material_index = e_index
        done += 1
    me.uv_layers.active_index = active
    return done


def apply_material_picker(scene):
    """Puts every row's choice on the design's boards. Returns a report dict."""
    settings, looks_base = _looks_settings(scene)
    looks = settings.get("looks", {})
    boards = _boards(scene)
    lay_uvs(boards)
    # 1. which row each board's material follows, and role copies where a role has its own row
    # every pass starts from what SolidCraft gave each board, so any choice can be changed again
    chosen = {}  # material -> row
    for o in boards:
        role = role_of(o)
        _unedge(o)
        for i, s in enumerate(o.material_slots):
            if s.material is None or s.material.get("handoff_edge"):
                continue
            base, orig = _slot_origin(o, i)
            row = _row(scene, base, role)
            if row is not None:
                m = _role_copy(o, s, orig, role)
            else:
                s.material = m = orig
                row = _row(scene, base, "all")
            if row is not None:
                chosen.setdefault(m, row)
    # 2. each material's look
    report = {"photos": 0, "woods": 0, "colours": 0, "materials": 0, "edges": 0, "left": 0}
    by_name = {}
    for m, row in chosen.items():
        if row.use in ("material", "library"):
            try:
                new = row.material if row.use == "material" else _library_material(row.library, row.library_material)
            except Exception as e:
                report.setdefault("errors", []).append(str(e))
                continue
            if new is None:
                continue
            for o in boards:
                for s in o.material_slots:
                    if s.material == m:
                        s.material = new
            report["materials"] += 1
            m = new
        else:
            got = row_look(row, looks, looks_base)
            if got is None:
                report["left"] += 1
                continue
            by_name[m.name] = got
        if row.edge != "same":
            for o in boards:
                if any(s.material == m for s in o.material_slots):
                    report["edges"] += put_edges(o, m, row.edge, row.edge_color)
    if by_name:
        looks_now = {name: look for name, (look, _) in by_name.items()}
        seeds = {}
        if getattr(scene, "handoff_match", False):
            seeds, _ = match_fronts(boards, looks_now)
        for name, (look, base) in by_name.items():
            mat = bpy.data.materials[name]
            users = [o for o in boards if any(s.material == mat for s in o.material_slots)]
            scale_uv = (1.0, 1.0)
            if "color" in look or "wood" in look:
                mm = mm_per_uv(users, mat)
                if mm is None:
                    report.setdefault("no_uvs", []).append(name)
                    continue
                size = look.get("size_mm", [600, 600])
                scale_uv = (mm[0] / float(size[0]), mm[1] / float(size[1]))
                fix_edge_uvs(users, mat, mm)
            uv_name = users[0].data.uv_layers[0].name if users and users[0].data.uv_layers else None
            kind = rebuild(mat, look, base, scale_uv, uv_name, seeds.get(name))
            report[{"photo": "photos", "wood": "woods"}.get(kind, "colours")] += 1
    section_refresh(scene)
    return report


def remember_materials(scene):
    """Notes what every board was given, so a material dragged on later can be told from it."""
    for o in _boards(scene):
        for i, s in enumerate(o.material_slots):
            if s.material is not None and not s.material.get("handoff_edge"):
                _slot_origin(o, i)


def dragged_materials(scene):
    """[(SolidCraft material, material dragged onto it, board name)]: slots holding something this
    add-on did not put there. Reads only, so a panel can ask while drawing."""
    found = {}
    for o in _boards(scene):
        rec = o.get("handoff_bases")
        if not rec:
            continue
        role = role_of(o)
        for i, s in enumerate(o.material_slots):
            cur, got = s.material, rec.get(str(i))
            orig = bpy.data.materials.get(got) if got else None
            if cur is None or orig is None or cur == orig or cur.get("handoff_edge"):
                continue
            if cur.name in [f"{orig.name}_{r}" for r, _, _ in ROLES[1:]]:
                continue
            base = orig.get("handoff_base") or material_base(orig.name)
            row = _row(scene, base, role) or _row(scene, base, "all")
            if row is not None and row.use == "material" and row.material == cur:
                continue
            if row is not None and row.use == "library" and cur.get("handoff_library_name") == row.library_material:
                continue
            found.setdefault((base, cur.name), o.name)
    return [(base, name, board) for (base, name), board in sorted(found.items())]


def swap_material(scene, base, new, role="all"):
    """`new` replaces SolidCraft's material `base` on every board that has it (or on one role's boards).
    Only those boards change; the choice goes in the list, so later passes keep it. Returns boards changed."""
    scene, _ = job_scene(scene)
    find_materials(scene)  # keeps every choice already made
    main = _row(scene, base, "all")
    if main is None or new is None:
        return 0
    row = _row(scene, base, role)
    if row is None:
        row = scene.handoff_mats.add()
        main = _row(scene, base, "all")  # adding can move the list's items
        row.base, row.role = base, role
        row.label = material_label(base) + " · " + ROLE_LABEL[role].lower()
        row.edge, row.edge_color = main.edge, main.edge_color
    row.use, row.material = "material", new
    edge, edge_color = row.edge, tuple(row.edge_color)
    if role == "all":  # "everywhere" wins over separate choices for fronts, boxes or cabinets
        for i in reversed(range(len(scene.handoff_mats))):
            r = scene.handoff_mats[i]
            if r.base == base and r.role != "all":
                scene.handoff_mats.remove(i)
    scene.handoff_mat_index = min(scene.handoff_mat_index, len(scene.handoff_mats) - 1)
    changed = []
    for o in _boards(scene):
        if role != "all" and role_of(o) != role:
            continue
        slots = [i for i, s in enumerate(o.material_slots)
                 if s.material is not None and not s.material.get("handoff_edge") and _slot_origin(o, i)[0] == base]
        if not slots:
            continue
        _unedge(o)  # the board's own slots come before the edge slots, so their numbers hold
        for i in slots:
            o.material_slots[i].material = new
        changed.append(o)
    lay_uvs(changed)
    if edge != "same":
        for o in changed:
            put_edges(o, new, edge, edge_color)
    section_refresh(scene)
    return len(changed)


def swap_part(scene, role, new):
    """`new` on every front, drawer box or cabinet board, whatever each has now. Returns boards changed."""
    scene, _ = job_scene(scene)
    find_materials(scene)
    bases = {_slot_origin(o, i)[0] for o in _boards(scene) if role_of(o) == role
             for i, s in enumerate(o.material_slots) if s.material is not None and not s.material.get("handoff_edge")}
    return sum(swap_material(scene, base, new, role) for base in sorted(bases))


def clicked_material(obj):
    """The material on the clicked object's active face, else its first; edge materials don't count."""
    if obj is None or obj.type != "MESH":
        return None, -1
    order = [obj.active_material_index] + list(range(len(obj.material_slots)))
    for i in order:
        if 0 <= i < len(obj.material_slots):
            m = obj.material_slots[i].material
            if m is not None and not m.get("handoff_edge"):
                return m, i
    return None, -1


def _swap_items(self, context):
    items = [(r.base, r.label or material_label(r.base), "", _stable(r.base)) for r in self.handoff_mats if r.role == "all"]
    _ENUM_CACHE["swap_from"] = items or [("", "(find materials first)", "", 0)]
    return _ENUM_CACHE["swap_from"]


def row_to_dict(row, folder):
    d = {k: getattr(row, k) for k in ("base", "role", "use", "grain", "roughness", "edge", "wood")}
    d["size"] = list(row.size)
    d["color"] = list(row.color)
    d["edge_color"] = list(row.edge_color)
    for k in ("photo", "rough_photo", "normal_photo", "library"):
        v = _abspath(getattr(row, k))
        if v:
            try:
                rel = os.path.relpath(v, folder)
                v = rel.replace("\\", "/") if not rel.startswith("..") else v
            except ValueError:
                pass
        d[k] = v
    d["library_material"] = row.library_material
    d["material"] = row.material.name if row.material else ""
    return d


def dict_to_row(row, d, folder):
    for k in ("base", "role", "use", "grain", "roughness", "edge", "wood", "library_material"):
        if k in d:
            setattr(row, k, d[k])
    for k in ("size", "color", "edge_color"):
        if k in d:
            setattr(row, k, d[k])
    for k in ("photo", "rough_photo", "normal_photo", "library"):
        v = d.get(k, "")
        setattr(row, k, os.path.normpath(os.path.join(folder, v)) if v and not os.path.isabs(v) else v)
    row.material = bpy.data.materials.get(d.get("material", "")) if d.get("material") else None
    row.label = material_label(row.base) + ("" if row.role == "all" else " · " + ROLE_LABEL[row.role].lower())


def save_material_set(scene, name):
    lib = load_library()
    folder = os.path.dirname(library_path())
    lib.setdefault("material_sets", {})[name] = [row_to_dict(r, folder) for r in scene.handoff_mats if r.use != "keep"]
    save_library(lib)


def load_material_set(scene, name):
    """Puts a saved set's choices on the rows of the materials it names (others stay)."""
    data = load_library().get("material_sets", {}).get(name, [])
    folder = os.path.dirname(library_path())
    hit = 0
    for d in data:
        if not any(r.base == d.get("base") and r.role == "all" for r in scene.handoff_mats):
            continue  # a material this design doesn't have
        row = _row(scene, d["base"], d.get("role", "all")) or scene.handoff_mats.add()
        dict_to_row(row, d, folder)
        hit += 1
    return hit


def _set_items(self, context):
    try:
        names = sorted(load_library().get("material_sets", {}))
    except Exception:
        names = []
    items = [(n, n, "Saved material set", _stable(n)) for n in names] or [("", "(none saved yet)", "", 0)]
    _ENUM_CACHE["material_sets"] = items
    return items


def _library_items(self, context):
    names = library_materials(self.library) if self.library else []
    items = [(n, n, "", _stable(n)) for n in names] or [("", "(pick a .blend)", "", 0)]
    _ENUM_CACHE[("lib", self.as_pointer())] = items
    return items


class HandoffMat(bpy.types.PropertyGroup):
    base: bpy.props.StringProperty()
    label: bpy.props.StringProperty()
    count: bpy.props.IntProperty()
    role: bpy.props.EnumProperty(items=ROLES, default="all")
    use: bpy.props.EnumProperty(name="Use", items=USES, default="keep")
    photo: bpy.props.StringProperty(name="Photo", subtype="FILE_PATH")
    size: bpy.props.FloatVectorProperty(name="Real size (mm)", size=2, default=(600.0, 1200.0), min=1.0,
                                        description="How wide and how high the photo is in real life")
    grain: bpy.props.EnumProperty(name="Grain runs", default="vertical",
                                  items=[("vertical", "Along the photo's height", ""),
                                         ("horizontal", "Along the photo's width", "")])
    rough_photo: bpy.props.StringProperty(name="Roughness photo", subtype="FILE_PATH")
    normal_photo: bpy.props.StringProperty(name="Normal photo", subtype="FILE_PATH")
    roughness: bpy.props.FloatProperty(name="Roughness", default=0.6, min=0.0, max=1.0)
    material: bpy.props.PointerProperty(name="Material", type=bpy.types.Material)
    library: bpy.props.StringProperty(name=".blend", subtype="FILE_PATH")
    library_material: bpy.props.StringProperty(name="Material")
    library_pick: bpy.props.EnumProperty(name="Material", items=_library_items,
                                         update=lambda self, ctx: setattr(self, "library_material", self.library_pick))
    color: bpy.props.FloatVectorProperty(name="Colour", subtype="COLOR", size=3, default=(0.8, 0.8, 0.78), min=0, max=1)
    wood: bpy.props.EnumProperty(name="Look", items=WOOD_ITEMS, default="birch_ply")
    more: bpy.props.BoolProperty(name="More settings", default=False)
    edge: bpy.props.EnumProperty(name="Board edges", items=EDGES, default="same")
    edge_color: bpy.props.FloatVectorProperty(name="Band colour", subtype="COLOR", size=3, default=(0.7, 0.6, 0.45), min=0, max=1)


def _thumb(row):
    """An icon for the row: the photo, the material's preview, or none."""
    try:
        if row.use == "photo" and row.photo and os.path.isfile(_abspath(row.photo)):
            img = bpy.data.images.load(_abspath(row.photo), check_existing=True)
            img.preview_ensure()
            return img.preview.icon_id
        mat = row.material if row.use == "material" else None
        if mat is not None:
            mat.preview_ensure()
            return mat.preview.icon_id
    except Exception:
        pass
    return 0


class HANDOFF_UL_materials(bpy.types.UIList):
    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index=0):
        row = layout.row(align=True)
        thumb = _thumb(item)
        if item.use == "color":
            sw = row.row()
            sw.scale_x = 0.35
            sw.prop(item, "color", text="")
        elif thumb:
            row.label(text="", icon_value=thumb)
        else:
            row.label(text="", icon=next(u[3] for u in USES if u[0] == item.use))
        row.label(text=item.label or material_label(item.base))
        sub = row.row()
        sub.alignment = "RIGHT"
        if item.role == "all":
            sub.label(text=f"{item.count} boards")
        sub.label(text=next(u[1] for u in USES if u[0] == item.use))


class HANDOFF_OT_find_materials(bpy.types.Operator):
    bl_idname = "handoff.find_materials"
    bl_label = "Find materials in the design"
    bl_description = "List the design's materials by their own names, with how many boards use each"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        n = find_materials(context.scene)
        self.report({"INFO"}, f"{n} materials")
        return {"FINISHED"}


class HANDOFF_OT_apply_materials(bpy.types.Operator):
    bl_idname = "handoff.apply_materials"
    bl_label = "Put the materials on"
    bl_description = "Give every listed material its choice"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        try:
            if not len(context.scene.handoff_mats):
                find_materials(context.scene)  # nothing listed yet: list and guess first
            rep = apply_material_picker(context.scene)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        msg = f"{rep['woods']} ready-made, {rep['photos']} photos, {rep['colours']} colours, {rep['materials']} materials"
        if rep["edges"]:
            msg += f", {rep['edges']} edge faces"
        if rep.get("errors"):
            msg += "; " + "; ".join(rep["errors"][:2])
        self.report({"WARNING"} if rep.get("errors") else {"INFO"}, msg)
        return {"FINISHED"}


class HANDOFF_OT_split_material(bpy.types.Operator):
    bl_idname = "handoff.split_material"
    bl_label = "Different for"
    bl_description = "Give this material a separate choice on these parts only"
    bl_options = {"REGISTER", "UNDO"}
    role: bpy.props.EnumProperty(items=ROLES[1:])

    def execute(self, context):
        sc = context.scene
        src = sc.handoff_mats[sc.handoff_mat_index]
        if _row(sc, src.base, self.role) is None:
            row = sc.handoff_mats.add()
            folder = os.path.dirname(library_path())
            dict_to_row(row, {**row_to_dict(src, folder), "role": self.role}, folder)
            sc.handoff_mat_index = len(sc.handoff_mats) - 1
        return {"FINISHED"}


class HANDOFF_OT_remove_split(bpy.types.Operator):
    bl_idname = "handoff.remove_split"
    bl_label = "Same as the rest"
    bl_description = "Drop this separate choice: these parts follow the material's main choice again"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        sc = context.scene
        if sc.handoff_mats[sc.handoff_mat_index].role != "all":
            sc.handoff_mats.remove(sc.handoff_mat_index)
            sc.handoff_mat_index = max(0, sc.handoff_mat_index - 1)
        return {"FINISHED"}


class HANDOFF_OT_save_material_set(bpy.types.Operator):
    bl_idname = "handoff.save_material_set"
    bl_label = "Save set"
    bl_description = "Keep these choices under a name, for other jobs (in your hardware folder)"
    name: bpy.props.StringProperty(name="Name")

    def invoke(self, context, event):
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        if not self.name.strip():
            return {"CANCELLED"}
        save_material_set(context.scene, self.name.strip())
        context.scene.handoff_mat_set = self.name.strip()
        self.report({"INFO"}, f"Saved {self.name.strip()} in {library_path()}")
        return {"FINISHED"}


class HANDOFF_OT_load_material_set(bpy.types.Operator):
    bl_idname = "handoff.load_material_set"
    bl_label = "Use set"
    bl_description = "Put the picked set's choices on the materials of this design that it names"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        sc = context.scene
        if not len(sc.handoff_mats):
            find_materials(sc)
        n = load_material_set(sc, sc.handoff_mat_set)
        self.report({"INFO"}, f"{n} choices from {sc.handoff_mat_set}")
        return {"FINISHED"}


class HANDOFF_OT_swap_material(bpy.types.Operator):
    bl_idname = "handoff.swap_material"
    bl_label = "Replace it"
    bl_description = "Put the new material on every board that has the old one"
    bl_options = {"REGISTER", "UNDO"}
    base: bpy.props.StringProperty(options={"SKIP_SAVE"})
    new: bpy.props.StringProperty(options={"SKIP_SAVE"})
    part: bpy.props.StringProperty(options={"SKIP_SAVE"})  # a role: every such board, whatever it has

    def execute(self, context):
        sc = context.scene
        new = bpy.data.materials.get(self.new) if self.new else sc.handoff_swap_with
        if new is None:
            self.report({"ERROR"}, "Pick the new material first")
            return {"CANCELLED"}
        if self.part:
            n = swap_part(sc, self.part, new)
        else:
            n = swap_material(sc, self.base or sc.handoff_swap_from, new)
        self.report({"INFO"} if n else {"WARNING"}, f"{new.name} on {n} boards" if n else "No boards to put it on")
        return {"FINISHED"} if n else {"CANCELLED"}


class HANDOFF_OT_swap_pick(bpy.types.Operator):
    bl_idname = "handoff.swap_pick"
    bl_label = "From the clicked part"
    bl_description = "Take the material from the part you last clicked"
    bl_options = {"REGISTER", "UNDO"}
    which: bpy.props.EnumProperty(items=[("from", "Replace", ""), ("with", "With", "")])

    def execute(self, context):
        sc, obj = context.scene, context.active_object
        mat, slot = clicked_material(obj)
        if mat is None:
            self.report({"ERROR"}, "Click a part that has a material first")
            return {"CANCELLED"}
        if self.which == "with":
            sc.handoff_swap_with = mat
            return {"FINISHED"}
        if not len(sc.handoff_mats):
            find_materials(sc)
        base = _slot_origin(obj, slot)[0]
        if _row(sc, base, "all") is None:
            self.report({"ERROR"}, "That part is not one of the design's boards")
            return {"CANCELLED"}
        sc.handoff_swap_from = base
        return {"FINISHED"}


PART_LABEL = {"fronts": "Fronts", "boxes": "Drawer boxes", "carcass": "Cabinets"}


def _draw_swap(layout, sc):
    box = layout.box()
    box.label(text="Swap a material", icon="FILE_REFRESH")
    seen = set()
    for base, name, board in dragged_materials(sc):
        part = role_of(bpy.data.objects[board])
        if (part, name) in seen or len(seen) >= 3:
            continue
        seen.add((part, name))
        box.label(text=f"Dragged on: {name}", icon="BRUSH_DATA")
        op = box.operator(HANDOFF_OT_swap_material.bl_idname, text=f"Use it on all {PART_LABEL[part].lower()}",
                          icon="CHECKMARK")
        op.part, op.new = part, name
        row = _row(sc, base, "all")
        op = box.operator(HANDOFF_OT_swap_material.bl_idname,
                          text=f"Use it on every {row.label if row else material_label(base)}")
        op.base, op.new = base, name
    r = box.row(align=True)
    r.prop(sc, "handoff_swap_with", text="With")
    r.operator(HANDOFF_OT_swap_pick.bl_idname, text="", icon="EYEDROPPER").which = "with"
    r = box.row(align=True)
    r.enabled = sc.handoff_swap_with is not None
    for part, label in PART_LABEL.items():
        r.operator(HANDOFF_OT_swap_material.bl_idname, text=label).part = part
    box.separator()
    r = box.row(align=True)
    r.prop(sc, "handoff_swap_from", text="Or replace")
    r.operator(HANDOFF_OT_swap_pick.bl_idname, text="", icon="EYEDROPPER").which = "from"
    r = box.row()
    r.enabled = sc.handoff_swap_with is not None
    r.operator(HANDOFF_OT_swap_material.bl_idname, text="Replace it everywhere")


class HANDOFF_PT_materials(bpy.types.Panel):
    bl_label = "Materials"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"
    bl_parent_id = "HANDOFF_PT_panel"

    def draw(self, context):
        sc = context.scene
        col = self.layout.column()
        col.operator(HANDOFF_OT_find_materials.bl_idname, icon="VIEWZOOM")
        if not len(sc.handoff_mats):
            col.label(text="Lists the design's materials and guesses a look for each.", icon="INFO")
            col.label(text="Press it before you drag materials on.")
            return
        _draw_swap(col, sc)
        col.template_list("HANDOFF_UL_materials", "", sc, "handoff_mats", sc, "handoff_mat_index", rows=4)
        if 0 <= sc.handoff_mat_index < len(sc.handoff_mats):
            row = sc.handoff_mats[sc.handoff_mat_index]
            box = col.box()
            box.label(text=row.label or material_label(row.base))
            box.prop(row, "use", text="")
            if row.use == "wood":
                box.prop(row, "wood", text="")
            elif row.use == "photo":
                box.prop(row, "photo")
                split = box.split(factor=0.3)
                thumb = _thumb(row)
                if thumb:
                    split.template_icon(icon_value=thumb, scale=4.0)
                else:
                    split.label(text="")
                sub = split.column()
                sub.label(text="Real size of the photo (mm):")
                sub.prop(row, "size", text="")
                sub.prop(row, "grain", text="")
            elif row.use == "material":
                box.template_ID(row, "material")
                if row.material:
                    box.template_preview(row.material, show_buttons=False)
            elif row.use == "library":
                box.prop(row, "library")
                box.prop(row, "library_pick")
            elif row.use == "color":
                box.prop(row, "color")
            if row.use != "keep":
                box.prop(row, "edge")
                if row.edge == "band":
                    box.prop(row, "edge_color")
            box.prop(row, "more", icon="TRIA_DOWN" if row.more else "TRIA_RIGHT", emboss=False)
            if row.more:
                if row.use == "photo":
                    box.prop(row, "rough_photo")
                    box.prop(row, "normal_photo")
                if row.use in ("photo", "color") and not (row.use == "photo" and row.rough_photo):
                    box.prop(row, "roughness")
                if row.role == "all":
                    box.label(text="A different choice for some boards:")
                    r = box.row(align=True)
                    r.operator(HANDOFF_OT_split_material.bl_idname, text="Fronts").role = "fronts"
                    r.operator(HANDOFF_OT_split_material.bl_idname, text="Drawer boxes").role = "boxes"
                    r.operator(HANDOFF_OT_split_material.bl_idname, text="Cabinets").role = "carcass"
            if row.role != "all":
                box.operator(HANDOFF_OT_remove_split.bl_idname, icon="X")
        col.operator(HANDOFF_OT_apply_materials.bl_idname, icon="CHECKMARK")
        r = col.row(align=True)
        r.label(text="Sets:")
        r.prop(sc, "handoff_mat_set", text="")
        r.operator(HANDOFF_OT_load_material_set.bl_idname, text="", icon="IMPORT")
        r.operator(HANDOFF_OT_save_material_set.bl_idname, text="", icon="FILE_TICK")



# --------------------------------------------------------------------------------------------
# Feet and shelf pins. Woodwork's casters ("<Cabinet> Caster <n>") and adjustable legs
# ("<Cabinet> Leg <n>") are plain stand-in bodies the height of the plinth; its shelf pins are
# only holes. Each foot gets a model built for its own height (wheel and fork scale with it;
# plate, screws, sheet thickness and brake tabs stay real size), and each pin hole under a loose
# shelf a round 5 mm pin. Empty holes stay empty. A worktop's "Wing Leg" is a post, not a foot.
# --------------------------------------------------------------------------------------------

FOOT_RE = re.compile(r"[ _](Caster|Leg)[ _](\d+)$")
SHELF_RE = re.compile(r"[ _]Shelf[ _][\d_.]+$")
PIN_SETBACK_MM = 37.0  # Woodwork's pin rows, in from a shelf's front and back
PIN_R_MM = 2.5
CASTER_PLATE_MM, CASTER_SCREWS_MM, CASTER_PLATE_T = 80.0, 60.0, 3.5
CASTER_REF_TOP = 129.2  # the drawn caster's raceway top (a 4 in wheel), before scaling
LEG_FOOT_R = 22.25  # 1-3/4 in foot


def _mm_mesh(name, verts, faces, finish, solid=0.0, bevel=0.0, sharp=35):
    """A mesh from mm points, merged, its normals outward; `solid`: a sheet's real thickness."""
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(c * 0.001 for c in v) for v in verts], [], faces)
    bm = bmesh.new()
    bm.from_mesh(me)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=1e-7)
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(me)
    bm.free()
    for p in me.polygons:
        p.use_smooth = True
    me.set_sharp_from_angle(angle=math.radians(sharp)) if hasattr(me, "set_sharp_from_angle") else None
    me.materials.append(_finish_material(finish))
    o = bpy.data.objects.new(name, me)
    if solid:
        m = o.modifiers.new("Sheet", "SOLIDIFY")
        m.thickness, m.offset, m.use_even_offset = solid * 0.001, 0.0, True
    if bevel:
        m = o.modifiers.new("Edge", "BEVEL")
        m.width, m.segments, m.limit_method = bevel * 0.001, 3, "ANGLE"
        m.angle_limit = math.radians(50)
        m.harden_normals = True
    return o


def _grid(rows):
    n = len(rows[0])
    return [p for r in rows for p in r], [(i * n + j, i * n + j + 1, (i + 1) * n + j + 1, (i + 1) * n + j)
                                          for i in range(len(rows) - 1) for j in range(n - 1)]


def _spin(profile, axis, at, n=96):
    """A grid spun round `axis` ("x" or "z") through `at`, from [(radius, along)]."""
    rows = []
    for r, h in profile:
        row = []
        for k in range(n + 1):
            a = 2 * math.pi * k / n
            c, s = r * math.cos(a), r * math.sin(a)
            row.append((at[0] + c, at[1] + s, at[2] + h) if axis == "z" else (at[0] + h, at[1] + c, at[2] + s))
        rows.append(row)
    return _grid(rows)


def _sheet(outline, x0, x1):  # an outline in (y, z), x0..x1 thick
    n = len(outline)
    v = [(x0, *p) for p in outline] + [(x1, *p) for p in outline]
    return v, [tuple(range(n))[::-1], tuple(range(n, 2 * n))] + [(i, (i + 1) % n, (i + 1) % n + n, i + n) for i in range(n)]


def _catmull(points, n=6):
    out = []
    for i in range(len(points) - 1):
        a, b, c, d = points[max(i - 1, 0)], points[i], points[i + 1], points[min(i + 2, len(points) - 1)]
        for k in range(n):
            t = k / n
            out.append(tuple(0.5 * (2 * b[j] + (c[j] - a[j]) * t + (2 * a[j] - 5 * b[j] + 4 * c[j] - d[j]) * t * t
                                    + (3 * b[j] - a[j] - 3 * c[j] + d[j]) * t ** 3) for j in range(len(b))))
    return out + [tuple(points[-1])]


def _caster_parts(height_mm):
    """A swivel caster with a side brake, `height_mm` from the floor to the top of its plate. Origin
    on the floor under the swivel, Z up, the brake toward -Y, the wheel trailing toward -X.
    Drawn at 4 in (the workbench film's caster), then the wheel, fork and swivel scaled to fit
    under an 80 mm plate; the plate, its screws, sheet thickness and the brake's foot tabs stay
    real size."""
    zinc, rub, core, dark = "caster zinc", "caster rubber", "caster core dark grey", "caster shadow black"
    s = (height_mm - CASTER_PLATE_T) / CASTER_REF_TOP
    cy, cz = -37.8, 50.8  # the axle, drawn
    turn = Matrix.Rotation(math.radians(-9), 3, "X")  # the brake rocker, off

    def place(v, how="", pivot=None):
        v = Vector(v)
        if how in ("rocker", "tab"):
            if how == "tab":  # the foot tab keeps its size, its root stays on the scaled arm
                v = Vector(pivot) * s + (v - Vector(pivot))
            else:
                v = v * s
            axle = Vector((0, cy * s, cz * s))
            v = axle + turn @ (v - axle)
        else:
            v = v * s
        return (v.y, -v.x, v.z)  # brake +X -> -Y, trail -Y -> -X

    parts = []

    def add(name, vf, finish, how="", pivot=None, **kw):
        v, f = vf
        parts.append(_mm_mesh(name, [place(p, how, pivot) for p in v], f, finish, **kw))

    def mirror_both(q):
        return q + [(r, -x) for r, x in q[::-1]]

    ax = (0, cy, cz)
    hub = [(6, 17.6), (15, 17.6), (16.4, 16.4), (17.2, 9), (19, 7.2), (33, 7.4), (35.4, 8.6), (37, 12.5),
           (38.6, 14.8), (40.4, 15.6)]
    tread = _catmull([(40.4, 15.6), (43.4, 15.75), (46.3, 14.6), (48.7, 11.8), (50.2, 7), (50.75, 1.6)], 5) + \
        [(50.8, 0.7), (51.0, 0.35), (51.0, 0)]
    add("tread", _spin(mirror_both(tread), "x", ax), rub)
    add("wheel core", _spin(hub, "x", ax), core)
    add("wheel core back", _spin([(r, -x) for r, x in hub], "x", ax), core)
    race = _catmull([(9, 129.2), (20, 129.2), (27.5, 128.9), (31, 127.2), (32.4, 124), (32.5, 120.4)], 5) + \
        [(32.2, 119), (30.8, 118.6), (28, 118.4)]
    add("raceway", _spin(race, "z", (0, 0, 0)), zinc, solid=0.8)
    add("swivel boss", _spin([(28, 121), (28, 116.8), (9, 116.8), (8, 112.5), (0, 112.2)], "z", (0, 0, 0), 64), zinc, bevel=0.6)
    X, top, r = 20.4, 117.2, 5.0
    S = [(-X, 36.9 + (top - r - 36.9) * (1 - math.cos(math.pi / 2 * k / 47))) for k in range(48)]
    S += [(-X + r - r * math.cos(a), top - r + r * math.sin(a)) for a in [math.pi / 2 * k / 8 for k in range(1, 9)]]
    half = S + [(-X + r + (2 * (X - r)) * k / 8, top) for k in range(1, 8)]
    S = half + [(-x, z) for x, z in S[::-1]]

    def edges(z):
        if z <= cz:
            q = math.sqrt(max(0, 14 ** 2 - (cz - z) ** 2))
            return cy - q, cy + q
        t = min(1, (z - cz) / (top - 6 - cz))
        return cy - 14 + 9 * t ** 1.6 - 4 * max(0, t - 0.8) * 5, cy + 14 + 53 * math.sin(math.pi / 2 * t) ** 1.35

    add("fork", _grid([[(x, a + (b - a) * j / 20, z) for j in range(21)] for x, z in S for a, b in [edges(z)]]),
        zinc, solid=2.4, bevel=0.7)
    B = [(cy - 13, cz - 3), (cy - 12, cz + 20), (cy - 17, cz + 44), (cy - 8, cz + 50), (cy + 8, cz + 50),
         (cy + 12, cz + 24), (cy + 13, cz - 3)] + \
        [(cy + 13 * math.cos(a), cz - 3 - 13 * math.sin(a)) for a in [math.pi * k / 14 for k in range(1, 14)]]
    add("brake bracket", _sheet(B, 21.9, 23.7), zinc, bevel=0.6)

    def q(y, z, w, h):
        return [(y - w / 2, z - h / 2), (y + w / 2, z - h / 2), (y + w / 2, z + h / 2), (y - w / 2, z + h / 2)]

    add("bracket slot", _sheet(q(cy + 1, cz + 38, 6, 10), 23.4, 23.78), dark)
    add("bracket hook", _sheet(q(cy + 1.5, cz + 31.4, 9, 4.4), 23.4, 28.5), zinc, bevel=1.1)
    add("bracket stop", _sheet(q(cy + 1, cz + 17.6, 6, 7), 23.4, 27), zinc, bevel=0.9)

    def hexa(rad, t=0):
        return [(cy + rad * math.cos(math.pi / 3 * k + t), cz + rad * math.sin(math.pi / 3 * k + t)) for k in range(6)]

    add("axle head", _sheet(hexa(8.6), -27.4, -22.4), zinc, bevel=0.8)
    add("axle washer", _spin([(0, -22.6), (11, -22.6), (11, -21.4)], "x", ax, 64), zinc, bevel=0.3)
    add("axle spacer", _spin([(8, 21), (8, 17), (8, -17), (8, -21)], "x", ax, 48), zinc)
    hub_r = 15

    def arm(sd):
        return [(sd * 11, 10.2), (sd * 30, 8.2), (sd * 38, 9.0), (sd * 66, 9.0), (sd * 66, 2.0), (sd * 60, -3.5),
                (sd * 40, -5.5), (sd * 24, -9.5)]

    O = [(cy + y, cz + z) for y, z in arm(1)] + \
        [(cy + hub_r * math.cos(a), cz + hub_r * math.sin(a)) for a in [math.radians(-42 - 96 * k / 10) for k in range(11)]] + \
        [(cy + y, cz + z) for y, z in arm(-1)[::-1]] + \
        [(cy + hub_r * math.cos(a), cz + hub_r * math.sin(a)) for a in [math.radians(130 - 80 * k / 10) for k in range(11)]]
    add("brake rocker", _sheet(O, 24.5, 27.2), zinc, "rocker", bevel=0.8)
    add("rocker nut", _sheet(hexa(9, 0.2), 27.2, 33.4), zinc, "rocker", bevel=0.9)
    add("rocker stud", _spin([(0, 36), (3.8, 36), (4.6, 35.2), (4.6, 33)], "x", ax, 48), zinc, "rocker")
    for sd, word in ((-1, "on"), (1, "off")):
        rr, L = 5, 34
        sec = [(25.85, cz + 1.5 + k * 0.75) for k in range(4)] + \
            [(25.85 + rr - rr * math.cos(a), cz + 3.9 + rr * math.sin(a)) for a in [math.pi / 2 * k / 8 for k in range(9)]]
        sec += [(30.85 + (L - 6) * k / 14, cz + 8.9) for k in range(1, 15)]
        x0, z0 = sec[-1]
        bend = 1 if sd < 0 else 0.35
        sec += [(x0 + 6 * math.sin(a), z0 - 6 * (1 - math.cos(a))) for a in [math.radians(80 * bend) * k / 8 for k in range(1, 9)]]
        d = [0.0]
        for a, b in zip(sec, sec[1:]):
            d.append(d[-1] + math.dist(a, b))
        rows = []
        for (x, z), u in zip(sec, d):
            e = min(1, max(0, (u - (d[-1] - 7)) / 7))
            w = 14.5 - 7 * (1 - math.sqrt(max(0, 1 - e * e * 0.98)))
            rows.append([(x, cy + sd * 51.5 + w * (j / 12 * 2 - 1), z) for j in range(13)])
        add(f"brake tab {word}", _grid(rows), zinc, "tab", pivot=(25.85, cy + sd * 51.5, cz + 1.5), solid=2.5, bevel=0.7)
    A = []
    for k in range(17):
        ang = math.radians(38 + 34 * k / 16)
        rr = 53.6 if k > 2 else 53.6 + (3 - k) ** 2 * 0.9
        A.append([(-19 + 39 * j / 16, cy - rr * math.cos(ang), cz + rr * math.sin(ang)) for j in range(17)])
    A = [row + [(20 + 4.6 * math.sin(b), y + (cy - y) * (1 - math.cos(b)) * 0.09, z + (cz - z) * (1 - math.cos(b)) * 0.09)
                for b in [math.pi / 2 * j / 6 for j in range(1, 7)] for y, z in [row[-1][1:]]] for row in A]
    A = [row + [(24.6, row[-1][1] + (cy - row[-1][1]) * f, row[-1][2] + (cz - row[-1][2]) * f) for f in (0.08, 0.16, 0.22)]
         for row in A]
    add("brake shoe", _grid(A), zinc, solid=2.0, bevel=0.6)
    # the plate, real size whatever the height, and its four screws (heads under it)
    h0 = height_mm - CASTER_PLATE_T
    half_p, half_s = CASTER_PLATE_MM / 2, CASTER_SCREWS_MM / 2
    parts.append(_prism("caster plate", _round_rect(-half_p, half_p, -half_p, half_p, 6), h0, height_mm, zinc, bevel=0.6))
    parts += [_hex_screw(f"plate screw {i + 1}", h0, zinc, at=(x * half_s, y * half_s), r=4.2, h=2.4, socket=2.5,
                         axis="Z", sign=-1.0, drive="cross")
              for i, (x, y) in enumerate(((-1, -1), (1, -1), (1, 1), (-1, 1)))]
    return parts


def _turned(name, profile, finish, segments=64):
    """A part turned round Z through the origin, mm: `profile` [(radius, z)]."""
    o = _lathe(name, profile, finish, segments=segments)
    o.data.transform(Matrix.Rotation(math.pi / 2, 4, "X"))  # _lathe's axis is Y
    return o


def _leg_parts(height_mm, clip=True):
    """The shop's black plastic adjustable leg, `height_mm` from the floor to the top of its
    flange (95 to 125 mm by turning the foot; lower, the tube is cut down). Origin on the floor
    under its middle, Z up; the toe-kick clip faces -Y."""
    H, black = height_mm, "leg black plastic"
    flange_t, foot_h, tube_h = 4.0, 14.0, 52.0
    tube_top = H - flange_t
    tube_bot = max(foot_h + 6.0, tube_top - tube_h)
    parts = [_turned("leg foot", [(0, 0), (LEG_FOOT_R - 0.8, 0), (LEG_FOOT_R, 0.8), (LEG_FOOT_R, 5.0), (LEG_FOOT_R - 1.2, 6.4),
                                  (16.5, 9.0), (14.0, 10.2), (14.0, foot_h), (0, foot_h)], black)]
    # the grip ribs round the foot's shoulder
    for k in range(16):
        rib = _box(f"foot rib {k + 1}", 13.5, 20.5, -1.1, 1.1, 5.0, 10.0, black, 0.4)
        rib.data.transform(Matrix.Rotation(2 * math.pi * k / 16, 4, "Z"))
        parts.append(rib)
    # the threaded spindle: as much shows as the foot is turned out
    pitch, prof, z = 2.5, [(0, foot_h - 1)], foot_h - 1
    while z < tube_bot + 6:
        prof += [(9.0, z), (10.0, z + pitch * 0.4), (10.0, z + pitch * 0.55), (9.0, z + pitch * 0.95)]
        z += pitch
    prof.append((0, z))
    parts.append(_turned("leg spindle", prof, black, 48))
    parts.append(_turned("leg tube", [(0, tube_bot), (13.0, tube_bot), (15.0, tube_bot + 2.0), (15.0, tube_top - 10),
                                      (24.0, tube_top - 2), (31.5, tube_top - 1), (31.5, tube_top), (0, tube_top)], black))
    for k in range(12):  # ribs up the tube
        rib = _box(f"tube rib {k + 1}", 14.0, 16.6, -0.9, 0.9, tube_bot + 4.0, tube_top - 11, black, 0.4)
        rib.data.transform(Matrix.Rotation(2 * math.pi * (k + 0.5) / 12, 4, "Z"))
        parts.append(rib)
    for k in range(6):  # gussets under the flange
        g = _prism(f"leg gusset {k + 1}", [(14.5, tube_top - 18), (16.0, tube_top - 18), (30.0, tube_top - 1.5), (14.5, tube_top - 1.5)],
                   -1.2, 1.2, black, axis="Y")
        g.data.transform(Matrix.Rotation(2 * math.pi * k / 6, 4, "Z"))
        parts.append(g)
    parts.append(_turned("leg flange", [(0, tube_top), (32.0, tube_top), (32.0, H - 0.6), (31.4, H), (0, H)], black))
    parts += [_hex_screw(f"flange screw {k + 1}", tube_top, "zinc", at=(24 * math.cos(a), 24 * math.sin(a)), r=4.2, h=2.4,
                         socket=2.5, axis="Z", sign=-1.0, drive="cross")
              for k, a in enumerate(math.radians(30 + 60 * i) for i in range(0, 6, 2))]
    if clip:  # a collar on the tube with a hooked tab the toe kick's clip snaps over
        zc = min(tube_top - 14, tube_bot + (tube_top - tube_bot) * 0.55)
        parts.append(_turned("kick clip collar", [(16.4, zc - 5), (18.6, zc - 5), (18.6, zc + 5), (16.4, zc + 5), (16.4, zc - 5)], black))
        parts.append(_box("kick clip tab", -5.5, 5.5, -33.0, -17.5, zc - 3, zc + 3, black, 0.6))
        parts.append(_box("kick clip hook", -5.5, 5.5, -34.5, -31.0, zc - 3, zc + 9, black, 0.6))
    return parts


def _pin_parts():
    """A plain round 5 mm shelf pin: origin at its hole's middle on the panel face, +X out into
    the cabinet, Z up (the shelf rests on top of it)."""
    nickel = "pin nickel"
    return [_cylinder("pin shank", PIN_R_MM, -8.0, 0.0, "X", nickel, segments=24),
            _cylinder("pin collar", 3.6, 0.0, 1.0, "X", nickel, segments=32),
            _cylinder("pin", PIN_R_MM, 1.0, 9.4, "X", nickel, segments=24),
            _cylinder("pin end", 2.1, 9.4, 9.9, "X", nickel, segments=24)]


def _feet_model(scene, key, build, mirrored=False):
    name = f"HW model {key}" + (" mirrored" if mirrored else "")
    coll = bpy.data.collections.get(name)
    if coll is not None and len(coll.objects):
        return coll
    if coll is None:
        coll = bpy.data.collections.new(name)
        _models_root(scene).children.link(coll)
    objs = build()
    _finishes(objs)
    for o in objs:
        if mirrored:
            o.data.transform(Matrix.Scale(-1, 4, Vector((1, 0, 0))))
            o.data.flip_normals()
        coll.objects.link(o)
    coll["handoff_file"] = key
    return coll


def _placement(name, coll, parent, matrix):
    inst = bpy.data.objects.get(name)
    if inst is None:
        inst = bpy.data.objects.new(name, None)
        for c in (parent.users_collection if parent else [bpy.context.scene.collection]):
            c.objects.link(inst)
    inst.instance_type = "COLLECTION"
    inst.instance_collection = coll
    inst.empty_display_size = 0.01
    inst["handoff_detail"] = True
    inst.parent = parent
    inst.matrix_parent_inverse = Matrix.Identity(4)
    inst.matrix_world = matrix
    return inst


def _in_frame(objs, frame_inv):
    """All points of `objs`' meshes in a frame, as an (n, 3) array of mm."""
    import numpy as np
    out = []
    for o in objs:
        n = len(o.data.vertices)
        if not n:
            continue
        co = np.empty(n * 3)
        o.data.vertices.foreach_get("co", co)
        m = np.array(frame_inv @ o.matrix_world)
        co = co.reshape(-1, 3) @ m[:3, :3].T + m[:3, 3]
        out.append(co * 1000.0)
    return np.concatenate(out) if out else np.zeros((0, 3))


def place_feet_and_pins(scene, feet=True, pins=True):
    """Casters and legs to fit each cabinet's plinth, round pins in the holes under its loose
    shelves. Run again, it rebuilds them."""
    import numpy as np
    report = {"casters": 0, "legs": 0, "pins": 0}
    meshes = [o for o in scene.objects if o.type == "MESH" and not o.get("handoff_detail")]
    for o in [o for o in scene.objects if o.get("handoff_foot") or o.get("handoff_pin")]:
        bpy.data.objects.remove(o, do_unlink=True)
    for o in meshes:  # back to the stand-ins
        if o.get("handoff_foot_of") is not None:
            o.hide_render = o.hide_viewport = False
    if feet:
        for o in meshes:
            m = FOOT_RE.search(o.name)
            if not m or re.search(r"[ _]Wing[ _]Leg[ _]\d+$", o.name):
                continue
            cab = o.parent
            F = cab.matrix_world.copy() if cab else Matrix.Identity(4)
            p = _in_frame([o], F.inverted())
            lo, hi = p.min(0), p.max(0)
            height = float(hi[2] - lo[2])
            if height < 20:
                continue
            mid = (lo + hi) / 2
            boards = [c for c in (cab.children_recursive if cab else []) if c.type == "MESH" and c is not o
                      and not FOOT_RE.search(c.name)]
            body = _in_frame(boards, F.inverted()) if boards else p
            centre = (body.min(0) + body.max(0)) / 2
            hround = round(height)
            if m.group(1) == "Caster":
                inboard = 1 if centre[0] > mid[0] else -1  # the model trails toward -X
                coll = _feet_model(scene, f"caster {hround} mm", lambda h=hround: _caster_parts(h), mirrored=inboard > 0)
                report["casters"] += 1
            else:
                front = mid[1] < centre[1]  # Woodwork's cabinets face -Y
                coll = _feet_model(scene, f"leg {hround} mm" + (" clip" if front else ""),
                                   lambda h=hround, c=front: _leg_parts(h, c))
                report["legs"] += 1
            at = F @ Matrix.Translation(Vector((mid[0], mid[1], lo[2])) * 0.001)
            inst = _placement(f"{o.name} model", coll, cab, at)
            inst["handoff_foot"] = o.name
            o["handoff_foot_of"] = inst.name
            o.hide_render = o.hide_viewport = True
    if pins:
        cabs = {}
        for o in meshes:
            if not SHELF_RE.search(o.name) or o.name.endswith("return") or o.parent is None:
                continue
            cabs.setdefault(o.parent, []).append(o)
        for cab, shelves in cabs.items():
            F = cab.matrix_world.copy()
            Fi = F.inverted()
            others = [c for c in cab.children_recursive if c.type == "MESH" and c not in shelves
                      and not c.get("handoff_detail") and not FOOT_RE.search(c.name)]
            pts = _in_frame(others, Fi)
            coll = None
            for sh in shelves:
                p = _in_frame([sh], Fi)
                lo, hi = p.min(0), p.max(0)
                for k, (x, into) in enumerate(((lo[0], 1), (hi[0], -1))):
                    for j, y in enumerate((lo[1] + PIN_SETBACK_MM, hi[1] - PIN_SETBACK_MM)):
                        z = lo[2] - PIN_R_MM
                        near = pts[(np.abs(pts[:, 0] - x) < 0.6) & (np.abs(pts[:, 1] - y) < 4) & (np.abs(pts[:, 2] - z) < 4)]
                        if len(near):
                            d = np.hypot(near[:, 1] - y, near[:, 2] - z)
                            near = near[(d > 1.6) & (d < 3.4)]
                        if len(near) < 6:
                            continue  # no hole here (a fixed shelf, clips on strips)
                        yc, zc = float(near[:, 1].mean()), float(near[:, 2].mean())
                        coll = coll or _feet_model(scene, "shelf pin", _pin_parts)
                        m = Matrix.Translation(Vector((x, yc, zc)) * 0.001)
                        if into < 0:
                            m = m @ Matrix.Rotation(math.pi, 4, "Z")
                        inst = _placement(f"{sh.name} pin {k * 2 + j + 1}", coll, cab, F @ m)
                        inst["handoff_pin"] = sh.name
                        report["pins"] += 1
    return report


def apply_all(path, scene=None):
    """Wood photos (when looks.json has looks), the picked hardware and pulls, glass, and the
    opening fronts. `path`: looks.json, or None to go without one."""
    scene = scene or bpy.context.scene
    settings, base = _settings(path) if path else ({}, "")
    if path and not scene.handoff_looks_path:
        scene.handoff_looks_path = path
    report = {}
    scene, report["source"] = job_scene(scene)
    if not len(scene.handoff_mats) and not settings.get("looks"):
        find_materials(scene)  # first Apply on a new import: the woods its names point to
    remember_materials(scene)
    if any(r.use != "keep" for r in scene.handoff_mats):
        report["materials"] = apply_material_picker(scene)  # the sidebar's choices, looks.json's among them
    elif settings.get("looks"):
        report["looks"] = apply_looks(path, list(scene.objects))
    report["glass"] = apply_glass(settings, scene)
    report["fronts"] = rig_fronts(settings, scene)
    report["hardware"] = apply_picker(scene)
    report["feet"] = place_feet_and_pins(scene)
    section_refresh(scene)
    return report


def _path(context, needed=True):
    path = bpy.path.abspath(context.scene.handoff_looks_path or "")
    if os.path.isfile(path):
        return path
    if needed:
        raise FileNotFoundError(f"No looks.json at {path}" if path else "Pick your looks.json first")
    return None


def _untouched(names):
    """Material names as SolidCraft wrote them, once each ("Wood___Cream_Birch_Uniform_Preview")."""
    seen = []
    for n in names:
        n = re.sub(r"(_Blender)?(_\d+)?(\.\d{3})?$", "", n)
        if n not in seen:
            seen.append(n)
    return seen


class _Step(bpy.types.Operator):
    bl_options = {"REGISTER", "UNDO"}
    needs_looks = False

    def run(self, context, path):
        raise NotImplementedError

    def execute(self, context):
        try:
            message = self.run(context, _path(context, self.needs_looks))
        except Exception as e:  # a bad JSON, a missing file: say which
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, message)
        return {"FINISHED"}


class HANDOFF_OT_apply_looks(_Step):
    bl_idname = "handoff.apply_looks"
    bl_label = "Wood photos"
    bl_description = "Rebuild the imported SolidCraft materials from the photos listed in looks.json"
    needs_looks = True

    def run(self, context, path):
        rep = apply_looks(path, list(context.scene.objects))
        msg = f"{len(rep['applied'])} materials from your photos"
        edges = sum(a.get("edges_fixed", 0) for a in rep["applied"])
        if edges:
            msg += f" ({edges} board edges given room for the photo)"
        if rep["matched"]:
            msg += f"; grain runs on across {len(rep['matched'])} sets of fronts"
        names = _untouched(rep["untouched"])
        if names:
            msg += "; no look named for: " + ", ".join(names[:6]) + (" ..." if len(names) > 6 else "")
        return msg


def _hardware_message(rep):
    hw = rep["hardware"]
    msg = f"{sum(hw['swapped'].values())} fittings swapped"
    p = rep.get("pulls")
    if p:
        msg += f", {p['pulls']} pulls and {p['knobs']} knobs"
        if p["fronts_without_holes"] and p["pulls"] + p["knobs"] == 0:
            msg += f" ({p['fronts_without_holes']} fronts have no handle holes)"
    return msg


class HANDOFF_OT_hardware(_Step):
    bl_idname = "handoff.hardware"
    bl_label = "Put the hardware on"
    bl_description = "Swap Woodwork's hardware stand-ins for the models picked above, and put pulls and knobs on"

    def run(self, context, path):
        return _hardware_message(apply_picker(context.scene))


class HANDOFF_OT_glass(_Step):
    bl_idname = "handoff.glass"
    bl_label = "Glass"
    bl_description = "Real glass on every glass pane"

    def run(self, context, path):
        settings, _ = _settings(path) if path else ({}, "")
        rep = apply_glass(settings, context.scene)
        return f"{sum(rep['glass'].values())} glass panes"


class HANDOFF_OT_fronts(_Step):
    bl_idname = "handoff.fronts"
    bl_label = "Doors and drawers open"
    bl_description = "Rig every door and drawer to the one Handoff fronts > open control, keyed closed-open-closed"

    def run(self, context, path):
        settings, _ = _settings(path) if path else ({}, "")
        rep = rig_fronts(settings, context.scene)
        return f"{len(rep['doors'])} doors and {len(rep['drawers'])} drawers rigged to {CONTROL}"


class HANDOFF_OT_all(_Step):
    bl_idname = "handoff.all"
    bl_label = "All of it"
    bl_description = "Wood photos (with a looks.json), glass, opening fronts, and the picked hardware and pulls"

    def run(self, context, path):
        rep = apply_all(path, context.scene)
        return "Done: " + ", ".join(rep) + "; " + _hardware_message(rep["hardware"])


class HANDOFF_OT_open_model(bpy.types.Operator):
    bl_idname = "handoff.open_model"
    bl_label = "Look at a hardware file"
    bl_description = "Bring a maker's model (.dae too, which Blender 5 can't open) into the scene as it is, to read its part names and frame"
    bl_options = {"REGISTER", "UNDO"}
    filepath: bpy.props.StringProperty(subtype="FILE_PATH")
    filter_glob: bpy.props.StringProperty(default="*.dae;*.glb;*.gltf;*.fbx;*.obj;*.stl;*.usd;*.usdz;*.blend", options={"HIDDEN"})

    def invoke(self, context, event):
        context.window_manager.fileselect_add(self)
        return {"RUNNING_MODAL"}

    def execute(self, context):
        try:
            objs = _import_file(self.filepath, {})
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        for o in objs:
            if not o.users_collection:
                context.scene.collection.objects.link(o)
        draft = context.scene.handoff_draft
        if not draft.file:
            draft.file = self.filepath
        self.report({"INFO"}, "Parts: " + ", ".join(o.name for o in objs))
        return {"FINISHED"}


class HANDOFF_OT_try_draft(bpy.types.Operator):
    bl_idname = "handoff.try_draft"
    bl_label = "Try it"
    bl_description = "Put this model on every matching stand-in in the scene, to check how it lines up"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        draft = context.scene.handoff_draft
        try:
            if not draft.file:
                raise ValueError("Pick the model's file first")
            kind, mapping = draft_map(draft)
            overrides = {kind: mapping}
            if kind == "runner":
                # the other members keep what the runner dropdown says
                current, _, _, _ = picked_table(context.scene)
                overrides = {kind: {**{k: e for k, e in current.items() if kind_of(k) == "runner"}, **mapping}}
            rep = apply_picker(context.scene, overrides, kinds=[kind])
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, _hardware_message(rep))
        return {"FINISHED"}


class HANDOFF_OT_save_draft(bpy.types.Operator):
    bl_idname = "handoff.save_draft"
    bl_label = "Save as a choice"
    bl_description = "Keep this model as a choice in the dropdown, for every later job"

    def execute(self, context):
        draft = context.scene.handoff_draft
        if not draft.file or not draft.name.strip():
            self.report({"ERROR"}, "Give the choice a name and a file")
            return {"CANCELLED"}
        kind, mapping = draft_map(draft)
        lib = load_library()
        choice = lib["choices"][kind].setdefault(draft.name.strip(), {"map": {}})
        choice["map"].update({k: _rel_entry(e, os.path.dirname(library_path())) for k, e in mapping.items()})  # a runner's members are saved one by one under one name
        save_library(lib)
        setattr(context.scene.handoff_pick, kind, "lib:" + draft.name.strip())
        self.report({"INFO"}, f"Saved \"{draft.name.strip()}\" as a {KIND_LABEL[kind].lower()} choice in {library_path()}")
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------
# Your own part as hardware: put it where one belongs, select it, and it is saved to your
# hardware folder as that choice and used everywhere. Where you put it is the alignment.
# --------------------------------------------------------------------------------------------

OWN_KINDS = [("hinge", "Hinge", ""), ("plate", "Hinge plate", ""), ("under", "Undermount runner", ""),
             ("runner cabinet", "Side runner: cabinet member", ""), ("runner middle", "Side runner: middle member", ""),
             ("runner drawer", "Side runner: drawer member", ""), ("pull", "Pull", ""), ("knob", "Knob", "")]
SET_ASIDE = "Handoff set aside"
OWN_REACH = 0.15  # metres: how far from a spot the part may sit and still count as on it


def own_parts(objects):
    """The selected objects and everything under them that can be drawn, hardware of ours left out."""
    found = []
    for o in objects:
        for c in [o, *o.children_recursive]:
            if c not in found and stand_in(c) is None and not c.get("handoff_detail") and (
                    c.type in ("MESH", "CURVE", "SURFACE", "META", "FONT")
                    or c.type == "EMPTY" and c.instance_type == "COLLECTION" and c.instance_collection):
                found.append(c)
    return found


def _points(o):
    if o.type == "EMPTY":
        off = o.instance_collection.instance_offset
        return [o.matrix_world @ (c.matrix_world @ Vector(v) - off)
                for c in o.instance_collection.all_objects if c.type == "MESH" for v in c.bound_box]
    return [o.matrix_world @ Vector(v) for v in o.bound_box]


def _spot_kind(obj):
    """Which OWN_KINDS a placement is, else None."""
    if obj.get("handoff_pull"):
        return "knob" if " knob " in obj.name else "pull"
    key = stand_in(obj)
    if key is None or obj.get("handoff_detail") and not obj.get("handoff_job_kind"):
        return None
    kind = kind_of(key)
    if kind == "runner":
        return next((f"runner {m}" for m in ("cabinet", "middle", "drawer") if _kind(obj, f"slide_{m}")), None)
    return kind if kind in ("hinge", "plate", "under") else None


def nearest_spot(scene, parts, kind=None):
    """(placement, distance) closest to the parts' middle, of `kind` or of any."""
    pts = [p for o in parts for p in _points(o)]
    if not pts:
        return None, 0.0
    centre = Vector([(min(p[i] for p in pts) + max(p[i] for p in pts)) / 2 for i in range(3)])
    best, far = None, 1e9
    for o in scene.objects:
        got = _spot_kind(o)
        if got is None or (kind and got != kind):
            continue
        world = _world_of(o)
        theirs = [p for p in map(bpy.data.objects.get, json.loads(o.get("handoff_job_parts", "[]"))) if p]
        if theirs and got == "under":  # the job's runner says how far it runs
            lo, hi = _wbox(theirs)
            near = Vector([min(max(centre[i], lo[i]), hi[i]) for i in range(3)])
        elif got.startswith(("under", "runner")):  # long: measure to the box, not to its origin
            lo, hi = _local_box(o)
            at = world.inverted_safe() @ centre
            near = world @ Vector([min(max(at[i], lo[i]), hi[i]) for i in range(3)])
        else:
            near = world.translation
        d = (near - centre).length
        if d < far:
            best, far = o, d
    return best, far


def _write_part(parts, frame, path):
    """The parts, moved into `frame`, in a .blend of their own (a collection called "part")."""
    # a name of its own: a second part loaded into one file would otherwise be renamed
    coll = bpy.data.collections.new(os.path.splitext(os.path.basename(path))[0][-60:])
    copies = []
    try:
        inverse = frame.inverted_safe()
        for o in parts:
            world = o.matrix_world.copy()
            c = o.copy()
            c.parent = None
            c.constraints.clear()
            c.animation_data_clear()
            c.hide_render = c.hide_viewport = False
            coll.objects.link(c)
            c.matrix_world = inverse @ world
            copies.append(c)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        bpy.data.libraries.write(path, {coll}, path_remap="ABSOLUTE", fake_user=True)
        written = coll.name
    finally:
        for c in copies:
            bpy.data.objects.remove(c, do_unlink=True)
        bpy.data.collections.remove(coll)
    return written


def save_own_part(scene, objects, kind, name, stays=False):
    """Makes `objects` the `kind` choice called `name` and puts it everywhere. Returns a message."""
    name = name.strip()
    parts = own_parts(objects)
    if not name:
        raise ValueError("Give it a name")
    if not parts:
        raise ValueError("Select your part first (not the hardware Handoff put on)")
    bpy.context.view_layer.update()
    spot, far = nearest_spot(scene, parts, kind)
    label = dict((k, n) for k, n, _ in OWN_KINDS)[kind].lower()
    if spot is None:
        raise ValueError(f"No {label} on this job yet: press Put the hardware on first")
    if far > OWN_REACH:
        raise ValueError(f"Move your part onto a {label} first: the nearest one is {far * 1000:.0f} mm away")
    main = kind.split()[0]
    patterns = next(p for k, _, p in KINDS if k == main)
    world = _world_of(spot)
    at, turn, size = world.decompose()
    if spot.get("handoff_pull"):
        size = Vector((1, 1, 1))  # the stretch to this front's screw spacing is not part of the model
    frame = Matrix.LocRotScale(at, turn, size)

    folder = os.path.dirname(library_path())
    slug = re.sub(r"[^A-Za-z0-9]+", "-", f"{kind} {name}").strip("-").lower()
    stamp = int(time.time() * 1000)
    path = os.path.join(folder, "parts", f"{slug}-{stamp}.blend")
    inside = _write_part(parts, frame, path)
    entry = {"file": path, "collection": inside, "fit": "origin", "colors": "file"}
    if main in ("hinge", "under", "runner") and spot.parent is not None:
        # which side of its drawer or door it was drawn on, so the other side gets the mirror image
        entry["hand"] = "+x"
        entry["hand"] = "-x" if _hand(spot, entry) else "+x"
    if spot.get("handoff_pull"):
        entry["cc_mm"] = float(spot.get("handoff_cc", PULL_CC))

    lib = load_library()
    choice = lib["choices"][main].get(name)
    if choice is None:  # whatever this choice does not replace stays as it looks now
        table, base, pull, knob = picked_table(scene)
        now = {main: pull if main == "pull" else knob} if main in ("pull", "knob") else \
            {k: e for k, e in table.items() if k != "legrabox" and kind_of(k) == main}
        choice = {"map": {k: _rel_entry(e, folder) for k, e in now.items() if e}}
    own = choice.setdefault("own", [])
    key = stand_in(spot)
    if main in ("pull", "knob"):
        targets = [main]
    elif main == "plate":
        targets = patterns
    elif main == "hinge":
        targets = patterns
    else:  # a runner or undermount: this length, and every length that has no model of its own yet
        pattern = f"HW slide {kind.split()[1]} *" if main == "runner" else patterns[0]
        targets = [key] + ([] if pattern in own else [pattern])
    for target in targets:
        old = _abs_entry(choice["map"][target], folder) if target in own else None
        if stays and main in ("hinge", "under"):
            if old is None:  # nothing of yours rides with the front yet: an empty model does
                empty = os.path.join(folder, "parts", f"nothing-{stamp}.blend")
                old = {**entry, "file": empty, "collection": _write_part([], Matrix.Identity(4), empty)}
            new = {**old, "stay": {"file": path, "collection": inside}}
        else:
            new = dict(entry)
            if old and old.get("stay"):
                new["stay"] = old["stay"]
        choice["map"][target] = _rel_entry(new, folder)
        if target not in own:
            own.append(target)
    lib["choices"][main][name] = choice
    save_library(lib)

    aside = bpy.data.collections.get(SET_ASIDE)
    if aside is None:
        aside = bpy.data.collections.new(SET_ASIDE)
        scene.collection.children.link(aside)
    for o in {c for o in objects for c in [o, *o.children_recursive]}:
        if stand_in(o) is not None or o.get("handoff_detail"):
            continue
        for c in list(o.users_collection):
            c.objects.unlink(o)
        aside.objects.link(o)
        o.hide_render = o.hide_viewport = True
    setattr(scene.handoff_pick, main, "lib:" + name)
    if spot.get("handoff_job_kind"):
        scene.handoff_replace = set(scene.handoff_replace) | {spot["handoff_job_kind"]}
    apply_picker(scene, kinds={main})
    return f'"{name}" is your {label} now, saved in {folder}'


_OWN_GUESS = []


class HANDOFF_OT_own_part(bpy.types.Operator):
    bl_idname = "handoff.own_part"
    bl_label = "Add my part to the library"
    bl_description = ("Put your part where one belongs, select it and press this: it is saved to your "
                      "hardware folder and used everywhere")
    bl_options = {"REGISTER", "UNDO"}
    kind: bpy.props.EnumProperty(name="It is a", items=OWN_KINDS)
    name: bpy.props.StringProperty(name="Name")
    rides: bpy.props.EnumProperty(name="When it opens", items=[
        ("moves", "Rides with the door or drawer", ""), ("stays", "Stays on the cabinet", "")])

    def invoke(self, context, event):
        parts = own_parts(context.selected_objects)
        if not parts:
            self.report({"ERROR"}, "Select your part first")
            return {"CANCELLED"}
        context.view_layer.update()
        spot, _ = nearest_spot(context.scene, parts)
        if spot is not None:
            self.kind = _spot_kind(spot)
        self.rides = "stays" if self.kind == "under" else "moves"
        top = context.active_object if context.active_object in context.selected_objects else parts[0]
        self.name = _base_name(top.name)
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        col = self.layout.column()
        col.prop(self, "kind")
        col.prop(self, "name")
        if self.kind in ("hinge", "under"):
            col.prop(self, "rides")

    def execute(self, context):
        try:
            message = save_own_part(context.scene, list(context.selected_objects), self.kind, self.name,
                                    self.rides == "stays")
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, message)
        return {"FINISHED"}


class HANDOFF_OT_delete_choice(bpy.types.Operator):
    bl_idname = "handoff.delete_choice"
    bl_label = "Delete choice"
    bl_description = "Remove the picked saved choice from the dropdown (its model files stay where they are)"
    kind: bpy.props.StringProperty()

    def invoke(self, context, event):
        return context.window_manager.invoke_confirm(self, event)

    def execute(self, context):
        value = getattr(context.scene.handoff_pick, self.kind)
        if not value.startswith("lib:"):
            self.report({"ERROR"}, "Only your own saved choices can be deleted")
            return {"CANCELLED"}
        lib = load_library()
        lib["choices"][self.kind].pop(value[4:], None)
        save_library(lib)
        self.report({"INFO"}, f"Deleted {value[4:]}")
        return {"FINISHED"}


class HANDOFF_OT_keep_looks(bpy.types.Operator):
    bl_idname = "handoff.keep_looks"
    bl_label = "Keep looks.json's hardware as choices"
    bl_description = "Save the hardware lined up in this looks.json as dropdown choices, for jobs without it"

    def execute(self, context):
        settings, base = _looks_settings(context.scene)
        hw = settings.get("hardware", {})
        if not hw:
            self.report({"ERROR"}, "This looks.json has no hardware")
            return {"CANCELLED"}
        name = os.path.basename(base.rstrip("\\/")) or "looks.json"
        lib = load_library()
        kept = set()
        for key, entry in hw.items():
            kind = kind_of(key)
            if kind is None:
                continue
            lib["choices"][kind].setdefault(f"From {name}", {"map": {}})["map"][key] = \
                _rel_entry(_abs_entry(entry, base), os.path.dirname(library_path()))
            kept.add(KIND_LABEL[kind].lower())
        save_library(lib)
        self.report({"INFO"}, f"Saved as \"From {name}\": " + ", ".join(sorted(kept)))
        return {"FINISHED"}


class HANDOFF_OT_make_default(bpy.types.Operator):
    bl_idname = "handoff.make_default"
    bl_label = "Make these my defaults"
    bl_description = "Every new scene starts on the hardware picked now (saved in your hardware folder)"

    def execute(self, context):
        lib = load_library()
        pick = context.scene.handoff_pick
        lib["defaults"] = {kind: getattr(pick, kind) for kind, _, _ in KINDS if getattr(pick, kind) != "looks"}
        lib["defaults"]["pulls_where"] = pick.pulls_where
        save_library(lib)
        self.report({"INFO"}, f"Defaults saved in {library_path()}")
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------
# A hinge added by hand: select a panel (a blind door exported without hinges, say), say which
# side it hangs on, and it opens like any other door. Nothing is guessed about the side.
# --------------------------------------------------------------------------------------------

MANUAL_HINGE = "handoff_manual_hinge"


def _face_normal(obj):
    """The level direction through the panel's biggest face, or None for a panel lying flat."""
    areas = {}
    turn = obj.matrix_world.to_3x3().inverted_safe().transposed()
    for p in obj.data.polygons:
        n = (turn @ p.normal).normalized()
        if n.x < -1e-4 or (abs(n.x) <= 1e-4 and n.y < 0):
            n = -n
        key = (round(n.x, 3), round(n.y, 3), round(n.z, 3))
        areas[key] = areas.get(key, 0.0) + p.area
    n = Vector(max(areas, key=areas.get))
    if abs(n.z) > 0.2:
        return None
    n.z = 0
    return n.normalized()


def _world_points(obj):
    return [obj.matrix_world @ v.co for v in obj.data.vertices]


def _front_of(scene, door, n, along, box):
    """Which way out of `door` is: away from the side that has the cabinet on it."""
    (a0, a1), (z0, z1), (d0, d1) = box
    mid = (d0 + d1) / 2
    score = 0.0
    for o in scene.objects:
        if o.type != "MESH" or o == door or not o.visible_get() or not o.data.vertices:
            continue
        pts = [o.matrix_world @ Vector(c) for c in o.bound_box]
        a = [p.dot(along) for p in pts]
        d = [p.dot(n) for p in pts]
        z = [p.z for p in pts]
        wide = _overlap(min(a), max(a), a0, a1)
        high = _overlap(min(z), max(z), z0, z1)
        if wide <= 0 or high <= 0:
            continue
        behind = _overlap(min(d), max(d), mid - 0.65, d0 - 0.002)
        ahead = _overlap(min(d), max(d), d1 + 0.002, mid + 0.65)
        score += (max(ahead, 0) - max(behind, 0)) * wide * high
    return n if score < 0 else -n


class _Unkeyed:
    """The open control with its keys set aside, so values can be tried one after another."""

    def __enter__(self):
        self.ctrl = bpy.data.objects[CONTROL]
        anim = self.ctrl.animation_data
        self.action = anim.action if anim else None
        self.slot = getattr(anim, "action_slot", None) if self.action else None
        if self.action:
            anim.action = None
        self.at(0.0)
        return self

    def at(self, value):
        self.ctrl["open"] = value
        self.ctrl.update_tag()
        bpy.context.view_layer.update()

    def __exit__(self, *_):
        self.at(0.0)
        if self.action:
            anim = self.ctrl.animation_data
            anim.action = self.action
            if self.slot is not None:
                anim.action_slot = self.slot


def _solid(o, pull=0.0):
    """o's mesh in the world as a tree to test for overlaps, drawn in by `pull` metres all round
    so that things which only touch don't count; with its bounds."""
    lo = [min(c[i] for c in o.bound_box) for i in range(3)]
    hi = [max(c[i] for c in o.bound_box) for i in range(3)]
    mid = [(a + b) / 2 for a, b in zip(lo, hi)]
    scale = o.matrix_world.to_scale()
    k = [max(0.0, 1 - 2 * pull / ((b - a) * abs(s))) if (b - a) * abs(s) > 2 * pull else 0.5
         for a, b, s in zip(lo, hi, scale)]
    verts = [o.matrix_world @ Vector([m + (c - m) * f for c, m, f in zip(v.co, mid, k)]) for v in o.data.vertices]
    if not verts or not o.data.polygons:
        return None
    bounds = [(min(p[i] for p in verts), max(p[i] for p in verts)) for i in range(3)]
    return BVHTree.FromPolygons(verts, [p.vertices[:] for p in o.data.polygons]), bounds


def check_collisions(scene, groups=None):
    """Runs every opening front through its travel, one against everything else standing shut, and
    returns {front's name: [what it runs into]}. Overlaps already there when shut don't count.
    Hardware is left out: this looks for doors, drawers and boxes hitting the job itself."""
    if bpy.data.objects.get(CONTROL) is None:
        return {}
    every = [o for o in scene.objects if o.type == "EMPTY" and o.get("handoff_rigged") and o.children
             and not o.get("handoff_rig") and stand_in(o) is None]

    table = SOURCES.get(source_of(scene), {})

    def body(o):
        if re.search(r"BORE|DADO|NOTCH", _part_name(o)) \
                or any(_src_match(table, k, o) for k in ("hinge_cup", "hinge_stay", "runner_stay")):
            return False  # hardware and drill marks the job draws itself
        return o.type == "MESH" and o.visible_get() and stand_in(o) is None and not o.name.startswith("HW_") \
            and not (o.parent is not None and stand_in(o.parent) is not None) \
            and (not o.get("handoff_rig") or o.get("handoff_body")) and not o.get("handoff_part")

    moving = {}
    for g in every:
        root = bpy.data.objects.get(g.get("handoff_motion", ""))
        moving[g] = [o for o in (root or g).children_recursive if body(o)
                     and not (o.parent is not None and o.parent.get("handoff_stays"))]
    frame = scene.frame_current
    hits = {}
    with _Unkeyed() as ctrl:
        still = {}
        for o in scene.objects:
            if body(o):
                t = _solid(o)
                if t:
                    still[o] = t
        picked = [g for g in every if groups is None or g in groups]
        # what waits for a door moves with that door already open, not shut
        ctrl.at(DOORS_FIRST)
        opened = {}
        for g in every:
            if g.parent and g.parent.parent and g.parent.parent.get("handoff_when") == "first":
                for o in moving[g]:
                    t = _solid(o)
                    if t:
                        opened[o] = t
        seen = {}
        for step in range(21):
            ctrl.at(step / 20)
            for g in picked:
                mine = set(moving[g])
                around = {**still, **opened} if g.get("handoff_when") == "last" else still
                for o in moving[g]:
                    t = _solid(o, 0.002)
                    if t is None:
                        continue
                    for other, (tree, bounds) in around.items():
                        if other in mine or any(a1 < b0 or b1 < a0 for (a0, a1), (b0, b1) in zip(t[1], bounds)):
                            continue
                        key = (g.name, o.name, other.name)
                        if step and key in seen:
                            continue
                        if t[0].overlap(tree):
                            if step and step / 20 <= DOORS_FIRST and g.get("handoff_when") == "last":
                                continue  # it hasn't set off yet
                            if step == 0:
                                seen[key] = "shut"  # there before anything moved
                            else:
                                seen[key] = "hit"
                                hits.setdefault(g.name, set()).add(_base_name(other.name))
    scene.frame_set(frame)
    return {name: sorted(found) for name, found in hits.items()}


def _hit_text(found):
    if not found:
        return ". Runs clear"
    return f". Hits: {', '.join(found[:5])}" + (f" and {len(found) - 5} more" if len(found) > 5 else "")


def _pocket(scene, g, out, inboard, edge):
    """Makes a door hinged by hand a pocket door: once swung square to the front it slides back
    into the cabinet, its hinges and plates riding with it (on the real thing, a carrier on
    slides screwed to the pocket wall). The wall itself and its front piece are the cabinet's."""
    ctrl = bpy.data.objects[CONTROL]
    fixed = g.parent.parent
    up = Vector((0, 0, 1))
    names = [k.name for k in g.children if k.name.startswith("HW_")] + list(g.get("handoff_hinge_extra", []))
    parts = {fixed} | {o for o in scene.objects
                       if o.get("handoff_front") == g.name or any(o.name == k or o.name.startswith(k + " ") for k in names)}
    with _Unkeyed() as tried:
        return _fit_pocket(scene, g, out, inboard, edge, ctrl, tried, fixed, parts, up)


KV_SIZES_IN = (12, 13, 14, 15, 16, 18, 20, 22, 24, 26, 28, 30)  # the 8091's lengths


def _slide_length(door_wide, depth):
    """Which length (inches): the smallest that hides the door (a slide conceals its size less 4 in)
    among those the cabinet takes (its size plus 3/8 in of depth), else the longest it takes."""
    fits = [s for s in KV_SIZES_IN if (s + 0.375) * 0.0254 <= depth + 0.001] or [KV_SIZES_IN[0]]
    return next((s for s in fits if (s - 4) * 0.0254 >= door_wide), fits[-1])


def _pocket_hardware(scene, g, out, inboard, kit):
    """The slides, their wall channels and the shaft, as stand-ins the picker puts models on."""
    carrier, wall, front, inch, z0, z1 = (kit[k] for k in ("carrier", "wall", "front", "inch", "z0", "z1"))
    coll = bpy.data.collections["Handoff groups"]
    high = z1 - z0
    mm = round((inch + 0.125) * 25.4)
    # centred on the hinge pair it carries (cups 70 and 294 mm in from the door's top and bottom)
    at_z = 0.182 if high >= 0.64 else 0.12
    spots = [("slide", mm, z0 + at_z, 0.0), ("slide", mm, z1 - at_z, 0.0)]
    if high > 0.5:
        spots.append(("shaft", round((high - 0.266) * 1000), (z0 + z1) / 2, 0.0))
    used = [o.name for o in scene.objects]
    base = 900
    while any(re.match(rf"HW_pocket_\w+?_\d+_mm_{base}\d$", x) for x in used):
        base += 1
    names = []
    for i, (what, size, z, _) in enumerate(spots):
        at = inboard * wall + out * (front - 0.0048) + Vector((0, 0, z))
        mk = _marker(scene, f"HW_pocket_{what}_{size}_mm_{base}{i}", coll, at, out, own=False)
        if (mk.matrix_world.to_3x3() @ Vector((1, 0, 0))).dot(inboard) < 0:  # the wall is its +X
            mk.matrix_world = mk.matrix_world @ Matrix.Scale(-1.0, 4, Vector((1, 0, 0)))
        _reparent(mk, carrier)
        names.append(mk.name)
    g["handoff_hinge_extra"] = list(g.get("handoff_hinge_extra", [])) + names
    bpy.context.view_layer.update()


def _fit_pocket(scene, g, out, inboard, edge, ctrl, tried, fixed, parts, up):
    def held(o):
        o = o.parent
        while o is not None:
            if o in parts:
                return True
            o = o.parent
        return False

    base, carrier = _hinge_pair(scene, _base_name(g.name) + " carrier", fixed.parent,
                                _frame(edge, -out, up))
    for o in [o for o in parts if not held(o)]:
        _reparent(o, carrier)
    bpy.context.view_layer.update()

    # how far in: swung square, the door must sit just inside the side it hangs on
    panel = [c for c in g.children if c.type == "MESH"]
    door = max(panel, key=lambda o: sorted(o.dimensions)[1] * sorted(o.dimensions)[2])
    shut = _world_points(door)
    front = max(p.dot(out) for p in shut)
    lo_z, hi_z = min(p.z for p in shut), max(p.z for p in shut)
    wide = max(p.dot(inboard) for p in shut) - min(p.dot(inboard) for p in shut)
    hinge_at = edge.dot(inboard)
    carried = set(base.children_recursive)

    def boards():
        for o in scene.objects:
            if o.type == "MESH" and o not in carried and o.visible_get() and o.data.vertices:
                pts = [o.matrix_world @ Vector(c) for o_ in (o,) for c in o_.bound_box]
                a = [p.dot(inboard) for p in pts]
                d = [p.dot(out) for p in pts]
                z = [p.z for p in pts]
                yield o, (min(a), max(a)), (min(z), max(z)), (min(d), max(d))

    # the side: an upright board running back from the door, at its hinge edge
    side = [(a[1], d[0]) for o, a, z, d in boards()
            if a[1] - a[0] < 0.05 and d[1] - d[0] > 0.2 and _overlap(*z, lo_z, hi_z) > (hi_z - lo_z) * 0.5
            and -0.03 < a[0] - hinge_at < 0.05 and d[0] < front - 0.2]  # an end panel may run proud of the door
    inner = max(a for a, _ in side) if side else hinge_at + 0.019
    tried.at(POCKET_SWUNG)
    swung = _world_points(door)
    shift = max(0.0, inner + 0.003 - min(p.dot(inboard) for p in swung))
    reach = max(p.dot(out) for p in swung)
    # how far back there is room: the cabinet's back (or the wall), else as far as the side runs
    backs = [d[1] for o, a, z, d in boards()
             if a[1] - a[0] > 0.2 and d[1] - d[0] < 0.2 and front - 0.9 < d[1] < front - 0.2
             and _overlap(*a, hinge_at - 0.03, hinge_at + wide) > 0.01 and _overlap(*z, lo_z, hi_z) > (hi_z - lo_z) * 0.5]
    rear = min(p.dot(out) for p in swung)
    if backs:
        stop = max(backs) + 0.005
    elif side:
        stop = min(d for _, d in side) + 0.02
    else:
        stop = rear - wide
    front_edge = min(front - 0.019, max((d[1] for o, a, z, d in boards()
                                         if a[1] - a[0] < 0.05 and d[1] - d[0] > 0.2 and _overlap(*z, lo_z, hi_z) > 0
                                         and -0.03 < a[0] - hinge_at < 0.05 and d[1] < front + 0.001), default=front - 0.021))
    inch = _slide_length(wide, front_edge - stop)
    travel = max(0.0, min(reach - (front - 0.02), rear - stop, (inch - 4) * 0.0254))  # it conceals its size less 4 in
    sticking = max(0.0, reach - travel - front)
    x = base.matrix_world.to_3x3() @ Vector((1, 0, 0))

    def drive(index, expr):
        carrier.driver_remove("location", index)
        d = carrier.driver_add("location", index).driver
        d.type = "SCRIPTED"
        v = d.variables.new()
        v.name = "open"
        v.type = "SINGLE_PROP"
        v.targets[0].id = ctrl
        v.targets[0].data_path = '["open"]'
        d.expression = expr

    across = shift * (1 if x.dot(inboard) > 0 else -1)
    start = POCKET_SWUNG - 0.2
    drive(0, f"{across:.6f} * min(1, max(0, (open - {start:.2f}) / 0.2))")
    drive(1, f"{travel:.6f} * max(0, open - {POCKET_SWUNG}) / {1 - POCKET_SWUNG:.2f}")
    base["handoff_carrier"] = True
    bpy.context.view_layer.update()
    # the pocket wall: an inch clear of the swung door (KV's pocket is the door plus 1 in), on the
    # job's own partition where one stands about there
    wall = max(p.dot(inboard) for p in swung) + shift + 0.0254
    near = [a[0] for o, a, z, d in boards() if a[1] - a[0] < 0.05 and d[1] - d[0] > 0.2
            and _overlap(*z, lo_z, hi_z) > (hi_z - lo_z) * 0.5 and abs(a[0] - wall) < 0.015]
    wall = min(near, key=lambda a: abs(a - wall)) if near else wall
    return {"slides_mm": round(travel * 1000), "sticks_out_mm": round(sticking * 1000),
            "slide_in": inch,
            "kit": {"carrier": carrier, "wall": wall, "front": front_edge, "inch": inch,
                    "z0": lo_z, "z1": hi_z, "partition": bool(near)}}


def add_hinge(scene, objects, side, pocket=False):
    """Hangs the biggest panel of `objects` on its `side` ("left" or "right", as seen from the
    front) with hinges and their plates; the other objects, and handles on its face, go with it."""
    meshes = [o for o in objects if o.type == "MESH" and o.data.vertices]
    if not meshes:
        raise ValueError("Select the door panel first")
    door = max(meshes, key=lambda o: sorted(o.dimensions)[1] * sorted(o.dimensions)[2])
    p = door
    while p is not None:
        if p.get("handoff_rigged") or p.get("handoff_rig") or p.get(MANUAL_HINGE):
            raise ValueError(f"{_base_name(door.name)} already opens")
        p = p.parent
    if SOURCES.get(source_of(scene)) and not any(o.get("handoff_source_group") for o in scene.objects):
        raise ValueError("Run Apply everything first, then add the hinge")
    n = _face_normal(door)
    if n is None:
        raise ValueError("That panel lies flat: only upright doors can be hinged by side")
    ctrl = bpy.data.objects.get(CONTROL)
    frame = scene.frame_current
    if ctrl is not None:
        scene.frame_set(scene.frame_start)  # everything shut while we measure
    bpy.context.view_layer.update()
    along = Vector((0, 0, 1)).cross(n).normalized()
    pts = _world_points(door)
    box = [(min(q.dot(v) for q in pts), max(q.dot(v) for q in pts)) for v in (along, Vector((0, 0, 1)), n)]
    (a0, a1), (z0, z1), (d0, d1) = box
    thick, wide, high = d1 - d0, a1 - a0, z1 - z0
    if thick > 0.06 or wide < 0.08 or high < 0.08:
        raise ValueError(f"{_base_name(door.name)} isn't a door-sized panel")
    out = _front_of(scene, door, n, along, box)
    right = (-out).cross(Vector((0, 0, 1))).normalized()
    toward = right if side == "right" else -right  # toward the hinge edge
    centre = along * ((a0 + a1) / 2) + Vector((0, 0, (z0 + z1) / 2)) + n * ((d0 + d1) / 2)
    face = centre + out * (thick / 2)
    riders = [o for o in meshes if o != door]
    for o in scene.objects:
        if o == door or o in riders or o.type != "MESH" or not o.visible_get() or max(o.dimensions) > 0.6:
            continue
        if o.parent is not None and (o.parent == door or o.parent.get("handoff_rig") or o.parent.get("handoff_source_group")):
            continue
        q = sum((o.matrix_world @ Vector(c) for c in o.bound_box), Vector()) / 8
        rel = q - face
        if abs(rel.dot(right)) < wide / 2 and abs(rel.z) < high / 2 and -0.001 < rel.dot(out) < 0.08:
            riders.append(o)  # a handle on its face
    members = [door] + [o for o in riders if o.parent not in [door] + riders]

    coll = bpy.data.collections.get("Handoff groups") or bpy.data.collections.new("Handoff groups")
    if coll.name not in scene.collection.children:
        scene.collection.children.link(coll)
    number = 1
    while bpy.data.objects.get(f"Hinged door {number}"):
        number += 1
    home = door.parent
    g = bpy.data.objects.new(f"Hinged door {number}", None)
    coll.objects.link(g)
    g.empty_display_size = 0.05
    g.matrix_world = Matrix.Translation(centre)
    g[MANUAL_HINGE] = True
    if pocket:
        g["handoff_pocket"] = True
    bpy.context.view_layer.update()
    if home is not None:
        _reparent(g, home)
        bpy.context.view_layer.update()
    for m in members:
        m["handoff_hinge_home"] = m.parent.name if m.parent else ""
        _reparent(m, g)
    inboard = -toward
    edge = centre + toward * (wide / 2)
    count = 2 if high <= 0.9 else 3 if high <= 1.6 else 4 if high <= 2.0 else 5
    margin = min(0.1, high * 0.2)
    lo_z, hi_z = z0 + margin, z1 - margin
    used = [o.name for o in scene.objects]
    base = 900
    while any(x.startswith((f"HW_hinge_{base}", f"HW_hinge_plate_{base}")) for x in used):
        base += 10
    extra = []
    heights = [lo_z + (hi_z - lo_z) * i / (count - 1) for i in range(count)]
    if pocket:  # the slide kit's own: two on each slide, 70 and 294 mm in from the top and bottom
        heights = [z0 + 0.07, z0 + 0.294, z1 - 0.294, z1 - 0.07] if high >= 0.64 else [z0 + 0.07, z1 - 0.07]
        count = len(heights)
    for i in range(count):
        at = edge - out * (thick / 2) + inboard * 0.0225
        at.z = heights[i]
        mk = _marker(scene, f"HW_hinge_{base + i}", coll, at, out, own=False)
        _reparent(mk, g)
        pl = bpy.data.objects.new(f"HW_hinge_plate_{base + i}", None)
        coll.objects.link(pl)
        pl.empty_display_size = 0.02
        pl.matrix_world = _frame(at - inboard * 0.0055 - out * 0.039, inboard, Vector((0, 0, 1)))
        pl["handoff_source_marker"] = True
        extra.append(pl.name)
    g["handoff_hinge_extra"] = extra
    bpy.context.view_layer.update()
    apply_picker(scene, kinds=("hinge", "plate"))
    if not g.get("handoff_rigged"):
        rig_fronts(_looks_settings(scene)[0], scene)
    report = {"door": _base_name(door.name), "group": g.name, "side": side, "hinges": count,
              "moves_with_it": [m.name for m in members[1:]]}
    if pocket:
        scene.frame_set(scene.frame_start)
        _phase(g.parent.parent, bpy.data.objects[CONTROL], "pocket")
        fit = _pocket(scene, g, out, inboard, edge + out * (thick / 2) - out * thick)
        scene.frame_set(scene.frame_start)
        bpy.context.view_layer.update()
        kit = fit.pop("kit")
        _pocket_hardware(scene, g, out, inboard, kit)
        fit["partition"] = kit["partition"]
        apply_picker(scene, kinds=("pocket",))
        report["pocket"] = fit
    report["hits"] = check_collisions(scene, [g]).get(g.name, [])
    scene.frame_set(frame)
    return report


# --------------------------------------------------------------------------------------------
# More ways to open, picked by hand on a panel: pull-outs and lift flaps. All the
# hardware here is our own simple shape, and the paths are close to the real ones, not copies of
# any maker's linkage.
# --------------------------------------------------------------------------------------------

MOTIONS = [("slide", "Sliding doors", "Two doors on a top-running track (Slido F-Line21 12C): select both"),
           ("rollout", "Trash pull-out", "The front and two bins run out on full-extension slides"),
           ("file", "File drawer", "The front runs out with a box of hanging files"),
           ("hk", "Flap up (HK top)", "The front tilts up 107 degrees on an arm each side"),
           ("hks", "Small flap up (HK-S)", "A small, light front tilts up 107 degrees on a compact stay each side"),
           ("hl", "Lift straight up (HL)", "The front rises straight up and stays parallel"),
           ("hf", "Folding lift (HF)", "Two panels fold up together: select both"),
           ("hs", "Up and over (HS)", "The front goes up and leans back over the cabinet")]
STEPS = 41


def _ease(t):
    t = min(max(t, 0.0), 1.0)
    return t * t * (3 - 2 * t)


def _drive_curve(obj, path, index, ctrl, fn):
    """obj.path[index] follows fn(open): the driver's own curve holds the points, so any path
    works and nothing needs Python to run."""
    obj.driver_remove(path, index)
    fc = obj.driver_add(path, index)
    for m in list(fc.modifiers):
        fc.modifiers.remove(m)
    d = fc.driver
    d.type = "AVERAGE"
    v = d.variables.new()
    v.name = "open"
    v.type = "SINGLE_PROP"
    v.targets[0].id = ctrl
    v.targets[0].data_path = '["open"]'
    while len(fc.keyframe_points):  # a new driver comes with its own straight line
        fc.keyframe_points.remove(fc.keyframe_points[0])
    fc.keyframe_points.add(STEPS)
    for i, k in enumerate(fc.keyframe_points):
        u = i / (STEPS - 1)
        k.co = (u, fn(u))
        k.interpolation = "LINEAR"
    fc.update()


def _empty(scene, name, parent, at=(0.0, 0.0, 0.0), turn=None):
    """A rig empty under `parent`, at `at` (metres, parent's frame)."""
    o = bpy.data.objects.new(name, None)
    o.empty_display_size = 0.03
    o["handoff_rig"] = True
    (parent.users_collection[0] if parent and parent.users_collection else scene.collection).objects.link(o)
    o.parent = parent
    o.location = at
    if turn is not None:
        o.rotation_euler = turn
    return o


def _part(scene, obj, parent):
    """Puts a part built in mm (in `parent`'s frame) on the scene."""
    obj["handoff_rig"] = True
    (parent.users_collection[0] if parent.users_collection else scene.collection).objects.link(obj)
    obj.parent = parent
    return obj


class _Panel:
    """The panel picked and what's measured round it. Its frame: x to the right, y back into the
    cabinet, z up; the origin at the middle of its top edge, on its back face."""

    def __init__(self, scene, objects, what):
        meshes = [o for o in objects if o.type == "MESH" and o.data.vertices]
        if not meshes:
            raise ValueError("Select the panel first")
        big = sorted(meshes, key=lambda o: -(sorted(o.dimensions)[1] * sorted(o.dimensions)[2]))
        door = big[0]
        for o in meshes:
            p = o
            while p is not None:
                if p.get("handoff_rigged") or p.get("handoff_rig") or p.get(MANUAL_HINGE):
                    raise ValueError(f"{_base_name(o.name)} already opens")
                p = p.parent
        if SOURCES.get(source_of(scene)) and not any(o.get("handoff_source_group") for o in scene.objects):
            raise ValueError(f"Run Apply everything first, then add the {what}")
        n = _face_normal(door)
        if n is None:
            raise ValueError("That panel lies flat: pick an upright front")
        up = Vector((0, 0, 1))
        along = up.cross(n).normalized()

        def span(o):
            q = _world_points(o)
            return [(min(p.dot(v) for p in q), max(p.dot(v) for p in q)) for v in (along, up, n)]

        (a0, a1), (z0, z1), (d0, d1) = box = span(door)
        if d1 - d0 > 0.06 or a1 - a0 < 0.08 or z1 - z0 < 0.08:
            raise ValueError(f"{_base_name(door.name)} isn't a door-sized panel")
        self.out = _front_of(scene, door, n, along, box)
        self.right = (-self.out).cross(up).normalized()
        self.thick, self.wide, self.high = d1 - d0, a1 - a0, z1 - z0
        centre = along * ((a0 + a1) / 2) + up * ((z0 + z1) / 2) + n * ((d0 + d1) / 2)
        self.centre = centre
        self.world = _frame(centre + up * (self.high / 2) - self.out * (self.thick / 2), -self.out, up)
        self.door = door
        others = [o for o in meshes if o != door]
        face = centre + self.out * (self.thick / 2)
        for o in scene.objects:
            if o == door or o in others or o.type != "MESH" or not o.visible_get() or max(o.dimensions) > 0.6:
                continue
            if o.parent is not None and (o.parent.get("handoff_rig") or o.parent.get("handoff_source_group")):
                continue
            rel = sum((o.matrix_world @ Vector(c) for c in o.bound_box), Vector()) / 8 - face
            if abs(rel.dot(self.right)) < self.wide / 2 and abs(rel.z) < self.high / 2 and -0.001 < rel.dot(self.out) < 0.08:
                others.append(o)  # a handle on its face
        self.members = [door] + [o for o in others if o.parent not in [door] + others]

    def boards(self, scene, skip):
        """(object, its bounds in the panel's frame: x0, x1, y0, y1, z0, z1) for what stands still."""
        inv = self.world.inverted()
        for o in scene.objects:
            if o.type != "MESH" or o in skip or not o.visible_get() or not o.data.vertices or o.get("handoff_rig"):
                continue
            q = [inv @ (o.matrix_world @ Vector(c)) for c in o.bound_box]
            yield o, [f(p[i] for p in q) for i in range(3) for f in (min, max)]

    def inside(self, scene):
        """The room behind the front, in its frame: x0, x1, floor, ceiling, depth, and whether a
        cabinet was found there."""
        W, H = self.wide, self.high
        lefts, rights, floors, ceils, backs, rears = [], [], [], [], [], []
        for o, (x0, x1, y0, y1, z0, z1) in self.boards(scene, self.members):
            dx, dy, dz = x1 - x0, y1 - y0, z1 - z0
            if dx < 0.05 and dy > 0.2 and -0.05 < y0 < 0.15 and _overlap(z0, z1, -H, 0) > H * 0.5:
                if -W / 2 - 0.7 < x1 <= -W / 2 + 0.1:
                    lefts.append(x1)
                    rears.append(y1)
                elif W / 2 - 0.1 <= x0 < W / 2 + 0.7:
                    rights.append(x0)
                    rears.append(y1)
            if dx > 0.2 and x0 < 0.05 and x1 > -0.05:
                if dz < 0.05 and dy > 0.2 and -0.05 < y0 < 0.15:
                    if -H - 0.04 < z1 < -H + 0.1:
                        floors.append(z1)
                    if -0.1 < z0 < 0.04:
                        ceils.append(z0)
                if dy < 0.05 and 0.15 < y0 < 0.9 and _overlap(z0, z1, -H, 0) > H * 0.5:
                    backs.append(y0)
        found = bool(lefts or rights or backs)
        depth = min(backs) if backs else (max(rears) - 0.02 if rears else 0.55)
        return (max(lefts) if lefts else -W / 2 + 0.019, min(rights) if rights else W / 2 - 0.019,
                max(floors) if floors else -H + 0.019, min(ceils) if ceils else -0.019, depth, found)

    def group(self, scene, name, home):
        """The new group holding the panel, at its frame."""
        coll = bpy.data.collections.get("Handoff groups") or bpy.data.collections.new("Handoff groups")
        if coll.name not in scene.collection.children:
            scene.collection.children.link(coll)
        number = 1
        while bpy.data.objects.get(f"{name} {number}"):
            number += 1
        g = _empty(scene, f"{name} {number}", None)
        del g["handoff_rig"]
        coll.objects.link(g) if g.name not in coll.objects else None
        g[MANUAL_HINGE] = True
        g["handoff_rigged"] = True
        return g


def _hold(obj, parent):
    obj["handoff_hinge_home"] = obj.parent.name if obj.parent else ""
    bpy.context.view_layer.update()
    _reparent(obj, parent)


def _slides(scene, fixed, moving, x0, x1, z, L, travel, ctrl):
    """A plain full-extension slide each side: a channel on the cabinet, a middle that runs half
    way and a member on what comes out. mm in, metres for `travel`."""
    for x, s in ((x0, 1), (x1, -1)):
        _part(scene, _box("slide cabinet", *sorted((x, x + s * 4)), 4, L, z, z + 45, "zinc"), fixed)
        mid = _empty(scene, "slide middle move", fixed)
        _drive_curve(mid, "location", 1, ctrl, lambda u: -travel / 2 * u)
        _part(scene, _box("slide middle", *sorted((x + s * 4, x + s * 8)), 4, L, z + 8, z + 37, "bright zinc"), mid)
        _part(scene, _box("slide member", *sorted((x + s * 8, x + s * 13)), 0, L - 6, z + 13, z + 32, "zinc"), moving)


def _pull_out(scene, panel, kind, base, g, ctrl):
    x0, x1, floor, ceil, depth, found = panel.inside(scene)
    L = max(250, min(600, int((depth - 0.01) * 1000 / 50) * 50))
    travel = L / 1000 * 0.95
    moving = _empty(scene, g.name + " move", base)
    _drive_curve(moving, "location", 1, ctrl, lambda u: -travel * u)
    g.parent = moving
    g.location = (0, 0, 0)
    for m in panel.members:
        _hold(m, g)
    X0, X1, F, C = x0 * 1000, x1 * 1000, floor * 1000, ceil * 1000
    inner0, inner1 = X0 + 13, X1 - 13
    wide = inner1 - inner0
    zs = max(F + 4, -panel.high * 1000 + 25)
    _slides(scene, base, moving, X0, X1, zs, L, travel, ctrl)

    def add(name, a0, a1, b0, b1, c0, c1, finish, bevel=0.8):
        o = _part(scene, _box(name, a0, a1, b0, b1, c0, c1, finish, bevel), moving)
        o["handoff_body"] = name.startswith(("bin", "file box"))
        return o

    if kind == "rollout":
        deck = zs + 18
        for a0, a1, b0, b1 in ((inner0, inner0 + 18, 2, L - 6), (inner1 - 18, inner1, 2, L - 6),
                               (inner0 + 18, inner1 - 18, 2, 40), (inner0 + 18, inner1 - 18, L - 46, L - 6),
                               (inner0 + 18, inner1 - 18, L / 2 - 20, L / 2 + 20)):
            add("bin frame", a0, a1, b0, b1, deck - 6, deck + 6, "grey")
        tall = max(150.0, min(480.0, C - deck - 45, max(panel.high * 1000 - 60, 150)))
        each = (L - 60) / 2
        for i, finish in enumerate(("caster core", "pale grey")):
            b0 = 20 + i * (each + 12)
            _part(scene, _tub("bin", inner0 + 24, inner1 - 24, b0, b0 + each, deck - 4, deck - 4 + tall, 22, finish),
                  moving)["handoff_body"] = True
    else:
        box = max(150.0, min(270.0, C - zs - 40))
        t = 12
        add("file box bottom", inner0, inner1, 2, L - 8, zs + 10, zs + 10 + t, "white")
        for a0, a1 in ((inner0, inner0 + t), (inner1 - t, inner1)):
            add("file box side", a0, a1, 2, L - 8, zs + 10 + t, zs + 10 + box, "white")
        add("file box back", inner0 + t, inner1 - t, L - 8 - t, L - 8, zs + 10 + t, zs + 10 + box, "white")
        add("file box front", inner0 + t, inner1 - t, 2, 2 + t, zs + 10 + t, zs + 10 + box, "white")
        rail = zs + 10 + box - 12
        for a in (inner0 + t + 6, inner1 - t - 10):
            add("file rail", a, a + 4, 2 + t, L - 8 - t, rail, rail + 8, "zinc", 0.4)
        y, k = 45.0, 0
        while y < L - 80:
            low = zs + 10 + t + 6
            _part(scene, _box("hanging file", inner0 + t + 12, inner1 - t - 16, y, y + 3, low, rail - 6,
                              ("file green", "file manila")[k % 4 == 1], 0.6), moving)
            add("file hanger", inner0 + t + 2, inner1 - t - 2, y, y + 2, rail - 8, rail - 3, "zinc", 0.3)
            tab = inner0 + t + 30 + (k % 3) * max(0.0, wide - 160) / 3
            add("file tab", tab, tab + 55, y - 0.5, y + 1.5, rail - 6, rail + 14, "white", 0.3)
            y += 24 if k % 5 else 40
            k += 1
    return {"slides_mm": L, "cabinet_found": found}


def _tub(name, x0, x1, y0, y1, z0, z1, r, finish):
    """An open bin, mm: rounded, a little narrower at the bottom, with a floor and a lip."""
    def ring(inset, z):
        return [(x, y, z) for x, y in _round_rect(x0 + inset, x1 - inset, y0 + inset, y1 - inset, max(r - inset, 2))]

    loops = [ring(14, z0), ring(0, z1 - 14), ring(-4, z1 - 12), ring(-4, z1), ring(3, z1), ring(17, z0 + 4)]
    n = len(loops[0])
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    rows = [[bm.verts.new(p) for p in loop] for loop in loops]
    for a, b in zip(rows, rows[1:]):
        for k in range(n):
            bm.faces.new((a[k], a[(k + 1) % n], b[(k + 1) % n], b[k]))
    bm.faces.new(rows[0][::-1])
    bm.faces.new(rows[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(me)
    bm.free()
    me.transform(Matrix.Scale(0.001, 4))
    me.materials.append(_finish_material(finish))
    return bpy.data.objects.new(name, me)


def _turn(y, z, a):
    """(y, z) turned by `a`: up is positive for a front's bottom edge swinging out and up."""
    return y * math.cos(a) + z * math.sin(a), -y * math.sin(a) + z * math.cos(a)


def _lift_path(kind, H):
    """u -> (y, z, a): where the front's frame goes (metres) and how far it tilts."""
    if kind in ("hk", "hks"):
        most = math.radians(107)

        def path(u):  # about the top of its back face, then settling up and back once it's clear
            s = _ease((u - 0.5) / 0.5)
            return 0.015 * s, 0.03 * s, most * u
    elif kind == "hl":
        swing = math.radians(75)
        R = (H + 0.01) / (2 * math.sin(swing))

        def path(u):
            f = -swing + 2 * swing * u
            return -R * (math.cos(f) - math.cos(swing)), R * (math.sin(f) + math.sin(swing)), 0.0
    else:  # hs

        def path(u):
            a = math.radians(60) * u
            ey = -0.12 * math.sin(math.pi * u) - 0.05 * u
            ez = -H + (H + 0.03) * math.sin(u * math.pi / 2)
            if ez < 0:  # where the panel crosses the cabinet's top it must be out in front of it
                ey = min(ey, ez * math.tan(a) - 0.004)
            y, z = _turn(0.0, -H, a)
            return ey - y, ez - z, a
    return path


def _arms(scene, base, ctrl, inside, shoulder, wrist, H, box=(-40, 130, -90, 55)):
    """An arm each side from the cabinet to the front: two links with an elbow that opens as the
    front goes. `wrist(u)`: the (y, z) on the front it holds, metres."""
    sy, sz = shoulder
    reach = max(math.hypot(wrist(i / 40)[0] - sy, wrist(i / 40)[1] - sz) for i in range(41))
    link = reach * 0.54

    def angles(u):
        wy, wz = wrist(u)
        dy, dz = wy - sy, wz - sz
        d = min(math.hypot(dy, dz), 2 * link * 0.999)
        way = math.atan2(dz, dy)
        bend = math.acos(d / (2 * link))
        one = way + bend  # the elbow stays above the line
        ey, ez = sy + link * math.cos(one), sz + link * math.sin(one)
        return one, math.atan2(wz - ez, wy - ey)

    def unwrap(i):
        last, out = None, []
        for k in range(STEPS):
            a = angles(k / (STEPS - 1))[i]
            if last is not None:
                a += 2 * math.pi * round((last - a) / (2 * math.pi))
            out.append(a)
            last = a
        return lambda u: out[round(u * (STEPS - 1))]

    a1, a2 = unwrap(0), unwrap(1)
    x0, x1 = inside[0], inside[1]
    L = link * 1000
    for x, s in ((x0, 1), (x1, -1)):
        X = x * 1000
        _part(scene, _box("lift housing", *sorted((X, X + s * 32)), sy * 1000 + box[0], sy * 1000 + box[1],
                          sz * 1000 + box[2], sz * 1000 + box[3], "pale grey", 6), base)
        _part(scene, _cylinder("lift pivot", 13, X + s * 32, X + s * 41, "X", "zinc", (sy * 1000, sz * 1000)), base)
        one = _empty(scene, "lift arm move", base, (x + s * 0.044, sy, sz), (a1(0), 0, 0))
        _drive_curve(one, "rotation_euler", 0, ctrl, a1)
        _part(scene, _box("lift arm", -4, 4, 0, L, -11, 11, "zinc", 2.5), one)
        _part(scene, _cylinder("lift elbow", 10, -6, 9, "X", "caster core", (L, 0)), one)
        two = _empty(scene, "lift forearm move", one, (0, link, 0), (a2(0) - a1(0), 0, 0))
        _drive_curve(two, "rotation_euler", 0, ctrl, lambda u: a2(u) - a1(u))
        _part(scene, _box("lift forearm", *sorted((s * 4, s * 11)), 0, L, -9, 9, "zinc", 2.5), two)
        _part(scene, _cylinder("lift wrist", 9, -12, 12, "X", "caster core", (L, 0)), two)


def _bracket(scene, holder, inside, y, z):
    for x, s in ((inside[0], 1), (inside[1], -1)):
        X = (x + s * 0.044) * 1000
        _part(scene, _box("lift bracket", *sorted((X - s * 2, X + s * 14)), 0.2, 14, z * 1000 - 30, z * 1000 + 30, "zinc", 1.5),
              holder)


def _lift(scene, panel, kind, base, g, ctrl):
    H = panel.high
    inside = panel.inside(scene)
    path = _lift_path(kind, H)
    moving = _empty(scene, g.name + " move", base)
    for i, name, at in ((1, "location", 0), (2, "location", 1)):
        _drive_curve(moving, name, i, ctrl, lambda u, at=at: path(u)[at])
    _drive_curve(moving, "rotation_euler", 0, ctrl, lambda u: -path(u)[2])
    g.parent = moving
    g.location = (0, 0, 0)
    for m in panel.members:
        _hold(m, g)
    hold = 0.014  # the bracket's pin, just behind the front's back face
    grip = -min(H * 0.45, 0.19) if kind != "hl" else -H * 0.55

    def wrist(u):
        y, z, a = path(u)
        by, bz = _turn(hold, grip, a)
        return y + by, z + bz

    shoulder = (0.13, max(-H * 0.45, -0.17) if kind != "hl" else max(-H * 0.4, -0.2))
    if kind == "hks":  # the compact one: a smaller box, higher and nearer the front
        shoulder = (0.09, max(-H * 0.45, -0.11))
        _arms(scene, base, ctrl, inside, shoulder, wrist, H, (-30, 80, -55, 35))
    else:
        _arms(scene, base, ctrl, inside, shoulder, wrist, H)
    _bracket(scene, moving, inside, hold, grip)
    end = path(1.0)
    return {"opens_deg": round(math.degrees(end[2])), "rises_mm": round(end[1] * 1000), "cabinet_found": inside[5],
            "out_of_range": (kind == "hks" and not 0.18 <= H <= 0.61) or (kind == "hk" and not 0.2 <= H <= 0.61)}


def _fold_lift(scene, objects, ctrl):
    meshes = [o for o in objects if o.type == "MESH" and o.data.vertices]
    big = sorted(meshes, key=lambda o: -(sorted(o.dimensions)[1] * sorted(o.dimensions)[2]))[:2]
    mid = [sum((o.matrix_world @ Vector(c) for c in o.bound_box), Vector()) / 8 for o in big]
    if len(big) < 2 or abs(mid[0].z - mid[1].z) < 0.08:
        raise ValueError("Select both panels, one above the other")
    top, low = (big[0], big[1]) if mid[0].z > mid[1].z else (big[1], big[0])
    rest = [o for o in meshes if o not in (top, low)]
    upper = _Panel(scene, [top], "folding lift")
    lower = _Panel(scene, [low], "folding lift")
    if upper.out.dot(lower.out) < 0.99 or abs((upper.centre - lower.centre).dot(upper.right)) > upper.wide * 0.25:
        raise ValueError("Those two panels don't sit one above the other")
    for o in rest:
        z = sum((o.matrix_world @ Vector(c) for c in o.bound_box), Vector()).z / 8
        (upper if z > (mid[0].z + mid[1].z) / 2 else lower).members.append(o)
    home = upper.door.parent
    a, gap = upper.high, (upper.centre.z - upper.high / 2) - (lower.centre.z + lower.high / 2)
    a += gap
    b, t = lower.high, upper.thick
    base = _empty(scene, _base_name(upper.door.name) + " lift", None)
    g = upper.group(scene, "Folding lift", home)
    base.parent = home
    base.matrix_world = upper.world
    bpy.context.view_layer.update()
    most = math.radians(80) if b >= a else math.asin(b / a) * 0.95

    def top_a(u):
        return most * u

    def low_a(u):  # the lower front's tilt in the world: its bottom edge goes nearly straight up
        return -math.asin(min(1.0, max(-1.0, (a * math.sin(top_a(u)) - 0.04 * u) / b)))

    top_move = _empty(scene, g.name + " move", base, (0, -t, 0))  # turns about its front top edge
    _drive_curve(top_move, "rotation_euler", 0, ctrl, lambda u: -top_a(u))
    g.parent = top_move
    g.location = (0, t, 0)
    fold = _empty(scene, g.name + " fold", top_move, (0, 0, -a))
    _drive_curve(fold, "rotation_euler", 0, ctrl, lambda u: top_a(u) - low_a(u))
    bpy.context.view_layer.update()
    for m in upper.members:
        _hold(m, g)
    for m in lower.members:
        _hold(m, fold)
    inside = upper.inside(scene)

    def wrist(u):
        y, z = _turn(t + 0.014, -a * 0.55, top_a(u))
        return y - t, z

    _arms(scene, base, ctrl, inside, (0.13, -min(a, 0.2)), wrist, a)
    _bracket(scene, top_move, inside, t + 0.014, -a * 0.55)
    return base, g, {"opens_deg": round(math.degrees(most)), "cabinet_found": inside[5]}


def _sliding(scene, objects, ctrl):
    """Two doors on two tracks: the front one runs across the back one. Returns (base, group, report)."""
    meshes = [o for o in objects if o.type == "MESH" and o.data.vertices]
    big = sorted(meshes, key=lambda o: -(sorted(o.dimensions)[1] * sorted(o.dimensions)[2]))[:2]
    if len(big) < 2:
        raise ValueError("Select both sliding doors")
    a, b = (_Panel(scene, [o], "sliding doors") for o in big)
    out, right = a.out, a.right
    if out.dot(b.out) < 0.99 or abs(a.centre.z - b.centre.z) > min(a.high, b.high) * 0.25 \
            or abs((a.centre - b.centre).dot(right)) < min(a.wide, b.wide) * 0.5:
        raise ValueError("Those two panels aren't doors side by side")
    for o in meshes:
        if o not in big:
            q = sum((o.matrix_world @ Vector(c) for c in o.bound_box), Vector()) / 8
            min((a, b), key=lambda p: abs((q - p.centre).dot(right))).members.append(o)
    # the one nearer you runs in front; two in one plane: the right-hand one does
    step = (a.centre - b.centre).dot(out)
    if abs(step) < min(a.thick, b.thick) * 0.9:
        front, rear = (a, b) if (a.centre - b.centre).dot(right) > 0 else (b, a)
    else:
        front, rear = (a, b) if step > 0 else (b, a)
    warns = []
    moved = 0.0
    apart = (front.centre - rear.centre).dot(out)
    want = (front.thick + rear.thick) / 2 + (0.007 if front.thick > 0.0175 else 0.010)
    if apart < want - 0.003:  # not on two tracks: the back door steps back onto its own
        moved = want - apart
        for m in rear.members:
            m["handoff_home_world"] = [v for row in m.matrix_world for v in row]
            m.matrix_world = Matrix.Translation(-out * moved) @ m.matrix_world
        bpy.context.view_layer.update()
        rear.centre = rear.centre - out * moved
    travel = (rear.centre - front.centre).dot(right)
    for p in (front, rear):
        name = _base_name(p.door.name)
        kg = p.thick * p.wide * p.high * 650  # plywood or chipboard
        if not 0.0158 <= p.thick <= 0.0192:
            warns.append(f"{name} is {p.thick * 1000:.0f} mm thick (16 to 19)")
        if p.wide > 1.0:
            warns.append(f"{name} is {p.wide * 1000:.0f} mm wide (1000 at most)")
        if p.wide < 0.515:
            warns.append(f"{name} is narrower than 515 mm, too narrow for two soft closes")
        if not 6 <= kg <= 12:
            warns.append(f"{name} is about {kg:.0f} kg (6 to 12)")
    x0, x1, floor, ceil, depth, found = front.inside(scene)

    home = front.door.parent
    base = _empty(scene, _base_name(front.door.name) + " sliding", None)
    g = front.group(scene, "Sliding door", home)
    base.parent = home
    base.matrix_world = front.world
    bpy.context.view_layer.update()
    moving = _empty(scene, g.name + " move", base)
    _drive_curve(moving, "location", 0, ctrl, lambda u: travel * _ease(u))
    g.parent = moving
    g.location = (0, 0, 0)
    for m in front.members:
        _hold(m, g)
    holder = _empty(scene, g.name + " back door", base)
    holder["handoff_stays"] = True
    holder["handoff_group"] = g.name
    bpy.context.view_layer.update()
    for m in rear.members:
        _hold(m, holder)

    coll = bpy.data.collections["Handoff groups"]
    used = [o.name for o in scene.objects]
    n = 900
    while any(re.match(rf"HW_slider_\w+?_\d+_mm_{n}\d$", x) or re.match(rf"HW_slider_\w+?_{n}\d$", x) for x in used):
        n += 1
    count = [0]

    def put(what, at, parent):
        mk = _marker(scene, f"HW_slider_{what}_{n}{count[0]}", coll, at, out, own=False)
        _reparent(mk, parent)
        count[0] += 1

    up = Vector((0, 0, 1))
    spans = []
    for p, parent in ((front, g), (rear, holder)):
        c = p.centre.dot(right)
        spans.append((c - p.wide / 2, c + p.wide / 2))
        for s in (-1, 1):
            at = p.centre + right * (s * (p.wide / 2 - 0.05)) - out * (p.thick / 2) + up * (p.high / 2)
            put("gear", at, parent)
    left, rite = min(v[0] for v in spans), max(v[1] for v in spans)
    length = round((rite - left) * 1000)
    # the fixed guide stands where the doors lap (or meet), so the front one never leaves it
    mid = (max(v[0] for v in spans) + min(v[1] for v in spans)) / 2
    for p in (front, rear):
        at = p.centre + right * (left - p.centre.dot(right)) + up * (p.high / 2 + 0.005)
        put(f"track_{length}_mm", at, base)
        inside = min(max(mid, p.centre.dot(right) - p.wide / 2 + 0.02), p.centre.dot(right) + p.wide / 2 - 0.02)
        put("guide", p.centre + right * (inside - p.centre.dot(right)) - up * (p.high / 2), base)
    bpy.context.view_layer.update()
    return base, g, {"cabinet_found": found, "slides_mm": round(abs(travel) * 1000),
                     "moved_back_mm": round(moved * 1000), "warnings": warns}


def add_motion(scene, objects, kind):
    """Gives the picked panel one of MOTIONS."""
    ctrl = bpy.data.objects.get(CONTROL)
    if ctrl is None:
        settings = _looks_settings(scene)[0]
        ctrl = _control(scene, settings.get("fronts", {}).get("frames", [1, 40, 80, 120]))
    frame = scene.frame_current
    scene.frame_set(scene.frame_start)
    bpy.context.view_layer.update()
    try:
        if kind == "slide":
            base, g, report = _sliding(scene, objects, ctrl)
        elif kind == "hf":
            base, g, report = _fold_lift(scene, objects, ctrl)
        else:
            what = dict((k, n) for k, n, _ in MOTIONS)[kind]
            panel = _Panel(scene, objects, what)
            home = panel.door.parent
            base = _empty(scene, _base_name(panel.door.name) + (" pull-out" if kind in ("rollout", "file") else " lift"), None)
            g = panel.group(scene, {"rollout": "Pull-out", "file": "File drawer"}.get(kind, "Lift"), home)
            base.parent = home
            base.matrix_world = panel.world
            bpy.context.view_layer.update()
            report = (_pull_out if kind in ("rollout", "file") else _lift)(scene, panel, kind, base, g, ctrl)
        g["handoff_motion"] = base.name
        _finishes([o for o in base.children_recursive if o.type == "MESH" and o.get("handoff_rig")])
        bpy.context.view_layer.update()
        if kind == "slide":
            apply_picker(scene, kinds=("slider",))
        return dict(report, group=g.name, kind=kind, hits=check_collisions(scene, [g]).get(g.name, []))
    finally:
        scene.frame_set(frame)


def _manual_group(obj):
    while obj is not None:
        if obj.get(MANUAL_HINGE):
            return obj
        if obj.get("handoff_group"):  # the sliding pair's back door hangs beside its group
            return bpy.data.objects.get(obj["handoff_group"])
        obj = obj.parent
    return None


def remove_hinge(scene, objects):
    """Puts doors hinged by hand back as they were: shut, fixed, their hinges gone."""
    groups = {g.name: g for g in map(_manual_group, objects) if g is not None}
    if not groups:
        raise ValueError("Select a door you added a hinge to")
    ctrl = bpy.data.objects.get(CONTROL)
    frame = scene.frame_current
    if ctrl is not None:
        scene.frame_set(scene.frame_start)
    bpy.context.view_layer.update()
    for g in groups.values():
        fixed = g.parent.parent if g.get("handoff_rigged") else None
        members = [c for c in g.children_recursive if c.get("handoff_hinge_home") is not None]
        if g.get("handoff_motion"):  # a pull-out or lift: its members may hang lower down
            under = bpy.data.objects[g["handoff_motion"]]
            members = [c for c in under.children_recursive if c.get("handoff_hinge_home") is not None]
            fixed = under
        for m in members:
            home = bpy.data.objects.get(m["handoff_hinge_home"]) if m["handoff_hinge_home"] else None
            _reparent(m, home)
            del m["handoff_hinge_home"]
            if m.get("handoff_home_world"):  # a sliding door stepped back onto its own track
                w = list(m["handoff_home_world"])
                m.matrix_world = Matrix([w[i:i + 4] for i in range(0, 16, 4)])
                del m["handoff_home_world"]
        root = fixed or g
        if fixed is not None and not g.get("handoff_motion") and fixed.parent is not None and fixed.parent.parent is not None \
                and fixed.parent.parent.get("handoff_carrier"):
            root = fixed.parent.parent
        gone = {root, g} | set(root.children_recursive)
        names = [o.name for o in gone if o.name.startswith("HW_")] + list(g.get("handoff_hinge_extra", []))
        for o in scene.objects:
            if o.get("handoff_front") == g.name or any(o.name == k or o.name.startswith(k + " ") for k in names):
                gone.add(o)
        for o in gone:
            bpy.data.objects.remove(o, do_unlink=True)
    bpy.context.view_layer.update()
    scene.frame_set(frame)
    return len(groups)


class HANDOFF_OT_add_hinge(bpy.types.Operator):
    bl_idname = "handoff.add_hinge"
    bl_label = "Add hinge"
    bl_description = "Make the selected panel an opening door, hinged on this side as you face it"
    bl_options = {"REGISTER", "UNDO"}
    side: bpy.props.EnumProperty(name="Side", items=[("left", "Left", "Hinged on the left"),
                                                     ("right", "Right", "Hinged on the right")])
    pocket: bpy.props.BoolProperty(name="Pocket door", description="Swings open, then slides back into the cabinet",
                                   default=False, options={"SKIP_SAVE"})

    def execute(self, context):
        try:
            r = add_hinge(context.scene, list(context.selected_objects), self.side, self.pocket)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        said = f"{r['door']}: {r['hinges']} hinges on the {r['side']}"
        if self.pocket:
            p = r["pocket"]
            said += f", slides in {p['slides_mm']} mm on {p['slide_in']} in slides"
            if p["sticks_out_mm"] > 40:
                said += f", sticks out {p['sticks_out_mm']} mm"
        self.report({"WARNING"} if r["hits"] else {"INFO"}, said + _hit_text(r["hits"]))
        return {"FINISHED"}


class HANDOFF_OT_add_motion(bpy.types.Operator):
    bl_idname = "handoff.add_motion"
    bl_label = "Add motion"
    bl_options = {"REGISTER", "UNDO"}
    kind: bpy.props.EnumProperty(name="Motion", items=MOTIONS)

    @classmethod
    def description(cls, context, properties):
        return dict((k, d) for k, _, d in MOTIONS)[properties.kind]

    def execute(self, context):
        try:
            r = add_motion(context.scene, list(context.selected_objects), self.kind)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        said = dict((k, n) for k, n, _ in MOTIONS)[self.kind]
        if self.kind == "slide":
            said += f": the front door runs {r['slides_mm']} mm"
            if r["moved_back_mm"]:
                said += f", the back one moved in {r['moved_back_mm']} mm onto its own track"
            if r["warnings"]:
                said += ". " + "; ".join(r["warnings"])
        if not r["cabinet_found"]:
            said += ": no cabinet found behind it, so it was sized from the front"
        if r.get("out_of_range"):
            said += ": this front is taller or shorter than that lift takes (about 200 to 600 mm)"
        self.report({"WARNING"} if r["hits"] or r.get("out_of_range") or r.get("warnings") else {"INFO"},
                    said + _hit_text(r["hits"]))
        return {"FINISHED"}


class HANDOFF_OT_check_collisions(bpy.types.Operator):
    bl_idname = "handoff.check_collisions"
    bl_label = "Check for collisions"
    bl_description = "Run every front through its travel and select the ones that hit something"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        found = check_collisions(context.scene)
        for o in context.selected_objects:
            o.select_set(False)
        lines = []
        for name, hits in sorted(found.items()):
            g = context.scene.objects[name]
            fronts = [o for o in g.children_recursive if o.type == "MESH" and stand_in(o) is None and o.visible_get()]
            for o in fronts:
                o.select_set(True)
            front = max(fronts, key=lambda o: o.dimensions.length, default=g)
            lines.append(f"{_base_name(front.name)} ({name}){_hit_text(hits)}")
        for line in lines:
            self.report({"INFO"}, line)
        text = bpy.data.texts.get("Handoff collisions") or bpy.data.texts.new("Handoff collisions")
        text.clear()
        text.write("\n".join(lines) or "Every front runs clear.")
        self.report({"WARNING"} if lines else {"INFO"},
                    f"{len(lines)} fronts hit something (selected; list in the text \"Handoff collisions\")"
                    if lines else "Every front runs clear")
        return {"FINISHED"}


class HANDOFF_OT_remove_hinge(bpy.types.Operator):
    bl_idname = "handoff.remove_hinge"
    bl_label = "Back to fixed"
    bl_description = "Take off a hinge you added: the panel stays shut and fixed again"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        try:
            count = remove_hinge(context.scene, list(context.selected_objects))
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, f"{count} back to fixed")
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------
# A charging outlet in a drawer: a slim unit on the drawer box's back, its box sticking out
# behind, and a two-link arm that carries the cord as the drawer runs. Our own simple shape, to
# the published sizes of a slim in-drawer outlet (cover 182 x 64 x 7.5, box 49 deep, arm 76 high,
# 42 in cord). No maker's mark or CAD.
# --------------------------------------------------------------------------------------------

OUTLET = "handoff_outlet"
OUTLET_FINISHES = [("white", "White", ""), ("black plastic", "Black", ""), ("stainless steel", "Stainless", "")]
OUTLET_ARM = 0.303          # each link of the cord arm, pin to pin (m)
OUTLET_PIVOT = (-80.0, 56.0)  # where both links start, mm from the cover's middle: across, back


def _tube(name, points, r, finish, segments=10):
    """A round cord through `points` (mm)."""
    pts = [Vector(p) for p in points]
    path = []
    for i in range(len(pts) - 1):
        a, b, c, d = pts[max(i - 1, 0)], pts[i], pts[i + 1], pts[min(i + 2, len(pts) - 1)]
        for k in range(8):
            t = k / 8
            path.append(0.5 * ((2 * b) + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t
                               + (3 * b - a - 3 * c + d) * t ** 3))
    path.append(pts[-1])
    me = bpy.data.meshes.new(name)
    bm = bmesh.new()
    rings, side = [], None
    for i, p in enumerate(path):
        way = (path[min(i + 1, len(path) - 1)] - path[max(i - 1, 0)]).normalized()
        if side is None:
            side = way.orthogonal()
        side = (side - way * side.dot(way)).normalized()
        other = way.cross(side)
        rings.append([bm.verts.new((p + side * (r * math.cos(2 * math.pi * k / segments))
                                    + other * (r * math.sin(2 * math.pi * k / segments))) * 0.001)
                      for k in range(segments)])
    for a, b in zip(rings, rings[1:]):
        for k in range(segments):
            bm.faces.new((a[k], a[(k + 1) % segments], b[(k + 1) % segments], b[k])).smooth = True
    bm.faces.new(rings[0][::-1])
    bm.faces.new(rings[-1])
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
    bm.to_mesh(me)
    bm.free()
    me.materials.append(_finish_material(finish))
    return bpy.data.objects.new(name, me)


def _outlet_face(finish):
    """The cover, its two receptacles and the box behind, mm: x 0 the cover's middle, y 0 the face
    of the drawer back it sits on (-Y into the drawer), z 0 the cover's middle height."""
    dark = "black"
    lines = "pale grey" if finish == "black plastic" else "dark grey"
    parts = [_box("outlet cover", -91, 91, -7.5, 0, -32, 32, finish, 2.0),
             _box("outlet insert shadow", -40.5, 28.5, -7.9, -7.0, -18, 18, dark, 0.3),
             _box("outlet insert", -39.5, 27.5, -8.8, -7.0, -17, 17,
                  "caster core" if finish == "black plastic" else finish, 0.8)]
    for cx, turn in ((-22.5, 1), (10.5, 1)):  # two receptacles side by side, both turned a quarter
        parts.append(_box("outlet slot", cx - 5.5, cx + 2.5, -9.0, -8.5, 5.2, 7.0, dark, 0.1))
        parts.append(_box("outlet slot", cx - 4.5, cx + 2.5, -9.0, -8.5, -7.0, -5.2, dark, 0.1))
        parts.append(_cylinder("outlet ground", 2.6, -9.0, -8.5, "Y", dark, at=(cx + 9.5 * turn, 0), segments=20))
    parts += [_hex_screw(f"outlet screw {k}", -7.5, "zinc", at=(x, 0), r=3.6, h=1.2, socket=2.2,
                         drive="cross", axis="Y", sign=-1.0) for k, x in enumerate((-55.0, 43.0))]
    parts.append(_cylinder("outlet sensor", 3.4, -8.4, -7.0, "Y", lines, at=(65, 0), segments=24))
    for k, (z, half) in enumerate(((11, 5), (7.5, 9), (-7.5, 9), (-11, 5))):
        parts.append(_box(f"outlet vent {k}", 65 - half, 65 + half, -7.8, -7.2, z - 0.8, z + 0.8, dark, 0.1))
    for k in (-3.6, 3.6):
        parts.append(_box("outlet vent side", 65 + k * 3.0 - 3, 65 + k * 3.0 + 3, -7.8, -7.2, -0.8, 0.8, dark, 0.1))
    parts.append(_box("outlet box", -63, 76, 0, 49, -28, 28, "dark grey", 3.0))
    parts += [_box("outlet box vent", x, x + 22, 48.8, 49.3, z, z + 1.8, dark, 0.1)
              for x in (-42, 33) for z in range(-12, 13, 4)]
    return parts


def _outlet_drawer(objects):
    for o in objects:
        while o is not None:
            if o.get(OUTLET):
                o = bpy.data.objects.get(o[OUTLET])
                if o is not None:
                    return o
                break
            if "handoff_travel" in o:
                return o
            o = o.parent
    raise ValueError("Select a drawer that opens (run Apply everything first)")


def _bounds_in(inv, o):
    q = [inv @ (o.matrix_world @ Vector(c)) for c in o.bound_box]
    return [f(p[i] for p in q) for i in range(3) for f in (min, max)]


def _outlet_type(wide, high):
    """Which of the four drawer types the maker's guide gives this box (mm), or None."""
    for name, w, h in (("vertical", 8, 13), ("shallow", 15, 3), ("tall", 13, 4), ("narrow", 9, 4)):
        if wide >= w * 25.4 - 0.5 and high >= h * 25.4 - 0.5:
            return name
    return None


def remove_outlet(scene, objects):
    g = _outlet_drawer(objects)
    gone = [o for o in bpy.data.objects if o.get(OUTLET) == g.name]
    for o in gone:
        bpy.data.objects.remove(o, do_unlink=True)
    return len(gone)


def add_outlet(scene, objects, finish="white"):
    """Puts a charging outlet on the back of the selected drawer's box, its cord arm running."""
    scene, _ = job_scene(scene)
    ctrl = bpy.data.objects.get(CONTROL)
    g = _outlet_drawer(objects)
    if ctrl is None or g.parent is None or g.parent.parent is None:
        raise ValueError("Run Apply everything first, then add the outlet")
    frame = scene.frame_current
    with _Unkeyed():
        out = Vector(g["handoff_out"])
        out.z = 0
        out.normalize()
        fixed = g.parent.parent
        world = _frame(g.matrix_world.translation, -out, Vector((0, 0, 1)))
        inv = world.inverted()
        meshes = [o for o in g.children_recursive if o.type == "MESH" and o.data.vertices and o.visible_get()
                  and stand_in(o) is None and not o.get("handoff_rig") and not o.get(OUTLET)
                  and not (o.parent is not None and stand_in(o.parent) is not None)]
        parts = [_bounds_in(inv, o) for o in meshes]
        if not parts:
            raise ValueError("That drawer has no boards to put an outlet on")
        front = min(b[2] for b in parts)
        backs = [b for b in parts if b[3] - b[2] < 0.04 and b[1] - b[0] > 0.12 and b[5] - b[4] > 0.04
                 and b[2] > front + 0.15]
        if backs:
            back = max(backs, key=lambda b: b[2])
            y_in, y_out = back[2], back[3]
            x0, x1, floor, top = back[0], back[1], back[4], back[5]
            lefts = [b for b in parts if b[1] - b[0] < 0.04 and b[3] - b[2] > 0.2 and b[1] < (x0 + x1) / 2]
            rights = [b for b in parts if b[1] - b[0] < 0.04 and b[3] - b[2] > 0.2 and b[0] > (x0 + x1) / 2]
            wide = ((max(b[1] for b in rights) if rights else x1 + 0.012)
                    - (min(b[0] for b in lefts) if lefts else x0 - 0.012))
            floors = [b[5] for b in parts if b[5] - b[4] < 0.03 and b[3] - b[2] > 0.2 and b[1] - b[0] > 0.12
                      and b[5] < top - 0.02]
            floor = max(floors) if floors else floor + 0.018
        else:  # the box came in as one piece
            box = max(parts, key=lambda b: b[3] - b[2])
            y_in, y_out = box[3] - 0.016, box[3]
            x0, x1, floor, top = box[0] + 0.016, box[1] - 0.016, box[4] + 0.018, box[5]
            wide = box[1] - box[0]
        high = top - floor
        if x1 - x0 < 0.19 or high < 0.066:
            raise ValueError(f"Too small: the cover is 182 x 64 mm and this box has "
                             f"{(x1 - x0) * 1000:.0f} x {high * 1000:.0f} mm on its back")
        remove_outlet(scene, [g])
        travel = g["handoff_travel"]
        kind = _outlet_type(wide * 1000, high * 1000)
        warns = []
        if kind is None:
            warns.append(f"box {wide / 0.0254:.1f} in wide x {high / 0.0254:.1f} in inside is under the guide's sizes")
        elif kind == "narrow":
            warns.append("narrow drawer: the guide has a channel cut in the cabinet side for the arm (not cut here)")

        cx = (x0 + x1) / 2
        z = floor + min(max(high / 2, 0.033), 0.06)
        z = min(z, top - 0.033)
        unit = world @ Matrix.Translation((cx, y_in, z))

        # what stands still around it
        mine = set(g.children_recursive)
        still = [_bounds_in(unit.inverted(), o) for o in scene.objects
                 if o.type == "MESH" and o not in mine and o.visible_get() and o.data.vertices
                 and not o.get("handoff_rig") and not o.get(OUTLET) and stand_in(o) is None]
        px, py = OUTLET_PIVOT[0] / 1000, OUTLET_PIVOT[1] / 1000
        thick = y_out - y_in
        rears = [b[2] for b in still if b[3] - b[2] < 0.04 and b[0] < px + 0.05 and b[1] > px - 0.05
                 and b[2] > thick - 0.002 and b[2] < 0.5 and b[4] < 0 < b[5]]
        rear = min(rears) if rears else None
        if rear is None:
            warns.append("no cabinet back found behind the drawer")
        elif rear - thick < 0.0508 - 0.0005:
            gap = (rear - thick) / 0.0254
            warns.append(f"{gap:.2f} in behind the box: the guide wants 2 in"
                         + (" (1.25 to 2 takes a spacer)" if gap >= 1.25 else ", it won't fit"))
        if rear is not None:
            depth = rear - (front - y_in) + 0.019
            if depth > 0.610 + 0.02:
                warns.append(f"cabinet about {depth / 0.0254:.0f} in deep: the guide stops at 24 in")
        sides = [b[0] for b in still if b[1] - b[0] < 0.04 and b[0] > (x1 - cx) and b[3] > py and b[2] < py
                 and b[4] < -0.02 < b[5]]
        right = min(sides) if sides else (x1 - cx) + 0.025
        arm = min(OUTLET_ARM, right - px - 0.022)
        if arm * 2 < travel * 1.06:
            arm = travel * 1.06 / 2
            warns.append("the cord arm has to reach past the cabinet side on this drawer")

        coll = g.users_collection[0] if g.users_collection else scene.collection

        def put(obj, parent, matrix=None):
            coll.objects.link(obj)
            obj["handoff_rig"] = True
            obj[OUTLET] = g.name
            obj.parent = parent
            if matrix is not None:
                obj.matrix_world = matrix
            return obj

        def empty(name, parent, matrix=None):
            o = put(bpy.data.objects.new(name, None), parent, matrix)
            o.empty_display_size = 0.03
            bpy.context.view_layer.update()
            return o

        # with the drawer: the cover, the box behind, the arm's first link and the cord's loop
        head = empty(f"Outlet {g.name}", g, unit)
        turn = Matrix.Rotation(math.radians(-90), 4, "Y") if kind == "vertical" else Matrix.Identity(4)
        for o in _outlet_face(finish):
            o.data.transform(turn)
            o.matrix_basis = turn @ o.matrix_basis @ turn.inverted()
            put(o, head)
        ax, ay = OUTLET_PIVOT
        put(_box("outlet arm bracket", ax - 9, -60, 44, 62, -60, -28, "black plastic", 1.5), head)
        put(_cylinder("outlet arm pin", 7, -62, -30, "Z", "zinc", at=(ax, ay), segments=20), head)
        put(_tube("outlet cord loop", [(-62, 24, 2), (-84, 24, 0), (-100, 34, -14), (-96, 50, -34),
                                       (ax, ay, -46)], 5.0, "black plastic"), head)

        def angle(sign):
            def fn(u):
                if g.get("handoff_when") == "last":
                    u = max(0.0, u - DOORS_FIRST) / (1 - DOORS_FIRST)
                return sign * math.asin(min(1.0, travel * u / (2 * arm)))
            return fn

        L = arm * 1000
        one = empty("outlet arm move", head)
        one.location = (px, py, 0)
        _drive_curve(one, "rotation_euler", 2, ctrl, angle(1.0))
        put(_box("outlet arm lower", 0, L, -5, 5, -56, -40, "black plastic", 2.0), one)
        put(_tube("outlet cord lower", [(6, 0, -37.5), (L * 0.5, 0, -37.5), (L - 6, 0, -37.5)], 4.5,
                  "black plastic"), one)

        # on the cabinet: the second link (from its own pin to the elbow), the bracket and the cord
        base = empty("outlet rear", fixed, unit @ Matrix.Translation((px, py, 0)))
        two = empty("outlet arm back move", base)
        two.matrix_basis = Matrix.Identity(4)
        _drive_curve(two, "rotation_euler", 2, ctrl, angle(-1.0))
        put(_box("outlet arm upper", 0, L, -5, 5, 6, 20, "black plastic", 2.0), two)
        put(_box("outlet elbow", L - 9, L + 9, -7, 7, -58, 22, "black plastic", 3.0), two)
        put(_cylinder("outlet elbow pin", 4, 22, 25, "Z", "zinc", at=(L, 0), segments=16), two)
        put(_tube("outlet cord upper", [(6, 0, 23), (L * 0.5, 0, 23), (L - 8, 0, 23)], 4.5, "black plastic"), two)
        reach = ((rear - py) if rear is not None else 0.03) * 1000
        reach = max(reach, 8.0)
        put(_cylinder("outlet rear pin", 6, -2, 24, "Z", "zinc", segments=20), base)
        put(_box("outlet rear bracket arm", -10, 10, 0, reach, -6, 2, "zinc", 0.8), base)
        put(_box("outlet rear bracket plate", -16, 16, reach - 3, reach, -46, 30, "zinc", 0.8), base)
        for k, bz in enumerate((-36, 20)):
            put(_hex_screw(f"outlet rear screw {k}", reach - 3, "zinc", at=(0, bz), r=3.4, h=1.6, socket=2.0,
                           drive="cross", axis="Y", sign=-1.0), base)
        put(_box("outlet strain relief", -8, 8, reach - 19, reach - 3, -44, -20, "black plastic", 3.0), base)
        floors = [b[5] for b in still if b[5] - b[4] < 0.04 and b[5] < -0.1
                  and b[0] < px < b[1] and b[2] < py < b[3]]
        drop = (-max(floors) * 1000 - 30) if floors else 420.0
        drop = max(120.0, min(drop, 620.0))
        cy = reach - 11
        put(_tube("outlet cord drop", [(0, cy, -40), (0, cy, -90), (14, cy, -drop * 0.55), (4, cy, -drop + 40),
                                       (-22, cy, -drop + 6), (-44, cy, -drop + 18)], 5.0, "black plastic"), base)
        put(_cylinder("outlet plug", 19, reach - 17, reach - 2, "Y", "black plastic", at=(-58, -drop + 22),
                      segments=32), base)
        _finishes([o for o in bpy.data.objects if o.get(OUTLET) == g.name and o.type == "MESH"])
        bpy.context.view_layer.update()
    scene.frame_set(frame)
    return {"drawer": _base_name(g.name), "type": kind, "box_wide_mm": round(wide * 1000),
            "inside_high_mm": round(high * 1000), "behind_mm": None if rear is None else round((rear - thick) * 1000),
            "arm_mm": round(arm * 1000), "warnings": warns}


class HANDOFF_OT_add_outlet(bpy.types.Operator):
    bl_idname = "handoff.add_outlet"
    bl_label = "Drawer outlet"
    bl_description = "Put a charging outlet on the back of the selected drawer, its cord arm moving with it"
    bl_options = {"REGISTER", "UNDO"}
    finish: bpy.props.EnumProperty(name="Colour", items=OUTLET_FINISHES, default="white")

    def execute(self, context):
        try:
            r = add_outlet(context.scene, list(context.selected_objects), self.finish)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        said = f"Outlet in {r['drawer']}"
        if r["warnings"]:
            self.report({"WARNING"}, said + ". " + "; ".join(r["warnings"]))
        else:
            self.report({"INFO"}, said)
        return {"FINISHED"}


class HANDOFF_OT_remove_outlet(bpy.types.Operator):
    bl_idname = "handoff.remove_outlet"
    bl_label = "Remove outlet"
    bl_description = "Take the outlet out of the selected drawer"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        try:
            count = remove_outlet(context.scene, list(context.selected_objects))
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "Outlet removed" if count else "That drawer has no outlet")
        return {"FINISHED"}


# --------------------------------------------------------------------------------------------
# Section cut: one object in the viewport cuts away everything on one side of it, boards and
# hardware alike. It is done in the materials, so instances cut too, nothing is changed in the
# meshes, and moving the object (or keying it) animates the cut.
# --------------------------------------------------------------------------------------------

SECTION = "Handoff section cut"
SECTION_GROUP = "Handoff section"
SECTION_PLAIN = "Handoff section plain"


def _section_group(cutter):
    """The node group: shader in, the same shader cut and capped out."""
    group = bpy.data.node_groups.get(SECTION_GROUP)
    if group is None:
        group = bpy.data.node_groups.new(SECTION_GROUP, "ShaderNodeTree")
        face = group.interface
        face.new_socket("Shader", in_out="INPUT", socket_type="NodeSocketShader")
        cap = face.new_socket("Cap", in_out="INPUT", socket_type="NodeSocketFloat")
        cap.default_value, cap.min_value, cap.max_value = 1.0, 0.0, 1.0
        face.new_socket("Shader", in_out="OUTPUT", socket_type="NodeSocketShader")
        n, link = group.nodes, group.links.new
        inp, out = n.new("NodeGroupInput"), n.new("NodeGroupOutput")
        at = n.new("ShaderNodeTexCoord")
        at.name = "Cutter"
        xyz = n.new("ShaderNodeSeparateXYZ")
        side = n.new("ShaderNodeMath")
        side.operation = "GREATER_THAN"
        side.inputs[1].default_value = 0.0
        link(at.outputs["Object"], xyz.inputs[0])
        link(xyz.outputs["Z"], side.inputs[0])
        geo = n.new("ShaderNodeNewGeometry")
        inside = n.new("ShaderNodeMath")
        inside.operation = "MULTIPLY"
        link(geo.outputs["Backfacing"], inside.inputs[0])
        link(inp.outputs["Cap"], inside.inputs[1])
        flat = n.new("ShaderNodeEmission")  # the cut face: one flat colour, like a drawn section
        flat.name = "Cut face"
        flat.inputs["Color"].default_value = (0.35, 0.05, 0.03, 1.0)
        capped, cut = n.new("ShaderNodeMixShader"), n.new("ShaderNodeMixShader")
        clear = n.new("ShaderNodeBsdfTransparent")
        link(inside.outputs[0], capped.inputs[0])
        link(inp.outputs["Shader"], capped.inputs[1])
        link(flat.outputs[0], capped.inputs[2])
        link(side.outputs[0], cut.inputs[0])
        link(capped.outputs[0], cut.inputs[1])
        link(clear.outputs[0], cut.inputs[2])
        link(cut.outputs[0], out.inputs[0])
    group.nodes["Cutter"].object = cutter
    return group


def _job_drawn(scene):
    """Every object that shows in a render of the job: its own, and what its instances draw."""
    found, seen = [], set()
    for o in scene.objects:
        if o.hide_render or o.get("quick_shots"):
            continue
        if o.type == "MESH":
            found.append(o)
        elif o.instance_type == "COLLECTION" and o.instance_collection and o.instance_collection.name not in seen:
            seen.add(o.instance_collection.name)
            found += [c for c in o.instance_collection.all_objects if c.type == "MESH" and not c.hide_render]
    return found


def _see_through(mat):
    return any(n.type == "BSDF_PRINCIPLED" and n.inputs["Transmission Weight"].default_value > 0.5
               or n.type == "BSDF_GLASS" for n in mat.node_tree.nodes)


def section_refresh(scene):
    """Cuts every material the job draws with. Safe to run again: after materials or hardware
    change, the new ones are added. Returns (materials cut, materials that could not be)."""
    cutter = bpy.data.objects.get(SECTION)
    if cutter is None:
        return 0, []
    group = _section_group(cutter)
    glass, mats = set(), set()
    plain = None
    for o in _job_drawn(scene):
        if not any(s.material for s in o.material_slots):
            if plain is None:
                plain = bpy.data.materials.get(SECTION_PLAIN)
                if plain is None:
                    plain = bpy.data.materials.new(SECTION_PLAIN)
                    plain.use_nodes = True
            if o.material_slots:
                o.material_slots[0].material = plain
            elif o.data.library is None:
                o.data.materials.append(plain)
        for s in o.material_slots:
            if s.material is not None:
                mats.add(s.material)
                if is_glass(o):
                    glass.add(s.material)
    done, skipped = 0, []
    for mat in mats:
        if mat.library is not None or mat.node_tree is None:
            skipped.append(mat.name)
            continue
        nt = mat.node_tree
        if any(n.type == "GROUP" and n.node_tree == group for n in nt.nodes):
            done += 1
            continue
        fed = [n.inputs["Surface"] for n in nt.nodes if n.type == "OUTPUT_MATERIAL" and n.inputs["Surface"].is_linked]
        for surface in fed:
            node = nt.nodes.new("ShaderNodeGroup")
            node.node_tree = group
            node.location = (surface.node.location.x, surface.node.location.y - 200)
            node.inputs["Cap"].default_value = 0.0 if mat in glass or _see_through(mat) else 1.0
            nt.links.new(surface.links[0].from_socket, node.inputs["Shader"])
            nt.links.new(node.outputs["Shader"], surface)
        done += bool(fed)
    return done, skipped


def _job_box(scene):
    pts = [o.matrix_world @ Vector(c) for o in scene.objects
           if o.type == "MESH" and not o.hide_render and not o.get("quick_shots") for c in o.bound_box]
    if not pts:
        raise ValueError("Nothing to cut: import your job first")
    return (Vector([min(p[i] for p in pts) for i in range(3)]), Vector([max(p[i] for p in pts) for i in range(3)]))


# which way the cut-away side faces, and the turn that points the cutter's +Z there
SECTION_WAYS = {"front": ((0, -1, 0), (math.pi / 2, 0, 0)), "side": ((1, 0, 0), (0, math.pi / 2, 0)),
                "top": ((0, 0, 1), (0, 0, 0))}


def add_section(scene, way="front", through=None):
    """Puts the cutter through `through` (a selected part) or the middle of the job."""
    scene, _ = job_scene(scene)
    bpy.context.view_layer.update()
    lo, hi = _job_box(scene)
    at = (lo + hi) / 2
    if through is not None and through.type == "MESH" and through.name in scene.objects:
        at = sum((through.matrix_world @ Vector(c) for c in through.bound_box), Vector()) / 8
    cutter = bpy.data.objects.get(SECTION)
    if cutter is None:
        cutter = bpy.data.objects.new(SECTION, None)
        scene.collection.objects.link(cutter)
    cutter.animation_data_clear()
    cutter.empty_display_type = "CUBE"  # flattened: it shows as the sheet that does the cutting
    cutter.empty_display_size = 1.0
    cutter.rotation_euler = SECTION_WAYS[way][1]
    cutter.location = at
    size = (hi - lo) / 2 * 1.1
    half = {"front": (size.x, size.z), "side": (size.z, size.y), "top": (size.x, size.y)}[way]
    cutter.scale = (max(half[0], 0.05), max(half[1], 0.05), 0.001)
    bpy.context.view_layer.update()
    if scene.render.engine == "CYCLES":  # every cut surface a ray passes counts as a see-through one
        scene.cycles.transparent_max_bounces = max(scene.cycles.transparent_max_bounces, 64)
    return section_refresh(scene)


def remove_section(scene):
    group = bpy.data.node_groups.get(SECTION_GROUP)
    for mat in bpy.data.materials:
        nt = mat.node_tree
        if nt is None or group is None:
            continue
        for node in [n for n in nt.nodes if n.type == "GROUP" and n.node_tree == group]:
            if node.inputs["Shader"].is_linked:
                source = node.inputs["Shader"].links[0].from_socket
                for link in list(node.outputs["Shader"].links):
                    nt.links.new(source, link.to_socket)
            nt.nodes.remove(node)
    plain = bpy.data.materials.get(SECTION_PLAIN)
    if plain is not None:
        bpy.data.materials.remove(plain)
    if group is not None:
        bpy.data.node_groups.remove(group)
    cutter = bpy.data.objects.get(SECTION)
    if cutter is not None:
        bpy.data.objects.remove(cutter, do_unlink=True)


def sweep_section(scene, frames=48, open_after=36):
    """Keys the cutter from clear of the job to where it is now, starting at the current frame;
    `open_after` frames more then open the fronts (0 leaves them alone)."""
    cutter = bpy.data.objects.get(SECTION)
    if cutter is None:
        raise ValueError("Add a section cut first")
    bpy.context.view_layer.update()
    lo, hi = _job_box(scene)
    normal = (cutter.matrix_world.to_3x3() @ Vector((0, 0, 1))).normalized()
    end = cutter.location.copy()
    corners = [Vector((x, y, z)) for x in (lo.x, hi.x) for y in (lo.y, hi.y) for z in (lo.z, hi.z)]
    clear = max((c - end).dot(normal) for c in corners) + 0.02
    start = scene.frame_current
    for frame, where in ((start, end + normal * max(clear, 0.0)), (start + frames, end)):
        cutter.location = where
        cutter.keyframe_insert("location", frame=frame)
    last = start + frames
    ctrl = bpy.data.objects.get(CONTROL)
    if open_after and ctrl is not None and "open" in ctrl:
        for frame, value in ((last, 0.0), (last + open_after, 1.0)):
            ctrl["open"] = value
            ctrl.keyframe_insert('["open"]', frame=frame)
        last += open_after
    scene.frame_end = max(scene.frame_end, last)
    scene.frame_set(start)


class HANDOFF_OT_section(bpy.types.Operator):
    bl_idname = "handoff.section"
    bl_label = "Section cut"
    bl_description = ("Cut away one side of the job, through the selected part or the middle. Move the cut "
                      "with G, turn it with R, key it with I. Shows in Material Preview and renders")
    bl_options = {"REGISTER", "UNDO"}
    way: bpy.props.EnumProperty(name="Cut away", items=[("front", "Front", ""), ("side", "Side", ""), ("top", "Top", "")])

    def execute(self, context):
        picked = context.active_object if context.active_object in context.selected_objects else None
        try:
            done, skipped = add_section(context.scene, self.way, picked)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        cutter = bpy.data.objects[SECTION]
        for o in context.selected_objects:
            o.select_set(False)
        if cutter.name in context.view_layer.objects:
            cutter.select_set(True)
            context.view_layer.objects.active = cutter
        msg = f"{done} materials cut. Press G to move the cut"
        if skipped:
            msg += f"; {len(skipped)} linked materials stay whole"
        self.report({"INFO"}, msg)
        return {"FINISHED"}


class HANDOFF_OT_sweep_section(bpy.types.Operator):
    bl_idname = "handoff.sweep_section"
    bl_label = "Animate the cut"
    bl_description = "Key the cut sweeping in to where it is now, from the current frame, then the fronts opening"
    bl_options = {"REGISTER", "UNDO"}
    frames: bpy.props.IntProperty(name="Cut takes (frames)", default=48, min=1)
    open_after: bpy.props.IntProperty(name="Then fronts open (frames, 0 = no)", default=36, min=0)

    def execute(self, context):
        try:
            sweep_section(context.scene, self.frames, self.open_after)
        except Exception as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, "Keyed. Press Space to play it")
        return {"FINISHED"}


class HANDOFF_OT_remove_section(bpy.types.Operator):
    bl_idname = "handoff.remove_section"
    bl_label = "Remove the cut"
    bl_description = "Take the cutter out and put the materials back as they were"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context):
        remove_section(context.scene)
        return {"FINISHED"}


CLASSES = (HANDOFF_OT_add_outlet, HANDOFF_OT_remove_outlet, HANDOFF_OT_make_default, HANDOFF_OT_apply_looks, HANDOFF_OT_hardware, HANDOFF_OT_glass, HANDOFF_OT_fronts, HANDOFF_OT_all,
           HANDOFF_OT_open_model, HANDOFF_OT_try_draft, HANDOFF_OT_save_draft, HANDOFF_OT_delete_choice,
           HANDOFF_OT_keep_looks, HANDOFF_OT_section, HANDOFF_OT_sweep_section,
           HANDOFF_OT_remove_section, HANDOFF_OT_own_part, HANDOFF_UL_materials, HANDOFF_OT_find_materials, HANDOFF_OT_apply_materials,
           HANDOFF_OT_split_material, HANDOFF_OT_remove_split, HANDOFF_OT_save_material_set,
           HANDOFF_OT_load_material_set, HANDOFF_OT_swap_material, HANDOFF_OT_swap_pick, HANDOFF_OT_add_hinge, HANDOFF_OT_add_motion, HANDOFF_OT_remove_hinge,
           HANDOFF_OT_check_collisions)


class HandoffPick(bpy.types.PropertyGroup):
    hinge: bpy.props.EnumProperty(name="Hinge", items=_choice_items("hinge"))
    plate: bpy.props.EnumProperty(name="Hinge plate", items=_choice_items("plate"))
    runner: bpy.props.EnumProperty(name="Side-mount runner", items=_choice_items("runner"))
    under: bpy.props.EnumProperty(name="Undermount runner", items=_choice_items("under"))
    legrabox: bpy.props.EnumProperty(name="LEGRABOX drawers", items=_choice_items("legrabox"))
    pocket: bpy.props.EnumProperty(name="Pocket door slide", items=_choice_items("pocket"))
    slider: bpy.props.EnumProperty(name="Sliding door gear", items=_choice_items("slider"))
    pull: bpy.props.EnumProperty(name="Pull", items=_choice_items("pull"))
    knob: bpy.props.EnumProperty(name="Knob", items=_choice_items("knob"))
    pulls_where: bpy.props.EnumProperty(
        name="Pulls on", default="holes",
        items=[("holes", "Handle holes", "Only where Woodwork drilled pull or knob holes"),
               ("all", "Holes, and the usual spot on the rest",
                "Fronts without holes get one at Woodwork's usual spot (handleless fronts too)"),
               ("none", "No pulls", "No pulls or knobs")])


class HandoffDraft(bpy.types.PropertyGroup):
    kind: bpy.props.EnumProperty(name="For", items=DRAFT_KINDS)
    name: bpy.props.StringProperty(name="Name", description="How it shows in the dropdown")
    file: bpy.props.StringProperty(name="File", subtype="FILE_PATH")
    collection: bpy.props.StringProperty(name="Collection", description="In a .blend: the collection to use")
    moves: bpy.props.StringProperty(name="Parts", description="Part names to use (moving parts on a front), * matches anything; empty = all")
    stays: bpy.props.StringProperty(name="Stay on the cabinet", description="Parts that stay put when the front opens (a hinge arm, a runner's cabinet profile)")
    half: bpy.props.StringProperty(name="Run out half way", description="Parts that travel half as far (a runner's carriage)")
    rotate: bpy.props.FloatVectorProperty(name="Turn", subtype="EULER", size=3)
    offset: bpy.props.FloatVectorProperty(name="Move (mm)", size=3, step=10)
    scale: bpy.props.FloatProperty(name="Scale", default=1.0, min=0.0001)
    units_mm: bpy.props.BoolProperty(name="File is in mm", description="For .stl or .obj files drawn in millimetres")
    fit: bpy.props.EnumProperty(name="Fit", items=[("origin", "File's origin", "Keep the file's own origin on the stand-in's"),
                                                   ("center", "Centre", "Centre the model on the stand-in")])
    hand: bpy.props.EnumProperty(name="Hand", items=[("none", "Same both sides", ""),
                                                     ("+x", "+X faces the cabinet side", "The other side gets the mirror image"),
                                                     ("-x", "-X faces the cabinet side", "The other side gets the mirror image")])
    lighten: bpy.props.FloatProperty(name="Keep", description="Share of the triangles kept (1 = all)", default=1.0, min=0.05, max=1.0)
    cc: bpy.props.FloatProperty(name="Screw spacing (mm)", default=PULL_CC, min=1)
    length: bpy.props.FloatProperty(name="Drawn length (mm)", default=500.0, min=1,
                                    description="The side's length in the file; each drawer's side is stretched to its own")


class HandoffPrefs(bpy.types.AddonPreferences):
    bl_idname = __package__ or __name__
    folder: bpy.props.StringProperty(
        name="Hardware folder", subtype="DIR_PATH",
        description="Your own folder (a shop's network folder too) for your models, saved choices and defaults "
                    "(hardware.json). Kept outside the add-on, so updates never touch it. Empty = Blender's user folder")

    def draw(self, context):
        self.layout.prop(self, "folder")
        self.layout.label(text="Choices and defaults: " + library_path())


def _prefs():
    try:
        addon = bpy.context.preferences.addons.get(__package__ or __name__)
        return addon.preferences if addon else None
    except Exception:
        return None


class HANDOFF_PT_panel(bpy.types.Panel):
    bl_label = "Blender Handoff"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"

    def draw(self, context):
        col = self.layout.column()
        col.prop(context.scene, "handoff_looks_path", text="looks.json")
        col.prop(context.scene, "handoff_match")
        col.operator(HANDOFF_OT_all.bl_idname, icon="CHECKMARK")
        col.separator()
        for cls, icon in ((HANDOFF_OT_apply_looks, "TEXTURE"), (HANDOFF_OT_glass, "MATERIAL"), (HANDOFF_OT_fronts, "ANIM")):
            col.operator(cls.bl_idname, icon=icon)
        ctrl = bpy.data.objects.get(CONTROL)
        if ctrl is not None and "open" in ctrl:
            col.separator()
            col.prop(ctrl, '["open"]', text="Open", slider=True)
        col.separator()
        col.label(text="Selected panel")
        row = col.row(align=True)
        row.operator(HANDOFF_OT_add_hinge.bl_idname, text="Hinge left").side = "left"
        row.operator(HANDOFF_OT_add_hinge.bl_idname, text="Hinge right").side = "right"
        row = col.row(align=True)
        for side in ("left", "right"):
            op = row.operator(HANDOFF_OT_add_hinge.bl_idname, text=f"Pocket {side}")
            op.side, op.pocket = side, True
        for row_kinds in (("slide",), ("rollout", "file"), ("hk", "hks"), ("hl", "hf"), ("hs",)):
            row = col.row(align=True)
            for kind in row_kinds:
                op = row.operator(HANDOFF_OT_add_motion.bl_idname, text=dict((k, n) for k, n, _ in MOTIONS)[kind])
                op.kind = kind
        col.operator(HANDOFF_OT_check_collisions.bl_idname, icon="VIEWZOOM")
        col.operator(HANDOFF_OT_remove_hinge.bl_idname, icon="X")
        col.separator()
        col.label(text="Section cut, cutting away the")
        row = col.row(align=True)
        for way in ("front", "side", "top"):
            row.operator(HANDOFF_OT_section.bl_idname, text=way.title()).way = way
        if bpy.data.objects.get(SECTION) is not None:
            col.operator(HANDOFF_OT_sweep_section.bl_idname, icon="ANIM")
            col.operator(HANDOFF_OT_remove_section.bl_idname, icon="X")


class HANDOFF_PT_hardware(bpy.types.Panel):
    bl_label = "Hardware"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"
    bl_parent_id = "HANDOFF_PT_panel"

    def draw(self, context):
        pick = context.scene.handoff_pick
        col = self.layout.column()
        here = _kinds_here(context.scene)
        for kind, label, _ in KINDS:
            if here and kind not in here:
                continue
            row = col.row(align=True)
            row.prop(pick, kind, text=label)
            if getattr(pick, kind).startswith("lib:"):
                row.operator(HANDOFF_OT_delete_choice.bl_idname, text="", icon="X").kind = kind
        if any(o.get("handoff_job_kind") for o in context.scene.objects):
            col.label(text="Replace the job's own")
            col.row(align=True).prop(context.scene, "handoff_replace")
        col.operator(HANDOFF_OT_own_part.bl_idname, icon="EYEDROPPER")
        col.operator(HANDOFF_OT_hardware.bl_idname, icon="MODIFIER")
        col.separator()
        col.label(text="Outlet in the selected drawer")
        row = col.row(align=True)
        row.operator(HANDOFF_OT_add_outlet.bl_idname, text="Add", icon="PLUGIN")
        row.operator(HANDOFF_OT_remove_outlet.bl_idname, text="Remove")


def _kinds_here(scene):
    """The dropdowns this job has a use for (none found yet: all of them)."""
    found = {kind_of(k) for k in map(stand_in, scene.objects) if k}
    if not found:
        return found
    if any("legrabox" in o.name.lower() for o in scene.objects):
        found.add("legrabox")
    return found | {"pull", "knob"}  # these go on from the screw holes


class HANDOFF_PT_more(bpy.types.Panel):
    bl_label = "More"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"
    bl_parent_id = "HANDOFF_PT_hardware"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        col = self.layout.column()
        col.prop(context.scene.handoff_pick, "pulls_where")
        col.operator(HANDOFF_OT_make_default.bl_idname, icon="PINNED")
        settings, _ = _looks_settings(context.scene)
        if settings.get("hardware"):
            col.operator(HANDOFF_OT_keep_looks.bl_idname, icon="BOOKMARKS")


class HANDOFF_PT_new(bpy.types.Panel):
    bl_label = "Line up a new model"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"
    bl_parent_id = "HANDOFF_PT_more"
    bl_options = {"DEFAULT_CLOSED"}

    def draw(self, context):
        d = context.scene.handoff_draft
        col = self.layout.column()
        col.prop(d, "kind")
        col.prop(d, "name")
        col.prop(d, "file")
        col.operator(HANDOFF_OT_open_model.bl_idname, icon="FILE_3D")
        if d.file.lower().endswith(".blend"):
            col.prop(d, "collection")
        col.prop(d, "moves")
        if d.kind not in ("pull", "knob"):
            col.prop(d, "stays")
            col.prop(d, "half")
        col.prop(d, "rotate")
        col.prop(d, "offset")
        row = col.row()
        row.prop(d, "scale")
        row.prop(d, "units_mm")
        col.prop(d, "fit")
        if d.kind.startswith("runner") or d.kind == "under":
            col.prop(d, "hand")
        if d.kind == "pull":
            col.prop(d, "cc")
        if d.kind == "legrabox":
            col.prop(d, "length")
        col.prop(d, "lighten", slider=True)
        row = col.row(align=True)
        row.operator(HANDOFF_OT_try_draft.bl_idname, icon="PLAY")
        row.operator(HANDOFF_OT_save_draft.bl_idname, icon="FILE_TICK")


PANELS = (HANDOFF_PT_panel, HANDOFF_PT_materials, HANDOFF_PT_hardware, HANDOFF_PT_more, HANDOFF_PT_new)


def register():
    bpy.utils.register_class(HandoffPrefs)
    bpy.utils.register_class(HandoffPick)
    bpy.utils.register_class(HandoffDraft)
    bpy.utils.register_class(HandoffMat)
    bpy.types.Scene.handoff_mats = bpy.props.CollectionProperty(type=HandoffMat)
    bpy.types.Scene.handoff_mat_index = bpy.props.IntProperty()
    bpy.types.Scene.handoff_mat_set = bpy.props.EnumProperty(name="Material set", items=_set_items)
    bpy.types.Scene.handoff_swap_from = bpy.props.EnumProperty(name="Replace", items=_swap_items)
    bpy.types.Scene.handoff_swap_with = bpy.props.PointerProperty(
        name="With", type=bpy.types.Material, poll=lambda self, m: not m.get("handoff_edge"))
    bpy.types.Scene.handoff_looks_path = bpy.props.StringProperty(
        name="looks.json", subtype="FILE_PATH", default="")
    bpy.types.Scene.handoff_replace = bpy.props.EnumProperty(
        name="Replace the job's own", options={"ENUM_FLAG"}, default=set(),
        description="Hide the program's own hardware and put your picks there (press Put the hardware on)",
        items=[("hinge", "Hinges", "Cups and arms", 1), ("plate", "Plates", "Hinge plates", 2),
               ("under", "Runners", "Each side's drawer runner", 4)])
    bpy.types.Scene.handoff_match = bpy.props.BoolProperty(
        name="Grain-matched fronts", default=False,
        description="Run the wood on across fronts that would be cut from one sheet: down a drawer stack, across a "
                    "pair of doors, and from a tall's lower doors to its upper ones. Press the button again after changing it")
    bpy.types.Scene.handoff_pick = bpy.props.PointerProperty(type=HandoffPick)
    bpy.types.Scene.handoff_draft = bpy.props.PointerProperty(type=HandoffDraft)
    for cls in CLASSES + PANELS:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES + PANELS):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.handoff_draft
    del bpy.types.Scene.handoff_pick
    del bpy.types.Scene.handoff_match
    del bpy.types.Scene.handoff_replace
    del bpy.types.Scene.handoff_looks_path
    del bpy.types.Scene.handoff_mat_set
    del bpy.types.Scene.handoff_swap_from
    del bpy.types.Scene.handoff_swap_with
    del bpy.types.Scene.handoff_mat_index
    del bpy.types.Scene.handoff_mats
    bpy.utils.unregister_class(HandoffMat)
    bpy.utils.unregister_class(HandoffDraft)
    bpy.utils.unregister_class(HandoffPick)
    bpy.utils.unregister_class(HandoffPrefs)


if __name__ == "__main__":
    register()
