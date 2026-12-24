"""Quick Shots: pick a few options, press one button, get a set of renders.

Everything is built in a scene of its own ("Quick Shots") that only links to the cabinets, so the
scene you were working in keeps its cameras, lights, world and render settings.

  subject.py  what is in the scene: size, floor, which way the fronts face, frames where doors open
  build.py    backdrop, lights, cameras, exposure
  tour.py     the tour's route, and the drawers opening one by one for it
  gif.py      a small GIF writer
  __init__.py settings, panel, and the operators that build and render
"""

bl_info = {
    "name": "Quick Shots",
    "author": "Nick",
    "version": (0, 4, 0),
    "blender": (4, 2, 0),
    "location": "3D View > Sidebar (N) > Quick Shots",
    "description": "Backdrop, lights and cameras fitted to your cabinets, rendered as a set",
    "category": "Render",
}

import os
import shutil
import tempfile
import time

import bpy
import numpy as np
from bpy.props import (BoolProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty,
                       FloatVectorProperty)

from . import build, gif, tour

SHOTS = [
    ("FRONT", "Front", "Straight on", 1),
    ("LEFT", "Three-quarter left", "From the viewer's left", 2),
    ("RIGHT", "Three-quarter right", "From the viewer's right", 4),
    ("HIGH", "From above", "Looking down at the top and the layout", 8),
    ("DETAIL", "Close-up", "Close on a handle, or on the corner of a front when there is none", 16),
    ("OPEN", "Doors open", "Three-quarter view at the frame where the doors and drawers are "
     "furthest open. Needs an animation", 32),
    ("DRAWER", "Drawer detail", "Looking down into an open drawer: the bottom, the sides and the top of its front. "
     "Needs an animation", 64),
    ("INSIDE", "Interior detail", "Close on the inside of an open cabinet: the side, a shelf edge and a "
     "hinge. Needs an animation", 128),
]


def _set_brightness(self, context):
    scene = self.id_data
    if scene.get("qs_scene"):
        scene.view_settings.exposure = scene.get("qs_exposure", 0.0) + self.brightness


class QuickShotsSettings(bpy.types.PropertyGroup):
    source: PointerProperty(type=bpy.types.Scene)
    only_selected: BoolProperty(
        name="Selected objects only", default=False,
        description="Shoot only what is selected, instead of everything visible")
    front: EnumProperty(name="Front faces", default="AUTO", items=[
        ("AUTO", "Work it out", "From the doors and drawer fronts"),
        ("VIEW", "Toward my view", "The side the 3D view is looking at now"),
        ("-Y", "-Y", ""), ("Y", "+Y", ""), ("-X", "-X", ""), ("X", "+X", "")])
    setting: EnumProperty(name="Setting", default="STUDIO", items=[
        ("STUDIO", "Studio", "A seamless curved backdrop"),
        ("ROOM", "Room", "Wood floor and a wall behind the cabinets"),
        ("CUTOUT", "Cut-out", "Transparent background that keeps the floor shadow"),
        ("NONE", "My own scene", "Add no backdrop. Keeps any floor or room you modelled")])
    wall_color: FloatVectorProperty(
        name="Backdrop", subtype="COLOR", size=3, min=0, max=1, default=(0.80, 0.78, 0.75))
    floor_material: PointerProperty(
        name="Floor", type=bpy.types.Material,
        description="Material for the room's floor. Empty: a plain oak floor")
    light: EnumProperty(name="Light", default="SOFT", items=[
        ("SOFT", "Soft studio", "Large soft boxes, gentle shadows"),
        ("BRIGHT", "Bright and even", "Catalogue light, next to no shadow"),
        ("DAY", "Window daylight", "Sun through a window, blue sky fill"),
        ("DAPPLED", "Dappled sun", "Sun through leaves"),
        ("EVENING", "Evening", "Low warm sun through a window"),
        ("DRAMA", "Dramatic", "One strong side light, dark surroundings"),
        ("MINE", "My own lights", "The lights and world already in your scene")])
    brightness: FloatProperty(
        name="Brightness", default=0.0, min=-4, max=4, soft_min=-2, soft_max=2, update=_set_brightness,
        description="Stops added to the exposure Quick Shots measured. Works live")
    shots: EnumProperty(name="Shots", items=SHOTS, options={"ENUM_FLAG"},
                        default={"FRONT", "LEFT", "RIGHT", "DETAIL"})
    shape: EnumProperty(name="Shape", default="3:2", items=[
        ("3:2", "3:2", "Landscape"), ("16:9", "16:9", "Wide"),
        ("1:1", "1:1", "Square"), ("4:5", "4:5", "Portrait")])
    quality: EnumProperty(name="Quality", default="DRAFT", items=[
        ("DRAFT", "Quick", "1280 px, to choose angles and light"),
        ("GOOD", "Good", "1920 px"),
        ("FINAL", "Final", "3840 px, slow")])
    sweep_seconds: FloatProperty(
        name="Length", default=4.0, min=1.0, max=20.0, soft_max=10.0, unit="TIME_ABSOLUTE",
        description="One full loop: across and back")
    sweep_angle: FloatProperty(
        name="Sweep", default=build.math.radians(50), min=build.math.radians(5), max=build.math.radians(76),
        subtype="ANGLE", description="How far around the front the camera travels")
    sweep_size: EnumProperty(name="Size", default="640", items=[
        ("480", "480 px", "Small, for email or chat"), ("640", "640 px", ""),
        ("960", "960 px", "Sharp, but a large GIF")])
    sweep_mp4: BoolProperty(name="MP4 too", default=True,
                            description="Also save the sweep as an MP4 video, which is smaller and sharper")
    folder: StringProperty(
        name="Folder", subtype="DIR_PATH", default="",
        description="Each set gets its own folder in here. Empty: \"renders\" beside the .blend, or "
                    "Pictures/Quick Shots when it is not saved")


