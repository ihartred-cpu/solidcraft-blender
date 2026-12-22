# How the pictures were made

**What this project did by itself:** the wood on every board at life size, with the grain the right way,
the hinges, runners and pulls, the opening doors and drawers, the room, the daylight, the cameras and the
exposure. Everything below was added on top. None of it is needed, and none of it is in this project.

| Added | What it did | Cost |
|---|---|---|
| [Render Raw](https://superhivemarket.com/products/render-raw) 1.3.4 | Graded every picture and the sweep, except the plain examples | Paid |
| [Lens Sim](https://superhivemarket.com/products/lens-sim) 4.1.0 | The camera for the README's top picture only: a 28 mm f/2.8 Leica Elmarit at f/5.6 | Paid, with a watermarked demo |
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
- The camera for the README's top picture was placed by eye. Quick Shots placed all the others, and some pictures
  were cropped.

## The two designs

Both are in the [examples](../examples) folder, as a SolidCraft file (`.sc`) and already exported (`.usdz`).

**The kitchen** is the one in the README. Here it is in SolidCraft, and finished:

![The demo kitchen in SolidCraft](images/solidcraft.png)

![The kitchen from above](images/from-above.jpg)

**The workbench** is from the Woodwork plugin's own Workshop card, rebuilt from its
[MIT-licensed](../examples/LICENSE.md) script. Its cabinets, worktop, dog holes and open pose are the
Woodwork author's design.

![The mobile workbench in oak and birch, open](images/workbench.jpg)

This is the workbench with nothing added, using the generated wood in the examples:

| | |
|---|---|
| ![The example workbench, closed](images/example-workbench.jpg) | ![The example workbench, open](images/example-workbench-open.jpg) |
