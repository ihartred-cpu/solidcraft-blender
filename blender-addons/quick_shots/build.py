"""Builds the Quick Shots scene: backdrop, lights, cameras and exposure around the cabinets."""

import math
import os
import random
import re
import tempfile

import bpy
import numpy as np
from mathutils import Vector

from . import subject
from .subject import direction

SCENE = "Quick Shots"
SENSOR = 36.0
LENS = 45.0
SIZES = {"DRAFT": (1280, 48), "GOOD": (1920, 160), "FINAL": (3840, 400)}
SHAPES = {"3:2": 3 / 2, "16:9": 16 / 9, "1:1": 1.0, "4:5": 4 / 5}

class Problem(Exception):
    """Something the user can fix; the message says what."""


# --- scene bookkeeping --------------------------------------------------------------------------

def existing(scene):
    """The Quick Shots scene that belongs to `scene` (or is `scene`)."""
    if scene.get("qs_scene"):
        return scene
    return next((s for s in bpy.data.scenes if s.get("qs_scene") and s.quick_shots.source == scene), None)


def copy_settings(a, b):
    for p in a.bl_rna.properties:
        if p.identifier in {"rna_type", "name", "source"} or p.is_readonly:
            continue
        setattr(b, p.identifier, getattr(a, p.identifier))


def remove(scene):
    """Deletes the scene and what we made for it. The cabinets are only linked, so they stay."""
    ours = [o for o in scene.objects if o.get("quick_shots")]
    holders = list(scene.collection.children_recursive)
    data = {o.data for o in ours if o.data}
    materials = {m for o in ours if o.type == "MESH" for m in o.data.materials if m and m.get("quick_shots")}
    for o in ours:
        bpy.data.objects.remove(o)
    for c in holders:
        if c.get("quick_shots"):
            bpy.data.collections.remove(c)
    world = scene.world
    bpy.data.scenes.remove(scene)
    for d in data:
        if d.users == 0:
            bpy.data.batch_remove([d])
    for m in materials:
        if m.users == 0:
            bpy.data.materials.remove(m)
    if world and world.get("quick_shots") and world.users == 0:
        bpy.data.worlds.remove(world)


def cameras(scene):
    cams = [o for o in scene.objects if o.type == "CAMERA" and not o.hide_render]
    return sorted(cams, key=lambda o: (o.get("qs_order", 99), o.name))


class Stage:
    """What every builder needs to know."""

    def __init__(self, scene, source):
        self.scene, self.source, self.s = scene, source, source.quick_shots
        self.notes = []
        self.collections = {}

    def collection(self, name):
        if name not in self.collections:
            c = bpy.data.collections.new(name)
            c["quick_shots"] = True
            self.scene.collection.children.link(c)
            self.collections[name] = c
        return self.collections[name]

    def add(self, name, data, collection):
        ob = bpy.data.objects.new(name, data)
        ob["quick_shots"] = True
        self.collection(collection).objects.link(ob)
        return ob

    def mesh(self, name, verts, faces, material, smooth=False):
        me = bpy.data.meshes.new(name)
        me.from_pydata([tuple(v) for v in verts], [], faces)
        me.materials.append(material)
        if smooth:
            me.polygons.foreach_set("use_smooth", [True] * len(me.polygons))
        return self.add(name, me, "Backdrop")

    def measure(self, all_parts):
        pts = np.concatenate([p.corners for p in all_parts])
        self.points = pts
        self.low, self.high = Vector(pts.min(0)), Vector(pts.max(0))
        size = self.high - self.low
        unit = self.source.unit_settings.scale_length or 1.0
        self.metre = 1.0 / unit
        if max(size) * unit > 60:  # nobody renders a 60 m cabinet run: the import was in mm
            self.metre = 1000.0
            self.notes.append("Sizes look like mm, treated as mm")
        self.mid = (self.low + self.high) / 2
        above = self.low.z / self.metre
        self.floor = 0.0 if 0 < above <= 2.3 else self.low.z
        if above > 0.3 and self.floor == 0.0:
            self.notes.append(f"Hangs {above * 1000:.0f} mm above the floor")
        self.height = self.high.z - self.floor
        self.radius = max(size.length / 2, 1e-6)

    def across(self, angle):
        """(min, max) of the cabinets measured along a horizontal direction."""
        d = self.points @ np.array(direction(angle))
        return float(d.min()), float(d.max())


# --- cameras ------------------------------------------------------------------------------------

def level_shot(stage, angle, eye, lens, aspect, margin=1.3):
    """A level camera (upright lines stay upright) that just fits the cabinets, using lens shift
    for the height, the way interiors are photographed. Returns (location, shift_y)."""
    back = np.array(direction(angle))
    right = np.array(direction(angle + math.pi / 2))
    p = stage.points
    x, y, z = p @ right, p[:, 2] - eye, p @ back  # z grows toward the camera
    tx = SENSOR / 2 / lens / margin
    ty = tx / aspect
    lo, hi = z.max() + stage.radius * 0.05, z.max() + stage.radius * 200
    for _ in range(60):
        cz = (lo + hi) / 2
        depth = cz - z
        fits_x = (x + depth * tx).min() >= (x - depth * tx).max()
        fits_y = (y / depth).max() - (y / depth).min() <= 2 * ty
        if fits_x and fits_y:
            hi = cz
        else:
            lo = cz
    depth = hi - z
    cx = ((x + depth * tx).min() + (x - depth * tx).max()) / 2
    v = (y / depth).max() + (y / depth).min()
    loc = Vector(right * cx + back * hi) + Vector((0, 0, eye))
    return loc, (v / 2) * lens / SENSOR


def aimed_shot(stage, toward, lens, aspect, margin=1.3):
    """A tilted camera that just fits the cabinets, looking from direction `toward`."""
    back = toward.normalized()
    right = Vector((0, 0, 1)).cross(back).normalized()
    up = back.cross(right)
    p = stage.points
    x, y, z = p @ np.array(right), p @ np.array(up), p @ np.array(back)
    tx = SENSOR / 2 / lens / margin
    ty = tx / aspect
    ax, bx = (x + z * tx).max(), (x - z * tx).min()
    ay, by = (y + z * ty).max(), (y - z * ty).min()
    cz = max((ax - bx) / (2 * tx), (ay - by) / (2 * ty))
    return right * ((ax + bx) / 2) + up * ((ay + by) / 2) + back * cz


def look_from(back):
    """Rotation of a camera or lamp whose -Z looks along -`back`, Y as near up as it goes."""
    return back.to_track_quat("Z", "Y").to_euler()


def clear_view(stage, point, toward, distance):
    """How much of the view of `point` is open, 0..1: rays from it and around it to the camera."""
    layer = stage.scene.view_layers[0]
    back = toward.normalized()
    right = Vector((0, 0, 1)).cross(back).normalized()
    up = back.cross(right)
    camera = point + back * distance
    step = 0.09 * stage.metre
    open_rays = 0.0
    spots = [(0, 0, 4), (1, 0, 1), (-1, 0, 1), (0, 1, 1), (0, -1, 1)]
    for a, b, weight in spots:
        start = point + right * a * step + up * b * step + back * 0.06 * stage.metre
        ray = camera - start
        if not stage.scene.ray_cast(layer.depsgraph, start, ray.normalized(), distance=ray.length)[0]:
            open_rays += weight
    return open_rays / sum(s[2] for s in spots)