def source_of(scene):
    """The scene with the cabinets, whichever of the two is showing. Raises when it is gone."""
    if scene.get("qs_scene"):
        if scene.quick_shots.source is None:
            raise build.Problem("The scene these shots came from is gone")
        return scene.quick_shots.source
    return scene


def output_folder(source):
    chosen = source.quick_shots.folder
    if chosen:
        root = bpy.path.abspath(chosen)
    elif bpy.data.filepath:
        root = os.path.join(os.path.dirname(bpy.data.filepath), "renders")
    else:
        root = os.path.join(os.path.expanduser("~"), "Pictures", "Quick Shots")
    name = bpy.path.clean_name(bpy.path.display_name_from_filepath(bpy.data.filepath) or source.name)
    return os.path.join(root, f"{name} {time.strftime('%Y-%m-%d %H-%M-%S')}")


def view_direction(context):
    """Horizontal direction from the scene toward the viewer, or None outside a 3D view."""
    r3d = getattr(context, "region_data", None)
    if r3d is None:
        return None
    d = r3d.view_rotation @ build.Vector((0, 0, 1))
    return d if d.xy.length > 1e-3 else None


def set_up(context):
    shown = context.scene
    source = source_of(shown)
    if shown != source:  # settings edited while looking at the shots
        build.copy_settings(shown.quick_shots, source.quick_shots)
    scene = build.build(source, view_direction(context))
    if context.window:
        context.window.scene = scene
        for area in context.window.screen.areas:
            if area.type == "VIEW_3D":
                area.spaces.active.region_3d.view_perspective = "CAMERA"
    return scene


class QUICKSHOTS_OT_setup(bpy.types.Operator):
    bl_idname = "quick_shots.setup"
    bl_label = "Set up only"
    bl_description = ("Build the backdrop, lights and cameras without rendering. Running it again starts "
                      "over, including any camera you moved")

    def execute(self, context):
        try:
            scene = set_up(context)
        except build.Problem as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        self.report({"INFO"}, f"{len(build.cameras(scene))} cameras ready")
        return {"FINISHED"}


