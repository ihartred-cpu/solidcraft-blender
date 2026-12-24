# The Handoff add-on

The Handoff add-on finishes an imported kitchen: wood, detailed hardware, real glass, and
doors and drawers that open. Woods and hardware are picked in the sidebar. The woods have their own guide:
[Picking materials](materials.md). Jobs from Cabinet Vision, PYTHA and
Home Builder have [one too](other-programs.md). This page covers the rest.

A file called `looks.json` is optional. It can list the wood, the glass and how far things open, so a shop
can pass one setup around.
[examples/looks.json](../examples/looks.json) is a working one to copy.

In Blender it lives in the 3D view's sidebar (press N) under **Handoff**. Press
**All of it**, or run one step at a time. If you have a `looks.json`, pick it first.

Import the `.usdz` with **Scene Instancing** unticked. With it ticked, Blender leaves the plain
hardware out. File paths in `looks.json` can be full paths, or relative to the file itself.

## Wood photos in looks.json

```json
"looks": {
  "Birch plywood": {"color": "wood/oak-color.jpg", "roughness": "wood/oak-roughness.jpg", "size_mm": [600, 1200]},
  "Oak":           {"color": "oak.jpg", "size_mm": [1200, 600], "grain": "horizontal"},
  "MDF":           {"rgb": "#b49a7c", "roughness_value": 0.8}
}
```

| Setting | What it does |
|---|---|
| `color` | The photo. Use `rgb` instead for a plain colour. |
| `size_mm` | The photo's real width and height, so the grain comes out life size. |
| `grain` | Which way the grain runs in the photo: `vertical` (the default) or `horizontal`. |
| `roughness`, `normal` | Optional maps to go with the photo. Normal maps are the OpenGL kind. |
| `roughness_value` | 0 is a mirror, 1 is fully matte. Used when there's no roughness map. |
| `random_offset` | On by default: each board starts at a different spot in the photo. |

Each board keeps the grain direction SolidCraft gave it.

### Grain-matched fronts

Tick **Grain-matched fronts** to run the wood on from one front to the next, as if they were cut from one
sheet: down a drawer stack, across a pair of doors, and from a tall's lower doors to its upper ones. Leave
it off and each front starts at its own spot in the photo.

- Shut the doors and drawers first. It reads which fronts belong together from where they stand.
- It joins fronts whose sides line up with only a small gap between them, in the same wood with the
  grain running the same way. Two cabinets side by side stay separate.
- The photo has to be bigger than the set of fronts, or its repeat will show.

**If nothing changes,** the name doesn't match. The key has to be the start of the material's name in
Blender, which is usually the SolidCraft material, such as `Birch_plywood_Blender_12`. When that material
has an appearance of its own, Blender shows the appearance's name instead. The message after **Wood
photos** lists the names that nothing matched. You can also click a board, look at its Material tab, and
use that name without the last part (`_Blender_12`). Spaces and underscores count as the same.

**Big designs.** SolidCraft saves wood on at most 128 boards in one design, and its **Wood textures** step
stops with an error past that. Export anyway: Handoff lays the wood on the rest itself, with the grain along
each board's longest side.

## Hardware

Woodwork sends hinges and runners over as simple stand-ins. Choose what replaces them in the **Hardware**
panel, then press **Put the hardware on** (or **All of it**). Change a dropdown and press it again to swap
them all. The models are shared, so a big kitchen stays light.

Simple hinges, plates, runners, bar pulls and round knobs are built in. An undermount runner shows the profile
screwed to the cabinet's side, laid out to common Blum sizes. The panel lists the kinds the job has a use for.
**Make these my defaults**, under **More**, starts every new scene on what's picked now.

A Cabinet Vision job draws its own hardware, and it stays unless you say otherwise. Tick **Hinges**, **Plates**
or **Runners** under **Replace the job's own**, then press **Put the hardware on**. For now the new hinge cup
doesn't sit exactly on the boring, and a pulled-out drawer doesn't look joined to its runner.

### Casters, legs and shelf pins

These go on by themselves, with nothing to pick:

- **Casters** become a locking swivel caster. The wheel and fork are sized to the height under the cabinet, and
  the 80 mm plate and its screws stay life size.
- **Legs** become a black plastic adjustable leg, turned out to the right height. Front legs get a clip for the
  toe kick. So far they've only been tried on test boxes.
- **Shelf pins** are round 5 mm pins. They only go in holes with a loose shelf on them, so the spare holes stay empty.

### Pulls and knobs

Woodwork exports the handle holes but no handles. The add-on finds the holes: two get a pull, stretched to
fit, and one gets a knob. **Pulls on**, under **More**, decides the rest:

| Choice | What gets one |
|---|---|
| Handle holes | Only fronts with holes drilled for a handle. This is the default. |
| Holes, and the usual spot on the rest | Every front. Ones without holes get it where Woodwork would have drilled. |
| No pulls | Nothing. |

The second choice also puts pulls on doors meant to have none, so decide per job. A corner door's return
leaf never gets one.

### Using a part you've put in the scene

