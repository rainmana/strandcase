#!/usr/bin/env python3
"""Build a drag-install disk image from the signed Apple Silicon workspace app."""

import argparse
import os
from pathlib import Path
import plistlib
import re
import subprocess
import tempfile


def build(app, output):
    with (app / "Contents/Info.plist").open("rb") as stream:
        version = plistlib.load(stream)["CFBundleShortVersionString"]
    if app.name != "Strandcase.app" or not re.fullmatch(r"[0-9][0-9A-Za-z.+-]*", version):
        raise ValueError("Expected a versioned Strandcase.app")
    subprocess.run(["codesign", "--verify", "--deep", "--strict", app], check=True)
    output.mkdir(parents=True, exist_ok=True)
    destination = output / f"Strandcase-{version}-macOS-arm64.dmg"
    with tempfile.TemporaryDirectory(dir=output) as work:
        volume = Path(work) / "volume"
        volume.mkdir()
        subprocess.run(["ditto", app, volume / app.name], check=True)
        (volume / "Applications").symlink_to("/Applications")
        image = Path(work) / destination.name
        subprocess.run(["hdiutil", "create", "-fs", "HFS+", "-volname", "Strandcase",
                        "-format", "UDZO", "-srcfolder", volume, image], check=True)
        subprocess.run(["hdiutil", "verify", image], check=True)
        os.replace(image, destination)
    print(destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("output_dir", type=Path)
    args = parser.parse_args()
    build(args.app.resolve(strict=True), args.output_dir.resolve())
