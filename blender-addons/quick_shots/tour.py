"""The tour: one unbroken move, as a loop. Round the cabinets while they open, in to the side of a drawer,
up over it to look inside, on to the edge of the top, and back round to where it began."""

import math

import numpy as np
from mathutils import Vector

from . import build, subject

LENGTH = 20.5  # seconds, for a sweep of the usual length
CLEAR = 0.12  # metres the camera keeps from anything it passes
CHECK = 0.35  # seconds between the places where the route is tried out


def smooth(t):
    t = min(max(t, 0.0), 1.0)
    return t ** 3 * (t * (6 * t - 15) + 10)


def between(x, a, b, p=0.0, q=1.0):
    return p + (q - p) * smooth((x - a) / (b - a))


class Key:
    """Where the camera is at one moment: its place, what it looks at, its lens and its f-number."""

    def __init__(self, time, place, look, lens, fstop, stops=0.0):
        self.time = time
        self.values = np.array([*place, *look, lens, fstop, stops])


def at(keys, x):
    """The camera at moment `x`: a curve through the keys that never stops or turns a corner on the way."""
    n = len(keys)
    i = next((j for j in range(n - 1) if x <= keys[j + 1].time), n - 2)

    def slope(j):
        a, b = keys[max(0, j - 1)], keys[min(n - 1, j + 1)]
        if j in (0, n - 1):  # the loop joins here, standing still
            return np.zeros(len(a.values))
        return (b.values - a.values) / (b.time - a.time)
    a, b = keys[i], keys[i + 1]
    h = b.time - a.time
    u = min(max((x - a.time) / h, 0.0), 1.0)
    return ((2 * u**3 - 3 * u * u + 1) * a.values + (u**3 - 2 * u * u + u) * h * slope(i)
            + (3 * u * u - 2 * u**3) * b.values + (u**3 - u * u) * h * slope(i + 1))


# --- drawers, each on its own time ----------------------------------------------------------------

class Slide:
    """Something that slides out with a drawer (the drawer, or the half of a runner that follows it), moved by a
    driver of its own."""

    def __init__(self, ob, shut, open):
        self.ob, self.shut, self.open = ob, shut, open


class Drawers:
    """Opens the drawers of a stack one after another, which a single door and drawer animation can't. While it
    works, the drivers that move them are switched off; release() hands them back."""

    def __init__(self, scene, boxes, moves, metre):
        self.scene, self.held = scene, []
        layer = scene.view_layers[0]
        movers = [o for o in scene.objects if o.animation_data and not o.get("quick_shots")
                  and any(d.data_path == "location" for d in o.animation_data.drivers)]

        def read(share):
            pose(scene, moves, share)
            graph = layer.depsgraph
            return {o: (o.evaluated_get(graph).location.copy(), o.evaluated_get(graph).matrix_world.copy())
                    for o in movers}
        early, opened, shut = read(0.3), read(1.0), read(0.0)
        for b in boxes:
            b.slides = []
        for o in movers:
            way = opened[o][1].translation - shut[o][1].translation
            if way.length < 0.03 * metre or max(abs(x - y) for p, q in zip(shut[o][1].to_3x3(), opened[o][1].to_3x3())
                                                for x, y in zip(p, q)) > 0.01:
                continue
            spots = [c.matrix_world.translation for c in (o, *o.children_recursive)]
            spots += [c.matrix_world @ (sum((Vector(v) for v in c.bound_box), Vector()) / 8)
                      for c in o.children_recursive if c.type == "MESH"]
            for b in boxes:
                if way.normalized().dot(b.out) > 0.99 and any(b.holds(p, 0.05 * metre) for p in spots):
                    b.slides.append(Slide(o, shut[o][0], opened[o][0]))
                    begun = (early[o][1].translation - shut[o][1].translation).length / way.length
                    b.waits = b.waits or begun < 0.1  # a rollout: it can't go before its doors
                    break
        self.boxes = [b for b in boxes if b.slides and not b.waits]
        self.steps()

    def steps(self):
        """How far each drawer comes out in the wide view: the bottom one furthest, so all of them show."""
        for b in self.boxes:
            b.share = 1.0
            stack = sorted((c for c in self.boxes if c.over(b)), key=lambda c: c.low)
            travel = [c.travel for c in stack]
            if len(stack) > 1 and max(travel) - min(travel) < 0.15 * max(travel):  # else they are steps already
                b.share = 0.95 - 0.68 * stack.index(b) / (len(stack) - 1)

    def hold(self):
        for b in self.boxes:
            for s in b.slides:
                for d in s.ob.animation_data.drivers:
                    if d.data_path == "location" and not d.mute:
                        d.mute = True
                        self.held.append(d)

    def move(self, b, share):
        for s in b.slides:
            s.ob.location = s.shut.lerp(s.open, share)

    def release(self):
        for d in self.held:
            d.mute = False
        for b in self.boxes:
            for s in b.slides:
                s.ob.location = s.shut
                s.ob.update_tag()
        self.held = []


