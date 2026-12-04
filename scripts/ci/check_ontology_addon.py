#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Qualify the standard Ubuntu package and both installation paths for its optional upstream agent."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

INSTALLER = Path("/usr/bin/strandcase-install-ontology-agent")
RELEASE = Path("strandcase/agents/ontology-agent/0.1.5-linux-amd64")
NOTICES = Path("/usr/share/doc/strandcase/ontology-agent-0.1.5-observed.txt")
# Independently recorded from the amd64 image pinned by Helix Foundry.
HASHES = {
    "ontology-agent": "edcf0024b927064fe126db2ad744449c1e4cba08b2d3b6d0a71f71f32b4af3b7",
    "extract": "b01202467cd20e00332d36dbb1b54d654aeba3e55232b878ba6cf734e4205fbf",
    "ingest-mapped": "7727f773fa0794fa9045cce1e7b94702b7189c085b7a1aad8ba9f341a7ab9a8c",
    "LICENSE": "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4",
}
SOURCE = {
    "image": "ghcr.io/helixdb/ontology-agent:0.1.5", "version": "0.1.5", "platform": "linux/amd64",
    "index_digest": "sha256:7b0bb198f23244fe6c094006b2e051a668539e675c6b0075d5af217f9d64df23",
    "manifest_digest": "sha256:6a6505d1f052e61c23425a9a56f23bad9971260a92265d5df645aa900cd15d36",
    "revision": "edd11ed04bb7f83952fff6a38f0489959b48370c",
    "upstream_pin": ("https://github.com/HelixDB/helix-foundry/blob/"
                     "2ab348517c87b995899ed9bf4e28d970af9fd801/local/compose.yaml"),
    "layers": {"executables": "sha256:b3641926e128749432d114b80c30ec3a65584d2be69a3db35f2ddaa8a7247d0a",
               "license": "sha256:20f6f586c40d7789a09d1e49e9d6f85c2d544b25856a908bc384f1dabcf31d99"},
    "sha256": HASHES, "project_license": "Apache-2.0", "observed_notices": str(NOTICES),
}


def verify(directory):
    if {f.name for f in directory.iterdir()} != {*HASHES, "SOURCE.json"}:
        raise ValueError("Optional distribution has an unexpected file list")
    identities = {}
    for path in directory.iterdir():
        if path.is_symlink() or not path.is_file():
            raise ValueError(f"Expected a regular file for {path.name}")
        info = path.stat()
        identities[path.name] = (info.st_ino, info.st_mtime_ns)
        if path.name in HASHES:
            with path.open("rb") as stream:
                if hashlib.file_digest(stream, "sha256").hexdigest() != HASHES[path.name]:
                    raise ValueError(f"Installed bytes differ from the pinned {path.name}")
        if path.name not in ("LICENSE", "SOURCE.json") and not os.access(path, os.X_OK):
            raise ValueError(f"{path.name} is not executable")
    source = json.loads((directory / "SOURCE.json").read_bytes())
    if any(source.get(key) != value for key, value in SOURCE.items()):
        raise ValueError("Installed source record differs from the reviewed upstream OCI release")
    return identities


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("user", "system"))
    args = parser.parse_args()
    installed = set(subprocess.check_output(["dpkg-query", "-L", "strandcase"], text=True).splitlines())
    if str(INSTALLER) not in installed or not os.access(INSTALLER, os.X_OK) or str(NOTICES) not in installed:
        raise ValueError("The installed package is missing the optional installer or its license notices")
    reviewed = Path(__file__).resolve().parents[2] / "docs/licenses" / NOTICES.name
    if NOTICES.read_bytes() != reviewed.read_bytes():
        raise ValueError("Installed component observations differ from the reviewed notice")
    system = Path("/usr/lib") / RELEASE
    if args.mode == "system":
        if not all(str(system / name) in installed for name in (*HASHES, "SOURCE.json")):
            raise ValueError("The package manager did not install the full optional distribution")
        verify(system)
        print("Verified the three upstream executables, license, provenance and installed package ownership.")
        return

    # Run before installing the offline variant, under the normal unprivileged runner account.
    if os.geteuid() == 0 or system.exists() or any(
        Path(f).name in ("ontology-agent", "extract", "ingest-mapped") and Path(f).is_file() for f in installed
    ):
        raise ValueError("Per-user installation requires the standard base package and a non-root caller")
    destination = Path(os.environ["XDG_DATA_HOME"]) / RELEASE
    if destination.exists():
        raise ValueError("The private CI add-on directory must start empty")
    subprocess.run([INSTALLER], check=True)
    snapshot = verify(destination)
    if any(f.stat().st_uid != os.geteuid() for f in destination.iterdir()):
        raise ValueError("The add-on files must belong to the installing user")
    with tempfile.TemporaryDirectory() as temp:
        trace = Path(temp) / "repeat-connect.trace"
        subprocess.run(["strace", "-f", "-qq", "-e", "trace=connect", "-o", trace, INSTALLER], check=True)
        if "sa_family=AF_INET" in trace.read_text():
            raise ValueError("An unchanged add-on tried to contact the network on a repeated installation")
    if verify(destination) != snapshot:
        raise ValueError("The second invocation replaced or rewrote installed files")
    print("Verified an explicit per-user install and an offline, idempotent second invocation.")


if __name__ == "__main__":
    main()
