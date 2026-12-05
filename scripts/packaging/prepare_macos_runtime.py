#!/usr/bin/env python3
"""Assemble or verify Strandcase's Apple Silicon Foundry workspace in a Tauri app."""

import argparse
import ctypes
import gzip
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

from build_apple_vm_guest import compile_init
from foundry_licenses import collect as collect_go_licenses
from workspace_runtime import DOCS, ROOT, RUNTIME, build_payload


HELPERS = ("foundry", "strandcase-title-agent", "versitygw", "node")
NOTICES = Path("Resources/licenses/workspace")
SITE = Path("Resources/workspace/site")
VM = Path("Resources/strandcase-vm")
VM_IMAGES = ("Image", "initramfs.cpio.gz")
VM_FILES = (*VM_IMAGES, "provenance.json")
INSTALLER = Path("Resources/agent-installer")
RECIPE = ("build_apple_vm_guest.py", "install_ontology_agent.py", "apple_vm_debian.json")
OBSERVED_NOTICES = "ontology-agent-amd64-observed-notices.txt"
ENTITLEMENTS = ROOT / "desktop/macos/entitlements.plist"


def vm_inventory(directory):
    """Check the locally built guest and return the exact files sealed in its bundle."""
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"Expected a guest asset directory: {directory}")
    notices = directory / "licenses"
    if notices.is_symlink() or not notices.is_dir():
        raise ValueError("Missing guest license directory")
    files = [directory / name for name in VM_FILES]
    for path in notices.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Guest licenses cannot contain links: {path}")
        if not path.is_dir():
            files.append(path)
    if len(files) == len(VM_FILES):
        raise ValueError("Missing guest license texts")
    sums = {}
    for path in files:
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError(f"Missing or invalid regular guest asset: {path}")
        with path.open("rb") as stream:
            sums[path.relative_to(directory).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    with (directory / "Image").open("rb") as stream:
        stream.seek(56)
        if stream.read(4) != b"ARM\x64":
            raise ValueError("Expected an uncompressed ARM64 Linux Image")
    with gzip.open(directory / "initramfs.cpio.gz", "rb") as stream:
        if stream.read(6) not in (b"070701", b"070702"):
            raise ValueError("Expected a gzip-compressed newc initramfs")
    provenance = json.loads((directory / "provenance.json").read_text(encoding="utf-8"))
    expected = provenance.get("sha256") if isinstance(provenance, dict) else None
    if not isinstance(expected, dict) or any(expected.get(name) != sums[name] for name in VM_IMAGES):
        raise ValueError("Guest image hashes differ from provenance.json")
    return sums


def install_vm_assets(source, destination):
    checksums = vm_inventory(source)
    if destination.parent.is_symlink() or not destination.parent.is_dir():
        raise ValueError("Expected the application's Resources directory")
    if destination.is_symlink():
        raise ValueError("Expected a regular guest asset directory")
    if destination.exists():
        # This is the private copy of an already verified application.
        shutil.rmtree(destination)
    destination.mkdir(mode=0o755)
    for name in checksums:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / name, target)
        target.chmod(0o644)
    for path in (destination, *(p for p in destination.rglob("*") if p.is_dir())):
        path.chmod(0o755)
    return checksums


def recipe_hashes(directory):
    sums = {}
    for path in directory.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file() and path.stat().st_size):
            raise ValueError(f"Invalid installer resource: {path}")
        if path.is_file() and path != directory / "init-provenance.json":
            with path.open("rb") as stream:
                sums[path.relative_to(directory).as_posix()] = hashlib.file_digest(stream, "sha256").hexdigest()
    return sums


def install_agent_installer(directory):
    directory.mkdir()
    here = Path(__file__).resolve().parent
    for name in RECIPE:
        shutil.copyfile(here / name, directory / name)
    shutil.copyfile(ROOT / "docs/licenses/ontology-agent-0.1.5-observed.txt", directory / OBSERVED_NOTICES)
    source = directory / "init-source"
    (source / "apple-agent").mkdir(parents=True)
    shutil.copyfile(ROOT / "guest/go.mod", source / "go.mod")
    for file in (ROOT / "guest/apple-agent").glob("*.go"):
        shutil.copyfile(file, source / "apple-agent" / file.name)

    licenses = directory / "init-licenses"
    licenses.mkdir()
    with tempfile.TemporaryDirectory(dir=directory.parent) as scratch:
        staging = Path(scratch)
        version = compile_init(staging, {}, licenses)
        binary = directory / "strandcase-guest-init"
        (staging / "init").rename(binary)
        collect_go_licenses(binary, licenses, ROOT / "guest", "./apple-agent")
    shutil.copyfile(ROOT / "NOTICE", licenses / "Strandcase-NOTICE")
    sums = recipe_hashes(directory)
    metadata = {"go_version": version, "sha256": sums["strandcase-guest-init"], "files_sha256": sums}
    (directory / "init-provenance.json").write_text(json.dumps(metadata, indent=2, sort_keys=True) + "\n")
    directory.chmod(0o755)
    for path in directory.rglob("*"):
        path.chmod(0o755 if path.is_dir() else 0o644)


