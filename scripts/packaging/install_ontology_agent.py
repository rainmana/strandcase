#!/usr/bin/python3 -I
# SPDX-License-Identifier: Apache-2.0
"""Install the official HelixDB ontology agent 0.1.5 for Linux amd64, directly from GHCR."""

import argparse
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import platform
import stat
import sys
import tarfile
import tempfile
from urllib.request import Request, urlopen


REPOSITORY = "helixdb/ontology-agent"
VERSION = "0.1.5"
PLATFORM = "linux/amd64"
INDEX = "7b0bb198f23244fe6c094006b2e051a668539e675c6b0075d5af217f9d64df23"
MANIFEST = "6a6505d1f052e61c23425a9a56f23bad9971260a92265d5df645aa900cd15d36"
EXECUTABLES = "b3641926e128749432d114b80c30ec3a65584d2be69a3db35f2ddaa8a7247d0a"
LICENSE = "20f6f586c40d7789a09d1e49e9d6f85c2d544b25856a908bc384f1dabcf31d99"
NOTICES = "/usr/share/doc/strandcase/ontology-agent-0.1.5-observed.txt"

# Reviewed file members and uncompressed sizes of the two pinned layers.
# No other archive paths are ever created on disk.
FILES = {
    "ontology-agent": ("usr/local/bin/ontology-agent", 108475192, "edcf0024b927064fe126db2ad744449c1e4cba08b2d3b6d0a71f71f32b4af3b7"),
    "extract": ("usr/local/bin/extract", 24773040, "b01202467cd20e00332d36dbb1b54d654aeba3e55232b878ba6cf734e4205fbf"),
    "ingest-mapped": ("usr/local/bin/ingest-mapped", 28374592, "7727f773fa0794fa9045cce1e7b94702b7189c085b7a1aad8ba9f341a7ab9a8c"),
    "LICENSE": ("usr/share/doc/ontology-agent/LICENSE", 11357, "c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4"),
}
LAYERS = (
    (EXECUTABLES, 50976683, ("ontology-agent", "extract", "ingest-mapped")),
    (LICENSE, 4140, ("LICENSE",)),
)
ACCEPT_MANIFESTS = ", ".join((
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
))