def detail_target(stage, all_parts, toward, distance):
    """(point, what): the handle nearest the camera, or the near top corner of a front. Only what
    the camera can see counts, and a front that faces it beats one seen edge-on."""
    side = np.array(toward)
    fronts = [p for p in all_parts if subject.is_front(p)]

    def facing(center):
        if not fronts:
            return 0.0
        near = min(fronts, key=lambda p: float(np.linalg.norm(p.center - center)))
        axis = min(near.axes, key=lambda a: a[0])[1]
        return abs(float(axis @ side)) / (float(np.linalg.norm(axis)) or 1.0)

    def best(spots):
        """The highest score that is in clear view, else the least hidden."""
        ranked = sorted(spots, key=lambda s: -s[0])[:60]
        seen = [(clear_view(stage, Vector(p), toward, distance), score, p) for score, p in ranked]
        good = [s for s in seen if s[0] > 0.8]
        pick = max(good, key=lambda s: s[1]) if good else max(seen, key=lambda s: (s[0], s[1]))
        return pick[0], Vector(pick[2])

    metre = stage.metre
    handles = [p for p in all_parts if subject.HANDLE.search(p.name)]
    if handles:
        seen, point = best([(p.center @ side + 0.5 * p.center[2] + 1.5 * metre * facing(p.center), p.center)
                            for p in handles])
        if seen > 0.4:
            return point, "handle"
    spots = [(c @ side + 0.7 * c[2] + 1.5 * metre * facing(p.center), c)
             for p in fronts or all_parts for c in p.corners]
    return best(spots)[1], "corner"


def clear_views(stage, points, camera):
    """Which of `points` can be seen from `camera`, as a list of true and false."""
    scene, layer = stage.scene, stage.scene.view_layers[0]
    clear = []
    for p in points:
        ray = camera - Vector(p)
        start = Vector(p) + ray.normalized() * 0.004 * stage.metre
        clear.append(not scene.ray_cast(layer.depsgraph, start, ray.normalized(), distance=ray.length)[0])
    return clear


def openness(stage, points, camera):
    """The share of `points` that nothing stands in front of, seen from `camera`."""
    return sum(clear_views(stage, points, camera)) / len(points)


def has_room(stage, place):
    """Can a camera stand at `place`? Not close to anything, and not under a shelf or a cabinet's top:
    the view may be clear from inside an open wall cabinet, but the tour can't fly in there."""
    scene, metre = stage.scene, stage.metre
    depsgraph = scene.view_layers[0].depsgraph
    if scene.ray_cast(depsgraph, place, Vector((0, 0, 1)), distance=1.5 * metre)[0]:
        return False
    rays = (Vector((x, y, z)) for x in (-1, 0, 1) for y in (-1, 0, 1) for z in (-1, 0, 1) if x or y or z)
    if any(scene.ray_cast(depsgraph, place, d.normalized(), distance=0.15 * metre)[0] for d in rays):
        return False
    # and a way in from the middle of the room, a little wider than the camera
    way = Vector(stage.mid) + direction(stage.view) * 2 * stage.radius - place
    way.z = 0.0
    beside = Vector((-way.y, way.x, 0)).normalized() * 0.15 * metre
    return not any(scene.ray_cast(depsgraph, place + b, way.normalized(), distance=way.length)[0]
                   for b in (beside, -beside))


def tilted(angle, pitch):
    toward = direction(angle) * math.cos(math.radians(pitch))
    toward.z = math.sin(math.radians(pitch))
    return toward


def span(part, axis):
    d = part.corners @ axis
    return float(d.min()), float(d.max())


class DrawerBox:
    """A drawer that has slid open: its front, its box and the way out."""

    def __init__(self, move, sides, across, out):
        up = np.array((0.0, 0.0, 1.0))
        self.out, self.across = Vector(out), Vector(across)
        self.front, self.rise = span(move.closed, across), span(move.closed, up)
        self.left, self.right = sides[0][1][1], sides[-1][1][0]  # the inside faces
        self.outer = sides[0][1][0], sides[-1][1][1]
        self.wide = self.outer[1] - self.outer[0]
        self.depth, h = sides[0][2], sides[0][3]
        self.low, self.tall = h[0], h[1] - h[0]
        self.travel = float(np.linalg.norm(move.shift))
        self.reach = min(self.depth[1] - self.depth[0], self.travel)  # how much of the box is out
        self.back = self.depth[1] - self.travel  # the box's front end when shut
        self.waits, self.slides, self.share, self.reach_share, self.rank = False, [], 1.0, 1.0, 0

    def holds(self, p, spare):
        """Does `p` belong with this drawer, seen from the front?"""
        return (self.front[0] - spare < p.dot(self.across) < self.front[1] + spare
                and self.rise[0] - spare / 2 < p.z < self.rise[1] + spare / 2)

    def over(self, other):
        """Is it in the same stack as `other`?"""
        a, b = self.front, other.front
        return (self.out.dot(other.out) > 0.99 and abs(self.back - other.back) < 0.3 * (a[1] - a[0])
                and min(a[1], b[1]) - max(a[0], b[0]) > 0.6 * min(a[1] - a[0], b[1] - b[0]))

    def side(self, hand):
        """The foot of the box's outer face on that side, at the cabinet's front."""
        return self.across * self.outer[1 if hand > 0 else 0] + self.out * self.back

    def settle(self, stack, shut, stage):
        """Its place in the stack, how far it comes out for the camera, and what stands above it."""
        self.rank = sum(c.over(self) and c.low < self.low for c in stack)
        long = self.depth[1] - self.depth[0]
        if self.slides:  # one that is only part way out, to make steps, may go further
            self.reach_share = min(max(1.0, 0.85 * long / self.travel), 2.5)
            self.reach = min(long, self.travel * self.reach_share)
        self.shut = shut

    def edge(self, hand, stage):
        """The front edge of the top above this drawer, at its corner when that's near."""
        metre, across, out = stage.metre, np.array(self.across), np.array(self.out)
        x = self.outer[1 if hand > 0 else 0]
        best = (self.rise[1], self.back, x)
        for p in self.shut:
            a, d, z = span(p, across), span(p, out), span(p, np.array((0.0, 0.0, 1.0)))
            if (a[0] - 0.03 * metre < x < a[1] + 0.03 * metre and abs(d[1] - self.back) < 0.12 * metre
                    and best[0] < z[1] < self.rise[1] + 0.25 * metre):
                end = a[1] if hand > 0 else a[0]
                best = (z[1], d[1], end if abs(end - x) < 0.3 * metre else x)
        return self.across * (best[2] - hand * 0.03 * metre) + self.out * (best[1] - 0.03 * metre) \
            + Vector((0, 0, best[0] - 0.03 * metre))

    def appeal(self, stage, view):
        """Which drawer to visit: a deep, wide one at a height people look into, near the end of the run."""
        middle = self.across * sum(self.outer) / 2 + self.out * self.back
        off = abs((middle - stage.mid).dot(self.across)) / stage.radius
        return ((self.reach + 0.5 * min(self.wide, 0.9 * stage.metre)) / stage.metre + 0.4 * off
                + 0.8 * self.out.dot(direction(view)) - 1.5 * max(0.0, (self.low - stage.floor) / stage.metre - 1.1)
                - max(0.0, 0.35 - (self.low - stage.floor) / stage.metre))

    def hands(self, stage, view):
        """The sides to see it from, the one nearer the end of the run first."""
        middle = self.across * sum(self.outer) / 2
        first = 1 if (middle - Vector(stage.mid)).dot(self.across) >= 0 else -1
        return first, -first


