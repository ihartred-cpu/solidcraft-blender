"""Reads the cabinets: their size, the floor, which way the fronts face, when the doors are open."""

import math
import re

import numpy as np
from mathutils import Vector

GEOMETRY = {"MESH", "CURVE", "SURFACE", "META", "FONT", "CURVES", "POINTCLOUD"}
# Names as SolidCraft Woodwork, Cabinet Vision and Pytha exports spell them.
# Cabinet Vision calls every door and drawer front S_DSLAB or another S_D name.
# "Doors_Side_L" is the side of a cabinet called Doors, not a door.
FRONT = re.compile(r"(?<![a-z])(door(?!s[ _.-]*[a-z])|drawer.*front|front|fascia|^s_d[a-z]*(?![a-z]))", re.I)
NOT_FRONT = re.compile(r"box|rail|frame|stretcher|hinge|slide|handle|pull|knob|^hw[ _]", re.I)
HANDLE = re.compile(r"handle|pull|knob", re.I)
# Whole names only: "Wall cabinet" is a cabinet.
GROUND = re.compile(r"^(ground|floor|plane|backdrop|walls?|room|ceiling)[ ._]*\d*$", re.I)


class Part:
    """One drawn object (or one instance of it): its name and its box corners in the world."""
    __slots__ = ("name", "corners", "axes")

    def __init__(self, name, bound_box, matrix):
        self.name = name
        m = np.array(matrix)
        box = np.array([tuple(c) for c in bound_box])
        self.corners = box @ m[:3, :3].T + m[:3, 3]
        size = box.max(0) - box.min(0)
        self.axes = [(size[i] * np.linalg.norm(m[:3, i]), m[:3, i]) for i in range(3)]

    @property
    def center(self):
        return self.corners.mean(0)


def collect(source, only_selected, keep_ground):
    """Objects of `source` to shoot, and the names left out because they look like a floor."""
    layer = source.view_layers[0]
    objects = [o for o in layer.objects if not o.hide_render and o.visible_get(view_layer=layer)]
    if only_selected:
        chosen = set()
        for o in layer.objects:
            if o.select_get(view_layer=layer):
                chosen.add(o)
                chosen.update(o.children_recursive)
        objects = [o for o in objects if o in chosen]
    objects = [o for o in objects if o.type in GEOMETRY or o.type == "EMPTY"]
    if keep_ground:
        return objects, []
    left_out = [o for o in objects if GROUND.match(o.name) and o.type in GEOMETRY]
    if len(left_out) == sum(o.type in GEOMETRY for o in objects):
        left_out = []  # it's all there is, so it is the subject
    return [o for o in objects if o not in left_out], [o.name for o in left_out]


def parts(depsgraph, skip_ground=False):
    found = []
    for inst in depsgraph.object_instances:
        ob = inst.object
        if ob.type not in GEOMETRY or not inst.show_self or ob.original.get("quick_shots"):
            continue
        name = ob.name
        if inst.is_instance and inst.parent:
            name = inst.parent.name  # hardware: the instance carries the useful name
        if skip_ground and GROUND.match(name):
            continue
        found.append(Part(name, ob.bound_box, inst.matrix_world))
    return found


def is_front(part):
    return bool(FRONT.search(part.name)) and not NOT_FRONT.search(part.name)


def facings(all_parts, metre):
    """[(angle, area, count)] of the directions the fronts face, largest area first."""
    fronts = [p for p in all_parts if is_front(p)]
    others = [p for p in all_parts if not is_front(p)]
    groups = []
    for p in fronts:
        dims = sorted(p.axes, key=lambda a: a[0])
        thickness, axis = dims[0]
        length = np.linalg.norm(axis)
        if length == 0:
            continue
        n = axis / length
        if abs(n[2]) > 0.5 or thickness > 0.5 * dims[1][0]:
            continue  # lies flat, or isn't a panel
        n = np.array([n[0], n[1], 0.0])
        n /= np.linalg.norm(n)
        side = np.array([-n[1], n[0], 0.0])
        c = p.center
        reach = np.abs((p.corners - c) @ side).max()
        vote = 0.0
        for q in others:  # the cabinet is behind its front
            v = q.center - c
            if abs(v @ side) <= reach + 0.05 * metre and abs(v @ n) < metre:
                vote -= v @ n
        if vote == 0.0:
            vote = sum(-(q.center - c) @ n for q in others) or 1.0
        if vote < 0:
            n = -n
        angle, area = math.atan2(n[1], n[0]), dims[1][0] * dims[2][0]
        for g in groups:
            if abs(wrap(g[0] - angle)) < math.radians(12):
                g[1] += area
                g[2] += 1
                break
        else:
            groups.append([angle, area, 1])
    return sorted(groups, key=lambda g: -g[1])


class Move:
    """A front that opens: the part closed and open, and whether it slides or swings."""
    __slots__ = ("closed", "open", "shift", "slides")

    def __init__(self, closed, opened):
        self.closed, self.open = closed, opened
        self.shift = opened.center - closed.center
        turned = max(np.linalg.norm(b[1] / (np.linalg.norm(b[1]) or 1) - a[1] / (np.linalg.norm(a[1]) or 1))
                     for a, b in zip(closed.axes, opened.axes))
        self.slides = turned < 0.05


def opening(closed, opened, metre):
    """The fronts that move between two poses. The parts have to be the same ones in the same order."""
    if [p.name for p in closed] != [p.name for p in opened]:
        return []
    moves = [Move(a, b) for a, b in zip(closed, opened) if is_front(a)]
    return [m for m in moves if np.linalg.norm(m.shift) > 0.05 * metre]


def wrap(a):
    return (a + math.pi) % (2 * math.pi) - math.pi


def direction(angle):
    return Vector((math.cos(angle), math.sin(angle), 0.0))


def open_frame(scene, objects):
    """(closed, open) frames of a door and drawer animation, or None when nothing moves."""
    start, end = scene.frame_start, scene.frame_end
    if not any(o.animation_data and (o.animation_data.action or o.animation_data.nla_tracks
                                     or o.animation_data.drivers) for o in objects) or end <= start:
        return None
    moving = [o for o in objects if o.type in GEOMETRY]
    keep = scene.frame_current
    steps = sorted({round(start + (end - start) * i / 24) for i in range(25)})
    poses = []
    layer = scene.view_layers[0]
    for f in steps:
        scene.frame_set(f)
        layer.update()  # read the evaluated copies: the originals only follow the scene on screen
        poses.append(np.array([[tuple(r) for r in o.evaluated_get(layer.depsgraph).matrix_world] for o in moving]))
    scene.frame_set(keep)
    away = [float(np.abs(p - poses[0]).sum()) for p in poses]
    best = max(range(len(steps)), key=away.__getitem__)
    return (start, steps[best]) if away[best] > 1e-4 else None