def source_metadata():
    metadata = {
        "image": f"ghcr.io/{REPOSITORY}:{VERSION}",
        "version": VERSION,
        "platform": PLATFORM,
        "index_digest": f"sha256:{INDEX}",
        "manifest_digest": f"sha256:{MANIFEST}",
        "revision": "edd11ed04bb7f83952fff6a38f0489959b48370c",
        "upstream_pin": "https://github.com/HelixDB/helix-foundry/blob/2ab348517c87b995899ed9bf4e28d970af9fd801/local/compose.yaml",
        "layers": {"executables": f"sha256:{EXECUTABLES}", "license": f"sha256:{LICENSE}"},
        "sha256": {name: digest for name, (_, _, digest) in FILES.items()},
        "project_license": "Apache-2.0",
        "observed_notices": NOTICES,
    }
    return (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode()


def default_directory():
    data = Path(os.environ.get("XDG_DATA_HOME") or ".")
    if not data.is_absolute():
        data = Path.home() / ".local" / "share"
    return data / "strandcase" / "agents" / "ontology-agent" / f"{VERSION}-linux-amd64"


def check_directory(path, *, ancestor=False):
    info = path.lstat()
    root_owner = Path("/").stat().st_uid  # May be mapped in a rootless build environment.
    if not stat.S_ISDIR(info.st_mode) or info.st_uid not in (0, root_owner, os.geteuid()):
        raise ValueError(f"Expected a trusted directory at {path}")
    sticky_root = ancestor and info.st_uid in (0, root_owner) and info.st_mode & stat.S_ISVTX
    if info.st_mode & 0o022 and not sticky_root:
        raise ValueError(f"Group or other users can write to {path}")


def prepare_parent(path):
    for directory in (*reversed(path.parents), path):
        try:
            check_directory(directory, ancestor=True)
        except FileNotFoundError:
            directory.mkdir(mode=0o700, exist_ok=True)
            check_directory(directory, ancestor=True)


def verify_install(directory):
    check_directory(directory)
    if {entry.name for entry in directory.iterdir()} != {*FILES, "SOURCE.json"}:
        raise ValueError(f"Unexpected or missing files in {directory}")
    metadata = source_metadata()
    expected = {name: (size, digest) for name, (_, size, digest) in FILES.items()}
    expected["SOURCE.json"] = (len(metadata), hashlib.sha256(metadata).hexdigest())
    for name, (size, digest) in expected.items():
        path = directory / name
        # Nonblocking also avoids waiting on an unexpected FIFO.
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
            info = os.fstat(stream.fileno())
            executable = name not in ("LICENSE", "SOURCE.json")
            if (not stat.S_ISREG(info.st_mode) or info.st_size != size
                    or info.st_uid not in (0, os.geteuid()) or info.st_mode & 0o7022
                    or not info.st_mode & stat.S_IRUSR
                    or bool(info.st_mode & stat.S_IXUSR) != executable
                    or hashlib.file_digest(stream, "sha256").hexdigest() != digest):
                raise ValueError(f"Installed file differs from the verified release: {path}")


def registry_request(kind, digest, token):
    req = Request(f"https://ghcr.io/v2/{REPOSITORY}/{kind}/sha256:{digest}")
    if kind == "manifests":
        req.add_header("Accept", ACCEPT_MANIFESTS)
    # GHCR may redirect a blob to storage. Keep the pull token on the initial request.
    req.add_unredirected_header("Authorization", f"Bearer {token}")
    return urlopen(req, timeout=90)


def read_manifest(digest, token):
    with registry_request("manifests", digest, token) as response:
        data = response.read(65537)
    if len(data) > 65536 or hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("Image manifest digest differs from the upstream pin")
    return json.loads(data)


def copy_verified(source, target, size, digest):
    total = 0
    observed = hashlib.sha256()
    while chunk := source.read(min(1024 * 1024, size - total + 1)):
        total += len(chunk)
        if total > size:
            raise ValueError("Upstream file exceeds its pinned size")
        observed.update(chunk)
        target.write(chunk)
    if total != size or observed.hexdigest() != digest:
        raise ValueError("Upstream file size or SHA-256 differs from the pin")


def unpack_layer(archive, names, directory):
    wanted = {FILES[name][0]: name for name in names}
    archive.seek(0)
    with tarfile.open(fileobj=archive, mode="r|gz") as files:
        for member in files:
            name = wanted.get(member.name)
            if not name:
                continue
            path = directory / name
            _, size, digest = FILES[name]
            if not member.isreg() or member.size != size:
                raise ValueError(f"Unexpected archive entry for {name}")
            # The exclusive open also rejects duplicate entries.
            with path.open("xb") as output, files.extractfile(member) as source:
                copy_verified(source, output, size, digest)
            path.chmod(0o600 if name == "LICENSE" else 0o700)
    if any(not (directory / name).is_file() for name in names):
        raise ValueError("A pinned archive member was missing")


def download(directory):
    with urlopen(f"https://ghcr.io/token?service=ghcr.io&scope=repository:{REPOSITORY}:pull", timeout=30) as response:
        token = json.loads(response.read(65536))["token"]
    index = read_manifest(INDEX, token)
    selected = [entry["digest"] for entry in index["manifests"]
                if entry["platform"].get("os") == "linux" and entry["platform"].get("architecture") == "amd64"]
    if selected != [f"sha256:{MANIFEST}"]:
        raise ValueError("The pinned image index lacks the reviewed Linux amd64 manifest")
    manifest = read_manifest(MANIFEST, token)
    descriptors = {(layer["digest"], layer["size"]) for layer in manifest["layers"]}
    for digest, size, names in LAYERS:
        if (f"sha256:{digest}", size) not in descriptors:
            raise ValueError("The reviewed layer is missing from the pinned amd64 manifest")
        with tempfile.TemporaryFile(dir=directory.parent) as archive:
            with registry_request("blobs", digest, token) as response:
                copy_verified(response, archive, size, digest)
            unpack_layer(archive, names, directory)
    path = directory / "SOURCE.json"
    path.write_bytes(source_metadata())
    path.chmod(0o600)


def publish(staged, destination):
    # Ordinary rename may overwrite an existing empty directory. Linux
    # renameat2(RENAME_NOREPLACE) never replaces a concurrent installation.
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint]
    rename.restype = ctypes.c_int
    at_fdcwd = -100
    if rename(at_fdcwd, os.fsencode(staged), at_fdcwd, os.fsencode(destination), 1) != 0:
        error = ctypes.get_errno()
        if error == errno.EEXIST:
            verify_install(destination)
        else:
            raise OSError(error, os.strerror(error), destination)


def install(output_directory):
    if sys.platform != "linux" or platform.machine().lower() not in ("x86_64", "amd64"):
        raise ValueError("This release supports Ubuntu Linux amd64")
    destination = Path(output_directory).absolute()
    if destination == destination.parent or ".." in destination.parts:
        raise ValueError("Choose a release directory without parent traversal")
    prepare_parent(destination.parent)
    try:
        destination.lstat()
    except FileNotFoundError:
        pass
    else:
        verify_install(destination)
        return destination
    # Directory and downloads share the destination filesystem for atomic publication.
    with tempfile.TemporaryDirectory(prefix=".strandcase-agent-", dir=destination.parent) as tmp:
        staged = Path(tmp) / destination.name
        staged.mkdir(mode=0o700)
        download(staged)
        publish(staged, destination)
    return destination


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install-dir", type=Path, help="Version directory (default: your Strandcase data directory)")
    args = parser.parse_args()
    try:
        installed = install(args.install_dir or default_directory())
    except (OSError, ValueError, KeyError, tarfile.TarError) as error:
        parser.exit(1, f"Could not install the HelixDB ontology agent: {error}\n")
    print(f"Verified HelixDB ontology agent {VERSION} ({PLATFORM}) in {installed}")
    print(f"Additional third-party notices: {NOTICES}")


if __name__ == "__main__":
    main()
