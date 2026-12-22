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
| Shots | Front, three-quarter left and right, from above, close-up, doors open |
| Shape | 3:2, 16:9, 1:1, 4:5 |
| Quality | Quick (1280 px), Good (1920 px), Final (3840 px) |

Exposure is measured for you, the way a photographer uses a grey card. **Brightness** adjusts from
there. For the room you can pick the wall colour and any floor material in your file.

**Make a sweep GIF** moves the camera across the kitchen and back while the doors open and close. It saves a GIF
that loops, and an MP4 if you want one. The MP4 is a small fraction of the GIF's size.

## Your render settings

Your own render settings don't affect the pictures. Quick Shots sets samples, bounces, denoising, size,
colour view and exposure in its own scene, and doesn't touch yours. It takes these from your Blender:

- the graphics card you picked in Preferences, which only changes the speed
- your file's units, frame rate and frame range
- your lights, world and exposure, if you set **Light** to your own

## Corner kitchens

An L or U kitchen gets a wall behind each run and is only photographed from its open side.

## How long it takes

Measured on an RTX 3080 with the kitchen in the README, with Blender's factory settings and
before any grading:

| | Time |
|---|---|
| Six pictures, Quick | about 20 seconds |
| Six pictures, Final | 7 min 14 s |
| A 4 second sweep at 640 px, GIF and MP4 | about 30 seconds |

If it's slow, check that Blender uses your graphics card: **Edit > Preferences > System > Cycles
Render Devices**.

## Naming

It finds the fronts by name: parts with *door*, *drawer front*, *front* or *fascia* in them. The
close-up looks for a *handle*, *pull* or *knob*, and uses the corner of a front if there isn't one.