def drawer_boxes(closed, opened, metre):
    """The drawers that slide open and have a box behind their front."""
    up, boxes = np.array((0.0, 0.0, 1.0)), []
    for m in subject.opening(closed, opened, metre):
        if not m.slides or abs(m.shift[2]) > 0.05 * np.linalg.norm(m.shift):
            continue
        out = m.shift / np.linalg.norm(m.shift)
        across = np.cross(up, out)
        f_lo, f_hi = span(m.closed, across)
        z_lo, z_hi = span(m.closed, up)
        # the sides of the box: they slide along with the front and stand behind it
        sides = []
        for a, b in zip(closed, opened):
            if np.linalg.norm((b.center - a.center) - m.shift) > 0.002 * metre:
                continue
            w, d, h = span(b, across), span(b, out), span(b, up)
            if (w[1] - w[0] < 0.03 * metre and d[1] - d[0] > 0.2 * metre and h[1] - h[0] > 0.05 * metre
                    and f_lo < sum(w) / 2 < f_hi and z_lo < sum(h) / 2 < z_hi):
                sides.append((sum(w) / 2, w, d, h))
        if len(sides) >= 2:
            boxes.append(DrawerBox(m, sorted(sides, key=lambda s: s[0]), across, out))
    return boxes


def drawer_target(stage, closed, opened, distance):
    """(point, direction to the camera, distance) for the box of an open drawer, or None. The camera stands
    over the open drawer and looks down into it, so the picture shows the bottom, the sides and the front's
    top edge. `distance` is the one that shows half a metre side to side; a wide box gets more."""
    metre, up = stage.metre, np.array((0.0, 0.0, 1.0))
    aspect = SHAPES[stage.s.shape]
    found = []
    drawers = [m for m in subject.opening(closed, opened, metre) if m.slides]
    for box in drawer_boxes(closed, opened, metre):
        out, across, angle = np.array(box.out), np.array(box.across), math.atan2(box.out.y, box.out.x)
        (f_lo, f_hi), (z_lo, z_hi) = box.front, box.rise
        left, right, d, h, reach = box.left, box.right, box.depth, (box.low, box.low + box.tall), box.reach

        def at(a, b, z):
            return across * (left + (right - left) * a) + out * (d[1] - reach * b) + up * (h[0] + (h[1] - h[0]) * z)
        rows = (0.1, 0.25, 0.4, 0.55, 0.7, 0.85)
        bottom = [at(a, b, 0.2) for b in rows for a in (0.15, 0.5, 0.85)]
        for pitch in (46, 54, 38):
            low = math.radians(pitch)
            for hand in (-1, 1):
                for yaw, like in ((20, 1.0), (28, 0.97), (38, 0.92)):
                    toward = tilted(angle + hand * math.radians(yaw), pitch)
                    # how much of the bottom shows: the drawer above may cover the back of it
                    clear = clear_views(stage, bottom, Vector(at(0.5, 0.3, 0.5)) + toward * distance * 1.5)
                    seen = sum(clear) / len(clear)
                    back = max((b for i, b in enumerate(rows) if sum(clear[i * 3:i * 3 + 3]) > 1), default=0)
                    target = at(0.5, back / 2, 0.35)
                    tall = back * reach * math.sin(low) + (z_hi - z_lo) * math.cos(low)
                    width = min(max((f_hi - f_lo) * 1.35, tall * aspect * 1.35, 0.4 * metre), 1.5 * metre)
                    near = float(target @ np.array(direction(stage.view))) / stage.radius
                    away = distance * width / (0.5 * metre)
                    if not has_room(stage, Vector(target) + toward * away):
                        like *= 0.1
                    found.append((seen * like * reach / metre + 0.01 * near, seen, target, toward, away))
    if not found:
        return None, "no drawer has a box behind its front" if drawers else "no drawer slides open"
    best = max(found, key=lambda f: f[0])
    if best[1] < 0.3:
        return None, "every drawer is hidden behind something"
    return (Vector(best[2]), best[3], best[4]), ""


def inside_target(stage, closed, opened, distance):
    """(point, direction to the camera, distance) for the inside of an open cabinet, or None: where a shelf meets
    the side the door hangs on, near a hinge when there is one."""
    metre, up = stage.metre, np.array((0.0, 0.0, 1.0))
    found = []
    still = [b for a, b in zip(closed, opened) if np.linalg.norm(b.center - a.center) < 0.001 * metre]
    hinges = [p for p in opened if re.search("hinge", p.name, re.I)]
    doors = [m for m in subject.opening(closed, opened, metre) if not m.slides]
    for m in doors:
        # the edge that stays put is the one it hangs on
        travel = np.linalg.norm(m.open.corners - m.closed.corners, axis=1)
        order = np.argsort(travel)
        hung, free = m.closed.corners[order[:4]].mean(0), m.closed.corners[order[4:]].mean(0)
        along = (free - hung) * (1, 1, 0)
        wide = float(np.linalg.norm(along))
        if wide < 0.1 * metre:
            continue  # a flap, or a lid
        along /= wide
        out = np.cross(up, along)
        if out @ m.shift < 0:
            out = -out
        hand = 1 if np.cross(up, out) @ along > 0 else -1
        edge, plane = float(hung @ along), span(m.closed, out)[0]
        z_lo, z_hi = span(m.closed, up)
        shelves = []
        for p in still:
            h, w, d = span(p, up), span(p, along), span(p, out)
            if (h[1] - h[0] < 0.05 * metre and w[1] - w[0] > 0.15 * metre and d[1] - d[0] > 0.15 * metre
                    and z_lo + 0.08 * metre < h[1] < z_hi - 0.08 * metre
                    and w[0] < edge + 0.1 * metre and w[1] > edge + 0.1 * metre and d[1] < plane + 0.01 * metre
                    and d[1] > plane - 0.2 * metre):
                shelves.append((h[1], d[1], w[0]))
        near = [float(p.center[2]) for p in hinges
                if abs(p.center @ along - edge) < 0.1 * metre and abs(p.center @ out - plane) < 0.12 * metre
                and z_lo < p.center[2] < z_hi]
        for z, lip, start in shelves or [(None, plane, edge + 0.02 * metre)]:
            if z is None and not near:
                continue
            hinge = min(near, key=lambda h: abs(h - (z if z is not None else (z_lo + z_hi) / 2))) if near else None
            close = hinge is not None and (z is None or abs(hinge - z) < 0.2 * metre)
            level = hinge if z is None else (z + hinge) / 2 if close else z + 0.04 * metre

            def at(a, b, c):
                return along * a + out * b + up * c
            target = at(start + 0.1 * metre, lip - 0.05 * metre, level)
            show = [at(start + 0.004 * metre, lip - t * metre, level + k * metre)
                    for t in (0.03, 0.12, 0.22) for k in (-0.07, 0.07)]  # the side
            if z is not None:
                show += [at(start + t * metre, lip - 0.02 * metre, z) for t in (0.04, 0.12, 0.2)]
            angle = math.atan2(out[1], out[0])
            for yaw, like in ((32, 1.0), (24, 0.95), (42, 0.95), (14, 0.8)):
                for pitch in (14, 24):
                    toward = tilted(angle + hand * math.radians(yaw), pitch)
                    seen = openness(stage, show, Vector(target) + toward * distance)
                    # a shelf and a hinge in one picture beat either alone; a comfortable height helps
                    extra = 0.5 * (z is not None) + 0.4 * close - 0.1 * abs(level - stage.floor - 1.2 * metre) / metre
                    found.append((seen * like + extra * seen, seen, target, toward))
    if not doors:
        return None, "no door swings open"
    if not found:
        return None, "no shelf or hinge behind a door"
    best = max(found, key=lambda f: (f[1] >= 0.75, f[0]))
    if best[1] < 0.6:
        return None, "every cabinet is hidden behind something"
    return (Vector(best[2]), best[3], distance), ""


def eye_level(stage):
    """Standing height for tall cabinets, a little lower for base units, never far above the top."""
    return stage.floor + min(1.5 * stage.metre, 0.55 * stage.height + 0.75 * stage.metre, 4 * stage.height)


