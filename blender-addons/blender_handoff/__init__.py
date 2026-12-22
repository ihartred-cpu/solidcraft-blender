bl_info = {
    "name": "Blender Handoff",
    "author": "Blender Handoff",
    "version": (0, 4, 2),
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

import bmesh
import bpy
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


def mm_per_uv(objects, material):
    """Millimetres along the board for one UV unit in u and in v, measured on the largest face
    that uses `material` and has usable UVs. None when no face can tell."""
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
    unit_mm = bpy.context.scene.unit_settings.scale_length * 1000.0
    return dpdu.length * unit_mm, dpdv.length * unit_mm


def _image(path, colour):
    img = bpy.data.images.load(path, check_existing=True)
    img.colorspace_settings.name = "sRGB" if colour else "Non-Color"
    return img


def _rgb(text):
    text = text.lstrip("#")
    srgb = [int(text[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    lin = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in srgb]
    return (*lin, 1.0)


def rebuild(material, look, base, scale_uv, uv_name):
    """Replaces `material`'s nodes with the look: photos at real size through a Mapping node."""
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
    if "color" not in look:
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
        rnd = random.Random(material.name)
        mapping.inputs["Location"].default_value = (rnd.random(), rnd.random(), 0.0)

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
    done, missing, skipped = [], [], []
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
        kind = rebuild(mat, look, base, scale_uv, uv_name)
        done.append({"material": name, "look": look_name, "kind": kind, "edges_fixed": edges,
                     "scale_uv": [round(scale_uv[0], 4), round(scale_uv[1], 4)]})
    return {"applied": done, "no_uvs": missing, "untouched": skipped}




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
    (("zinc", "verzink", "galvan"), (0.66, 0.68, 0.70), 1.0, 0.38),
    (("nickel", "vernickel"), (0.76, 0.72, 0.64), 1.0, 0.12),
    (("chrom", "chrome"), (0.80, 0.80, 0.80), 1.0, 0.08),
    (("alu", "edelstahl", "stainless", "steel", "st-"), (0.70, 0.70, 0.70), 1.0, 0.30),
    (("orange",), (0.85, 0.17, 0.03), 0.0, 0.45),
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
        objs = build_builtin(entry["builtin"], _model_length(key, target_box), entry.get("cc_mm", PULL_CC))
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
        o.matrix_world = a @ o.matrix_world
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
    pts = _mesh_points(obj.parent)
    if not pts:
        return False
    centre = sum(pts, Vector()) / len(pts)
    x = obj.matrix_world.to_3x3() @ Vector((1, 0, 0))
    outward = (obj.matrix_world.translation - centre).dot(x) > 0
    return outward != (hand == "+x")


def _carcass(group):
    """The group's parent, past the rig's own empties."""
    p = group.parent if group is not None else None
    while p is not None and p.get("handoff_rig"):
        p = p.parent
    return p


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
    for part in ("stay", "half"):
        _drop_extra(obj, part)


def swap_hardware(settings, base, scene, objects=None):
    table = settings.get("hardware", {})
    objects = list(objects or scene.objects)
    done, unmapped = {}, set()
    for obj in objects:
        key = stand_in(obj)
        if key is None or obj.get("handoff_detail"):
            continue
        entry = find_entry(key, table)
        if entry is None:
            unmapped.add(key)
            continue
        if entry.get("standin"):
            _restore(obj)
            continue
        for part in ("stay", "half"):
            if not entry.get(part):
                _drop_extra(obj, part)
        mirror = _hand(obj, entry)
        coll = load_model(scene, key, entry, base, _local_box(obj), mirror)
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
        for part in ("stay", "half"):
            # a part that stays on the cabinet when the front opens (a hinge arm, a runner's
            # cabinet profile), or travels half as far (a runner's carriage or middle member)
            if not entry.get(part) or obj.parent is None:
                continue
            model = load_model(scene, f"{key}_{part}", {**entry, **entry[part]}, base, _local_box(obj), mirror)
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
                extra.matrix_world = obj.matrix_world.copy()
        done[key] = done.get(key, 0) + 1
    return {"swapped": done, "no_model": sorted(unmapped)}


# --------------------------------------------------------------------------------------------
# Built-in models: simple hardware drawn here, so the picker works with no files at all
# --------------------------------------------------------------------------------------------
#
# Each is drawn in its stand-in's frame (see the README), in metres. Materials are named after
# their finish, so FINISHES colours them like a maker's model.

PULL_CC = 128.0  # Woodwork's pull: 128 mm between the screws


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


def build_builtin(what, length=0.45, cc=PULL_CC):
    """The objects of built-in model `what` (not linked to any collection)."""
    L = length * 1000
    nickel, zinc, black, steel = "nickel", "zinc", "black plastic", "stainless steel"
    if what == "hinge cup":  # turns with the door: -Y out through the door, +X inboard
        return [_cylinder("cup", 17.5, -11.5, 0, "Y", nickel),
                _cylinder("cup rim", 19.5, 0, 1.4, "Y", nickel),
                _box("cup wings", -6, 4, 0, 1.6, -26, 26, nickel, 0.5),
                _box("knuckle", -12, -2, 1, 9, -8, 8, nickel, 1.0)]
    if what == "hinge arm":  # stays on the plate
        return [_box("arm", -13.5, -3, 7, 50, -8.5, 8.5, nickel, 1.2),
                _box("arm cap", -14, -4, 24, 46, -7.5, 7.5, "brushed nickel", 1.5)]
    if what == "plate":  # +Y off the side panel, X along the depth, Z up
        return [_box("plate body", -17, 17, 0, 8.5, -9, 9, zinc, 1.0),
                _box("plate wings", -6, 6, 0, 2, -24, 24, zinc, 0.8)]
    if what == "runner cabinet":  # along +Y from the front end, X across, Z up
        return [_box("web", -3, -2, 0, L, -22.5, 22.5, zinc, 0.3)] + \
               [_box(f"lip {s}", -3, 3, 0, L, s * 22.5 - 0.6, s * 22.5 + 0.6, zinc, 0.3) for s in (-1, 1)]
    if what == "runner middle":
        return [_box("web", -0.6, 0.6, 0, L, -20, 20, zinc, 0.3)] + \
               [_box(f"track {s}", -1.5, 1.5, 0, L, s * 19 - 1.2, s * 19 + 1.2, zinc, 0.4) for s in (-1, 1)]
    if what == "runner drawer":
        return [_box("web", 1, 2, 0, L, -17.5, 17.5, zinc, 0.3),
                _box("front bracket", -2, 2, 0, 22, -17.5, 17.5, zinc, 0.6)] + \
               [_box(f"lip {s}", -2, 2, 0, L, s * 17.5 - 0.6, s * 17.5 + 0.6, zinc, 0.3) for s in (-1, 1)]
    if what == "under drawer":  # Woodwork's undermount: a bar centred on X, z -1..13, in the drawer
        return [_box("drawer member", -6, 6, 0, L - 10, 1, 12.5, zinc, 0.4),
                _box("locking device", -30, -6, 8, 60, 6, 12.5, "grey plastic", 1.5)]
    if what == "under cabinet":
        return [_box("cabinet profile", -7, 7, 10, L, -12, 1, zinc, 0.4)]
    if what == "under carriage":
        return [_box("carriage", -6.5, 6.5, 5, L - 20, -1, 1, zinc, 0.3)]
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
    pts = [obj.matrix_world @ Vector(c) for c in obj.bound_box]
    centre = sum(pts, Vector()) / 8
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
        holes = handle_holes(obj)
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
    ("hinge", "Hinge", ["HW hinge", "HW hinge crank *"]),
    ("plate", "Hinge plate", ["HW hinge plate"]),
    ("runner", "Side-mount runner", ["HW slide cabinet *", "HW slide middle *", "HW slide drawer *"]),
    ("under", "Undermount runner", ["HW slide under *"]),
    ("pull", "Pull", ["pull"]),
    ("knob", "Knob", ["knob"]),
]
KIND_LABEL = {k: label for k, label, _ in KINDS}

_HINGE = {"builtin": "hinge cup", "fit": "origin", "stay": {"builtin": "hinge arm"}}
BUILTIN_CHOICES = {
    "hinge": {"Simple hinge": {"HW hinge": _HINGE, "HW hinge crank *": _HINGE}},
    "plate": {"Simple plate": {"HW hinge plate": {"builtin": "plate", "fit": "origin"}}},
    "runner": {"Simple ball-bearing runner": {
        "HW slide cabinet *": {"builtin": "runner cabinet", "fit": "origin"},
        "HW slide middle *": {"builtin": "runner middle", "fit": "origin"},
        "HW slide drawer *": {"builtin": "runner drawer", "fit": "origin"}}},
    "under": {"Simple undermount runner": {"HW slide under *": {
        "builtin": "under drawer", "fit": "origin", "hand": "+x",
        "stay": {"builtin": "under cabinet"}, "half": {"builtin": "under carriage"}}}},
    "pull": {"Bar pull, stainless": {"pull": {"builtin": "bar pull", "fit": "origin"}},
             "Bar pull, black": {"pull": {"builtin": "bar pull black", "fit": "origin"}}},
    "knob": {"Round knob, stainless": {"knob": {"builtin": "knob", "fit": "origin"}},
             "Round knob, black": {"knob": {"builtin": "knob black", "fit": "origin"}}},
}


def kind_of(key):
    """Which dropdown a hardware key belongs to ("HW slide under 21 in" -> "under")."""
    k = key.lower().replace("_", " ")
    for word, kind in (("plate", "plate"), ("hinge", "hinge"), ("under", "under"), ("slide", "runner"),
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
    for part in [e] + [e[k] for k in ("stay", "half") if isinstance(e.get(k), dict)] + list(e.get("also", [])):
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
    for part in [e] + [e[k] for k in ("stay", "half") if isinstance(e.get(k), dict)] + list(e.get("also", [])):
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
            found.append(("standin", "Woodwork stand-in", "Keep Woodwork's plain stand-in"))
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
            chosen = BUILTIN_CHOICES[kind].get(value[8:], {})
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
    report = {"hardware": swap_hardware({"hardware": table}, base, scene)}
    if kinds is None or {"pull", "knob"} & set(kinds):
        pick = scene.handoff_pick
        where = pick.pulls_where if pick.is_property_set("pulls_where") else \
            load_library()["defaults"].get("pulls_where", "holes")
        report["pulls"] = place_pulls(scene, pull, knob, base, where)
    if bpy.data.objects.get(CONTROL) is not None:
        settings, _ = _looks_settings(scene)
        rig_fronts(settings, scene)
    scene.frame_set(frame)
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
    if draft.kind in ("pull", "knob") and draft.kind == "pull":
        e["cc_mm"] = draft.cc
    return e


DRAFT_KINDS = [("hinge", "Hinge", ""), ("plate", "Hinge plate", ""),
               ("runner cabinet", "Side runner: cabinet member", ""), ("runner middle", "Side runner: middle member", ""),
               ("runner drawer", "Side runner: drawer member", ""), ("under", "Undermount runner", ""),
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
    return any(s.material and _base_name(s.material.name).split("_")[0].lower() == "glass"
               for s in obj.material_slots)


def glass_kind(obj, default):
    name = _base_name(obj.name)
    for insert, kind in INSERT_KIND.items():
        if name.endswith(f"_{insert}_glass"):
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
# cups) and the runner length. It guesses: the pivot (the door's front face at the hinge edge),
# the opening angle and how far a drawer runs out. One control, "Handoff fronts" > open (0 to
# 1), drives them all; it is keyed closed-open-closed over 120 frames. Optional "fronts" in
# looks.json: {"door_angle_deg": 100, "drawer_open": 0.9, "frames": [1, 40, 80, 120]}.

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


def _drive(obj, path, index, ctrl, factor):
    obj.driver_remove(path, index)
    fc = obj.driver_add(path, index)
    d = fc.driver
    d.type = "SCRIPTED"
    v = d.variables.new()
    v.name = "open"
    v.type = "SINGLE_PROP"
    v.targets[0].id = ctrl
    v.targets[0].data_path = '["open"]'
    d.expression = f"open * {factor:.6f}"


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


def _rig_halves(scene, g, out, travel, ctrl):
    """A runner's carriage (a "half" part) runs out half as far as its drawer."""
    for extra in [o for o in scene.objects if o.get("handoff_front") == g.name and o.get("handoff_part") == "half"
                  and not o.get("handoff_rigged")]:
        f3, m3 = _hinge_pair(scene, _base_name(extra.name), extra.parent,
                             _frame(extra.matrix_world.translation, out, Vector((0, 0, 1))))
        _reparent(extra, m3)
        _drive(m3, "location", 1, ctrl, travel / 2)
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
    cfg = settings.get("fronts", {})
    angle = math.radians(float(cfg.get("door_angle_deg", 100)))
    share = float(cfg.get("drawer_open", 0.9))
    ctrl = _control(scene, cfg.get("frames", [1, 40, 80, 120]))
    groups = [o for o in (objects or scene.objects) if o.type == "EMPTY" and o.children
              and not o.get("handoff_rig") and stand_in(o) is None]
    doors, drawers, notes = [], [], []
    for g in groups:
        if g.get("handoff_rigged"):
            if "handoff_travel" in g:
                # hardware picked again after rigging: a new carriage still runs out half way
                _rig_halves(scene, g, Vector(g["handoff_out"]), g["handoff_travel"], ctrl)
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
            edge = max(p.dot(side) * sign for p in pts) * sign
            front = max(p.dot(out) for p in pts)
            pivot = centre + side * (edge - centre.dot(side)) + out * (front - centre.dot(out))
            fixed, moving = _hinge_pair(scene, _base_name(g.name), g.parent, _frame(pivot, out, axis))
            # the turn that swings the door's middle outward
            turn = Matrix.Rotation(0.3, 3, axis) @ (centre - pivot)
            turned = angle if turn.dot(out) > 0 else -angle
            _reparent(g, moving)
            # local Z of `fixed` is the hinge axis
            _drive(moving, "rotation_euler", 2, ctrl, turned)
            g["handoff_rigged"] = True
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
    bpy.context.view_layer.update()
    return {"doors": doors, "drawers": drawers, "control": CONTROL, "notes": notes}


def apply_all(path, scene=None):
    """Wood photos (when looks.json has looks), the picked hardware and pulls, glass, and the
    opening fronts. `path`: looks.json, or None to go without one."""
    scene = scene or bpy.context.scene
    settings, base = _settings(path) if path else ({}, "")
    if path and not scene.handoff_looks_path:
        scene.handoff_looks_path = path
    report = {}
    if settings.get("looks"):
        report["looks"] = apply_looks(path, list(scene.objects))
    report["glass"] = apply_glass(settings, scene)
    report["fronts"] = rig_fronts(settings, scene)
    report["hardware"] = apply_picker(scene)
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


CLASSES = (HANDOFF_OT_make_default, HANDOFF_OT_apply_looks, HANDOFF_OT_hardware, HANDOFF_OT_glass, HANDOFF_OT_fronts, HANDOFF_OT_all,
           HANDOFF_OT_open_model, HANDOFF_OT_try_draft, HANDOFF_OT_save_draft, HANDOFF_OT_delete_choice,
           HANDOFF_OT_keep_looks)


class HandoffPick(bpy.types.PropertyGroup):
    hinge: bpy.props.EnumProperty(name="Hinge", items=_choice_items("hinge"))
    plate: bpy.props.EnumProperty(name="Hinge plate", items=_choice_items("plate"))
    runner: bpy.props.EnumProperty(name="Side-mount runner", items=_choice_items("runner"))
    under: bpy.props.EnumProperty(name="Undermount runner", items=_choice_items("under"))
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
        col.operator(HANDOFF_OT_all.bl_idname, icon="CHECKMARK")
        col.separator()
        for cls, icon in ((HANDOFF_OT_apply_looks, "TEXTURE"), (HANDOFF_OT_glass, "MATERIAL"), (HANDOFF_OT_fronts, "ANIM")):
            col.operator(cls.bl_idname, icon=icon)
        ctrl = bpy.data.objects.get(CONTROL)
        if ctrl is not None and "open" in ctrl:
            col.separator()
            col.prop(ctrl, '["open"]', text="Open", slider=True)


class HANDOFF_PT_hardware(bpy.types.Panel):
    bl_label = "Hardware"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"
    bl_parent_id = "HANDOFF_PT_panel"

    def draw(self, context):
        pick = context.scene.handoff_pick
        col = self.layout.column()
        for kind, label, _ in KINDS:
            row = col.row(align=True)
            row.prop(pick, kind, text=label)
            if getattr(pick, kind).startswith("lib:"):
                row.operator(HANDOFF_OT_delete_choice.bl_idname, text="", icon="X").kind = kind
        col.prop(pick, "pulls_where")
        col.operator(HANDOFF_OT_hardware.bl_idname, icon="MODIFIER")
        col.operator(HANDOFF_OT_make_default.bl_idname, icon="PINNED")
        settings, _ = _looks_settings(context.scene)
        if settings.get("hardware"):
            col.operator(HANDOFF_OT_keep_looks.bl_idname, icon="BOOKMARKS")


class HANDOFF_PT_new(bpy.types.Panel):
    bl_label = "Line up a new model"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Handoff"
    bl_parent_id = "HANDOFF_PT_panel"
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
        col.prop(d, "lighten", slider=True)
        row = col.row(align=True)
        row.operator(HANDOFF_OT_try_draft.bl_idname, icon="PLAY")
        row.operator(HANDOFF_OT_save_draft.bl_idname, icon="FILE_TICK")


PANELS = (HANDOFF_PT_panel, HANDOFF_PT_hardware, HANDOFF_PT_new)


def register():
    bpy.utils.register_class(HandoffPrefs)
    bpy.utils.register_class(HandoffPick)
    bpy.utils.register_class(HandoffDraft)
    bpy.types.Scene.handoff_looks_path = bpy.props.StringProperty(
        name="looks.json", subtype="FILE_PATH", default="")
    bpy.types.Scene.handoff_pick = bpy.props.PointerProperty(type=HandoffPick)
    bpy.types.Scene.handoff_draft = bpy.props.PointerProperty(type=HandoffDraft)
    for cls in CLASSES + PANELS:
        bpy.utils.register_class(cls)


def unregister():
    for cls in reversed(CLASSES + PANELS):
        bpy.utils.unregister_class(cls)
    del bpy.types.Scene.handoff_draft
    del bpy.types.Scene.handoff_pick
    del bpy.types.Scene.handoff_looks_path
    bpy.utils.unregister_class(HandoffDraft)
    bpy.utils.unregister_class(HandoffPick)
    bpy.utils.unregister_class(HandoffPrefs)


if __name__ == "__main__":
    register()