class _Render:
    """Renders a list of jobs one after another without freezing Blender. A job is
    (set-up function, file to write)."""

    def begin(self, scene):
        self.scene = scene
        r = scene.render
        self.keep = (scene.frame_current, scene.camera, r.filepath, scene.view_settings.exposure)
        self.folder = output_folder(source_of(scene))
        self.jobs = self.plan(scene)
        self.total = len(self.jobs)
        try:
            os.makedirs(self.folder, exist_ok=True)
        except OSError as e:
            raise build.Problem(f"Can't write to {self.folder}: {e.strerror}")
        scene["qs_folder"] = self.folder
        self.started = None

    def plan(self, scene):
        cams = build.cameras(scene)
        if not cams:
            raise build.Problem("There are no cameras to render")

        def aim(cam):
            scene.camera = cam
            scene.frame_set(int(cam.get("qs_frame", self.keep[0])))
            scene.view_settings.exposure = self.keep[3] + cam.get("qs_stops", 0.0)

        return [((lambda c=c: aim(c)), os.path.join(self.folder, f"{n:02d} {bpy.path.clean_name(c.name).replace('_', ' ')}.png"))
                for n, c in enumerate(cams, 1)]

    def next_job(self):
        aim, path = self.jobs.pop(0)
        aim()
        self.scene.render.filepath = path

    def restore(self):
        scene = self.scene
        frame, scene.camera, scene.render.filepath, scene.view_settings.exposure = self.keep
        scene.frame_set(frame)

    def done(self):
        """Runs after the last render. Returns the message to show."""
        return f"{self.total} shots in {self.folder}"

    def execute(self, context):
        try:
            self.begin(self.prepare(context))
        except build.Problem as e:
            self.report({"ERROR"}, str(e))
            return {"CANCELLED"}
        if bpy.app.background:
            while self.jobs:
                self.next_job()
                bpy.ops.render.render(write_still=True, scene=self.scene.name)
            self.report({"INFO"}, self.done())
            self.restore()
            return {"FINISHED"}
        self.busy = self.stopped = False
        bpy.app.handlers.render_complete.append(self.on_complete)
        bpy.app.handlers.render_cancel.append(self.on_cancel)
        self.timer = context.window_manager.event_timer_add(0.05, window=context.window)
        context.window_manager.modal_handler_add(self)
        return {"RUNNING_MODAL"}

    def on_complete(self, *_):
        self.busy = False

    def on_cancel(self, *_):
        self.busy, self.stopped = False, True

    def modal(self, context, event):
        if event.type != "TIMER" or self.busy or bpy.app.is_job_running("RENDER"):
            return {"PASS_THROUGH"}
        if self.stopped or not self.jobs:
            bpy.app.handlers.render_complete.remove(self.on_complete)
            bpy.app.handlers.render_cancel.remove(self.on_cancel)
            context.window_manager.event_timer_remove(self.timer)
            context.workspace.status_text_set(None)
            try:
                if self.stopped:
                    self.report({"WARNING"}, self.halted())
                    return {"CANCELLED"}
                self.report({"INFO"}, self.done())
            except build.Problem as e:
                self.report({"ERROR"}, str(e))
                return {"CANCELLED"}
            finally:
                self.restore()
            return {"FINISHED"}
        n = self.total - len(self.jobs)  # finished so far
        text = f"Quick Shots: {n + 1} of {self.total}"
        if n == 1:
            self.started = time.time()  # the first one also loads the scene: don't count it
        elif n > 1:
            text += f", about {(time.time() - self.started) / (n - 1) * len(self.jobs):.0f} s left"
        context.workspace.status_text_set(text + ". Esc in the render window stops")
        self.next_job()
        self.busy = True
        bpy.app.timers.register(self.fire, first_interval=0)
        return {"PASS_THROUGH"}

    def fire(self):
        """Starts the render from a timer of its own. Started from modal(), while Blender is still handing
        events to its panels, it can crash Blender 5.2 when a panel is just sliding open or shut."""
        started = False
        try:
            started = "CANCELLED" not in bpy.ops.render.render(
                "INVOKE_DEFAULT", write_still=True, scene=self.scene.name)
        finally:
            if not started:
                self.busy, self.stopped = False, True

    def halted(self):
        return "Stopped. The shots already done are in the folder"


class QUICKSHOTS_OT_shoot(_Render, bpy.types.Operator):
    bl_idname = "quick_shots.shoot"
    bl_label = "Set up and render"
    bl_description = "Build the backdrop, lights and cameras from these options, then render every shot"

    def prepare(self, context):
        return set_up(context)


class QUICKSHOTS_OT_render(_Render, bpy.types.Operator):
    bl_idname = "quick_shots.render"
    bl_label = "Render again as it is"
    bl_description = ("Render every camera in this scene with whatever you changed by hand. Cameras you "
                      "add are included; hide one from renders to skip it")

    @classmethod
    def poll(cls, context):
        return bool(context.scene.get("qs_scene"))

    def prepare(self, context):
        build.render_settings(context.scene, context.scene.quick_shots)
        return context.scene


