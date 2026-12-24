# Cabinet Vision, PYTHA and Home Builder jobs

Handoff was made for SolidCraft exports, but it can also read jobs from Cabinet Vision, PYTHA and Home Builder. It knows how each
program names its parts, so it can tell a door from a drawer front and find what moves with it. You don't
need SolidCraft or its plugin for this.

Install the Handoff and Quick Shots add-ons first. For Cabinet Vision and PYTHA, start in an empty Blender file.

## Cabinet Vision

1. In Cabinet Vision, export the job as `.dae` and save it as **UTF-8**.
2. Install [Cabinet Vision to Blender](https://github.com/ihartred-cpu/Cabinet-Vision-to-Blender) and import the file
   with it, at its default settings. Blender 5 can't open `.dae` files by itself.
3. Press N in the 3D view, open **Handoff** and press **All of it**.
4. Shoot it with **Quick Shots**.

**What works**

- Doors swing on the side their hinge cups are on.
- Drawers and rollouts slide out with their boxes. [LEGRABOX](#legrabox) sides move with them, and a rollout behind doors waits
  until the doors are open.
- Hinges, runners and LEGRABOX sides get metal finishes. Drill marks are hidden.
- Hinges, plates and runners can be [swapped for your own](handoff.md#hardware).
- Materials with a wood in their name, such as *WoodCherry*, get that wood.

**What doesn't yet**

- A front that was exported without hinge parts stays shut. That's fine for fillers, but it also happened to flaps
  and tall doors. Select it and press one of the [other ways to open](handoff.md#other-ways-to-open).
- When both halves of a runner are named `CHROME`, they stay on the cabinet while the drawer slides out.
- Plain Cabinet Vision colours have no name to go by. They're listed as *CV colour 2* and so on, with the parts that
  use them, and you pick the wood under **Materials**.
- Corner and angled cabinets haven't been tested.

### LEGRABOX

LEGRABOX drawers need the LEGRABOX package for Cabinet Vision. It isn't built in, and not every shop runs it, because it
was broken for several versions. Handoff doesn't add the metal sides itself: it finds the ones the package puts in
the job. We tested it on a job made with scripts based on that package, not with the package as it comes.

## PYTHA

1. In PYTHA, export the job as `.glb`.
2. In Blender, use **File > Import > glTF 2.0**.
3. Press N in the 3D view, open **Handoff** and press **All of it**.
4. Shoot it with **Quick Shots**.

**What works**

- Doors swing on their hinge side. It's read from the cup holes in the door, or from the *LH* or *RH* in the
  group's name.
- Drawers slide out with their boxes and handles.
- The grain is laid along each board's longest side. Holes and unnamed fittings are hidden.
- Materials with a wood in their name get that wood. The rest keep the look they had in PYTHA.

**What doesn't yet**

- It goes by the group names from PYTHA's Kitchen Wizard: *Drawer_1*, *Door LH*, *Drawer Front*, *Drawer Box*,
  *Handle* and *Carcass*. Cabinets grouped another way won't open.
- Wide fronts can't have vertical grain yet.
- Walls, windows and room doors in the job stay in the picture. Hide them before you press **Set up and
  render**, or select the cabinets and tick **Selected objects only**.

**`.obj` files** work too, but they carry no materials, so there's no wood to pick. In Blender's OBJ import, turn
on **Split by Group**, and set Scale to 0.0254 if the file is in inches, Forward to Y and Up to Z.

## Home Builder

This part is new. It has been run on test cabinets and one real job with frameless cabinets, where the doors and
drawers opened. Look the result over before you render.

1. In Blender, open the file with your Home Builder 5 cabinets.
2. Press N in the 3D view, open **Handoff** and press **All of it**. It copies the job into a new scene, named after
   yours with *render* at the end, and takes you there. Your Home Builder scene isn't changed.
3. Shoot the new scene with **Quick Shots**.

To change a cabinet, go back to your own scene and edit it there. Then delete the *render* scene and press **All of
it** again.

**What it does**

- Opens doors and drawers.
- Adds hinges and runners from the hardware picker, because Home Builder doesn't draw any.
- Keeps Home Builder's own woods, unless you pick others.

**What doesn't work yet**

- Flip-up doors stay shut. The buttons for [other ways to open](handoff.md#other-ways-to-open) should work on them, but
  they haven't been tried on a Home Builder job.
- Doors on face-frame cabinets get the hinge for frameless ones. No real face-frame job has been tried.

## For Cabinet Vision and PYTHA

- The job's own hinges, runners and handles stay as they are. The hardware picker doesn't swap them yet.
- These were tested on real shop jobs, but only a few. If a part doesn't move, its name is the first thing to check.
