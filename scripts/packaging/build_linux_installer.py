#!/usr/bin/env python3
"""Combine the Tauri Debian package and the prepared local Foundry runtime for Ubuntu 24.04."""

import argparse
import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile


RUNTIME = Path("usr/lib/strandcase/workspace")
DOCS = Path("usr/share/doc/strandcase")
MYSQL = ("mysql-server-core-8.0", "mysql-client-core-8.0")


def field(package, name):
    return subprocess.check_output(["dpkg-deb", "-f", package, name], text=True).strip()


def write_control(root, base):
    control = root / "DEBIAN/control"
    text = control.read_text()
    deps = field(base, "Depends").split(", ")
    dependencies = ", ".join(dict.fromkeys([*filter(None, deps), *MYSQL]))
    text, count = re.subn(r"^Depends:.*$", "Depends: " + dependencies, text, flags=re.M)
    if count != 1:
        raise ValueError("Expected the base package to declare its native dependencies")
    # Debian records installed sizes in KiB, rounding each file up separately.
    files = sorted(p for p in root.rglob("*") if not p.is_relative_to(root / "DEBIAN"))
    size = sum((p.lstat().st_size + 1023) // 1024 if p.is_symlink() or p.is_file() else 1 for p in files)
    text = re.sub(r"^Installed-Size:.*$", f"Installed-Size: {size}", text, flags=re.M)
    text = re.sub(r"^Description:.*(?:\n [^\n]*)*", "Description: Local Helix graph database and Foundry workspace", text, flags=re.M)
    control.write_text(text)
    with (control.parent / "md5sums").open("w") as sums:
        for path in files:
            if not path.is_symlink() and path.is_file():
                with path.open("rb") as stream:
                    digest = hashlib.file_digest(stream, "md5").hexdigest()
                sums.write(f"{digest}  {path.relative_to(root)}\n")


def install_payload(staged, root):
    for subtree in (RUNTIME, DOCS):
        directory = staged / subtree
        if not directory.is_dir() or directory.is_symlink():
            raise ValueError(f"Missing staged package directory {directory}")
        shutil.copytree(directory, root / subtree, symlinks=True, dirs_exist_ok=True)
    for folder in ((root / RUNTIME).parent, (root / DOCS).parent):
        folder.chmod(0o755)
    runtime = root / RUNTIME
    for name in ("foundry", "versitygw", "node", "strandcase-title-agent", "site/server.js"):
        if not (runtime / name).is_file():
            raise ValueError(f"Missing workspace component {name}")
    # Keep pnpm links inside the package even when installed at a different root.
    for path in [runtime, *runtime.rglob("*"), root / DOCS, *(root / DOCS).rglob("*")]:
        if path.is_symlink():
            target = path.resolve(strict=True)
            if path.readlink().is_absolute() or not target.is_relative_to(root):
                raise ValueError(f"Non-relocatable package link {path}")
        elif path.is_dir():
            path.chmod(0o755)
        elif path.is_file():
            path.chmod(0o755 if path.stat().st_mode & 0o111 else 0o644)
        else:
            raise ValueError(f"Unexpected package entry {path}")
    for name in ("foundry", "versitygw", "node", "strandcase-title-agent"):
        if not os.access(runtime / name, os.X_OK):
            raise ValueError(f"Workspace executable is not executable: {name}")
    licenses = root / "usr/lib/Strandcase/licenses"
    (root / DOCS / "copyright").write_text(
        "Strandcase contributions and the HelixDB/Foundry imports use Apache-2.0.\n"
        "Other components retain their own terms. The following installed materials\n"
        "contain the applicable texts, attributions and covered sources.\n\n"
        "Desktop and viewer: /usr/lib/Strandcase/licenses/\n"
        "Foundry backend: /usr/share/doc/strandcase/foundry/\n"
        "Title helper: /usr/share/doc/strandcase/title-agent/\n"
        "S3 gateway: /usr/share/doc/strandcase/versitygw/\n"
        "Website and Node: /usr/share/doc/strandcase/workspace-site/\n\n"
        + (licenses / "NOTICE").read_text() + "\n" + (licenses / "LICENSE").read_text()
    )
    (root / DOCS / "copyright").chmod(0o644)
    for folder in ("foundry", "workspace-site", "versitygw", "title-agent"):
        if not any(p.is_file() for p in (root / DOCS / folder).rglob("*")):
            raise ValueError(f"Missing bundled third-party materials for {folder}")
    (root / "usr/bin/strandcase-title-agent").symlink_to("../lib/strandcase/workspace/strandcase-title-agent")
    desktop_file, = (root / "usr/share/applications").glob("*.desktop")
    entry = desktop_file.read_text()
    entry, count = re.subn(r"^Exec=strandcase$", "Exec=strandcase desktop", entry, flags=re.M)
    if count != 1:
        raise ValueError("Unrecognized Strandcase desktop entry point")
    desktop_file.write_text(entry.replace("Comment=Local Foundry schema viewer and HelixDB engine",
                                         "Comment=Open your local Foundry workspace"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-deb", type=Path, required=True, help="Tauri-generated .deb")
    parser.add_argument("--staged-root", type=Path, required=True, help="Root with audited runtime and documentation")
    parser.add_argument("--output", type=Path, required=True, help="Destination .deb (may replace the base atomically)")
    args = parser.parse_args()
    base = args.base_deb.resolve(strict=True)
    if field(base, "Package") != "strandcase" or field(base, "Architecture") != "amd64":
        parser.error("This Linux workspace bundle requires the amd64 Strandcase Debian package")
    output = args.output.absolute()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".strandcase-package-") as tmp:
        root = Path(tmp) / "root"
        subprocess.run(["dpkg-deb", "--raw-extract", base, root], check=True)
        install_payload(args.staged_root.resolve(strict=True), root)
        write_control(root, base)
        result = Path(tmp) / "workspace.deb"
        subprocess.run(["dpkg-deb", "-Zxz", "-z3", "--threads-max=2", "--root-owner-group", "--build", root, result], check=True)
        result.chmod(0o644)
        os.replace(result, output)
    print(output)


if __name__ == "__main__":
    main()