class _Movie(_Render):
    """Renders the frames of plan() small, then writes them as a GIF (and an MP4). A plain class: Blender
    drops an operator when another one that inherits from it registers."""
    HUNDREDTHS = 6  # per frame; GIF counts in 1/100 s
    NAME = ""

    def prepare(self, context):
        scene = context.scene
        return scene if scene.get("qs_scene") else set_up(context)

    def begin(self, scene):
        r, c = scene.render, scene.cycles
        self.look = (r.resolution_x, r.resolution_y, c.samples, c.adaptive_threshold, r.image_settings.color_mode)
        self.temp = tempfile.mkdtemp(prefix="quick_shots_")
        try:
            super().begin(scene)
        except Exception:
            shutil.rmtree(self.temp, ignore_errors=True)
            raise
        s = scene.quick_shots
        r.resolution_x = int(s.sweep_size)
        r.resolution_y = round(r.resolution_x / build.SHAPES[s.shape] / 2) * 2
        c.samples, c.adaptive_threshold = 48, 0.04

    def frame_jobs(self, aim, count):
        self.files = [os.path.join(self.temp, f"{i:04d}.png") for i in range(count)]
        return [((lambda i=i: aim(i)), f) for i, f in enumerate(self.files)]

    def done(self):
        frames = [self.read(f) for f in self.files]
        name = os.path.join(self.folder, self.NAME)
        gif.write(name + ".gif", frames, self.order, [self.HUNDREDTHS * n for n in self.shown])
        made = f"{self.NAME}.gif"
        if self.scene.quick_shots.sweep_mp4:
            build.write_mp4(name + ".mp4", [self.files[i] for i, n in zip(self.order, self.shown) for _ in range(n)],
                            self.HUNDREDTHS)
            made += f" and {self.NAME}.mp4"
        return f"{made} in {self.folder}"

    def read(self, path):
        """The frame as pixels. A cut-out goes on white, since GIF and MP4 have no soft transparency."""
        image = bpy.data.images.load(path)
        try:
            image.colorspace_settings.name = "Non-Color"  # finished colours: hand them over as they are
            w, h = image.size
            px = np.empty(w * h * 4, np.float32)
            image.pixels.foreach_get(px)
            px = px.reshape(h, w, 4)
            if self.scene.render.film_transparent:
                px[..., :3] = px[..., :3] * px[..., 3:] + 1 - px[..., 3:]
                px[..., 3] = 1
                image.pixels.foreach_set(px.ravel())
                image.save()
            return (px[::-1, :, :3] * 255 + 0.5).clip(0, 255).astype(np.uint8)
        finally:
            bpy.data.images.remove(image)

    def halted(self):
        return "Stopped. No GIF was made"

    def restore(self):
        super().restore()
        r, c = self.scene.render, self.scene.cycles
        r.resolution_x, r.resolution_y, c.samples, c.adaptive_threshold, r.image_settings.color_mode = self.look
        shutil.rmtree(self.temp, ignore_errors=True)


class QUICKSHOTS_OT_sweep(_Movie, bpy.types.Operator):
    bl_idname = "quick_shots.sweep"
    bl_label = "Make a sweep GIF"
    bl_description = ("Move the camera gently across the front and back, as a loop. A door and drawer "
                      "animation in your scene plays on the way across and closes on the way back")
    NAME = "Sweep"

    def plan(self, scene):
        cam, pose = build.sweep_rig(scene)
        half = max(2, round(scene.quick_shots.sweep_seconds * 100 / self.HUNDREDTHS / 2))

        def aim(i):
            scene.camera = cam
            pose(i / half)

        self.order = list(range(half + 1)) + list(range(half - 1, 0, -1))
        self.shown = [1] * len(self.order)
        return self.frame_jobs(aim, half + 1)


class QUICKSHOTS_OT_tour(_Movie, bpy.types.Operator):
    bl_idname = "quick_shots.tour"
    bl_label = "Make a tour GIF"
    bl_description = ("One smooth move, as a loop: round the cabinets while they open, in to a drawer's side, up "
                      "over it to look inside, to the edge of the top and back. Lasts about five times as long as "
                      "a sweep, and takes longer to render")
    HUNDREDTHS = 8
    NAME = "Tour"

    def plan(self, scene):
        cam, pose, count, self.release = tour.rig(scene, self.HUNDREDTHS / 100)
        self.order, self.shown = list(range(count)), [1] * count

        def aim(i):
            scene.camera = cam
            pose(i)

        return self.frame_jobs(aim, count)

    def begin(self, scene):
        self.release = lambda: None
        try:
            super().begin(scene)
        except Exception:
            self.release()
            raise

    def restore(self):
        self.release()
        super().restore()


class QUICKSHOTS_OT_back(bpy.types.Operator):
    bl_idname = "quick_shots.back"
    bl_label = "Back to my scene"
    bl_description = "Return to the scene you were working in. The Quick Shots scene is kept"

    @classmethod
    def poll(cls, context):
        return bool(context.scene.get("qs_scene")) and context.scene.quick_shots.source is not None

    def execute(self, context):
        shots = context.scene
        source = shots.quick_shots.source
        build.copy_settings(shots.quick_shots, source.quick_shots)
        context.window.scene = source
        for area in context.window.screen.areas:
            if area.type == "VIEW_3D" and area.spaces.active.region_3d.view_perspective == "CAMERA":
                area.spaces.active.region_3d.view_perspective = "PERSP"
        return {"FINISHED"}