def pose(scene, moves, share):
    if moves:
        f = moves[0] + (moves[1] - moves[0]) * share
        scene.frame_set(int(f), subframe=f - int(f))
    scene.view_layers[0].update()


# --- the route ------------------------------------------------------------------------------------

class Route:
    """One way to fly the tour: its keys, and how far everything is open at each moment."""

    def __init__(self, wide, box, hand, stage, early):
        self.box, self.hand, self.early = box, hand, early
        self.stage, metre = stage, stage.metre
        middle = Vector(stage.mid)
        right = Vector((-math.sin(wide.view), math.cos(wide.view), 0))
        if box:
            out, side = box.out, box.across * hand
            face = box.side(hand)
            size = min(max(max(box.reach, 0.75 * box.wide) / (0.42 * metre), 0.75), 2.2) * metre
            level = box.low + box.tall * 0.55
            slide = face + out * (box.reach * 0.5) + Vector((0, 0, level))
            inside = slide - side * min(0.16 * size, box.wide * 0.4)
            edge = box.edge(hand, stage)

            def seen(look, x, y, z):
                return look + side * x * size + out * y * size + Vector((0, 0, z * size))
            close = [(0.0, seen(slide, 0.70, 0.56, 0.065), slide, 46, 6, 0.0),
                     (1.2, seen(slide, 0.64, 0.52, 0.10), slide, 46, 6, 0.0),
                     (2.8, seen(inside, 0.54, 0.52, 0.50), inside, 44, 7, 0.1),
                     (4.0, seen(inside, 0.49, 0.52, 0.56), inside, 45, 7, 0.1),
                     (6.0, seen(edge, 0.56, 0.69, 0.325), edge, 58, 5, 0.0),
                     (7.2, seen(edge, 0.60, 0.675, 0.30), edge, 59, 5, 0.0),
                     (8.6, seen(edge, 0.58, 0.91, 0.34), edge - side * 0.06 * size, 56, 5.5, 0.0)]
        else:
            close = []
            for c in stage.details:
                back = c.rotation_euler.to_matrix() @ Vector((0, 0, 1))
                d = c.data.dof.focus_distance
                look = c.location - back * d
                drift = Vector((-back.y, back.x, 0)).normalized() * 0.05 * d
                t = 3.2 * len(close) / 2
                close += [(t, c.location - drift, look, c.data.lens, 6, c.get("qs_stops", 0.0)),
                          (t + 1.6, c.location + drift + Vector((0, 0, 0.03 * d)), look, c.data.lens, 6,
                           c.get("qs_stops", 0.0))]
        first, last = close[0], close[-1]
        # a long run is further away: give the way in and the way back more time, not more speed
        slow = min(max(wide.far / (2.75 * metre), 1.0), 2.0)

        def approach(k, look, share):
            place, near = Vector(k[1]), (Vector(k[1]) - Vector(k[2])).length
            half = math.sqrt(wide.far * near) * 1.25
            back = (place - Vector(k[2])).normalized().lerp(wide.back(share), 0.5).normalized()
            target = Vector(k[2]).lerp(look, 0.35)
            return target + back * half, target
        keys = [Key(0, wide.place(-hand), middle, wide.lens, 8),
                Key(1.8, wide.place(-0.4 * hand), middle, wide.lens, 8),
                Key(3.6, wide.place(0.45 * hand, 0.95), middle.lerp(Vector(first[2]), 0.12), wide.lens, 8)]
        t = 3.6 + 1.6 * slow
        keys.append(Key(t, *approach(first, middle, hand), 43, 7))
        self.start = t + 1.6 * slow
        keys += [Key(self.start + k[0], k[1], k[2], k[3], k[4], k[5]) for k in close]
        self.finish = self.start + last[0]
        t = self.finish + 2.0 * slow
        keys.append(Key(t, *approach(last, middle, 0.1 * hand), 45, 7))
        t += 1.9 * slow
        keys.append(Key(t, wide.place(-0.75 * hand, 0.95), middle, wide.lens, 8))
        keys.append(Key(t + 1.2, wide.place(-hand), middle, wide.lens, 8))
        self.keys, self.length = keys, t + 1.2
        self.right = right

    def doors(self, x):
        """How far the shared door and drawer animation has run."""
        if self.early:  # a door stands in the way: shut them all before the camera goes in
            return between(x, 0.5, 3.0) - between(x, 3.2, self.start - 0.2)
        return between(x, 0.5, 3.3) - between(x, self.finish - 0.8, self.finish + 2.4)

    def drawer(self, b, x, delay):
        """How far a drawer is out. The one the camera visits runs right out as the ones below it go home."""
        ready, over = self.start - 0.6, self.start + 3.8
        first = between(x, 0.7 + delay, 3.2 + delay) * b.share
        if self.box is None or not b.over(self.box):
            return first * (1 - between(x, self.finish - 0.8, self.finish + 2.4))
        if b is self.box:
            return (first + (b.reach_share - b.share) * between(x, 4.1, ready + 0.6)
                    - b.reach_share * between(x, over, over + 2.6))
        return first * (1 - between(x, 3.8 + delay / 3, ready))


