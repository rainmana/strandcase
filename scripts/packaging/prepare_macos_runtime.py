#!/usr/bin/env python3
"""Assemble or verify Strandcase's Apple Silicon Foundry workspace in a Tauri app."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import subprocess
import tempfile

from workspace_runtime import DOCS, ROOT, RUNTIME, build_payload


HELPERS = ("foundry", "strandcase-title-agent", "versitygw", "node")
NOTICES = Path("Resources/licenses/workspace")
SITE = Path("Resources/workspace/site")



def bundle_versions():
    config = json.loads((ROOT / "desktop/tauri.conf.json").read_text())
    version = config["version"]
    core = re.fullmatch(r"(\d+\.\d+\.\d+)(?:[-+][0-9A-Za-z.+-]+)?", version, re.ASCII)
    build = config["bundle"]["macOS"]["bundleVersion"]
    if not core or not re.fullmatch(r"[1-9][0-9]{0,3}(?:\.[0-9]{1,2}){0,2}", build):
        raise ValueError("Invalid Strandcase release or numeric Apple build version")
    return {"CFBundleShortVersionString": core[1], "CFBundleVersion": build,
            "CFBundleGetInfoString": f"Strandcase {version}", "StrandcaseVersion": version}


def install_payload(stage, contents):
    # Tauri uses the full SemVer (including "-dev") as its marketing version.
    # Launch Services requires a numeric version even for a private preview.
    plist = contents / "Info.plist"
    info = plistlib.loads(plist.read_bytes())
    info.update(bundle_versions())
    plist.write_bytes(plistlib.dumps(info))
    staged_runtime = stage / RUNTIME
    helpers = contents / "Helpers"
    helpers.mkdir(exist_ok=True)
    helpers.chmod(0o755)
    for name in HELPERS:
        dest = helpers / name
        if dest.exists() or dest.is_symlink():
            raise ValueError(f"Expected a base Tauri bundle without {dest}")
        shutil.move(staged_runtime / name, dest)
        dest.chmod(0o755)

    for source, dest in ((staged_runtime / "site", contents / SITE), (stage / DOCS, contents / NOTICES)):
        if dest.exists() or dest.is_symlink():
            raise ValueError(f"Expected a base Tauri bundle without {dest}")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.parent.chmod(0o755)
        shutil.move(source, dest)
        # Development environments can use a private umask. Installed app data
        # needs to be readable by the person launching it after a shared install.
        dest.chmod(0o755)
        for file in dest.rglob("*"):
            if not file.is_symlink():
                file.chmod(0o755 if file.is_dir() or file.stat().st_mode & 0o111 else 0o644)

    sums = contents / NOTICES / "workspace-site/SHA256SUMS"
    records = []
    for line in sums.read_text().splitlines():
        digest, path = line.split("  ", 1)
        relocated = "Helpers/node" if path == "node" else "Resources/workspace/" + path
        records.append(f"{digest}  {relocated}\n")
    sums.write_text("".join(records))


def verify_payload(app):
    contents = app / "Contents"
    with (contents / "Info.plist").open("rb") as stream:
        info = plistlib.load(stream)
    if info.get("CFBundleIdentifier") != "io.github.rainmana.strandcase":
        raise ValueError("Expected a Strandcase application bundle")
    if any(info.get(key) != value for key, value in bundle_versions().items()):
        raise ValueError("Installed Apple version metadata differs from the release configuration")
    executable = contents / "MacOS" / info["CFBundleExecutable"]
    helpers = contents / "Helpers"
    for binary in (executable, *(helpers / name for name in HELPERS)):
        if binary.is_symlink() or not binary.is_file() or not os.access(binary, os.X_OK):
            raise ValueError(f"Missing regular app executable: {binary}")
        subprocess.run(["/usr/bin/lipo", binary, "-verify_arch", "arm64"], check=True)
        if binary != executable:  # The app signature below covers its main executable and resources.
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", binary], check=True)

    docs = contents / NOTICES
    for binary, folder in (("foundry", "foundry"), ("strandcase-title-agent", "title-agent"),
                           ("versitygw", "versitygw/go")):
        inventory = json.loads((docs / folder / "inventory.json").read_text())
        with (helpers / binary).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != inventory["sha256"]:
                raise ValueError(f"Go inventory differs from the packaged {binary}")
    site = contents / SITE
    if not (site / "server.js").is_file():
        raise ValueError("Standalone Foundry site is missing its server")
    expected = {"Helpers/node"}
    for file in site.rglob("*"):
        if file.is_symlink():
            if file.readlink().is_absolute() or not file.resolve(strict=True).is_relative_to(site.resolve()):
                raise ValueError(f"Site link is not relocatable: {file}")
        elif file.is_file():
            expected.add(file.relative_to(contents).as_posix())
    sums = docs / "workspace-site/SHA256SUMS"
    for record in sums.read_text().splitlines():
        digest, path = record.split("  ", 1)
        if path not in expected:
            raise ValueError(f"Unexpected path in the site's checksum list: {path}")
        with (contents / path).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError(f"Node or site file differs from its redistribution inventory: {path}")
        expected.remove(path)
    if expected:
        raise ValueError("Incomplete site checksum list")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app", required=True, type=Path, help="Tauri Strandcase.app")
    parser.add_argument("--verify", action="store_true", help="Check an assembled application without changing it")
    parser.add_argument("--work-dir", type=Path, help="Scratch space for the workspace and gateway checkout")
    parser.add_argument("--cache-dir", type=Path, help="Cache for verified runtime and license inputs")
    parser.add_argument("--site-dist", type=Path, help="Reuse this checkout's cold local-mode production webpack build")
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        parser.error("Build and verify the Apple Silicon application on an arm64 Mac")
    app = args.app.resolve(strict=True)
    if args.verify:
        verify_payload(app)
        return
    if not args.work_dir or not args.cache_dir:
        parser.error("--work-dir and --cache-dir are required to build the application")
    work, cache = args.work_dir.resolve(), args.cache_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as stage_dir, tempfile.TemporaryDirectory(dir=app.parent) as temp:
        stage = Path(stage_dir)
        build_payload(stage, work, cache, args.site_dist, "darwin-arm64")
        bundle = Path(temp) / app.name
        subprocess.run(["/usr/bin/ditto", app, bundle], check=True)
        install_payload(stage, bundle / "Contents")
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none", bundle], check=True)
        verify_payload(bundle)
        # Preserve the original if installation of the completed bundle fails.
        previous = Path(temp) / "original.app"
        app.rename(previous)
        try:
            bundle.rename(app)
        except OSError:
            previous.rename(app)
            raise
    print(app)


if __name__ == "__main__":
    main()
