# Blender Handoff, the SolidCraft plugin

Adds a **Blender** group to the ribbon with two buttons:

- **Wood textures** puts SolidCraft's own wood maps on every board, with the grain running the right
  way, and saves that as a render setup (called `Blender` unless you rename it). It picks a look from
  each board's material name, such as birch plywood, oak, MDF, white melamine, pine or maple.
  Running it again starts the setup afresh.
- **Export for Blender** does the same, then writes `<name>.usdz` to the folder you chose when you
  installed the plugin. Turn off **Texture the boards first** to keep changes you made to the setup.

**Grain runs** has two settings: along each board's longest side, or vertical on every board that
stands (doors, sides, fronts). It uses the board's position in the room, so a cabinet turned in a
run still gets it right.
The sides, front and back of a drawer box always run lengthwise; the drawer front follows the doors.

## Limits

- The wood maps are SolidCraft's simple generated grain. For real wood, put your own photos on in
  Blender with the [Handoff add-on](../docs/handoff.md).
- A board's edges show the face grain stretched across the thickness.
- SolidCraft can't take image files from a plugin yet, so your photos can't go in on this side.

## Build

Install Rust with the `wasm32-unknown-unknown` target and a current `wasm-tools`
(1.264 works, 1.240 is too old). Then:

```
python build.py
```

This runs the tests and writes `dist/blender-handoff-<version>.zip`.

MIT license, see [LICENSE](LICENSE). `wit/plugin.wit` is SolidCraft's plugin interface, under
[its own MIT license](wit/LICENSE).
