"""Build and package Blender Handoff.

    python build.py        dist/blender-handoff/ and dist/blender-handoff-<version>.zip

Needs cargo with the wasm32-unknown-unknown target, and wasm-tools.
Install the zip in SolidCraft: Preferences > Plugins > Install, allow the `file` commands and
pick the folder the .usdz files go to.
"""
import json, shutil, subprocess, zipfile
from pathlib import Path

ROOT = Path(__file__).parent
PKG = ROOT / "dist" / "blender-handoff"

def main():
    subprocess.run(["cargo", "test", "--quiet"], cwd=ROOT, check=True)
    subprocess.run(["cargo", "build", "--release", "--target", "wasm32-unknown-unknown"], cwd=ROOT, check=True)
    PKG.mkdir(parents=True, exist_ok=True)
    subprocess.run(["wasm-tools", "component", "new",
                    str(ROOT / "target/wasm32-unknown-unknown/release/blender_handoff.wasm"),
                    "-o", str(PKG / "blender-handoff.wasm")], check=True)
    shutil.copy(ROOT / "plugin.json", PKG / "plugin.json")
    shutil.copytree(ROOT / "icons", PKG / "icons", dirs_exist_ok=True)
    version = json.loads((ROOT / "plugin.json").read_text())["version"]
    out = ROOT / "dist" / f"blender-handoff-{version}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(PKG.rglob("*")):
            if f.is_file():
                z.write(f, f.relative_to(PKG).as_posix())
    print(out)

if __name__ == "__main__":
    main()