def verify_agent_installer(directory):
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError("Missing the optional agent installer")
    sums = recipe_hashes(directory)
    metadata = json.loads((directory / "init-provenance.json").read_text())
    required = {*RECIPE, OBSERVED_NOTICES, "strandcase-guest-init", "init-source/go.mod",
                "init-source/apple-agent/main_linux.go",
                *("init-licenses/" + name for name in ("Go-LICENSE", "Go-PATENTS", "Strandcase-LICENSE",
                                                       "Strandcase-NOTICE", "inventory.json", "notices.zip",
                                                       "build-input-source.zip"))}
    if not required <= sums.keys() or sums != metadata["files_sha256"]:
        raise ValueError("Installer resources differ from init-provenance.json")
    legal = json.loads((directory / "init-licenses/inventory.json").read_text())
    if (metadata["sha256"] != sums["strandcase-guest-init"] or legal["sha256"] != metadata["sha256"]
            or legal["toolchain"] != metadata["go_version"] or legal["settings"].get("GOOS") != "linux"
            or legal["settings"].get("GOARCH") != "arm64" or legal["settings"].get("CGO_ENABLED") != "0"):
        raise ValueError("Guest init differs from its ARM64 Go build inventory")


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
    if (contents / VM).exists() or (contents / VM).is_symlink():
        raise ValueError("Expected a base Tauri bundle without a Linux guest")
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
    install_agent_installer(contents / INSTALLER)


def verify_payload(app, expected_guest=None):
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
    verify_agent_installer(contents / INSTALLER)
    guest = contents / VM
    if expected_guest is not None or guest.exists() or guest.is_symlink():
        actual = vm_inventory(guest)
        if {p.name for p in guest.iterdir()} != {*VM_FILES, "licenses"}:
            raise ValueError("Unexpected files in the bundled guest")
        if expected_guest is not None and actual != expected_guest:
            raise ValueError("Bundled guest differs from the selected local assets")
    subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", app], check=True)
    signed = subprocess.check_output(["/usr/bin/codesign", "--display", "--entitlements", "-", "--xml", executable])
    if plistlib.loads(signed).get("com.apple.security.virtualization") is not True:
        raise ValueError("The signed Strandcase executable lacks the virtualization entitlement")


def publish_app(staged, app):
    # Both are populated directories on the same volume. With Darwin's
    # RENAME_SWAP a crash cannot leave the installed application missing.
    swap = ctypes.CDLL(None, use_errno=True).renamex_np
    swap.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint]
    swap.restype = ctypes.c_int
    if swap(os.fsencode(staged), os.fsencode(app), 0x00000002) != 0:
        error = ctypes.get_errno()
        raise OSError(error, f"Could not atomically replace the bundle: {os.strerror(error)}", str(app))


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Assembly re-signs the selected app ad hoc for local use.")
    parser.add_argument("--app", required=True, type=Path, help="Tauri Strandcase.app")
    parser.add_argument("--verify", action="store_true", help="Check an assembled application without changing it")
    parser.add_argument("--work-dir", type=Path, help="Scratch space for the workspace and gateway checkout")
    parser.add_argument("--cache-dir", type=Path, help="Cache for verified runtime and license inputs")
    parser.add_argument("--site-dist", type=Path, help="Reuse this checkout's cold local-mode production webpack build")
    parser.add_argument("--vm-assets", type=Path, help="Bundle the local ARM64 guest's Image, initramfs.cpio.gz, provenance.json and licenses/")
    args = parser.parse_args()
    if (platform.system(), platform.machine()) != ("Darwin", "arm64"):
        parser.error("Build and verify the Apple Silicon application on an arm64 Mac")
    app = args.app.resolve(strict=True)
    if args.verify:
        verify_payload(app, vm_inventory(args.vm_assets) if args.vm_assets else None)
        return
    if bool(args.work_dir) != bool(args.cache_dir):
        parser.error("Supply both --work-dir and --cache-dir to build the workspace")
    if not args.work_dir:
        if not args.vm_assets or args.site_dist:
            parser.error("Supply --work-dir and --cache-dir to build, or --vm-assets to augment an assembled app")
        verify_payload(app)
    with tempfile.TemporaryDirectory(dir=app.parent) as temp:
        bundle = Path(temp) / app.name
        subprocess.run(["/usr/bin/ditto", app, bundle], check=True)
        contents = bundle / "Contents"
        if args.work_dir:
            work, cache = args.work_dir.resolve(), args.cache_dir.resolve()
            work.mkdir(parents=True, exist_ok=True)
            cache.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=work) as stage_dir:
                stage = Path(stage_dir)
                build_payload(stage, work, cache, args.site_dist, "darwin-arm64")
                install_payload(stage, contents)
        expected = install_vm_assets(args.vm_assets, contents / VM) if args.vm_assets else None
        subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none",
                        "--entitlements", ENTITLEMENTS, bundle], check=True)
        verify_payload(bundle, expected)
        publish_app(bundle, app)
    print(app)


if __name__ == "__main__":
    main()