def make_cameras(stage, all_parts, moves):
    s, metre = stage.s, stage.metre
    aspect = SHAPES[s.shape]
    lens = LENS
    eye = eye_level(stage)
    front = stage.front
    base, swing = front, math.radians(38)
    if len(stage.corner) == 1:  # an L: stay in the open quarter between the two runs
        base, swing = front + stage.corner[0] / 2, math.radians(20)
    elif len(stage.corner) == 2:  # a U: look in through the opening
        swing = math.radians(18)
    stage.left, stage.right = base - swing, base + swing
    # where a camera may stand, whichever shots are on: walls keep clear of these
    stage.stands = [level_shot(stage, a, eye, lens, aspect)[0] for a in (front, stage.left, stage.right)]
    stage.scene["qs_view"], stage.scene["qs_swing"] = base, swing
    order = 0

    def camera(name, loc, rot, focal, shift=0.0):
        nonlocal order
        order += 1
        data = bpy.data.cameras.new(name)
        data.lens, data.sensor_width, data.sensor_fit = focal, SENSOR, "HORIZONTAL"
        data.shift_y = shift
        ob = stage.add(name, data, "Cameras")
        ob.location, ob.rotation_euler = loc, rot
        ob["qs_order"] = order
        data.display_size = stage.radius * 0.15
        if moves:
            ob["qs_frame"] = moves[0]
        return ob

    def level(name, angle):
        loc, shift = level_shot(stage, angle, eye, lens, aspect)
        return camera(name, loc, look_from(direction(angle)), lens, shift)

    if "FRONT" in s.shots:
        level("Front", front)
    if "LEFT" in s.shots:
        level("Three-quarter left", stage.left)
    if "RIGHT" in s.shots:
        level("Three-quarter right", stage.right)
    if "HIGH" in s.shots:
        toward = direction(base + swing * 0.7) * math.cos(math.radians(38))
        toward.z = math.sin(math.radians(38))
        far = lens * 1.6  # looking down through a wide lens makes tall cabinets splay
        camera("From above", aimed_shot(stage, toward, far, aspect), look_from(toward), far)
    if "DETAIL" in s.shots:
        yaw = stage.right if s.shots & {"LEFT"} else stage.left
        toward = direction(front + subject.wrap(yaw - front) * 0.8) * math.cos(math.radians(16))
        toward.z = math.sin(math.radians(16))
        width = min(0.5 * metre, 1.2 * stage.radius)  # what the frame shows, side to side
        focal = 85.0
        target, what = detail_target(stage, all_parts, toward, width * focal / SENSOR)
        ob = camera("Close-up", target + toward * (width * focal / SENSOR), look_from(toward), focal)
        ob.data.dof.use_dof = True
        ob.data.dof.focus_distance = width * focal / SENSOR
        # the f-number that blurs like f/4 does on a real half-metre close-up, at any scene scale
        ob.data.dof.aperture_fstop = 4.0 * (0.5 * metre / width) / metre
        stage.notes.append(f"Close-up aims at a {what}")
    if "OPEN" in s.shots:
        if moves:
            ob = level("Doors open", stage.right)
            stage.scene.frame_set(moves[1])
            stage.scene.view_layers[0].update()
            closed = stage.points  # refit with the doors out
            opened = subject.parts(stage.scene.view_layers[0].depsgraph, skip_ground=True)
            stage.points = np.concatenate([p.corners for p in opened] + [closed])
            ob.location, ob.data.shift_y = level_shot(stage, stage.right, eye, lens, aspect)
            stage.points = closed
            stage.scene.frame_set(moves[0])
            ob["qs_frame"] = moves[1]
            stage.notes.append(f"Doors furthest open at frame {moves[1]}")
        else:
            stage.notes.append("Doors open skipped: nothing is animated")
    for key, name, aim, width, stops in (("DRAWER", "Drawer detail", drawer_target, 0.5, 0.0),
                                         ("INSIDE", "Interior detail", inside_target, 0.45, 0.9)):
        if key not in s.shots:
            continue
        if not moves:
            stage.notes.append(f"{name} skipped: nothing is animated")
            continue
        layer = stage.scene.view_layers[0]
        stage.scene.frame_set(moves[1])
        layer.update()
        opened = subject.parts(layer.depsgraph, skip_ground=s.setting == "NONE")
        focal, width = 70.0, width * metre
        found, why = aim(stage, all_parts, opened, width * focal / SENSOR)
        stage.scene.frame_set(moves[0])
        layer.update()
        if not found:
            stage.notes.append(f"{name} skipped: {why}")
            continue
        target, toward, distance = found
        ob = camera(name, target + toward * distance, look_from(toward), focal)
        ob["qs_frame"] = moves[1]
        ob["qs_stops"] = stops  # it's dark inside a cabinet: a longer exposure, as a photographer would
        ob.data.dof.use_dof = True
        ob.data.dof.focus_distance = distance
        ob.data.dof.aperture_fstop = 8.0 / metre  # sharp from the front edge to the hinge, soft beyond
    cams = cameras(stage.scene)
    if not cams:
        raise Problem("Pick at least one shot (the ones with open doors need an animation)")
    reach = max((Vector(c.location) - stage.mid).length for c in cams) + 40 * stage.radius
    for c in cams:
        c.data.clip_start, c.data.clip_end = stage.radius * 0.01, reach + 60 * metre
    stage.scene.camera = cams[0]
    stage.stands += [Vector(c.location) for c in cams]


# --- backdrop -----------------------------------------------------------------------------------

