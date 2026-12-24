# SolidCraft to Blender

**Turn a SolidCraft cabinet design into finished pictures.** Export the design from SolidCraft, open it
in Blender, and pick your wood and hardware. You get a set of rendered pictures with real wood grain,
hinges and pulls, and doors that open, plus a short moving GIF. The Blender half also takes Cabinet Vision and
PYTHA jobs, and there's early support for Home Builder.

![A demo kitchen in teak with a marble counter](docs/images/hero.jpg)

*This picture also used a few paid extras. [See what went into the pictures](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/pictures.md).*

## What it does

- **Real wood.** Puts wood on every board at life size, with the grain running the right way. Start with the
  built-in woods, or use your own photos and materials. With a photo, tick a box to match the grain across
  drawer stacks and door pairs.
- **Hardware.** Adds hinges, drawer runners, pulls, knobs, casters, adjustable legs and shelf pins. They're all
  built in, and you can use your own hinge, runner and pull models.
- **Doors and drawers that open.** Doors move out and around like they do on a real concealed hinge, and stop
  before they hit something. Drawers slide on their runners.
- **Other ways to open.** Select a panel and press a button to make it a pocket door, a lift-up, a sliding door or a
  pull-out, with its hardware. [See them all](#more-ways-to-open).
- **Swap materials by dragging.** Drag a material onto a door and put it on all the fronts in one click, or pick it
  and press Fronts, Drawer boxes or Cabinets.
- **Your own part as hardware.** Put your hinge or pull where one belongs, select it, and it's used everywhere and
  saved for later jobs.
- **A drawer outlet.** Adds a charging outlet to a drawer, with a cord arm that moves with it.
- **Section cut.** Slices away the front, side or top, boards and hardware alike, and can animate the cut.
  [How it looks](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/handoff.md#section-cut)
- **A collision check.** Runs every front through its travel and lists what hits what.
- **The photo studio.** Builds the room, sets the lights and exposure, and places the cameras.
- **The pictures.** Renders the whole set in one go: front, left, right, from above, doors open, and
  close-ups of a handle, a drawer box and a cabinet's inside. Add a moving GIF if you want one: a short sweep, or a longer tour.

![A camera sweep while the doors and drawers open](docs/images/sweep.gif)

*The sweep.*

![A tour of the workbench, moving in on a drawer slide and the top's corner](docs/images/tour.webp)

*The tour. This one was filmed by hand on the workbench. Quick Shots now makes the same kind of move on your own
cabinets: round them while they open, in to a drawer, up over its side, on to the edge of the top and back.*

## More ways to open

Handoff opens the doors and drawers it recognises by itself. For the rest, select the panel, press a button in the
**Handoff** tab, and it gets the motion and the hardware:

![Nine motions: pocket door, sliding doors, trash pull-out, four lift-ups, a folding lift and a file drawer](docs/images/motions.jpg)

There's a plain **Hinge left** and **Hinge right** too. **Back to fixed** undoes any of them, and **Check for
collisions** tells you if a door meets a shelf, a soffit or its neighbour. The hardware is our own simple version, laid
out after the real thing (Blum lift systems, KV pocket slides, Häfele sliding gear). It's for pictures, so don't
drill from it. [How each one works](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/handoff.md#other-ways-to-open)

## How the chain works

It starts with [Woodwork](https://workshop.solidcraft.io/plugin/tomasdjo/woodwork), SolidCraft's free cabinet plugin.
Each tool hands its work to the next, so a change to the cabinet is an export away from a new picture.

| | Tool | What you do there | What it hands on |
|---|---|---|---|
| 1 | **Woodwork**, in SolidCraft | Choose sizes, doors, drawers, joints, runners and materials. It builds every board, with the hinge, runner and handle holes drilled | A cabinet with named parts: this is a door, this is its hinge, this is birch plywood |
| 2 | **Export for Blender**, in SolidCraft | Press one button | One `.usdz` file with every board, its material and its grain direction, and a plain stand-in for each hinge and runner |
| 3 | **Handoff**, in Blender | Pick your woods, hinges, runners and pulls | A finished cabinet: life-size wood, real hardware in place of the stand-ins, and doors and drawers that open |
| 4 | **Quick Shots**, in Blender | Pick a room, a light and your shots | The pictures and the GIF |

The names are what make it work. Handoff knows which boards swing or slide, and where each hinge goes,
because Woodwork named them. Boards you draw yourself get their wood too, but they
only open if you [add the motion by hand](#more-ways-to-open).

## Cabinet Vision and PYTHA

Handoff and Quick Shots also take jobs from these two. You skip the SolidCraft steps: import the job into
Blender, press **All of it**, then set up your shots.

| | Import it with | Confirmed working | Not yet |
|---|---|---|---|
| **Cabinet Vision** `.dae` | [Cabinet Vision to Blender](https://github.com/ihartred-cpu/Cabinet-Vision-to-Blender) | Doors, drawers and rollouts open. So do LEGRABOX drawers, if your Cabinet Vision has the [LEGRABOX package](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/other-programs.md#legrabox). Metal parts get their finishes, and woods are picked from the material names | Fronts exported without hinges stay shut. You can [hang those by hand](#more-ways-to-open). Bare CV colours need a wood picked by hand. Corner and angled cabinets are untested |
| **PYTHA** `.glb` | Blender's own glTF import | Doors open on their LH or RH side, drawers open with their boxes and handles, and woods are picked from the material names | Only tried on base cabinets with Kitchen Wizard's group names. Grain always runs along a board's longest side |

Both keep the hinges, runners and handles from the job. The hardware picker doesn't swap them yet.

**Home Builder 5** support is new and has been run on one real job, with frameless cabinets. Press **All of it** in your Home
Builder file, and it works on a copy, so your own scene stays as it is.

[Steps and known gaps](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/other-programs.md)

## Install

You need three files: one for SolidCraft and two for Blender (4.2 or newer, tested on 5.2). For Cabinet Vision or
PYTHA jobs you only need the two for Blender, plus the importer above for Cabinet Vision.

| Download | Where it goes |
|---|---|
| [SolidCraft plugin](https://github.com/ihartred-cpu/solidcraft-blender/raw/main/downloads/solidcraft-plugin-blender-handoff-0.3.0.zip) | In SolidCraft, **Preferences > Plugins > Install plugin…**, then choose a folder for the exports |
| [Handoff for Blender](https://github.com/ihartred-cpu/solidcraft-blender/raw/main/downloads/blender_handoff-0.14.0.zip) | Drag the zip into the Blender window |
| [Quick Shots for Blender](https://github.com/ihartred-cpu/solidcraft-blender/raw/main/downloads/quick_shots-0.4.0.zip) | Drag the zip into the Blender window |

## From design to pictures

1. **Export.** In SolidCraft, open your Woodwork design and press **Export for Blender** on the ribbon.
2. **Import.** In an empty Blender file, use **File > Import > Universal Scene Description** and pick the
   exported `.usdz`. **Untick Scene Instancing** first, or the hinges and runners come in empty.
3. **Dress it.** Press N in the 3D view and open the **Handoff** tab. Choose your hardware and press
   **All of it**. The woods are picked from the material names, and you can change them under **Materials**.
   If your doors have no handle holes, set **Pulls on** to **Holes, and the usual spot on the rest**.
4. **Shoot it.** Open the **Quick Shots** tab, pick a room, a light and your shots, and press **Set up and
   render**.

| | |
|---|---|
| ![Front](docs/images/front.jpg) | ![Three-quarter left](docs/images/left.jpg) |
| ![A door hinge, open](docs/images/interior.jpg) | ![Doors and drawers open](docs/images/doors-open.jpg) |
| ![A drawer box](docs/images/drawer-box.jpg) | ![A LEGRABOX drawer](docs/images/legrabox.jpg) |
| ![A mobile workbench](docs/images/workbench-left.jpg) | ![The workbench, open](docs/images/workbench.jpg) |

Woodwork made the cabinets in both designs. On the kitchen, the fillers, sink skirt, rollout's scoop, toe kick
and crown starter were drawn by hand, and so were the counter, sink, light rail and props in the top picture.
The LEGRABOX drawer began as a wood one, because Woodwork doesn't draw them. [What was made by hand](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/pictures.md#what-was-made-by-hand)

## Try it without SolidCraft

[Download the project](https://github.com/ihartred-cpu/solidcraft-blender/archive/refs/heads/main.zip), unzip it, and start at step 2 with
`examples/demo-kitchen.usdz`. For the wood below, pick `examples/looks.json` in the Handoff tab before you
press **All of it**. With nothing else added, you get this:

| | |
|---|---|
| ![The example kitchen, closed](docs/images/example-kitchen.jpg) | ![The example kitchen, open](docs/images/example-kitchen-open.jpg) |

## Guides

- [Picking materials](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/materials.md): the built-in woods, your own photos, board edges,
  and different woods for fronts and cabinets.
- [Handoff](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/handoff.md): pocket doors, lift-ups and sliding doors, your own hardware models, the drawer outlet, section cuts, glass, wood lists in a file, and what to do
  if the wood doesn't change.
- [Cabinet Vision, PYTHA and Home Builder jobs](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/other-programs.md): how to import them, what works and what doesn't yet.
- [Quick Shots](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/quick-shots.md): every option, and how long renders take.
- [How the pictures were made](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/pictures.md): the other tools and the hand edits.
- [Working on the code](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/building.md): what's in each folder, and how to build it.

## License

The Blender add-ons are under the [GNU GPL, version 3 or later](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/LICENSE), the SolidCraft plugin is
[MIT](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/solidcraft-plugin/LICENSE), and the examples are
[free for any use](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/examples/LICENSE.md).

This is an independent project. It isn't made or endorsed by SolidCraft, Blender or any hardware maker named here.
