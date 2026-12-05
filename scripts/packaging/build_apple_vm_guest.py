#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Build the ARM64 Linux kernel and initramfs for the optional Apple Silicon VM."""

import argparse
import gzip
import hashlib
import io
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from urllib.error import URLError
from urllib.request import urlopen

# Invoking this recipe inside a signed application must leave its resources untouched.
sys.dont_write_bytecode = True
import install_ontology_agent as registry


PACKAGING = Path(__file__).resolve().parent
REPO = PACKAGING.parents[1]
KERNEL = "6.12.118+deb13-cloud-arm64"
MODULES = ("vsock", "vmw_vsock_virtio_transport_common", "vmw_vsock_virtio_transport")
MANIFEST = "c2dc32161219d536d7a355cded0f1dec6504e9b3bcb27ae1ec41f77221628d2b"
PROGRAM_LAYER = "b430258acd4a1eb1ebed2be44c759d97039d745a1c39de524ef4e9fd9fd477d8"
LICENSE_LAYER = "6af8f3b340826b3c5e667f4e7f90f385f2fcd9e1e7b6f99e70e7bdbc1d1fa782"
PROGRAMS = {
    "ontology-agent": (93935344, "835a6febeea8d3e1e650634ae76ef20e1a82cdccb40202432143126aaec7224a"),
    "extract": (21488104, "37a5d9913753098ec592668921cfd013ad9629caa76de1dab02d940973f87948"),
    "ingest-mapped": (24662440, "8a305dcc1295d8a97df455e55bd33b17ccbb8945220bc7dcf30a3a83f9c67692"),
}
LIBDIR = "usr/lib/aarch64-linux-gnu"
EXECUTABLE = stat.S_IFREG | 0o755
REGULAR = stat.S_IFREG | 0o644


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def tar_members(stream, names):
    """Read named regular files without materializing any archive-controlled path."""
    selected = {}
    with tarfile.open(fileobj=stream, mode="r|*") as archive:
        for member in archive:
            name = member.name.removeprefix("./")
            if name not in names:
                continue
            if name in selected or not member.isreg():
                raise ValueError(f"Invalid archive member: {name}")
            with archive.extractfile(member) as source:
                selected[name] = source.read()
    if missing := set(names) - selected.keys():
        raise ValueError(f"Missing archive members: {sorted(missing)}")
    return selected


def deb_payload(data):
    """Read the standard ar data member using Python alone on macOS and Linux."""
    with io.BytesIO(data) as archive:
        if archive.read(8) != b"!<arch>\n":
            raise ValueError("Invalid Debian archive")
        while header := archive.read(60):
            if len(header) != 60 or header[58:] != b"`\n":
                raise ValueError("Invalid Debian member header")
            size = int(header[48:58])
            if size < 0 or size > len(data) - archive.tell():
                raise ValueError("Invalid Debian member size")
            if header[:16].strip().rstrip(b"/") == b"data.tar.xz":
                return io.BytesIO(archive.read(size))
            archive.seek(size + size % 2, os.SEEK_CUR)
    raise ValueError("Missing Debian data.tar.xz")


def download_deb(pin):
    # Debian rotates the active mirror. The snapshot fallback is content addressed;
    # both must match the same SHA-256 from the signed Debian package index.
    for source in ("url", "snapshot"):
        try:
            with urlopen(pin[source], timeout=90) as stream:
                data = stream.read(pin["bytes"] + 1)
            if len(data) != pin["bytes"] or sha256(data) != pin["sha256"]:
                raise ValueError(f"Debian package differs from the pin: {pin['name']}")
            return data
        except URLError:
            if source == "snapshot":
                raise


def guest_kernel(pins, files, licenses, output):
    module_dir = f"usr/lib/modules/{KERNEL}/kernel/net/vmw_vsock"
    package = f"linux-image-{KERNEL}"
    notice = f"usr/share/doc/{package}/copyright"
    config = f"boot/config-{KERNEL}"
    image = f"boot/vmlinuz-{KERNEL}"
    names = [f"{module_dir}/{name}.ko.xz" for name in MODULES]
    kernel = tar_members(deb_payload(download_deb(pins[package])), [image, config, notice, *names])
    if kernel[image][56:60] != b"ARM\x64":
        raise ValueError("Expected a raw AArch64 Linux Image")
    features = set(kernel[config].decode().splitlines())
    required = {"CONFIG_BLK_DEV_INITRD=y", "CONFIG_RD_GZIP=y", "CONFIG_DEVTMPFS=y",
                "CONFIG_FUSE_FS=y", "CONFIG_PCI_HOST_GENERIC=y", "CONFIG_VIRTIO_PCI=y",
                "CONFIG_VIRTIO_FS=y", "CONFIG_VIRTIO_CONSOLE=y", "CONFIG_VIRTIO_VSOCKETS=m"}
    if not required <= features:
        raise ValueError(f"Guest kernel lacks required configuration: {sorted(required - features)}")
    (output / "Image").write_bytes(kernel[image])
    for name, path in zip(MODULES, names):
        files[f"lib/strandcase/modules/{name}.ko"] = (REGULAR, lzma.decompress(kernel[path]))
    (licenses / "linux-copyright").write_bytes(kernel[notice])


