# Quick Shots

Quick Shots sets up backdrop, lights and cameras around your cabinets, then renders the set. It works
on any cabinets in Blender, not only ones from SolidCraft.

It builds a scene of its own, called Quick Shots, and only links your cabinets into it. Your own scene
stays as it was. **Back to my scene** takes you back, and **Remove Quick Shots scene** clears it away.

Find it in the 3D view's sidebar (press N) under **Quick Shots**. Pick a few options and
press **Set up and render**. When it's done, **Open the renders** shows the folder.

| Option | Choices |
|---|---|
| Front | Worked out from the door and drawer names, or you pick the side |
| Setting | Studio, room, cut-out (transparent, keeps the shadow), or your own scene |
| Light | Soft studio, bright and even, window daylight, dappled sun, evening, dramatic, or your own |
| Shots | Front, three-quarter left and right, from above, close-up, doors open, drawer detail, interior detail |
| Shape | 3:2, 16:9, 1:1, 4:5 |
| Quality | Quick (1280 px), Good (1920 px), Final (3840 px) |

Exposure is measured for you, the way a photographer uses a grey card. **Brightness** adjusts from
there. For the room you can pick the wall colour and any floor material in your file.

**Make a sweep GIF** moves the camera across the kitchen and back while the doors open and close. It saves a GIF
that loops, and an MP4 if you want one. The MP4 is a small fraction of the GIF's size.

**Make a tour GIF** is one smooth move that never stops. It goes round the cabinets while everything opens, in to the
side of a drawer, up over it to look inside, on to the edge of the top, and back to the start.

- It picks the drawer: a big one with a clear view, near the end of the run. It tries both sides, and picks the route
  that keeps furthest from open doors and cabinets.
- In the wide view the drawers in a stack open like steps, the bottom one furthest. As the camera comes in, the
  others close and the top one runs right out. This needs Handoff's doors and drawers. With an animation of your
  own, they all open together.
- With no drawer to visit, it goes to the **Interior detail** and **Close-up** shots instead, so tick at least one.
- **Length** stretches it: at the usual 4 seconds the tour lasts about 20 on a workbench, and up to about 28 on a long
  kitchen, so the camera doesn't have to rush.

## The detail shots

- **Close-up** goes to the handle the camera sees best, or the corner of a front if there isn't one.
- **Drawer detail** looks down into an open drawer: the bottom, the sides and the top edge of its front.
- **Interior detail** looks inside an open cabinet: the side, a shelf edge and a hinge. It gets a longer
  exposure than the others, because it's dark in there.

The last two need doors and drawers that open, which Handoff adds. Each picks one the camera can really see
into. If there isn't one, that shot is skipped and **What it worked out** in the panel says why. When every
drawer in a stack is fully open, that's the top one. Open them like steps, the bottom one furthest, and you see
into the lower ones too.

## Your render settings

Your own render settings don't affect the pictures. Quick Shots sets samples, bounces, denoising, size,
colour view and exposure in its own scene, and doesn't touch yours. It takes these from your Blender:

- the graphics card you picked in Preferences, which only changes the speed
- your file's units, frame rate and frame range
- your lights, world and exposure, if you set **Light** to your own

## Corner kitchens

An L or U kitchen gets a wall behind each run and is only photographed from its open side.

## How long it takes

Measured on an RTX 3080 with the demo kitchen, with Blender's factory settings and
before any grading. The sweep and the tour were timed on the workbench:

| | Time |
|---|---|
| The first six shots, Quick | about 20 seconds |
| The first six shots, Final | 7 min 14 s |
| A 4 second sweep at 640 px, GIF and MP4 | about 20 seconds |
| A tour of the workbench at 640 px, GIF and MP4 | about 2 minutes, worked out from the sweep and not timed yet |

A tour is about 260 pictures, so its GIF is big: 14 MB at 480 px for the example workbench, and more at 640. The MP4 of
the same tour is under 1 MB. Many chat apps limit the size of a file, so the MP4 is the one to post.

If it's slow, check that Blender uses your graphics card: **Edit > Preferences > System > Cycles
Render Devices**.

## Naming

It finds the fronts by name: parts with *door*, *drawer front*, *front* or *fascia* in them, and Cabinet
Vision's `S_DSLAB`. The
close-up looks for a *handle*, *pull* or *knob*, and uses the corner of a front if there isn't one.
