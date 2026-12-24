# How the pictures were made

**What this project did by itself:** the wood on every board at life size, with the grain the right way,
the hinges, runners and pulls, the opening doors and drawers, the room, the daylight, the cameras and the
exposure. Everything below was added on top. None of it is needed, and none of it is in this project.

| Added | What it did | Cost |
|---|---|---|
| [Render Raw](https://superhivemarket.com/products/render-raw) 1.3.4 | Graded every picture and both moving ones, except the plain examples and the nine motions | Paid |
| [Lens Sim](https://superhivemarket.com/products/lens-sim) 4.1.0 | The camera for the README's top picture only: a 28 mm f/2.8 Leica Elmarit at f/5.6 | Paid, with a watermarked demo |
| Teak, birch plywood, MDF and brushed aluminum materials | The kitchen's fronts and toe kick, and the whole workbench | From a personal Blender library |
| Buff Linen (GS20M) decor photo, Salt collection by Saviola | The cabinet insides in the top picture | From the laminate's maker |
| Cleaf Quercia S206 decor photo | The cabinet insides in the other kitchen pictures | From the laminate's maker |
| [materialiq](https://superhivemarket.com/products/materialiq) | The marble on the counter and splash, and the plywood's edge in the workbench tour | Paid |
| [interniq](https://superhivemarket.com/products/interniq) | The faucet and the towels | Paid |
| "Heavy duty swivel caster wheel" by Joachim Bornemann, from BlenderKit | The workbench's casters, reshaped to a common 4 in locking size. In the workbench tour, only its metals, used on the hardware | Free (CC0) |
| [Flow](https://polyspaace.com) material library, by Polyspaace | The concrete floor tiles, and in the top picture the dishes and the two outlets | Third-party library |

The cabinets were drawn in [SolidCraft](https://github.com/tangency-labs/solidcraft) with the Woodwork
plugin, and everything was rendered in Blender 5.2 with Cycles.

**Yes, they were graded.** Straight out of Blender, the wood came out lighter and pinker than the real
thing, and the white walls came out grey. The grade brings both back. It uses the PBR Neutral view,
slightly lower exposure, a touch cooler white balance and a little clarity.

## What was made by hand

**In the SolidCraft model, on the kitchen.** Woodwork built the cabinets. These were drawn or changed after:

- The fillers at both ends and beside the drawers, and the mitered one beside the tall cabinet that the counter dies into.
- The tall cabinet, made deeper so its doors sit flush with that filler.
- The skirt behind the sink doors. Woodwork leaves a sink base out by choice, so you won't find one in
  its cabinet options.
- The toe kick, and the 1/2 in crown starter along the top.
- The upper doors, made longer at the bottom so they cover the light rail.
- The rollout under the sink: a Woodwork drawer moved into the sink base, with a scoop cut in its front.
- The glass shelf over the sink.

**In the SolidCraft model, on the workbench:**

- The casters, cut to four and moved in from the edges. Where the two cabinets meet they stood too close to
  swivel.
- The case, lowered a little to suit taller wheels.

**Only in the README's top picture:**

- The counter, sink, splash, light rail, the panel under the uppers and the short walls at each end.
- The light under the uppers, at 3500K as a daylight camera sees it.
- The donuts, towels, dishes and outlets. The donuts were modelled for this picture.
- One bright speck where two upper doors meet, painted out.
- The camera, placed by eye. The hinge and LEGRABOX close-ups were placed by eye too. Quick Shots placed all the
  others, and some pictures were cropped.

**In Blender, in the other pictures:**

- The doors and drawers were set to open by different amounts, so nothing hits its neighbour.
- The workbench's plain casters were swapped for the BlenderKit model, and its plywood edges got their
  layers.
- The workbench tour's camera move and the order its drawers open in were set by hand, and so were its casters, bolts
  and metal finishes. Quick Shots' tour button was then rebuilt to make the same kind of move on any cabinets.
- Strips the camera can't see keep the sun from shining through the hinge gaps onto the shelves.
- The glass shelf's edge was given a soft green colour.
- The nine motions were shot on plain test boxes made by a script, with nothing else added: Handoff's own hardware and
  built-in oak, Quick Shots' studio, and no grading. The names were written on afterwards.
- On the hinge close-up, two pin heads that sat just off the hinge were moved in. Handoff versions after 0.10.1 have them
  in the right place.
- For the LEGRABOX picture, one stack's wood drawer boxes were cut to LEGRABOX heights and their box fronts were removed,
  because Woodwork doesn't draw LEGRABOX drawers. Handoff did the rest: it found the sides and put its own plain
  LEGRABOX-style sides on them. They're not Blum's model. In a Cabinet Vision job the sides come from the job.
  [More on LEGRABOX](other-programs.md#legrabox)

The grain running on across the drawer stacks and door pairs is not a hand edit. That's Handoff's
**Grain-matched fronts** option.

## The two designs

Both are in the [examples](../examples) folder, as a SolidCraft file (`.sc`) and already exported (`.usdz`).

**The kitchen** is the one in the README. Here it is in SolidCraft, and finished:

![The demo kitchen in SolidCraft](images/solidcraft.png)

![The kitchen with its doors and drawers open](images/doors-open.jpg)

**The workbench** started as the one on the Woodwork plugin's own Workshop card, rebuilt from its
[MIT-licensed](../examples/LICENSE.md) script. The cabinets, worktop, dog holes and open pose are the
Woodwork author's design. The hand holes, casters, plywood fronts and MDF top were chosen here.

![The mobile workbench in birch plywood with an MDF top, open](images/workbench.jpg)

This is the workbench with nothing added, using the generated wood in the examples:

| | |
|---|---|
| ![The example workbench, closed](images/example-workbench.jpg) | ![The example workbench, open](images/example-workbench-open.jpg) |