class Wide:
    """The far view: round the middle of the cabinets, on the arc the sweep takes."""

    def __init__(self, scene, stage, cam):
        self.stage, self.lens = stage, cam.data.lens
        self.view, self.swing = scene["qs_view"], min(scene["qs_swing"], max(scene.quick_shots.sweep_angle / 2, 0.44))
        self.eye = build.eye_level(stage)
        points = stage.points - np.array(stage.mid)
        tan = build.SENSOR / 2 / self.lens / 1.12
        tall = tan / build.SHAPES[scene.quick_shots.shape]
        self.far = 0.0
        for i in range(-3, 4):  # one distance that shows everything from all the way round
            back = self.back(i / 3)
            side = Vector((0, 0, 1)).cross(back).normalized()
            up = back.cross(side)
            x, y, z = (points @ np.array(v) for v in (side, up, back))
            self.far = max(self.far, float((z + np.abs(x) / tan).max()), float((z + np.abs(y) / tall).max()))

    def back(self, share):
        """The way from the middle to the camera. `share`: -1 the left end of the arc, 1 the right end."""
        level = subject.direction(self.view + self.swing * share)
        rise = (self.eye - self.stage.mid.z) / max(3 * self.stage.radius, 1.5 * self.stage.metre)
        return (level + Vector((0, 0, max(rise, 0.0)))).normalized()

    def place(self, share, near=1.0):
        return Vector(self.stage.mid) + self.back(share) * self.far * near


# --- does it fit ----------------------------------------------------------------------------------

def feelers():
    """Directions spread over a ball."""
    n, golden = 40, math.pi * (3 - math.sqrt(5))
    for i in range(n):
        z = 1 - 2 * (i + 0.5) / n
        r = math.sqrt(1 - z * z)
        yield Vector((math.cos(golden * i) * r, math.sin(golden * i) * r, z))


FEELERS = tuple(feelers())


def clear_line(scene, a, b, spare):
    """Is there nothing between `a` and `b`? The last `spare` before `b` doesn't count."""
    way = b - a
    return way.length <= spare or not scene.ray_cast(
        scene.view_layers[0].depsgraph, a, way.normalized(), distance=way.length - spare)[0]


