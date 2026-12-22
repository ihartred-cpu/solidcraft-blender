"""The tour: a sweep across the front, then a zoom to each detail the still shots picked, and back to
where it began, as one loop."""

import math

from mathutils import Vector

from . import build, subject

STOPS = ("Drawer detail", "Interior detail", "Close-up")  # the ones with open doors first, while they're open
TURN = 1.15  # seconds from one stop to the next, for a sweep of the usual length
HOLD = 0.8
CLEAR = 0.12  # metres the camera keeps from anything it passes


def stops(scene):
    """The detail cameras in the scene, in the order the tour visits them."""
    found = {c.name.split(".")[0]: c for c in build.cameras(scene)}
    return [found[n] for n in STOPS if n in found]


class View:
    """Where a camera looks from, as the point it looks at, the way back to it and how far that is."""

    def __init__(self, target, back, distance, lens, shift=0.0, blur=0.0, stops=0.0, open=0.0):
        self.target, self.back, self.distance = target, back.normalized(), distance
        self.lens, self.shift, self.blur, self.stops, self.open = lens, shift, blur, stops, open

    @classmethod
    def of(cls, cam, distance, open=0.0):
        back = cam.rotation_euler.to_matrix() @ Vector((0, 0, 1))
        d = cam.data
        return cls(cam.location - back * distance, back, distance, d.lens, d.shift_y,
                   1 / d.dof.aperture_fstop if d.dof.use_dof else 0.0, cam.get("qs_stops", 0.0), open)

    @property
    def place(self):
        return self.target + self.back * self.distance


def smooth(t):
    return t * t * (3 - 2 * t)


def move(a, b, count, out=0.0):
    """`count` views on the way from `a` to `b`, the last one being `b`. `out` pulls the camera back
    half way. The zoom feels even, and it turns to the new spot mostly while it's far away."""
    def distance(t):
        return math.exp(math.log(a.distance) * (1 - t) + math.log(b.distance) * t + out * math.sin(math.pi * t) ** 2)

    fine = 200
    run = [0.0]
    for i in range(fine):
        run.append(run[-1] + distance((i + 0.5) / fine))
    a0, b0 = (math.atan2(v.back.y, v.back.x) for v in (a, b))
    p0, p1 = (math.asin(max(-1.0, min(1.0, v.back.z))) for v in (a, b))
    turn = subject.wrap(b0 - a0)
    views = []
    for i in range(1, count + 1):
        t = smooth(i / count)
        at = t * fine
        j = min(int(at), fine - 1)
        there = (run[j] + (run[j + 1] - run[j]) * (at - j)) / run[-1]
        pitch = p0 + (p1 - p0) * t
        back = build.direction(a0 + turn * t) * math.cos(pitch)
        back.z = math.sin(pitch)

        def mix(x, y, k=t):
            return x + (y - x) * k
        views.append(View(a.target.lerp(b.target, there), back, distance(t), mix(a.lens, b.lens),
                          mix(a.shift, b.shift, there), mix(a.blur, b.blur), mix(a.stops, b.stops),
                          mix(a.open, b.open)))
    return views


def feelers():
    """Directions spread over a ball."""
    n, golden = 40, math.pi * (3 - math.sqrt(5))
    for i in range(n):
        z = 1 - 2 * (i + 0.5) / n
        r = math.sqrt(1 - z * z)
        yield Vector((math.cos(golden * i) * r, math.sin(golden * i) * r, z))


FEELERS = tuple(feelers())


def room_around(scene, place, reach):
    """How far the nearest thing is from `place`, up to `reach`."""
    depsgraph = scene.view_layers[0].depsgraph
    near = reach
    for d in FEELERS:
        hit, at, *_ = scene.ray_cast(depsgraph, place, d, distance=near)
        if hit:
            near = min(near, (at - place).length)
    return near


def bumps(scene, start, views, set_open, reach):
    """How many of `views` come too close to something, or pass through it since the one before."""
    count, before = 0, start.place
    # a stop may itself stand near an open door: only ask for the room it has there
    room = []
    for v in (start, views[-1]):
        set_open(v.open)
        room.append(room_around(scene, v.place, reach) * 0.9)
    for i, v in enumerate(views[:-1], 1):
        set_open(v.open)
        place = v.place
        step = place - before
        t = i / len(views)
        need = min(reach, min(room) + (reach - min(room)) * math.sin(math.pi * t))
        through = step.length > 1e-6 and scene.ray_cast(scene.view_layers[0].depsgraph, before,
                                                        step.normalized(), distance=step.length)[0]
        count += bool(through) or room_around(scene, place, reach) < need
        before = place
    return count


def rig(scene, frame_time):
    """The camera and its route: (camera, pose(i), number of pictures, how many times each is shown).
    `frame_time` is in seconds."""
    details = stops(scene)
    if not details:
        raise build.Problem("Tick Close-up, Drawer detail or Interior detail, press Set up only, "
                            "and the tour will stop at each one")
    cam, sweep = build.sweep_rig(scene)
    s = scene.quick_shots
    moves = subject.open_frame(scene, [o for o in scene.objects if not o.get("quick_shots")])
    metre = 1 / scene.unit_settings.scale_length
    layer = scene.view_layers[0]
    pace = s.sweep_seconds / 4

    def set_open(share):
        if moves:
            f = moves[0] + (moves[1] - moves[0]) * share
            scene.frame_set(int(f), subframe=f - int(f))
        layer.update()

    def wide(t):
        sweep(t)
        return View.of(cam, scene["qs_far"], t if moves else 0.0)

    across = max(8, round(s.sweep_seconds / 2 / frame_time))
    views = [wide(i / across) for i in range(across + 1)]
    begin = views[0]
    hold = max(1, round(HOLD * pace / frame_time))
    shown = [max(1, hold // 2)] + [1] * across
    turn = max(6, round(TURN * pace / frame_time))
    reach = CLEAR * metre
    trouble = 0
    here = views[-1]
    for c in details + [None]:
        if c is None:
            there = begin
        else:
            is_open = bool(moves) and c.get("qs_frame") == moves[1]
            there = View.of(c, c.data.dof.focus_distance, 1.0 if is_open else 0.0)
        # between two close views, back off far enough to see where it's going
        apart = (there.target - here.target).length * 1.4
        base = max(0.0, math.log(apart / math.sqrt(here.distance * there.distance))) \
            if apart > max(here.distance, there.distance) else 0.0
        best = None
        for extra in (0.0, 0.2, 0.4, 0.7, 1.0):
            route = move(here, there, turn, base + extra)
            hits = bumps(scene, here, route, set_open, reach)
            if best is None or hits < best[0]:
                best = (hits, route)
            if not hits:
                break
        trouble += best[0]
        views += best[1]
        shown += [1] * (turn - 1) + [hold if c else 1]
        here = there
    views.pop()  # the loop comes back to the first picture by itself
    shown.pop()
    cam.data.dof.use_dof = True
    exposure = scene.view_settings.exposure

    def pose(i):
        v = views[i]
        set_open(v.open)
        cam.location, cam.rotation_euler = v.place, build.look_from(v.back)
        d = cam.data
        d.lens, d.shift_y = v.lens, v.shift
        d.dof.focus_distance, d.dof.aperture_fstop = v.distance, 1 / max(v.blur, 1e-3)
        d.clip_start = min(d.clip_start, 0.02 * metre)
        scene.view_settings.exposure = exposure + v.stops
    scene["qs_tour_hits"] = trouble
    return cam, pose, len(views), shown
