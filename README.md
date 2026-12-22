# SolidCraft to Blender

**Turn a SolidCraft cabinet design into finished pictures.** Export the design from SolidCraft, open it
in Blender, and pick your wood and hardware. You get a set of rendered pictures with real wood grain,
hinges and pulls, and doors that open, plus a short moving GIF.

![A demo kitchen in walnut with a marble counter](docs/images/hero.jpg)

*This picture also used a few paid extras. [See what went into the pictures](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/pictures.md).*

## What it does

- **Real wood.** Puts your wood photos on every board at life size, with the grain running the right way.
- **Hardware.** Adds hinges, drawer runners, pulls and knobs. Simple ones are built in, or use your own
  models.
- **Doors and drawers that open.** They swing and slide on their hinges and runners.
- **The photo studio.** Builds the room, sets the lights and exposure, and places the cameras.
- **The pictures.** Renders front, left, right, from above, close-up and doors open in one go, and a
  moving GIF if you want one.

![A camera sweep while the doors and drawers open](docs/images/sweep.gif)

It's made for cabinets drawn with SolidCraft's Woodwork plugin.

## Install

You need three files: one for SolidCraft and two for Blender (4.2 or newer, tested on 5.2).

| Download | Where it goes |
|---|---|
| [SolidCraft plugin](https://github.com/ihartred-cpu/solidcraft-blender/raw/main/downloads/solidcraft-plugin-blender-handoff-0.2.0.zip) | In SolidCraft, **Preferences > Plugins > Install plugin…**, then choose a folder for the exports |
| [Handoff for Blender](https://github.com/ihartred-cpu/solidcraft-blender/raw/main/downloads/blender_handoff-0.4.2.zip) | Drag the zip into the Blender window |
| [Quick Shots for Blender](https://github.com/ihartred-cpu/solidcraft-blender/raw/main/downloads/quick_shots-0.1.2.zip) | Drag the zip into the Blender window |

## From design to pictures

1. **Export.** In SolidCraft, open your design and press **Export for Blender** on the ribbon.
2. **Import.** In an empty Blender file, use **File > Import > Universal Scene Description** and pick the
   exported `.usdz`. **Untick Scene Instancing** first, or the hinges and runners come in empty.
3. **Dress it.** Press N in the 3D view and open the **Handoff** tab. Pick a wood file, such as
   [examples/looks.json](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/examples/looks.json), choose your hardware, and press **All of it**.
   If your doors have no handle holes, set **Pulls on** to **Holes, and the usual spot on the rest**.
4. **Shoot it.** Open the **Quick Shots** tab, pick a room, a light and your shots, and press **Set up and
   render**.

| | |
|---|---|
| ![Front](docs/images/front.jpg) | ![Three-quarter left](docs/images/left.jpg) |
| ![Close-up](docs/images/close-up.jpg) | ![Doors and drawers open](docs/images/doors-open.jpg) |

Counters, sinks and faucets aren't covered. Add those in Blender yourself.

## Try it without SolidCraft

[Download the project](https://github.com/ihartred-cpu/solidcraft-blender/archive/refs/heads/main.zip), unzip it, and start at step 2 with
`examples/demo-kitchen.usdz` and `examples/looks.json`. With nothing else added, you get this:

| | |
|---|---|
| ![The example kitchen, closed](docs/images/example-kitchen.jpg) | ![The example kitchen, open](docs/images/example-kitchen-open.jpg) |

## Guides

- [Handoff](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/handoff.md): using your own wood photos and hardware models, glass, and what to
  do if the wood doesn't change.
- [Quick Shots](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/quick-shots.md): every option, and how long renders take.
- [How the pictures were made](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/pictures.md): the other tools and the hand edits.
- [Working on the code](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/docs/building.md): what's in each folder, and how to build it.

## License

The Blender add-ons are under the [GNU GPL, version 3 or later](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/LICENSE), the SolidCraft plugin is
[MIT](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/solidcraft-plugin/LICENSE), and the examples are
[free for any use](https://github.com/ihartred-cpu/solidcraft-blender/blob/main/examples/LICENSE.md).

This is an independent project. It isn't made or endorsed by SolidCraft or Blender.