def _material(name, color, roughness):
    m = bpy.data.materials.new(name)
    m["quick_shots"] = True
    m.use_nodes = True
    bsdf = next(n for n in m.node_tree.nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Base Color"].default_value = (*color, 1)
    bsdf.inputs["Roughness"].default_value = roughness
    return m, bsdf


def oak_floor(metre, angle):
    """Plain oak boards 180 mm wide, running toward the viewer."""
    m, bsdf = _material("Quick Shots oak floor", (0.4, 0.27, 0.16), 0.42)
    nt = m.node_tree
    new, link = nt.nodes.new, nt.links.new
    geo, turn = new("ShaderNodeNewGeometry"), new("ShaderNodeMapping")
    turn.inputs["Rotation"].default_value[2] = -angle
    turn.inputs["Scale"].default_value = (1 / metre,) * 3
    link(geo.outputs["Position"], turn.inputs["Vector"])
    boards = new("ShaderNodeTexBrick")
    boards.offset, boards.offset_frequency = 0.37, 2
    for key, value in {"Scale": 1.0, "Brick Width": 1.9, "Row Height": 0.18, "Mortar Size": 0.0012,
                       "Mortar Smooth": 0.3, "Bias": 0.0}.items():
        boards.inputs[key].default_value = value
    boards.inputs["Color1"].default_value = (0.46, 0.31, 0.185, 1)
    boards.inputs["Color2"].default_value = (0.33, 0.215, 0.125, 1)
    boards.inputs["Mortar"].default_value = (0.09, 0.055, 0.03, 1)
    link(turn.outputs["Vector"], boards.inputs["Vector"])
    stretch, grain = new("ShaderNodeMapping"), new("ShaderNodeTexNoise")
    stretch.inputs["Scale"].default_value = (2.0, 45.0, 1.0)
    grain.inputs["Scale"].default_value, grain.inputs["Detail"].default_value = 1.5, 6.0
    link(turn.outputs["Vector"], stretch.inputs["Vector"])
    link(stretch.outputs["Vector"], grain.inputs["Vector"])
    shade = new("ShaderNodeMapRange")
    shade.inputs["From Min"].default_value, shade.inputs["From Max"].default_value = 0.3, 0.7
    shade.inputs["To Min"].default_value, shade.inputs["To Max"].default_value = 0.72, 1.12
    link(grain.outputs[0], shade.inputs["Value"])
    mix = new("ShaderNodeVectorMath")
    mix.operation = "MULTIPLY"
    link(boards.outputs["Color"], mix.inputs[0])
    link(shade.outputs["Result"], mix.inputs[1])
    link(mix.outputs[0], bsdf.inputs["Base Color"])
    return m


def studio(stage, material, reach):
    """A seamless sweep: floor curving up into a wall that wraps around behind the cabinets."""
    r_in = max(reach * 1.15, stage.radius * 3.2)
    bend = r_in * 0.35
    tall = max(stage.height * 3, r_in * 1.1)
    c = Vector((stage.mid.x, stage.mid.y, stage.floor))
    profile = [(0.0, 0.0), (r_in * 0.6, 0.0), (r_in, 0.0)]
    profile += [(r_in + bend * math.sin(a), bend * (1 - math.cos(a)))
                for a in (math.pi / 2 * i / 16 for i in range(1, 17))]
    profile.append((r_in + bend, bend + tall))
    n, open_half = 72, math.radians(65)  # open behind the cameras, so the backdrop can't box them in
    verts, faces = [], []
    for i in range(n + 1):
        a = stage.view + open_half + (2 * math.pi - 2 * open_half) * i / n
        d = direction(a)
        verts += [c + d * r + Vector((0, 0, h)) for r, h in profile]
    k = len(profile)
    for i in range(n):
        for j in range(k - 1):
            a, b = i * k + j, (i + 1) * k + j
            faces.append((a, a + 1, b + 1, b) if j else (a, a + 1, b + 1))
    stage.mesh("Backdrop", verts, faces, material, smooth=True).visible_shadow = False  # don't block the sun
    # the floor of the open side
    far = r_in * 3
    e1, e2 = direction(stage.view - open_half), direction(stage.view + open_half)
    front = direction(stage.view)
    stage.mesh("Backdrop floor", [c, c + e1 * far, c + front * far * 1.5, c + e2 * far], [(0, 1, 2, 3)], material)


def slab(stage, name, origin, u, v, material, hole=None):
    """A flat wall spanned by u and v from origin, with an optional rectangular hole
    (u0, u1, v0, v1 in 0..1)."""
    if hole is None:
        ob = stage.mesh(name, [origin, origin + u, origin + u + v, origin + v], [(0, 1, 2, 3)], material)
        # one texture tile a metre, for materials that go by the UV map
        layer = ob.data.uv_layers.new(name="UVMap")
        a, b = u.length / stage.metre, v.length / stage.metre
        for loop, uv in zip(layer.data, ((0, 0), (a, 0), (a, b), (0, b))):
            loop.uv = uv
        return ob
    u0, u1, v0, v1 = hole
    grid = [origin + u * a + v * b for b in (0, v0, v1, 1) for a in (0, u0, u1, 1)]
    faces = [(j * 4 + i, j * 4 + i + 1, j * 4 + i + 5, j * 4 + i + 4)
             for j in range(3) for i in range(3) if (i, j) != (1, 1)]
    return stage.mesh(name, grid, faces, material)


def box(stage, name, a, b, material):
    """An upright box from corner a to corner b, square to the direction stage.front."""
    d, r = direction(stage.front), direction(stage.front + math.pi / 2)
    span = b - a
    du, dv, h = r * span.dot(r), d * span.dot(d), Vector((0, 0, span.z))
    v = [a, a + du, a + du + dv, a + dv]
    v += [p + h for p in v]
    return stage.mesh(name, v, [(0, 1, 2, 3), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)],
                      material)