def faults(scene, route, act, metre):
    """(places where the camera comes too close to something or passes through it, moments when what it looks at
    is hidden)"""
    graph, bumped, hidden, before = scene.view_layers[0].depsgraph, 0, 0, None
    x = route.keys[2].time
    while x < route.keys[-2].time:
        act(route, x)
        v = at(route.keys, x)
        place, look = Vector(v[:3]), Vector(v[3:6])
        tight = any(scene.ray_cast(graph, place, d, distance=CLEAR * metre)[0] for d in FEELERS)
        bumped += tight or (before is not None and not clear_line(scene, before, place, 0.0))
        if route.start <= x <= route.finish:
            hidden += not clear_line(scene, place, look, 0.09 * metre)
        before = place
        x += CHECK
    return bumped, hidden


def rig(scene, frame_time):
    """The camera and its route: (camera, pose(i), number of pictures, release). `frame_time` is in seconds. Call
    release() when the pictures are done: it hands the drawers back to their own animation."""
    s = scene.quick_shots
    cam, _ = build.sweep_rig(scene)
    stage = build.Stage(scene, s.source)
    moves = subject.open_frame(scene, [o for o in scene.objects if not o.get("quick_shots")])
    layer = scene.view_layers[0]

    def read(share):
        pose(scene, moves, share)
        return subject.parts(layer.depsgraph, skip_ground=s.setting == "NONE")
    shut = read(0.0)
    opened = read(1.0) if moves else shut
    if not shut:
        raise build.Problem("There is nothing visible to shoot")
    stage.measure(shut + opened)
    stage.details = [c for name in ("Interior detail", "Close-up") for c in build.cameras(scene)
                     if c.name.split(".")[0] == name]
    wide = Wide(scene, stage, cam)
    boxes = build.drawer_boxes(shut, opened, stage.metre) if moves else []
    drawers = Drawers(scene, boxes, moves, stage.metre)

    def act(route, x):
        pose(scene, moves, route.doors(x))
        for b in drawers.boxes:
            drawers.move(b, route.drawer(b, x, 0.3 * b.rank))
        layer.update()

    try:
        # with drawers that can't be moved one by one (animated by hand), the top one of a stack still shows
        able = drawers.boxes or [b for b in boxes if not b.waits]
        for b in boxes:
            b.settle(able, shut, stage)
        tops = [b for b in able if not any(c.over(b) and c.low > b.low for c in able)]
        tops.sort(key=lambda b: -b.appeal(stage, wide.view))
        tries = [(b, hand, early) for b in tops[:5] for early in (False, True) for hand in b.hands(stage, wide.view)]
        if stage.details:
            tries.append((None, 1, False))
        if not tries:
            raise build.Problem("The tour needs a drawer that opens, or tick Close-up or Interior detail and press "
                                "Set up only, so it has something to visit")
        drawers.hold()
        best = None
        for i, (b, hand, early) in enumerate(tries):
            route = Route(wide, b, hand, stage, early)
            bumped, hidden = faults(scene, route, act, stage.metre)
            cost = 3 * bumped + 2 * hidden + 0.4 * i + (2 if b is None else 0)
            if best is None or cost < best[0]:
                best = (cost, route, bumped, hidden)
            if not bumped and not hidden:
                break
        _, route, bumped, hidden = best
    except Exception:
        drawers.release()
        raise
    scene["qs_tour_hits"], scene["qs_tour_hidden"] = bumped, hidden
    count = max(12, round(route.length * s.sweep_seconds / 4 / frame_time))
    cam.data.shift_y = 0.0
    cam.data.dof.use_dof = True
    cam.data.clip_start = min(cam.data.clip_start, 0.02 * stage.metre)
    exposure = scene.view_settings.exposure

    def aim(i):
        x = route.length * i / count
        act(route, x)
        v = at(route.keys, x)
        place, look = Vector(v[:3]), Vector(v[3:6])
        cam.location, cam.rotation_euler = place, build.look_from(place - look)
        cam.data.lens = v[6]
        cam.data.dof.focus_distance = (place - look).length
        cam.data.dof.aperture_fstop = v[7] / stage.metre
        scene.view_settings.exposure = exposure + v[8]

    def release():
        scene.view_settings.exposure = exposure
        drawers.release()
    return cam, aim, count, release
