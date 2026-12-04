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

import install_ontology_agent
from workspace_runtime import DOCS, HERE, ROOT, RUNTIME

AGENT_NOTICES = "ontology-agent-0.1.5-observed.txt"
AGENT_DIR = Path("usr/lib/strandcase/agents/ontology-agent/0.1.5-linux-amd64")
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
    # Python is used by the explicitly invoked per-user downloader only.
    suggests = field(base, "Suggests")
    items = [item.strip() for item in suggests.split(",") if item.strip()]
    if not any(re.match(r"^python3(?: |$)", item) for item in items):
        items.append("python3 (>= 3.11)")
    suggestion = "Suggests: " + ", ".join(items)
    if suggests:
        text = re.sub(r"^Suggests:.*(?:\n [^\n]*)*", lambda _: suggestion, text, flags=re.M)
    else:
        text = re.sub(r"^Depends: ", lambda _: suggestion + "\nDepends: ", text, count=1, flags=re.M)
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


def install_payload(staged, root, with_agent):
    for relative in (RUNTIME, DOCS, AGENT_DIR, Path("usr/bin"), Path("usr/share/applications")):
        path = root / relative
        if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
            raise ValueError(f"Unexpected package directory link in {relative}")
    if staged is not None:
        for subtree in (RUNTIME, DOCS):
            if not (staged / subtree).is_dir() or (staged / subtree).is_symlink():
                raise ValueError(f"Missing staged package directory {staged / subtree}")
        (root / DOCS).mkdir(parents=True, exist_ok=True)
        # Only replace workspace-owned trees in the private extraction. This
        # drops stale pnpm links but preserves unrelated base package notices.
        for subtree in (RUNTIME, *(p.relative_to(staged) for p in (staged / DOCS).iterdir())):
            source = staged / subtree
            destination = root / subtree
            if destination.is_symlink() or destination.is_file():
                destination.unlink()
            elif destination.is_dir():
                shutil.rmtree(destination)
            if source.is_symlink() or source.is_file():
                shutil.copy2(source, destination, follow_symlinks=False)
            else:
                shutil.copytree(source, destination, symlinks=True)
    elif not (root / RUNTIME).is_dir():
        raise ValueError("A base Tauri package needs --staged-root with the prepared Foundry runtime")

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
    downloader = root / "usr/bin/strandcase-install-ontology-agent"
    if downloader.is_symlink():
        raise ValueError(f"Unexpected package link {downloader}")
    shutil.copyfile(HERE / "install_ontology_agent.py", downloader)
    downloader.chmod(0o755)

    agent_dir = root / AGENT_DIR
    if with_agent:
        # Work inside the builder's private scratch tree. Only the published
        # per-user installation needs to validate ancestors all the way to /.
        if not agent_dir.exists():
            agent_dir.mkdir(mode=0o700, parents=True)
            install_ontology_agent.download(agent_dir)
        install_ontology_agent.verify_install(agent_dir)
        # User installations may be private; Debian files are owned by root.
        for parent in (agent_dir, agent_dir.parent, agent_dir.parent.parent):
            parent.chmod(0o755)
        for name in ("ontology-agent", "extract", "ingest-mapped"):
            (agent_dir / name).chmod(0o755)
        for name in ("LICENSE", "SOURCE.json"):
            (agent_dir / name).chmod(0o644)
    elif agent_dir.exists():
        shutil.rmtree(agent_dir)
    agent_notices = root / DOCS / AGENT_NOTICES
    if agent_notices.is_symlink():
        raise ValueError(f"Unexpected documentation link {agent_notices}")
    shutil.copyfile(ROOT / "docs/licenses" / AGENT_NOTICES, agent_notices)
    agent_notices.chmod(0o644)
    licenses = root / "usr/lib/Strandcase/licenses"
    (root / DOCS / "copyright").write_text(
        "Strandcase contributions and the HelixDB/Foundry imports use Apache-2.0.\n"
        "Other components retain their own terms. The following installed materials\n"
        "contain the applicable texts, attributions and covered sources.\n\n"
        "Desktop and viewer: /usr/lib/Strandcase/licenses/\n"
        "Foundry backend: /usr/share/doc/strandcase/foundry/\n"
        "Title helper: /usr/share/doc/strandcase/title-agent/\n"
        "S3 gateway: /usr/share/doc/strandcase/versitygw/\n"
        "Website and Node: /usr/share/doc/strandcase/workspace-site/\n"
        f"License evidence for optional upstream binaries: /{DOCS / AGENT_NOTICES}\n\n"
        + (f"Optional upstream ontology agent license and provenance: /{AGENT_DIR}/\n\n" if with_agent else "")
        + (licenses / "NOTICE").read_text() + "\n" + (licenses / "LICENSE").read_text()
    )
    (root / DOCS / "copyright").chmod(0o644)
    for folder in ("foundry", "workspace-site", "versitygw", "title-agent"):
        if not any(p.is_file() for p in (root / DOCS / folder).rglob("*")):
            raise ValueError(f"Missing bundled third-party materials for {folder}")
    title = root / "usr/bin/strandcase-title-agent"
    target = Path("../lib/strandcase/workspace/strandcase-title-agent")
    if title.is_symlink():
        if title.readlink() != target:
            raise ValueError("Unexpected title helper link")
    else:
        title.symlink_to(target)
    desktop_file, = (root / "usr/share/applications").glob("*.desktop")
    entry = desktop_file.read_text()
    entry, count = re.subn(r"^Exec=strandcase(?: desktop)?$", "Exec=strandcase desktop", entry, flags=re.M)
    if count != 1:
        raise ValueError("Unrecognized Strandcase desktop entry point")
    desktop_file.write_text(entry.replace("Comment=Local Foundry schema viewer and HelixDB engine",
                                         "Comment=Open your local Foundry workspace"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-deb", type=Path, required=True, help="Tauri-generated or previously assembled Strandcase .deb")
    parser.add_argument("--staged-root", type=Path, help="Root with reviewed runtime and documentation, required for a base Tauri .deb")
    parser.add_argument("--with-ontology-agent", action="store_true",
                        help="Include the pinned upstream Linux agent for a local offline installation")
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
        install_payload(args.staged_root.resolve(strict=True) if args.staged_root else None, root, args.with_ontology_agent)
        write_control(root, base)
        result = Path(tmp) / "workspace.deb"
        subprocess.run(["dpkg-deb", "-Zxz", "-z3", "--threads-max=2", "--root-owner-group", "--build", root, result], check=True)
        result.chmod(0o644)
        os.replace(result, output)
    print(output)


if __name__ == "__main__":
    main()