The quickest way to use your own hardware. Press **Put the hardware on** first, so there are hinges and pulls to aim at. On a Cabinet Vision job,
adding your part also ticks that kind under **Replace the job's own**.

1. Bring your part into the Blender file, and put it where one belongs, right over the hinge, plate, runner, pull or
   knob that's there.
2. Select it and press **Add my part to the library** under **Hardware**.
3. Check what it is and name it. For a hinge or an undermount runner, say whether it **rides with the door or drawer**
   or **stays on the cabinet**. To use both halves, add them one after the other under the same name.

It goes on every matching spot, and is saved to your [hardware folder](#where-your-choices-are-kept), so it's in the
dropdown on later jobs. Your original is hidden in a collection called *Handoff set aside*. A runner isn't stretched to
other lengths. LEGRABOX sides, pocket slides and sliding gear are added with **Line up a new model**, under **More**.

### Adding your own model

For a real hinge or runner, download the part from its maker and keep it on your own computer. Makers
don't generally let you pass their CAD on, so don't add it to a copy of this project.
[hardware-demo.blend](../examples/hardware-demo.blend) has plain home-made parts to practise on.

1. Open **Line up a new model** under **Hardware** > **More**, choose what it's **For**, and pick the **File**. It reads `.dae`, `.glb`,
   `.fbx`, `.obj`, `.stl`, `.usd` and `.blend`. For a `.blend`, also name the **Collection** to
   use. **Look at a hardware file** opens it by itself and lists its parts.
2. Fill in which **Parts** move with the front, which **Stay on the cabinet**, and which **Run out half
   way**. A `*` matches anything.
3. Adjust **Turn** and **Move**, pressing **Try it** each time, until it sits right on the stand-ins.
4. Give it a **Name** and press **Save as a choice**. It's now in the dropdown.

A side-mount runner has three members. Save each one under the same name.

| Setting | What it does |
|---|---|
| Fit | **File's origin** uses the file's own zero point, **Centre** centres it on the stand-in. |
| Hand | Which way the file is drawn. The other side gets its mirror image. |
| Keep | The share of triangles to keep. 0.3 is usually hard to tell from the original. |
| Screw spacing | For pulls: the spacing it's drawn at, so it can be stretched to the holes. |

Where a model's zero point and axes should be:

- **Hinge:** the cup's centre on the back of the door. -Y points out through the door, +X away from the
  hinge edge, Z along it.
- **Plate:** +Y off the cabinet side, X along its depth.
- **Runner:** the front end, running back along +Y, Z up.
- **Pull:** on the door's face, midway between the screws. X runs along the screws, -Y out of the door.

### Where your choices are kept

Set a **Hardware folder** under **Edit > Preferences > Add-ons > Blender Handoff**. Your choices are saved
there in `hardware.json`, and models inside the folder move with it, so a shop can share one on a network
drive. Without one they go in Blender's own user folder. Updating the add-on doesn't touch either.

### Hardware in looks.json

A job's `looks.json` can name its hardware too. It then shows up in the dropdowns as **As in looks.json**
and is used first. **Keep looks.json's hardware as choices**, under **More**, saves it for other jobs.

```json
"hardware": {
  "HW hinge": {"file": "hardware-demo.blend", "collection": "Hinge cup", "fit": "origin",
               "stay": {"collection": "Hinge arm"}},
  "HW slide under *": {
    "file": "D:/CAD/my-runner.dae", "fit": "origin", "hand": "+x", "offset_mm": [6, 0, 0],
    "pick": ["drawer-part*"],
    "stay": {"pick": ["cabinet-part*"]},
    "half": {"pick": ["carriage-part*"]},
    "lighten": 0.3
  }
}
```

The names to use are `HW hinge`, `HW hinge crank *`, `HW hinge plate`, `HW slide cabinet *`,
`HW slide middle *`, `HW slide drawer *` and `HW slide under *` (undermount). `pick` is the parts that move,
`rotate_deg`, `offset_mm`, `scale` and `units` line the model up, `"colors": "file"` keeps the maker's flat
CAD colours, and `finish` changes single parts, such as `{"cap*": "brushed nickel"}`.

A hinge's two levers can turn on their own. Name them as `lever1` and `lever2`, and give the four pins
as `linkage`: millimetres in the hinge's frame (see above), `arm` the pins on the arm and `cup` the pins in
the cup, lever 1 joining the first of each. Without `linkage` the add-on uses the built-in hinge's pins.

```json
"HW hinge": {
  "file": "D:/CAD/hinge.dae", "fit": "origin", "rotate_deg": [0, 180, 0], "offset_mm": [-6.5, 38.5, 0],
  "pick": ["cup-part*"],
  "stay": {"pick": ["arm-part*", "cover-part*"]},
  "lever1": {"pick": ["inner-lever*"]},
  "lever2": {"pick": ["outer-lever*"]},
  "linkage": {"arm": [[2.0, 4.2], [11.5, -4.1]], "cup": [[-13.4, -2.3], [-8.6, -6.9]]}
}
```

## Drawer outlet

Select any part of a drawer that opens and press **Add** under **Outlet in the selected drawer** in the
**Hardware** panel. A charging outlet goes on the
back of the box, and its cord arm unfolds as the drawer runs. Pick **White**, **Black** or **Stainless** in the box that
appears at the bottom left of the view. **Remove** takes it out.

It's our own simple model at the sizes of a slim in-drawer outlet (cover 182 x 64 x 7.5 mm, box 49 mm deep). It warns
you when the drawer box is too narrow or low for it, has less than 2 in behind it, or the cabinet is over 24 in deep.
No cutout is drawn in the drawer back, and the arm isn't part of the collision check.

## Glass

Woodwork's glass panes become real glass on their own. An aluminum door's insert picks its kind (satin,
grey, bronze, reeded, low iron, backpainted). `"glass": {"default": "clear"}` sets the rest. A board of your own
becomes glass when its name ends in `glass`, such as a shelf. Daylight passes through it, so the inside of the
cabinet isn't black.

## Doors and drawers

Every door and drawer follows one slider, **Open** in the sidebar, from 0 to 1. It's also keyed over
time: closed, open, closed. Quick Shots uses that for its doors-open picture and its sweep.

```json
"fronts": {"door_angle_deg": 100, "drawer_open": 0.6, "frames": [1, 40, 80, 120]}
```

- `drawer_open` is a share of the runner's length.
- A door moves the way a concealed hinge moves it: out and forward as it turns, not on one pin. The cup
  and the levers go with it, and the levers turn on the arm.
- A door stops before it reaches the next door or drawer, the space that one opens into, a filler or a
  wall. The report says how far each such door opens.
- A rollout behind doors waits until they're open. Everything else opens together. A door that would meet
  something in front of it straight away (a blind corner's) still opens fully, and the report names it.
- The return leaf of a corner cabinet's door swings with the first. It doesn't get a pull.
- A door with no hinges, or a drawer with no runners, doesn't move by itself. You can add the motion by hand, as below.

## Other ways to open

These are the buttons under **Selected panel**. Select the panel in the 3D view and press one. The biggest selected
part is the front. Handles on its face and anything else you select go with it. It follows the **Open** slider like
everything else, and **Back to fixed** puts it back as it was.

On a Cabinet Vision, PYTHA or Home Builder job, press **All of it** first. The panel has to be upright.

| Button | What it does |
|---|---|
| Hinge left, Hinge right | A normal door, with hinges and plates. The side is as you face it. |
| Pocket left, Pocket right | The door swings square to the front, then slides back into the cabinet. |
| Sliding doors | Two doors on a track along the top. Select both. |
| Trash pull-out | The front runs out with two bins. |
| File drawer | The front runs out with a box of hanging files. |
| Flap up (HK top) | Tilts up 107 degrees on an arm each side. |
| Small flap up (HK-S) | The same, on a compact stay, for a small light front. |
| Lift straight up (HL) | Rises and stays upright. |
| Folding lift (HF) | Two panels, one above the other, fold up together. Select both. |
| Up and over (HS) | Goes up and leans back over the cabinet. |

The hardware is our own simple version, not the makers' models. The lift-ups' paths are close to Blum's, but Blum
doesn't publish them, so they're approximate. Use the maker's own sheets for drilling and clearances.

**Pocket doors** get two slides, their channels on the pocket wall and the shaft that joins them, laid out like KV's
8091. The slide is picked to suit the door and the cabinet's depth, and the message says how far the door goes in and
how much stays out. The pocket wall isn't drawn. Shelves, a top or a bottom that reach into the pocket have to be cut
back in your design, and the message names what's in the way.

**Sliding doors** are laid out like Häfele's Slido F-Line21 12C, for doors 16 to 19 mm thick, up to 1000 mm wide and 6
to 12 kg. Outside that it still works, but it warns you. If both doors sit in one plane, the back one is moved in onto
its own track. The groove and the drilling in the doors aren't cut.

You can put your own models in for the pocket slides and the sliding gear, like any other
[hardware](#adding-your-own-model).

### Check for collisions

Runs every front from shut to open, one at a time, with the rest shut. Fronts that hit something are selected and
listed in a text called *Handoff collisions*, in Blender's Text Editor. Each motion you add by hand is checked as you
add it.

It finds doors, drawers and boxes running into the job. It doesn't check the hardware, or two fronts that are open at
the same time, and it ignores anything under 2 mm. So a clean result isn't a promise.

## Section cut

![A demo kitchen cut from the side, with the drawers open](images/section.jpg)

*A plain render of the example kitchen.*

Under **Section cut**, press **Front**, **Side** or **Top** to cut that side away. The cut goes through the selected part,
or the middle of the job. It appears as a flat sheet in the 3D view: press G to move it, R to tilt it, and I to key it.
**Animate the cut** keys it sweeping in from the current frame, and then the fronts opening. **Remove the cut** puts
everything back.

Boards and hardware are both cut, and the cut faces show in flat red. Nothing is changed in the meshes: the cut is done
in the materials, so it shows in **Material Preview** and renders, not in Solid view. It has been rendered with Cycles,
not yet with Eevee. Materials linked from another file stay whole.
