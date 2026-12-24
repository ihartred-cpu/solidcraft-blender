# Working on the code

```
solidcraft-plugin/    the SolidCraft plugin (Rust)
blender-addons/       the two Blender add-ons (Python)
examples/             the kitchen, the workbench, a looks.json, a practice hardware file, stand-in woods
docs/                 the guides
downloads/            what people install
```

`python build.py` packs the add-ons into `downloads/`. Add `--plugin` to rebuild the SolidCraft plugin
too ([what that needs](../solidcraft-plugin/README.md#build)).

The zips in `downloads/` have no version in their names, so links to them keep working after an update.
The ones with a version are there for the Workshop page, which still links to them. They can go once a new
release has updated that page.