def guest_libraries(pins, files, licenses):
    names = [f"{LIBDIR}/{name}" for name in ("ld-linux-aarch64.so.1", "libc.so.6", "libm.so.6")]
    needed = {
        "libc6": [*names, "usr/share/doc/libc6/copyright"],
        "libgcc-s1": [f"{LIBDIR}/libgcc_s.so.1"],
        "gcc-14-base": ["usr/share/doc/gcc-14-base/copyright"],
        "ca-certificates": ["usr/share/ca-certificates/mozilla/ISRG_Root_X1.crt",
                            "usr/share/doc/ca-certificates/copyright"],
        "base-files": ["usr/share/common-licenses/" + n for n in
                       ("GPL-1", "GPL-2", "GPL-3", "LGPL-2", "LGPL-2.1", "LGPL-3", "Artistic")],
    }
    for package, members in needed.items():
        contents = tar_members(deb_payload(download_deb(pins[package])), members)
        for path, data in contents.items():
            if path.startswith(LIBDIR + "/"):
                files[path.removeprefix("usr/")] = (EXECUTABLE, data)
            elif path.endswith(".crt"):
                # Helix initializes its TLS client even when every model is on loopback.
                files["etc/ssl/certs/ca-certificates.crt"] = (REGULAR, data)
            else:
                name = f"{package}-copyright" if path.endswith("/copyright") else Path(path).name
                (licenses / name).write_bytes(data)
    files["lib/ld-linux-aarch64.so.1"] = (stat.S_IFLNK | 0o777, b"aarch64-linux-gnu/ld-linux-aarch64.so.1")


def guest_agent(files, licenses, observed_notices):
    url = f"https://ghcr.io/token?service=ghcr.io&scope=repository:{registry.REPOSITORY}:pull"
    with urlopen(url, timeout=30) as source:
        token = json.loads(source.read(65536))["token"]
    index = registry.read_manifest(registry.INDEX, token)
    selected = [item["digest"] for item in index["manifests"]
                if item["platform"].get("os") == "linux" and item["platform"].get("architecture") == "arm64"]
    if selected != ["sha256:" + MANIFEST]:
        raise ValueError("Expected the pinned linux/arm64 Helix release")
    manifest = registry.read_manifest(MANIFEST, token)
    descriptors = {(item["digest"], item["size"]) for item in manifest["layers"]}
    license_path, license_size, license_sha = registry.FILES["LICENSE"]
    members = {f"usr/local/bin/{name}": pin for name, pin in PROGRAMS.items()}
    for digest, size, paths in [(PROGRAM_LAYER, 49602438, members),
                                (LICENSE_LAYER, 4140, {license_path: (license_size, license_sha)})]:
        if ("sha256:" + digest, size) not in descriptors:
            raise ValueError("Required ARM64 release layer missing")
        with tempfile.TemporaryFile() as archive:
            with registry.registry_request("blobs", digest, token) as source:
                registry.copy_verified(source, archive, size, digest)
            archive.seek(0)
            contents = tar_members(archive, paths)
        for path, data in contents.items():
            if (len(data), sha256(data)) != paths[path]:
                raise ValueError(f"Upstream file differs from the ARM64 pin: {path}")
            if path == license_path:
                (licenses / "ontology-agent-LICENSE").write_bytes(data)
            else:
                files["opt/strandcase/bin/" + Path(path).name] = (EXECUTABLE, data)
    shutil.copyfile(observed_notices, licenses / "ontology-agent-amd64-observed-notices.txt")


def compile_init(staging, files, licenses):
    env = {**os.environ, "GOOS": "linux", "GOARCH": "arm64", "CGO_ENABLED": "0",
           "GOTOOLCHAIN": "local", "GOENV": "off", "GOWORK": "off", "GOPROXY": "off",
           "GOFLAGS": "", "GOEXPERIMENT": "", "GOARM64": "v8.0"}
    guest = REPO / "guest"
    tool = json.loads(subprocess.check_output(["go", "env", "-json", "GOVERSION", "GOROOT"],
                                              cwd=guest, env=env, text=True))
    init = staging / "init"
    subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false",
                    "-ldflags=-s -w -buildid=", "-o", init, "./apple-agent"], cwd=guest, env=env, check=True)
    files["init"] = (EXECUTABLE, init.read_bytes())
    tool_root = Path(tool["GOROOT"])
    for name in ("LICENSE", "PATENTS"):
        shutil.copyfile(tool_root / name, licenses / ("Go-" + name))
    shutil.copyfile(REPO / "LICENSE", licenses / "Strandcase-LICENSE")
    return tool["GOVERSION"]