def room(stage, wall):
    """Floor, a wall behind every run of cabinets, baseboards beside them."""
    metre = stage.metre
    tall = max(3.2 * metre, stage.height * 1.8)
    up = Vector((0, 0, tall))
    gap = 0.001 * metre
    front = stage.front
    # extents along right (r) and front (d) of a frame turned to the cabinets
    far = max((p - stage.mid).length for p in stage.stands)
    lo_r, hi_r = stage.across(front + math.pi / 2)
    lo_d, hi_d = stage.across(front)
    r, d = direction(front + math.pi / 2), direction(front)
    base = Vector((0, 0, stage.floor))
    left, right = lo_r - far * 1.6, hi_r + far * 1.6
    toward = hi_d + far * 2.0
    walls_on = {round(math.degrees(a)) // 90 for a in stage.corner}  # +1: on its left end, -1: right end
    if 1 in walls_on:
        left = lo_r - gap
    if -1 in walls_on:
        right = hi_r + gap
    back = lo_d - gap
    stage.room_d = back
    floor = stage.s.floor_material or oak_floor(metre, front)
    slab(stage, "Floor", base + r * left + d * back, r * (right - left), d * (toward - back), floor)
    slab(stage, "Back wall", base + r * left + d * back, r * (right - left), up, wall)
    if 1 in walls_on:
        slab(stage, "Left wall", base + r * left + d * back, d * (toward - back), up, wall)
    if -1 in walls_on:
        slab(stage, "Right wall", base + r * right + d * back, d * (toward - back), up, wall)
    trim, _ = _material("Quick Shots baseboard", (0.75, 0.74, 0.72), 0.35)
    depth, high = 0.014 * metre, 0.09 * metre
    if stage.low.z - stage.floor > high:  # wall cabinets: the baseboard runs through
        spans = [(left, right)]
    else:
        spans = [(left, lo_r - gap), (hi_r + gap, right)]
    for i, (a, b) in enumerate(spans):
        if b - a > 0.02 * metre:
            box(stage, f"Baseboard {i + 1}", base + r * a + d * back,
                base + r * b + d * (back + depth) + Vector((0, 0, high)), trim)
    stage.free_side = 1 if 1 not in walls_on else (-1 if -1 not in walls_on else 0)


# --- lights -------------------------------------------------------------------------------------

def area(stage, name, loc, target, size, watts, color=(1, 1, 1)):
    data = bpy.data.lights.new(name, "AREA")
    data.shape, data.size, data.energy, data.color = "DISK", size, watts, color
    ob = stage.add(name, data, "Lights")
    ob.location = loc
    ob.rotation_euler = look_from(Vector(loc) - Vector(target))
    ob.visible_camera = False
    return ob


def set_world(stage, color, strength):
    w = bpy.data.worlds.new("Quick Shots")
    w["quick_shots"] = True
    w.use_nodes = True
    nt = w.node_tree
    nt.nodes.clear()
    out, bg = nt.nodes.new("ShaderNodeOutputWorld"), nt.nodes.new("ShaderNodeBackground")
    bg.inputs["Color"].default_value = (*color, 1)
    bg.inputs["Strength"].default_value = strength
    nt.links.new(bg.outputs[0], out.inputs["Surface"])
    stage.scene.world = w


def around(stage, degrees, out, height):
    """A point `out` radii from the middle, `degrees` to the viewer's right of the front."""
    a = stage.view + math.radians(degrees)
    return stage.mid + direction(a) * stage.radius * out + Vector((0, 0, stage.radius * height))


def in_room(stage, loc):
    """Keeps a light on the room's side of the back wall."""
    d = getattr(stage, "room_d", None)
    if d is None:
        return loc
    n = direction(stage.front)
    return loc + n * max(0.0, d + 0.25 * stage.radius - loc.dot(n))


def soft_lights(stage):
    k = stage.radius ** 2  # same brightness on the cabinets whatever their size
    area(stage, "Key", around(stage, -42, 3.2, 2.2), stage.mid, stage.radius * 2.2, 420 * k)
    area(stage, "Fill", around(stage, 55, 3.6, 0.9), stage.mid, stage.radius * 3.2, 110 * k)
    area(stage, "Top", in_room(stage, around(stage, 0, 0.6, 3.2)), stage.mid, stage.radius * 2.4, 150 * k)
    set_world(stage, (0.95, 0.97, 1.0), 0.35)


def bright_lights(stage):
    """Catalogue light: broad and even from both sides, next to no shadow."""
    k = stage.radius ** 2
    for name, degrees in (("Left", -50), ("Right", 50)):
        area(stage, name, around(stage, degrees, 3.4, 1.4), stage.mid, stage.radius * 3.6, 260 * k)
    area(stage, "Top", in_room(stage, around(stage, 0, 0.8, 3.2)), stage.mid, stage.radius * 3.0, 200 * k)
    set_world(stage, (1, 1, 1), 0.8)


def dappled_lights(stage):
    """Sun through leaves. The leaves are out of shot; only their shadow shows."""
    side = getattr(stage, "free_side", 1) or 1
    lift = math.radians(36)
    off = math.radians(22 if stage.corner else 48)  # both runs of an L need sun
    to_sun = direction(stage.view - side * off) * math.cos(lift) + Vector((0, 0, math.sin(lift)))
    leaf, _ = _material("Quick Shots leaves", (0.1, 0.2, 0.05), 0.8)
    u = to_sun.cross(Vector((0, 0, 1))).normalized()
    v = u.cross(to_sun)
    center = stage.mid + to_sun * stage.radius * 2.6
    rng = random.Random(7)  # the same leaves every time
    verts, faces = [], []
    size = stage.radius * 0.14
    if size > 0.075 * stage.metre:  # real leaves by a small cabinet, bigger ones by a long run
        size = max(0.075 * stage.metre, stage.radius * 0.055)
    # soft edges about a third of a leaf wide, however far off the leaves are
    sunlight(stage, to_sun, 6.0, (1.0, 0.93, 0.82), math.degrees(0.35 * size / (stage.radius * 2.6)))
    reach = stage.radius * 2.4
    for _ in range(int(min(9000, 1.1 * (2 * reach) ** 2 / (size * size)) / 12)):  # twigs of 12
        x, y, bend = rng.uniform(-reach, reach), rng.uniform(-reach, reach), rng.uniform(0, 6.28)
        for i in range(12):
            a = bend + (0.9 if i % 2 else -0.9) + rng.uniform(-0.3, 0.3)
            px, py = x + math.cos(bend) * size * 0.75 * i, y + math.sin(bend) * size * 0.75 * i
            n = len(verts)
            long, wide = size * rng.uniform(0.8, 1.3), size * rng.uniform(0.25, 0.4)
            for along, off in ((0, 0), (0.3, 0.8), (0.6, 0.9), (1, 0), (0.6, -0.9), (0.3, -0.8)):
                ex = px + math.cos(a) * long * along - math.sin(a) * wide * off
                ey = py + math.sin(a) * long * along + math.cos(a) * wide * off
                verts.append(center + u * ex + v * ey)
            faces.append(tuple(range(n, n + 6)))
    only_shadow(stage.mesh("Leaves", verts, faces, leaf))
    k = stage.radius ** 2
    set_world(stage, (0.82, 0.9, 1.0), 0.7)
    area(stage, "Sky fill", around(stage, side * 30, 3.6, 1.8), stage.mid, stage.radius * 3.0, 80 * k, (0.93, 0.97, 1))


def sunlight(stage, to_sun, strength, color, spread):
    data = bpy.data.lights.new("Sun", "SUN")
    data.angle, data.energy, data.color = math.radians(spread), strength, color
    sun = stage.add("Sun", data, "Lights")
    sun.rotation_euler = look_from(to_sun)
    sun.location = stage.mid + to_sun * stage.radius * 5


def only_shadow(ob):
    ob.visible_camera = ob.visible_glossy = ob.visible_diffuse = ob.visible_transmission = False
    ob.display_type = "WIRE"


def drama_lights(stage):
    k = stage.radius ** 2
    area(stage, "Key", around(stage, -52, 3.0, 1.6), stage.mid, stage.radius * 0.9, 420 * k, (1, 0.93, 0.84))
    area(stage, "Edge", in_room(stage, around(stage, 105, 2.8, 2.0)), stage.mid, stage.radius * 0.8, 130 * k,
         (0.8, 0.9, 1.0))
    set_world(stage, (0.6, 0.7, 1.0), 0.045)


def window_lights(stage, evening, wall):
    """Sun through a window: a real wall with a window in a room, an unseen one anywhere else."""
    metre, front = stage.metre, stage.front
    side = getattr(stage, "free_side", 1) or 1  # +1: the viewer's left
    yaw = -side * math.radians(62)
    lift = math.radians(17 if evening else 27)
    to_sun = direction(front + yaw) * math.cos(lift) + Vector((0, 0, math.sin(lift)))
    sunlight(stage, to_sun, *((5.0, (1.0, 0.76, 0.52)) if evening else (6.0, (1.0, 0.93, 0.83))), 1.4)

    r, d = direction(front + math.pi / 2), direction(front)
    seen = hasattr(stage, "room_d") and getattr(stage, "free_side", 1) != 0
    lo, hi = stage.across(front + math.pi / 2)
    out = -side  # along r: the window wall is on the viewer's left when side is +1
    edge = lo if out < 0 else hi
    cam_out = max([(p.dot(r) - edge) * out for p in stage.stands] + [0.0])
    wall_r = edge + out * (max(cam_out + 0.4 * metre, 1.3 * metre) if seen else stage.radius * 2.0)
    aim = stage.mid.copy()
    aim.z = stage.floor + 0.6 * stage.height
    t = (wall_r - aim.dot(r)) / to_sun.dot(r)
    center = aim + to_sun * t  # where the ray from the sun to the cabinets crosses the wall
    wide, high = max(1.5 * metre, stage.radius * 1.9), max(1.5 * metre, stage.height * 1.25)
    sill = max(center.z - high / 2, stage.floor + 0.25 * metre)
    lo_d = stage.room_d if seen else center.dot(d) - 5 * wide
    hi_d = max(center.dot(d) + 2 * wide, max(p.dot(d) for p in stage.stands) + metre) if seen \
        else center.dot(d) + 5 * wide
    tall = max(3.2 * metre, stage.height * 1.8, sill + high + 0.4 * metre - stage.floor)
    origin = r * wall_r + d * lo_d + Vector((0, 0, stage.floor))
    u, v = d * (hi_d - lo_d), Vector((0, 0, tall))
    c0 = (center.dot(d) - lo_d) / (hi_d - lo_d)
    hu, v0 = wide / 2 / (hi_d - lo_d), (sill - stage.floor) / tall
    panes = [slab(stage, "Window wall", origin, u, v, wall, (max(c0 - hu, 0.01), min(c0 + hu, 0.99), v0, v0 + high / tall))]
    frame, _ = _material("Quick Shots window frame", (0.75, 0.74, 0.72), 0.4)
    bar = 0.032 * metre
    corner = r * wall_r + d * (center.dot(d) - wide / 2) + Vector((0, 0, sill))
    for i in range(4):  # uprights
        at = corner + d * (wide * i / 3 - bar / 2) - r * bar / 2
        panes.append(box(stage, f"Window upright {i + 1}", at, at + d * bar + r * bar + Vector((0, 0, high)), frame))
    for i in range(3):  # crossbars
        at = corner + Vector((0, 0, high * i / 2 - bar / 2)) - r * bar / 2
        panes.append(box(stage, f"Window crossbar {i + 1}", at, at + d * wide + r * bar + Vector((0, 0, bar)), frame))
    if not seen:
        for p in panes:  # only its shadow is wanted
            only_shadow(p)
    k = stage.radius ** 2
    if evening:
        set_world(stage, (0.55, 0.62, 0.95), 0.22)
        area(stage, "Room glow", around(stage, side * 35, 3.4, 1.6), stage.mid, stage.radius * 2.6, 45 * k, (1, 0.86, 0.7))
    else:
        set_world(stage, (0.78, 0.88, 1.0), 0.75)
        area(stage, "Sky fill", around(stage, side * 30, 3.6, 1.8), stage.mid, stage.radius * 3.0, 90 * k, (0.93, 0.97, 1))


def my_lights(stage):
    lights = [o for o in stage.source.objects if o.type == "LIGHT" and not o.hide_render
              and o.visible_get(view_layer=stage.source.view_layers[0])]
    for o in lights:
        stage.collection("My lights").objects.link(o)
    stage.scene.world = stage.source.world
    if not lights and stage.source.world is None:
        raise Problem("Your scene has no lights and no world. Pick another Light")
    stage.notes.append(f"Using your {len(lights)} light{'s' * (len(lights) != 1)} and world")


# --- exposure and render settings ---------------------------------------------------------------

def use_gpu(scene):
    try:
        prefs = bpy.context.preferences.addons["cycles"].preferences
        if prefs.compute_device_type != "NONE" and any(d.use and d.type != "CPU" for d in prefs.devices):
            scene.cycles.device = "GPU"
            # Blender turns this off by itself on cards that can't do it. On the CPU it takes longer than the picture
            scene.cycles.denoising_use_gpu = True
            return True
    except (KeyError, AttributeError):
        pass
    scene.cycles.device, scene.cycles.denoising_use_gpu = "CPU", False
    return False


def render_settings(scene, s):
    long_side, samples = SIZES[s.quality]
    aspect = SHAPES[s.shape]
    r = scene.render
    r.engine = "CYCLES"
    r.resolution_x = round(long_side * min(aspect, 1.0) / 2) * 2
    r.resolution_y = round(r.resolution_x / aspect / 2) * 2
    r.resolution_percentage = 100
    r.film_transparent = s.setting == "CUTOUT"
    r.use_persistent_data = True  # the cabinets don't change between shots
    r.image_settings.file_format = "PNG"
    r.image_settings.color_mode = "RGBA" if r.film_transparent else "RGB"
    r.image_settings.color_depth = "8"
    use_gpu(scene)
    c = scene.cycles
    c.samples, c.use_adaptive_sampling, c.use_denoising = samples, True, True
    c.adaptive_threshold = 0.01 if s.quality == "FINAL" else 0.03
    c.max_bounces, c.sample_clamp_indirect = 10, 8.0
    c.caustics_reflective = c.caustics_refractive = False


def meter(stage):
    """Sets the exposure the way a photographer uses a grey card: renders a thumbnail with
    everything mid-grey and reads the middle of the picture. Dark walnut then stays dark."""
    scene, layer = stage.scene, stage.scene.view_layers[0]
    r, c = scene.render, scene.cycles
    grey, _ = _material("Quick Shots grey card", (0.5, 0.5, 0.5), 1.0)
    keep = (r.resolution_x, r.resolution_y, r.filepath, c.samples, r.use_persistent_data,
            r.film_transparent, scene.camera)
    path = os.path.join(tempfile.gettempdir(), f"quick_shots_meter_{os.getpid()}.exr")
    image = None
    try:
        scene.camera = next((o for o in cameras(scene) if o.name.startswith("Three-quarter")), scene.camera)
        layer.material_override = grey
        r.resolution_x, r.resolution_y = 192, max(2, round(192 * keep[1] / keep[0]))
        r.use_persistent_data, c.samples = False, 32
        r.image_settings.file_format = "OPEN_EXR"
        r.filepath = path
        bpy.ops.render.render(write_still=True, scene=scene.name)
        image = bpy.data.images.load(path)
        w, h = image.size
        px = np.empty(w * h * 4, dtype=np.float32)
        image.pixels.foreach_get(px)
        px = px.reshape(h, w, 4)[h // 4: h - h // 4, w // 4: w - w // 4, :3]
        light = float((px @ np.array([0.2126, 0.7152, 0.0722])).mean())
    finally:
        layer.material_override = None
        (r.resolution_x, r.resolution_y, r.filepath, c.samples, r.use_persistent_data,
         r.film_transparent, scene.camera) = keep
        r.image_settings.file_format = "PNG"
        r.image_settings.color_mode = "RGBA" if r.film_transparent else "RGB"
        r.image_settings.color_depth = "8"  # EXR left it at 16
        if image:
            bpy.data.images.remove(image)
        if os.path.exists(path):
            os.remove(path)
        bpy.data.materials.remove(grey)
    target = {"DRAMA": 0.34, "EVENING": 0.42, "DAY": 0.55, "DAPPLED": 0.55, "BRIGHT": 0.8}.get(stage.s.light, 0.62)
    if not light > 1e-6:
        stage.notes.append("No light reaches the cabinets")
        return
    scene["qs_exposure"] = max(-10.0, min(10.0, math.log2(target / light)))
    scene.view_settings.exposure = scene["qs_exposure"] + stage.s.brightness


# --- all together -------------------------------------------------------------------------------

def _inches(v):
    whole = round(v * 16)
    num, den = whole % 16, 16
    while num and num % 2 == 0:
        num, den = num // 2, den // 2
    return f"{whole // 16}" + (f"-{num}/{den}" if num else "")


def build(source, viewer=None):
    """Builds (or rebuilds) the Quick Shots scene for `source` and returns it."""
    s = source.quick_shots
    objects, left_out = subject.collect(source, s.only_selected, s.setting == "NONE")
    if not any(o.type in subject.GEOMETRY or o.instance_type == "COLLECTION" for o in objects):
        raise Problem("Nothing is selected" if s.only_selected else "There is nothing visible to shoot")
    if not s.shots:
        raise Problem("Pick at least one shot")
    old = existing(source)
    if old:
        remove(old)
    scene = bpy.data.scenes.new(SCENE)
    try:
        return _build(scene, source, viewer, objects, left_out)
    except Exception:
        remove(scene)  # never leave half a scene behind
        raise


def _build(scene, source, viewer, objects, left_out):
    scene["qs_scene"] = True
    scene.quick_shots.source = source
    copy_settings(source.quick_shots, scene.quick_shots)
    for key in ("system", "scale_length", "length_unit"):
        setattr(scene.unit_settings, key, getattr(source.unit_settings, key))
    scene.frame_start, scene.frame_end = source.frame_start, source.frame_end
    scene.render.fps = source.render.fps
    scene.frame_set(source.frame_current)
    stage = Stage(scene, source)
    s = stage.s
    holder = stage.collection("Cabinets")
    for o in objects:
        holder.objects.link(o)
    layer = scene.view_layers[0]
    for o in objects:
        o.select_set(False, view_layer=layer)
    moves = subject.open_frame(scene, objects) if s.shots & {"OPEN", "DRAWER", "INSIDE"} else None
    if moves:
        scene.frame_set(moves[0])
    layer.update()
    all_parts = subject.parts(layer.depsgraph, skip_ground=s.setting == "NONE")
    if not all_parts:
        raise Problem("There is nothing visible to shoot")
    stage.measure(all_parts)

    found = subject.facings(all_parts, stage.metre)
    stage.corner = []
    if s.front == "VIEW" and viewer is not None:
        a = math.atan2(viewer.y, viewer.x)
        stage.front = round(a / (math.pi / 2)) * math.pi / 2
        why = "your view"
    elif s.front in {"X", "Y", "-X", "-Y"}:
        stage.front = {"X": 0.0, "Y": math.pi / 2, "-X": math.pi, "-Y": -math.pi / 2}[s.front]
        why = "you chose it"
    elif found:
        stage.front = found[0][0]
        why = f"{found[0][2]} door or drawer front{'s' * (found[0][2] != 1)}"
    else:
        size = stage.high - stage.low
        stage.front = -math.pi / 2 if size.x >= size.y * 0.8 else 0.0
        why = "a guess, no fronts by name"
    total = sum(g[1] for g in found)
    for angle, amount, _ in found:
        turn = subject.wrap(angle - stage.front)
        if amount > 0.08 * total and abs(abs(turn) - math.pi / 2) < math.radians(15):
            stage.corner.append(turn)
    stage.view = stage.front + sum(stage.corner) / 2
    size_r = stage.across(stage.front + math.pi / 2)
    size_d = stage.across(stage.front)
    dims = [size_r[1] - size_r[0], stage.high.z - stage.low.z, size_d[1] - size_d[0]]
    mm = [v / stage.metre * 1000 for v in dims]
    stage.notes.insert(0, "W x H x D: " + " x ".join(_inches(v / 25.4) for v in mm) + " in")
    stage.notes.insert(1, "             " + " x ".join(f"{v:.0f}" for v in mm) + " mm")
    deg = round(math.degrees(subject.wrap(stage.front)))
    axis = {0: "+X", 90: "+Y", -90: "-Y", 180: "-X", -180: "-X"}.get(deg, f"{deg} degrees")
    stage.notes.insert(2, f"Front faces {axis} ({why})")
    if stage.corner:
        stage.notes.append(f"{'L' if len(stage.corner) == 1 else 'U'} shape: shot from the open side")
    if left_out:
        stage.notes.append("Left out: " + ", ".join(left_out[:4]) + (" ..." if len(left_out) > 4 else ""))

    make_cameras(stage, all_parts, moves)
    dim = 0.12 if s.light == "DRAMA" and s.setting == "STUDIO" else 1.0  # a pale backdrop would fill the shadows
    wall, _ = _material("Quick Shots wall", tuple(v * dim for v in s.wall_color), 0.9)
    if s.setting == "STUDIO":
        lamps = 4.0 * stage.radius
        studio(stage, wall, max([(p - stage.mid).length for p in stage.stands] + [lamps]) * 0.75)
    elif s.setting == "ROOM":
        room(stage, wall)
    elif s.setting == "CUTOUT":
        w = stage.radius * 30
        floor = Vector((stage.mid.x, stage.mid.y, stage.floor))
        x, y = Vector((w, 0, 0)), Vector((0, w, 0))
        stage.mesh("Shadow catcher", [floor - x - y, floor + x - y, floor + x + y, floor - x + y],
                   [(0, 1, 2, 3)], wall).is_shadow_catcher = True

    light = s.light
    if light == "MINE":
        my_lights(stage)
    elif light == "BRIGHT":
        bright_lights(stage)
    elif light == "DAPPLED":
        dappled_lights(stage)
    elif light == "DRAMA":
        drama_lights(stage)
    elif light in {"DAY", "EVENING"}:
        window_lights(stage, light == "EVENING", wall)
    else:
        soft_lights(stage)
    if wall.users == 0:
        bpy.data.materials.remove(wall)

    scene.view_settings.view_transform = "AgX"
    scene.view_settings.look = "AgX - Medium High Contrast"
    scene.cycles.samples = 32
    render_settings(scene, s)
    if light == "MINE":
        scene["qs_exposure"] = source.view_settings.exposure
        scene.view_settings.exposure = source.view_settings.exposure + s.brightness
    else:
        meter(stage)
    text = "\n".join(stage.notes)
    scene["qs_notes"] = source["qs_notes"] = text
    return scene


# --- sweep --------------------------------------------------------------------------------------

def sweep_rig(scene):
    """The sweep camera, and where it stands. Returns pose(t), t from 0 (left end) to 1 (right end),
    which moves it and any door animation. The doors open on the way across; the way back is the same
    frames reversed, so the loop has no jump."""
    s = scene.quick_shots
    layer = scene.view_layers[0]
    stage = Stage(scene, s.source)
    moves = subject.open_frame(scene, [o for o in scene.objects if not o.get("quick_shots")])
    rest = scene.frame_current
    points = []
    for f in moves or (rest,):
        scene.frame_set(f)
        layer.update()
        points += subject.parts(layer.depsgraph, skip_ground=s.setting == "NONE")
    if not points:
        raise Problem("There is nothing visible to shoot")
    stage.measure(points)
    view, swing = scene["qs_view"], min(scene["qs_swing"], s.sweep_angle / 2)
    eye, aspect = eye_level(stage), SHAPES[s.shape]
    tx = SENSOR / 2 / LENS / 1.2
    p = stage.points - np.array(stage.mid)
    far, top, bottom = 0.0, -1e9, 1e9
    looks = []
    for i in range(9):  # one distance that works all the way across
        a = view + swing * (i / 4 - 1)
        x, z = p @ np.array(direction(a + math.pi / 2)), p @ np.array(direction(a))
        looks.append(z)
        far = max(far, (z + np.abs(x) / tx).max())
    v = stage.points[:, 2] - eye
    while True:
        slopes = [v / (far - z) for z in looks]
        top, bottom = max(q.max() for q in slopes), min(q.min() for q in slopes)
        if top - bottom <= 2 * tx / aspect:
            break
        far *= 1.03
    cam = bpy.data.objects.get(scene.get("qs_sweep", ""))
    if cam is None or cam.name not in scene.objects:
        cam = bpy.data.objects.new("Sweep", bpy.data.cameras.new("Sweep"))
        cam["quick_shots"] = True
        cam.hide_render = True  # so the stills leave it out
        next(c for c in scene.collection.children if c.name.startswith("Cameras")).objects.link(cam)
        scene["qs_sweep"] = cam.name
    cam.data.lens, cam.data.sensor_width, cam.data.sensor_fit = LENS, SENSOR, "HORIZONTAL"
    cam.data.shift_y = (top + bottom) / 2 * LENS / SENSOR
    cam.data.dof.use_dof = False
    scene["qs_far"] = far
    cam.data.clip_start, cam.data.clip_end = stage.radius * 0.01, far * 40

    def pose(t):
        ease = (1 - math.cos(math.pi * t)) / 2  # slow at both ends
        d = direction(view + swing * (2 * ease - 1))
        cam.location = Vector((stage.mid.x, stage.mid.y, eye)) + d * far
        cam.rotation_euler = look_from(d)
        if moves:
            f = moves[0] + (moves[1] - moves[0]) * t
            scene.frame_set(int(f), subframe=f - int(f))
    return cam, pose


def write_mp4(path, files, hundredths):
    """Joins finished frames into an MP4 through Blender's own video output."""
    scene = bpy.data.scenes.new("Quick Shots video")
    try:
        first = bpy.data.images.load(files[0])
        r = scene.render
        r.resolution_x, r.resolution_y = first.size
        bpy.data.images.remove(first)
        r.resolution_percentage = 100
        r.fps, r.fps_base = 100, hundredths
        scene.view_settings.view_transform = "Standard"  # the frames are finished pictures
        editor = scene.sequence_editor_create()
        strips = editor.strips if hasattr(editor, "strips") else editor.sequences
        strip = strips.new_image("Sweep", files[0], channel=1, frame_start=1)
        for f in files[1:]:
            strip.elements.append(os.path.basename(f))
        scene.frame_start, scene.frame_end = 1, len(files)
        if hasattr(r.image_settings, "media_type"):
            r.image_settings.media_type = "VIDEO"
        r.image_settings.file_format = "FFMPEG"
        r.ffmpeg.format, r.ffmpeg.codec, r.ffmpeg.audio_codec = "MPEG4", "H264", "NONE"
        r.ffmpeg.constant_rate_factor = "HIGH"
        r.use_file_extension, r.filepath = False, path
        bpy.ops.render.render(animation=True, scene=scene.name)
    finally:
        bpy.data.scenes.remove(scene)
    if not os.path.isfile(path):
        raise Problem("The GIF is done, but Blender could not write the MP4")
