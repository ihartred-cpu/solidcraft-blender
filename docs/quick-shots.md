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

**Make a tour GIF** starts with the same sweep, then zooms in on each detail shot you ticked and pauses there
before it goes back to the start. It visits the drawer first, then the interior, then the close-up, while the
doors close again. Stops that were skipped are left out, and the camera keeps clear of open doors and
cabinets. With no detail shots ticked there is nothing to zoom to.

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
| A tour at 640 px with two or three stops, GIF and MP4 | about 50 seconds |

A tour runs 7 to 9 seconds. At 640 px its GIF is about 10 MB and the MP4 under 1 MB. At 480 px the GIF is about
half that. Many chat apps limit the size of a file, so the MP4 is the easier one to post.

### The same tour in 4K

We also rendered the workbench tour as a wallpaper that loops: 26 seconds at 3840 x 2160, made overnight on the same
RTX 3080. The MP4s are 86 MB and 98 MB:

| | Pictures | Time, with the MP4 |
|---|---|---|
| 30 frames a second | 572 | about 1 h 55 min |
| 60 frames a second | 1,143 | about 3 h 50 min |

Each picture took about 12 seconds.

There's no button for this in Quick Shots, where a sweep or tour stops at 960 px. A separate script ran the same tour with
the same light and the same number of samples (48), and changed these things:

- 4K at 30 or 60 frames a second
- a slower camera, 26 seconds instead of 7 to 9
- doors and drawers that ease in and out
- colours graded with [Render Raw](pictures.md), a paid add-on

If it's slow, check that Blender uses your graphics card: **Edit > Preferences > System > Cycles
Render Devices**.

## Naming

It finds the fronts by name: parts with *door*, *drawer front*, *front* or *fascia* in them, and Cabinet
Vision's `S_DSLAB`. The
close-up looks for a *handle*, *pull* or *knob*, and uses the corner of a front if there isn't one.
