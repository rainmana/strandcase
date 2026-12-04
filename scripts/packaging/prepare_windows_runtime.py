#!/usr/bin/env python3
"""Stage a Windows x64 Foundry payload for the Tauri NSIS installer, or verify an installation."""
import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile

from site_stage import NODE_DISTRIBUTIONS, digest, linked
from workspace_runtime import DOCS, RUNTIME, build_payload


GO_HELPERS = {"foundry.exe": "foundry", "strandcase-title-agent.exe": "title-agent", "versitygw.exe": "versitygw/go"}
NOTICES = Path("licenses/workspace")
CHECKSUMS = NOTICES / "SHA256SUMS"


def payload_files(root):
    for folder in ("workspace", NOTICES):
        for path in sorted((root / folder).rglob("*")):
            if linked(path):
                raise ValueError(f"Windows installers require regular payload files: {path}")
            if path.is_file() and path != root / CHECKSUMS:
                yield path.relative_to(root)


def check_executable(path):
    with path.open("rb") as handle:
        if handle.read(2) != b"MZ":
            raise ValueError(f"Expected a Windows executable: {path}")
        handle.seek(60)
        handle.seek(struct.unpack("<I", handle.read(4))[0])
        if handle.read(6) != b"PE\0\0\x64\x86":
            raise ValueError(f"Expected an AMD64 PE executable: {path}")


def verify_node(path):
    if sys.platform != "win32":
        raise ValueError("Node Authenticode verification requires Windows")
    check_executable(path)
    # A PowerShell 7 build can pass an incompatible PSModulePath to Windows
    # PowerShell 5.1. Load its own inbox security module from the system host.
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    env = {k: v for k, v in os.environ.items() if k.upper() != "PSMODULEPATH"}
    env["STRANDCASE_VERIFY_NODE"] = str(path)
    command = r"""$ErrorActionPreference = 'Stop'
Import-Module "$PSHOME\Modules\Microsoft.PowerShell.Security\Microsoft.PowerShell.Security.psd1"
$s = Microsoft.PowerShell.Security\Get-AuthenticodeSignature -LiteralPath $env:STRANDCASE_VERIFY_NODE
if ($s.Status -ne 'Valid') { throw "Node Authenticode status: $($s.Status) ($($s.StatusMessage))" }
if ($s.SignerCertificate.GetNameInfo('SimpleName', $false) -ne 'OpenJS Foundation') {
    throw "Unexpected Node signer: $($s.SignerCertificate.Subject)"
}
Write-Output "Node signer: $($s.SignerCertificate.Subject)"
"""
    subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-Command", command], env=env, check=True)
    version = NODE_DISTRIBUTIONS["windows-amd64"].split("-")[1]
    if subprocess.check_output([path, "--version"], text=True).strip() != version:
        raise ValueError("Installed Node does not match the pinned runtime version")


def verify(root):
    runtime, docs = root / "workspace", root / NOTICES
    expected = {*GO_HELPERS, "node.exe", "site"}
    if {f.name for f in runtime.iterdir()} != expected or not (runtime / "site/server.js").is_file():
        raise ValueError("The installed workspace has missing or unexpected components")
    for name in sorted(expected - {"site"}):
        check_executable(runtime / name)
    for name, report in GO_HELPERS.items():
        inventory = json.loads((docs / report / "inventory.json").read_text(encoding="utf-8"))
        if (inventory["settings"]["GOOS"] != "windows" or inventory["settings"]["GOARCH"] != "amd64"
                or inventory["sha256"] != digest(runtime / name)):
            raise ValueError(f"The packaged {name} differs from its Go redistribution inventory")
    expected_files = {path.as_posix() for path in payload_files(root)}
    for line in (root / CHECKSUMS).read_text(encoding="utf-8").splitlines():
        checksum, name = line.split("  ", 1)
        if name not in expected_files or digest(root / name) != checksum:
            raise ValueError(f"Unexpected or changed installed file: {name}")
        expected_files.remove(name)
    if expected_files:
        raise ValueError(f"Installed files missing from the fingerprint list: {sorted(expected_files)[:5]}")
    if sys.platform == "win32":
        # The official archive is pinned independently. Retain and verify its vendor signature.
        verify_node(runtime / "node.exe")


def prepare(work, cache, config, site):
    work.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    output = work / "nsis-resources"
    if output.exists():
        raise ValueError(f"Windows resource staging directory already exists: {output}")
    with tempfile.TemporaryDirectory(dir=work) as tmp:
        stage = Path(tmp)
        build_payload(stage, work, cache, site, "windows-amd64")
        arranged = stage / "payload"
        (arranged / NOTICES).parent.mkdir(parents=True)
        shutil.move(stage / RUNTIME, arranged / "workspace")
        shutil.move(stage / DOCS, arranged / NOTICES)
        with (arranged / CHECKSUMS).open("w", encoding="utf-8", newline="\n") as handle:
            for rel in payload_files(arranged):
                print(f"{digest(arranged / rel)}  {rel.as_posix()}", file=handle)
        verify(arranged)
        arranged.rename(output)
    # Tauri merges this map with its standard attribution resources. Directory
    # mappings preserve nested file paths, including dot-directories such as .next.
    resources = {
        "../license-inventory.json": "licenses/dependency-inventory.json",
        "../THIRD-PARTY-NOTICES.txt": "licenses/THIRD-PARTY-NOTICES.txt",
        "target/covered-sources/": "licenses/covered-sources/",
        (output / "workspace").as_posix(): "workspace/",
        (output / NOTICES).as_posix(): "licenses/workspace/",
    }
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"bundle": {"resources": resources}}, indent=2) + "\n", encoding="utf-8")
    print(f"Verified Windows workspace resources. Pass --config {config} to tauri bundle --bundles nsis.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--work-dir", type=Path, help="Short local staging path for NSIS resources")
    parser.add_argument("--cache-dir", type=Path, help="Cache for pinned runtime and license inputs")
    parser.add_argument("--config", type=Path, help="Write the Tauri CLI resource configuration here")
    parser.add_argument("--site-dist", type=Path, help="Reuse this checkout's cold local Foundry webpack build")
    parser.add_argument("--verify", type=Path, metavar="INSTALL_DIR", help="Check the installed workspace and notices")
    parser.add_argument("--verify-node", type=Path, metavar="EXE", help="Verify the pinned Node runtime on Windows")
    args = parser.parse_args()
    if args.verify_node:
        verify_node(args.verify_node.resolve(strict=True))
    elif args.verify:
        root = args.verify.resolve(strict=True)
        check_executable(root / "strandcase.exe")
        verify(root)
        print("Verified installed Windows x64 workspace, Node, and component notices.")
    elif args.work_dir and args.cache_dir and args.config:
        prepare(args.work_dir.resolve(), args.cache_dir.resolve(), args.config.resolve(), args.site_dist)
    else:
        parser.error("Staging requires --work-dir, --cache-dir and --config")
