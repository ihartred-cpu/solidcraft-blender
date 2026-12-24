# Picking materials

The Materials panel gives each SolidCraft material a look in Blender: a ready-made wood, your own wood photo, a material from a .blend, or a plain colour. You don't edit any files.

It sits in the 3D view sidebar (N), under **Handoff**, below **Hardware**.

## Quickest way: two clicks

1. Import the .usdz from SolidCraft.
2. Press **Put the materials on**.

That's all. The add-on lists the design's materials and picks a ready-made look from each name: birch or plywood, oak, red oak, maple, cherry, walnut, MDF, white or black paint. The look goes on at real size, with the grain the way SolidCraft laid it. Plywood also gets plies on its edges and MDF gets an MDF core. Any material whose name it can't place is left as SolidCraft sent it.

**All of it** does the same on a fresh import, along with hardware, glass and the opening fronts.

## Swapping in your own material

For a material from an asset library or your own file.

1. Press **Find materials in the design** first (or **All of it**), so the add-on knows what each board had.
2. Drag your material onto a door. The **Swap a material** box offers **Use it on all fronts**, or on every board that
   had the same material as that door.

Or pick it under **With** (the eyedropper takes it from the part you last clicked), then press **Fronts**, **Drawer
boxes** or **Cabinets**. **Or replace** swaps one material for it everywhere. The swap stays when you press **All of it**
again. The add-on doesn't change how the material is mapped, so check which way a wood's grain runs.

## Worked example: birch carcass, walnut fronts, maple drawer boxes

1. Press **Find materials in the design**. The list shows one row per material, with how many boards use it, for example "Birch plywood · 95 boards · Ready-made".
2. Click the row. Its box shows the choice: **Ready-made**, set to **Birch plywood**, with **Board edges: Plywood plies**.
3. Open **More settings** and press **Fronts** under "A different choice for some boards". A new row appears, "Birch plywood · fronts". Set it to **Ready-made > Walnut** and **Board edges: Same as the face**.
4. Click the main Birch row again, open **More settings**, and press **Drawer boxes**. Set the new row to **Ready-made > Maple**.
5. Press **Put the materials on**.
6. To use the same picks on the next job, pick a name under **Sets** and press the save icon (**Save set**). On the next job, press **Find materials in the design**, choose the set, and press the load icon (**Use set**).

You can change any row and press **Put the materials on** again as often as you like. Each board remembers what SolidCraft gave it, so nothing builds up.

## The choices

- **Leave as exported**: SolidCraft's own colour.
- **Ready-made**: the add-on's own woods, MDF and paints. They need no files. They are drawn by nodes, so they are good for a first look but plainer than a photo.
- **Photo**: your own wood photo (jpg or png). Set **Real size of the photo (mm)** to how wide and how tall the photographed piece of wood is in real life. A 600 × 1200 mm sheet photographed edge to edge is 600, 1200. If you're unsure, measure a knot or a board width you can see in the photo. **Grain runs** tells the add-on which way the grain goes in the photo, and it turns the photo to follow SolidCraft's grain on every board. Under **More settings** you can add a roughness photo, a normal photo, or a plain roughness value.
- **Material**: any material already in this Blender file.
- **From a .blend**: any material in another .blend, such as your Wood Library.blend or an asset library. Pick the file, then the material. It is added to this file once. The add-on never copies your files anywhere else.
- **Plain colour**: paint, laminate or melamine. Roughness is under **More settings**.
- **As in looks.json**: whatever an old looks.json says for this material. Rows start on this choice when a looks.json is set and names the material.

## Board edges

These apply to every choice except **Leave as exported**:

- **Same as the face**: the face's look wraps round the edge.
- **Plywood plies**: thin light and dark layers across the thickness.
- **MDF**: a fine, even brown core.
- **Banding colour**: an edge band in a colour you pick.

## Different looks for fronts, drawer boxes and cabinets

Under **More settings** on a material's main row, press **Fronts**, **Drawer boxes** or **Cabinets** to give those boards their own row and their own choice. The parts are sorted as follows:

- **Fronts** are doors and drawer fronts, with their frame parts.
- **Drawer boxes** are drawer sides, backs, bottoms and box fronts.
- **Cabinets** are everything else.

To send those boards back to the main choice, select the split row and press **Same as the rest**.

## Sets

**Save set** stores every row that isn't "Leave as exported" under a name, in hardware.json in your Hardware folder (the add-on's preferences). File paths inside that folder are stored relative to it, so the folder can move. **Use set** fills in only the materials this design has.

## Tips

- **Grain-matched fronts** runs a photo's grain on from one front to the next. See [Handoff](handoff.md#grain-matched-fronts).
- Paid or shop textures stay in your own folders. The add-on only points to them.
