"""Packs what people install into downloads/.

    python build.py            the two Blender add-ons
    python build.py --plugin   the SolidCraft plugin too (needs cargo and wasm-tools)
"""
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).parent
OUT = ROOT / "downloads"


def fresh(name, version):
    """Where <name>-<version>.zip goes, with older versions of it cleared away."""
    OUT.mkdir(exist_ok=True)
    for old in OUT.glob(f"{name}-*.zip"):
        old.unlink()
    return OUT / f"{name}-{version}.zip"


def addon(folder):
    manifest = (folder / "blender_manifest.toml").read_text(encoding="utf-8")
    version = re.search(r'^version = "(.+)"', manifest, re.M).group(1)
    out = fresh(folder.name, version)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(folder.iterdir()):
            if f.suffix in {".py", ".toml"}:
                z.write(f, f.name)
        z.write(ROOT / "LICENSE", "LICENSE")
    print(out)


def plugin():
    folder = ROOT / "solidcraft-plugin"
    subprocess.run([sys.executable, str(folder / "build.py")], check=True)
    version = re.search(r'^version = "(.+)"', (folder / "Cargo.toml").read_text(encoding="utf-8"), re.M).group(1)
    built = folder / "dist" / f"blender-handoff-{version}.zip"
    out = fresh("solidcraft-plugin-blender-handoff", version)
    shutil.copy(built, out)
    print(out)


for name in ("blender_handoff", "quick_shots"):
    addon(ROOT / "blender-addons" / name)
if "--plugin" in sys.argv:
    plugin()