class QUICKSHOTS_OT_remove(bpy.types.Operator):
    bl_idname = "quick_shots.remove"
    bl_label = "Remove Quick Shots scene"
    bl_description = "Delete the backdrop, lights and cameras Quick Shots made. Your own scene is not touched"
    bl_options = {"REGISTER", "UNDO"}

    @classmethod
    def poll(cls, context):
        return build.existing(context.scene) is not None

    def execute(self, context):
        scene = build.existing(context.scene)
        if context.scene == scene:
            if scene.quick_shots.source is None:
                self.report({"ERROR"}, "The scene these shots came from is gone")
                return {"CANCELLED"}
            bpy.ops.quick_shots.back()
        build.remove(scene)
        return {"FINISHED"}


class QUICKSHOTS_OT_open_folder(bpy.types.Operator):
    bl_idname = "quick_shots.open_folder"
    bl_label = "Open the renders"

    @classmethod
    def poll(cls, context):
        return os.path.isdir(context.scene.get("qs_folder", ""))

    def execute(self, context):
        bpy.ops.wm.path_open(filepath=context.scene["qs_folder"])
        return {"FINISHED"}


class QUICKSHOTS_PT_panel(bpy.types.Panel):
    bl_label = "Quick Shots"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Quick Shots"

    def draw(self, context):
        scene, s, layout = context.scene, context.scene.quick_shots, self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        col = layout.column()
        col.prop(s, "only_selected")
        col.prop(s, "front")

        col = layout.column()
        col.prop(s, "setting")
        if s.setting in {"STUDIO", "ROOM"}:
            col.prop(s, "wall_color", text="Wall" if s.setting == "ROOM" else "Backdrop")
        if s.setting == "ROOM":
            col.prop(s, "floor_material")

        col = layout.column()
        col.prop(s, "light")
        col.prop(s, "brightness", slider=True)

        col = layout.column(align=True)
        col.label(text="Shots")
        grid = col.grid_flow(columns=2, align=True, row_major=True)
        grid.use_property_split = False
        for key, *_ in SHOTS:
            grid.prop_enum(s, "shots", key)

        col = layout.column()
        col.prop(s, "shape")
        col.prop(s, "quality")
        col.prop(s, "folder")

        col = layout.column()
        col.scale_y = 1.5
        col.operator("quick_shots.shoot", icon="RENDER_STILL")
        row = layout.row(align=True)
        row.operator("quick_shots.setup")
        if scene.get("qs_scene"):
            row.operator("quick_shots.back")
            layout.operator("quick_shots.render")
            layout.operator("quick_shots.open_folder", icon="FILE_FOLDER")
        if build.existing(scene):
            layout.operator("quick_shots.remove", icon="TRASH")

        notes = scene.get("qs_notes")
        if notes:
            box = layout.box()
            box.label(text="What it worked out", icon="INFO")
            for line in notes.split("\n"):
                box.label(text=line)


class QUICKSHOTS_PT_sweep(bpy.types.Panel):
    bl_label = "Moving GIF"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "Quick Shots"
    bl_parent_id = "QUICKSHOTS_PT_panel"

    def draw(self, context):
        s, layout = context.scene.quick_shots, self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        col = layout.column()
        col.prop(s, "sweep_seconds")
        col.prop(s, "sweep_angle", text="Angle")
        col.prop(s, "sweep_size")
        col.prop(s, "sweep_mp4")
        col = layout.column()
        col.scale_y = 1.3
        col.operator("quick_shots.sweep", icon="CAMERA_DATA")
        col.operator("quick_shots.tour", icon="VIEWZOOM")


CLASSES = (QuickShotsSettings, QUICKSHOTS_OT_setup, QUICKSHOTS_OT_shoot, QUICKSHOTS_OT_render,
           QUICKSHOTS_OT_sweep, QUICKSHOTS_OT_tour, QUICKSHOTS_OT_back, QUICKSHOTS_OT_remove, QUICKSHOTS_OT_open_folder,
           QUICKSHOTS_PT_panel, QUICKSHOTS_PT_sweep)


def register():
    for c in CLASSES:
        bpy.utils.register_class(c)
    bpy.types.Scene.quick_shots = PointerProperty(type=QuickShotsSettings)


def unregister():
    del bpy.types.Scene.quick_shots
    for c in reversed(CLASSES):
        bpy.utils.unregister_class(c)