def packaged_init(recipe, files, licenses):
    binary = recipe / "strandcase-guest-init"
    metadata = json.loads((recipe / "init-provenance.json").read_text())
    payload = binary.read_bytes()
    # The helper and its expected digest are resources of the installed app.
    # AArch64 ELF64, little endian, executable or position-independent executable.
    if (binary.is_symlink() or len(payload) < 64 or payload[:7] != b"\x7fELF\x02\x01\x01"
            or int.from_bytes(payload[16:18], "little") not in (2, 3) or payload[18:20] != b"\xb7\0"
            or sha256(payload) != metadata["sha256"] or not metadata["go_version"].startswith("go1.")):
        raise ValueError("Invalid packaged ARM64 guest init or checksum")
    texts = recipe / "init-licenses"
    if not {"Go-LICENSE", "Go-PATENTS", "Strandcase-LICENSE"} <= {f.name for f in texts.iterdir()}:
        raise ValueError("Missing packaged guest init licenses")
    for text in texts.iterdir():
        if text.is_symlink() or not text.is_file() or not text.stat().st_size:
            raise ValueError(f"Invalid packaged guest init notice: {text.name}")
        shutil.copyfile(text, licenses / text.name)
    files["init"] = (EXECUTABLE, payload)
    return metadata["go_version"]


def archive_entry(stream, inode, name, mode, data=b"", device=(0, 0)):
    name = name.encode() + b"\0"
    numbers = (inode, mode, 0, 0, 2 if stat.S_ISDIR(mode) else 1, 0, len(data),
               0, 0, *device, len(name), 0)
    header = b"070701" + b"".join(f"{n:08x}".encode() for n in numbers)
    stream.write(header + name + bytes(-(len(header) + len(name)) % 4))
    stream.write(data)
    stream.write(bytes(-len(data) % 4))


def write_ramdisk(path, files):
    # Linux newc requires parents to precede children. Fixed ownership, order,
    # times and device numbers keep this independent of the builder's OS/user.
    directories = {"dev", "etc", "proc", "sys", "tmp", "work", "run"}
    for name in files:
        directories.update(str(p) for p in PurePosixPath(name).parents if str(p) != ".")
    entries = {name: (stat.S_IFDIR | (0o1777 if name == "tmp" else 0o755), b"") for name in directories}
    entries.update(files)
    devices = {"dev/console": (5, 1), "dev/null": (1, 3)}
    entries.update({name: (stat.S_IFCHR | 0o600, b"") for name in devices})
    with path.open("wb") as out, gzip.GzipFile(filename="", fileobj=out, mode="wb", mtime=0, compresslevel=6) as stream:
        for inode, (name, (mode, data)) in enumerate(sorted(entries.items()), start=1):
            archive_entry(stream, inode, name, mode, data, devices.get(name, (0, 0)))
        archive_entry(stream, 0, "TRAILER!!!", 0)


def build(destination):
    pins = {p["name"]: p for p in json.loads((PACKAGING / "apple_vm_debian.json").read_text())}
    if destination.is_symlink() or destination.exists() and (not destination.is_dir() or any(destination.iterdir())):
        raise ValueError("Choose a new or empty output directory for guest assets")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".strandcase-guest-", dir=destination.parent) as tmp:
        staging = Path(tmp)
        output = staging / "assets"
        licenses = output / "licenses"
        licenses.mkdir(parents=True)
        files = {"etc/hosts": (REGULAR, b"127.0.0.1 localhost\n::1 localhost\n")}
        if PACKAGING.name == "agent-installer":
            go_version = packaged_init(PACKAGING, files, licenses)
            notices = PACKAGING / "ontology-agent-amd64-observed-notices.txt"
        else:
            from foundry_licenses import collect as collect_go_licenses

            go_version = compile_init(staging, files, licenses)
            collect_go_licenses(staging / "init", licenses, REPO / "guest", "./apple-agent")
            shutil.copyfile(REPO / "NOTICE", licenses / "Strandcase-NOTICE")
            notices = REPO / "docs/licenses/ontology-agent-0.1.5-observed.txt"
        guest_kernel(pins, files, licenses, output)
        guest_libraries(pins, files, licenses)
        guest_agent(files, licenses, notices)
        write_ramdisk(output / "initramfs.cpio.gz", files)
        hashes = {}
        for name in ("Image", "initramfs.cpio.gz"):
            with (output / name).open("rb") as stream:
                hashes[name] = hashlib.file_digest(stream, "sha256").hexdigest()
        provenance = {
            "platform": "linux/arm64", "kernel": KERNEL, "go_version": go_version,
            "init_sha256": sha256(files["init"][1]), "sha256": hashes,
            "debian_packages": list(pins.values()),
            "ontology_agent": {"image": f"ghcr.io/{registry.REPOSITORY}:{registry.VERSION}",
                               "index": registry.INDEX, "manifest": MANIFEST,
                               "program_layer": PROGRAM_LAYER, "license_layer": LICENSE_LAYER,
                               "files_sha256": {name: pin[1] for name, pin in PROGRAMS.items()}},
        }
        (output / "provenance.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
        output.rename(destination)
    print("Wrote personal Apple Silicon guest assets to", destination)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="new or empty guest asset directory")
    build(parser.parse_args().output.absolute())
