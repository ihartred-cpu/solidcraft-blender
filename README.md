# SolidCraft to Blender

Takes a cabinet design from SolidCraft to finished renders in Blender: real wood with the grain running
the right way, hardware, doors that open, and a set of pictures from every angle.

![A demo kitchen in walnut with a marble counter](docs/images/hero.jpg)

![A camera sweep while the doors and drawers open](docs/images/sweep.gif)

These pictures had some extra help on top of what you'll download here.
[How the pictures were made](#how-the-pictures-were-made) lists all of it.

It comes in three pieces, each with its own download:

| Piece | Goes into | What it does |
|---|---|---|
| [solidcraft-plugin-blender-handoff](downloads/solidcraft-plugin-blender-handoff-0.2.0.zip) | SolidCraft | Lays the grain on every board and exports a `.usdz` |
| [blender_handoff](downloads/blender_handoff-0.4.2.zip) | Blender | Puts on your wood photos, hinges, runners, pulls and glass, and makes the fronts open |
| [quick_shots](downloads/quick_shots-0.1.2.zip) | Blender | Sets up the room, lights and cameras, and renders the set |

Quick Shots also works by itself, on any cabinets you have in Blender.

The cabinets are expected to come from the Woodwork plugin for SolidCraft, because the add-ons
recognize doors, drawers and hardware by the names Woodwork gives them.

## Install

**In SolidCraft:** go to **Preferences > Plugins > Install plugin…** and pick the first zip. It asks
which folder to put exports in, so choose one you'll find again.

**In Blender:** drag the other two zips into the window, one at a time. They need Blender 4.2 or newer,
and have been tested on 5.2 only.

To render quickly, check that Blender uses your graphics card under
**Edit > Preferences > System > Cycles Render Devices**.

## Try it without SolidCraft

The [examples](examples) folder has two designs, each as a SolidCraft file (`.sc`) and already exported
(`.usdz`). Download the whole project (**Code > Download ZIP** on GitHub), unzip it, and start at step 2
below with `examples/demo-kitchen.usdz` or `examples/demo-workbench.usdz`, and `examples/looks.json`.

This is what they give you with nothing else added. The kitchen's counter has no material yet, and the
wood is a generated stand-in:

| | |
|---|---|
| ![The example kitchen, closed](docs/images/example-kitchen.jpg) | ![The example kitchen, open](docs/images/example-kitchen-open.jpg) |
| ![The example workbench, closed](docs/images/example-workbench.jpg) | ![The example workbench, open](docs/images/example-workbench-open.jpg) |

## From design to pictures

### 1. Export from SolidCraft

![The demo kitchen in SolidCraft](docs/images/solidcraft.png)

Open your kitchen and press **Export for Blender** in the **Blender** group on the ribbon. Set
**Grain runs** to **Vertical on standing boards** if you want doors and drawer fronts to match.

### 2. Bring it into Blender

Start a new file and delete the default cube, camera and light. Then use **File > Import > Universal
Scene Description** and pick the `.usdz`.

**Untick Scene Instancing in the import options.** If you leave it on, the hinges and runners come in
empty.

### 3. Wood, hardware and opening doors

Press N in the 3D view and open the **Handoff** tab.

1. Pick a `looks.json` for the wood. [examples/looks.json](examples/looks.json) is a good one to start
   from. To use your own wood, point it at your photo and give the photo's real size in mm.
   If the wood doesn't change, the name in the file doesn't match yours:
   [here's how to find it](docs/handoff.md#wood-photos).
2. Under **Hardware**, choose the hinges, runners, pulls and knobs from the dropdowns. Simple ones are
   built in, and you can add your own models.
3. Pulls go wherever Woodwork drilled handle holes. If yours have none, set **Pulls on** to **Holes, and
   the usual spot on the rest**.
4. Press **All of it**.

Anything the add-on doesn't cover, such as the counter's stone or a sink, you add in Blender as usual.
All the settings are in the [Handoff guide](docs/handoff.md).

### 4. Take the pictures

Open the **Quick Shots** tab, choose a setting, a light and the shots you want, and press **Set up and
render**. Start on **Quick** to check the angles, then switch to **Final**. For the moving version, press
**Make a sweep GIF**.

![Doors and drawers open](docs/images/doors-open.jpg)

| | |
|---|---|
| ![Front](docs/images/front.jpg) | ![Three-quarter left](docs/images/left.jpg) |
| ![From above](docs/images/from-above.jpg) | ![Close-up](docs/images/close-up.jpg) |

On an RTX 3080 the six pictures took about 20 seconds on Quick, and 7 minutes 14 seconds on Final at
3840 px, with Blender's factory settings. Quick Shots sets its own render settings, so yours don't change
the result. More in the [Quick Shots guide](docs/quick-shots.md).

### A smaller one: the workbench

![The mobile workbench in oak and birch, open](docs/images/workbench.jpg)

This is the workbench from the Woodwork plugin's own Workshop card, rebuilt from its
[MIT-licensed](examples/LICENSE.md) script. Its cabinets, worktop, dog holes and open pose are the
Woodwork author's design.

## How the pictures were made

**What this project did by itself:** the wood on every board at life size, with the grain the right way,
the hinges, runners and pulls, the opening doors and drawers, the room, the daylight, the cameras and the
exposure. Everything below was added on top. None of it is needed, and none of it is in this project.

| Added | What it did | Cost |
|---|---|---|
| [Render Raw](https://superhivemarket.com/products/render-raw) 1.3.4 | Graded every picture and the sweep, except the plain examples | Paid |
| [Lens Sim](https://superhivemarket.com/products/lens-sim) 4.1.0 | The camera for the top picture only: a 28 mm f/2.8 Leica Elmarit at f/5.6 | Paid, with a watermarked demo |
| Cleaf Quercia decor photos | The wood: S185 fronts, S206 insides and S182 kick on the kitchen, S203 and S206 on the workbench | From the laminate's maker |
| [materialiq](https://superhivemarket.com/products/materialiq) | The marble on the counter and splash | Paid |
| [interniq](https://superhivemarket.com/products/interniq) | The faucet | Paid |
| [Flow](https://polyspaace.com) material library, by Polyspaace | The concrete floor tiles | Third-party library |

The cabinets were drawn in [SolidCraft](https://github.com/tangency-labs/solidcraft) with the Woodwork
plugin, and everything was rendered in Blender 5.2 with Cycles.

**Yes, they were graded.** Straight out of Blender, the wood came out lighter and pinker than the real
laminate, and the white walls came out grey. The grade brings both back. It uses the PBR Neutral view,
slightly lower exposure, a touch cooler white balance and a little clarity.

**Placed or changed by hand:**

- The sink bowl, the backsplash and the short walls at each end were modelled in Blender.
- The kitchen's fronts were set to open by different amounts, so nothing hits its neighbour.
- The workbench opens to the same pose as on its Workshop card, and its legs were painted black.
- The skirt behind the sink doors was added to the model for this demo. Woodwork leaves a sink base out
  by choice, so you won't find one in its cabinet options.
- The camera for the top picture was placed by eye. Quick Shots placed all the others, and some pictures
  were cropped.

## Known limits

- Everything opens at once and by the same amount, so neighbours can pass through each other.
- The built-in hinges, runners and pulls are simple shapes, not a maker's models.
- The return leaf of a corner cabinet's door doesn't get a pull.

## Working on it

```
solidcraft-plugin/    the SolidCraft plugin (Rust)
blender-addons/       the two Blender add-ons (Python)
examples/             the kitchen, the workbench, a looks.json, a practice hardware file, stand-in woods
docs/                 the guides
downloads/            what people install
```

`python build.py` packs the add-ons into `downloads/`. Add `--plugin` to rebuild the SolidCraft plugin
too ([what that needs](solidcraft-plugin/README.md#build)).

## License

The Blender add-ons are under the [GNU GPL, version 3 or later](LICENSE), which is what Blender asks of
add-ons. The SolidCraft plugin is under the [MIT license](solidcraft-plugin/LICENSE). The example files
are [free for any use](examples/LICENSE.md).

This is an independent project. It isn't made or endorsed by SolidCraft or Blender.
