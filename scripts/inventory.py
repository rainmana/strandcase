#!/usr/bin/env python3
"""Report the selected target's normal Cargo dependencies and emitted UI packages."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
LICENSES = ROOT / "docs/licenses"
APPROVED_EXPRESSIONS = {
    "MIT", "Apache-2.0", "MIT OR Apache-2.0", "Apache-2.0 OR MIT",
    "MIT/Apache-2.0", "Apache-2.0/MIT",
}


def output(*args):
    return subprocess.check_output(args, cwd=DESKTOP, encoding="utf-8")


NOTICE_NAME = re.compile(r"(?:^|[._ -])(?:licen[cs]es?|notices?|copyright|copying|unlicense|patents?)(?:$|[._ -])", re.I)
SOURCE_EXTENSIONS = {".rs", ".c", ".h", ".js", ".ts", ".json", ".toml", ".yaml", ".yml", ".py", ".sh"}


def notice_files(directory, recursive=True):
    """Discover conventional text notices, including nested vendored sources."""
    for parent, dirs, files in os.walk(directory):
        dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules", "target"}) if recursive else []
        folder = Path(parent)
        in_license_dir = any(part.lower() in {"licenses", "licences"} for part in folder.relative_to(directory).parts)
        for name in sorted(files):
            path = folder / name
            if (in_license_dir or NOTICE_NAME.search(name)) and path.suffix.lower() not in SOURCE_EXTENSIONS:
                yield path


def npm_roots(package):
    modules = ROOT / "upstream/foundry/node_modules"
    suffix = Path(package["name"]) / "package.json"
    candidates = [modules / suffix, *(modules / ".pnpm").glob(f"*/node_modules/{suffix.as_posix()}")]
    for path in sorted({p.resolve() for p in candidates if p.is_file()}):
        if not path.is_relative_to(modules.resolve()):
            continue
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if (manifest["name"], manifest["version"]) == (package["name"], package["version"]):
            yield path.parent


def published_texts(pkg, directory, record):
    """Supply license materials the locked crate omitted from its published archive."""
    package = f"{pkg['name']}@{pkg['version']}"
    metadata = directory / ".cargo_vcs_info.json"
    if metadata.is_file():
        revision = json.loads(metadata.read_text(encoding="utf-8"))["git"]["sha1"]
        if revision != record["revision"]:
            raise SystemExit(f"{package} has a different source revision than its supplemental notices")

    upstream = f"{record['repository']}/blob/{record['revision']}/"
    for original, local in record.get("files", {}).items():
        yield upstream + original, (LICENSES / local).read_text(encoding="utf-8-sig")

    if standard := record.get("standard"):
        template = ROOT / "LICENSE" if standard == "Apache-2.0" else LICENSES / (standard + ".txt")
        declaration = upstream + record["packages"][package]
        authors = ", ".join(pkg["authors"]) or "unspecified"
        yield (f"{standard} standard text; declaration: {declaration}; package authors: {authors}",
               template.read_text(encoding="utf-8-sig"))

    if archive := record.get("archive"):
        library = archive["verified_library"]
        if hashlib.sha256((directory / library["crate_path"]).read_bytes()).hexdigest() != library["sha256"]:
            raise SystemExit(f"{package} contains a different library than the verified vendor archive")
        for member, local in archive["files"].items():
            yield f"{archive['url']} / {member}", (LICENSES / local).read_text(encoding="utf-8-sig")


def write_notices(destination, target, crates, ui):
    by_text = {}
    gaps = set()
    records = json.loads((LICENSES / "sources.json").read_text(encoding="utf-8"))
    supplemental = {package: record for record in records for package in record["packages"]}

    def collect(label, root, paths, prefix=""):
        primary = False
        for path in paths:
            relative = path.relative_to(root)
            name = f"{label} / {prefix}{relative.as_posix()}"
            if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
                gaps.add(f"{name} (unavailable in package source)")
                continue
            try:
                contents = path.read_text(encoding="utf-8-sig")
                if not contents.strip() or "\0" in contents:
                    raise ValueError("empty or binary file")
            except (UnicodeError, ValueError):
                gaps.add(f"{name} (review original encoding or contents)")
                continue
            by_text.setdefault(contents.rstrip("\n"), set()).add(name)
            if len(relative.parts) == 1 or relative.parts[0].lower() in {"licenses", "licences"}:
                primary = True
        return primary

    for pkg in crates:
        directory = Path(pkg["manifest_path"]).resolve().parent
        label = f"Cargo {pkg['name']} {pkg['version']}"
        source = pkg["source"] or ""
        primary = collect(label, directory, notice_files(directory))
        repository = None
        if not source and directory.is_relative_to(ROOT):
            helix = ROOT / "upstream/helix-db"
            repository = helix if directory.is_relative_to(helix) else ROOT
            # The checkout root may also contain this generator's prior output.
            primary |= collect(label, repository,
                               (p for p in (repository / "LICENSE", repository / "NOTICE") if p.is_file()),
                               "repository/")
        elif source.startswith("git+"):
            repository = next((p for p in [directory, *directory.parents] if (p / ".git").exists()), None)
            if repository and repository != directory:
                primary |= collect(label, repository, notice_files(repository, recursive=False), "repository/")
        if pkg.get("license_file"):
            path = (directory / pkg["license_file"]).resolve()
            base = repository or directory
            if path.is_relative_to(base) and path.is_file():
                primary |= collect(label, path.parent, [path], "declared/")
            else:
                gaps.add(f"{label} (declared license file unavailable in source)")
        key = f"{pkg['name']}@{pkg['version']}"
        record = supplemental.get(key) if source == "registry+https://github.com/rust-lang/crates.io-index" else None
        if record:
            for origin, contents in published_texts(pkg, directory, record):
                by_text.setdefault(contents.rstrip("\n"), set()).add(f"{label} / {origin}")
            if review := record.get("review"):
                gaps.add(f"{label} ({review})")
            if not record.get("files"):
                gaps.add(f"{label} (standard {record['standard']} text supplied from the declaration; verify per-file notices)")
        elif not primary:
            gaps.add(f"{label} (no package-level license or notice text located)")

    for pkg in ui:
        label = f"npm {pkg['name']} {pkg['version']}"
        roots = list(npm_roots(pkg))
        if not roots:
            raise SystemExit(f"Cannot locate installed package for emitted UI dependency {label}")
        primary = False
        for root in roots:
            primary |= collect(label, root, notice_files(root))
        if not primary:
            gaps.add(f"{label} (no package-level license or notice text located)")

    foundry = ROOT / "upstream/foundry"
    collect("Helix Foundry", foundry, [foundry / "LICENSE", foundry / "NOTICE"])
    sections = [
        "Strandcase third-party notices", f"Build target: {target}",
        "Collected license, copyright and NOTICE files from resolved Cargo packages and the npm packages that contributed UI bytes. Supplements identify upstream files by revision, vendor source archives, or standard license texts paired with the actual declaration. Identical texts appear once.",
        "Review still required: generated and bundled native code, per-file copyright notices and exceptions, fonts, system libraries and webviews, installer dependencies and corresponding-source obligations. A resolved package can include development-only material. This collection does not authorize distribution.",
        "Package-level texts or files requiring manual review\n" + ("\n".join(sorted(gaps)) or "None identified by filename scan."),
    ]
    for contents, names in sorted(by_text.items(), key=lambda entry: sorted(entry[1])):
        sections.append("\n".join(sorted(names)) + "\n\n" + contents)
    destination.write_text("\n\n".join(sections) + "\n", encoding="utf-8", newline="\n")



def include_mpl_sources(destination, crates):
    """Give recipients the unmodified source archives for our MPL-only Rust dependencies."""
    import tomllib  # Python 3.11+ for the installer source bundle.

    locked = tomllib.loads((DESKTOP / "Cargo.lock").read_text())["package"]
    checksums = {(p["name"], p["version"], p.get("source")): p.get("checksum") for p in locked}
    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    destination.mkdir(parents=True, exist_ok=True)
    expected = {"README.txt"}
    for package in crates:
        if package["license"] != "MPL-2.0":
            continue
        name = f"{package['name']}-{package['version']}.crate"
        checksum = checksums[package["name"], package["version"], package["source"]]
        candidates = (cargo_home / "registry/cache").glob("*/" + name)
        archive = next((p for p in candidates if hashlib.sha256(p.read_bytes()).hexdigest() == checksum), None)
        if archive is None:
            raise SystemExit(f"Missing locked registry archive for {name}")
        shutil.copyfile(archive, destination / name)
        expected.add(name)
    extra = {p.name for p in destination.iterdir()} - expected
    if extra:
        raise SystemExit(f"Unexpected files in {destination}. Use an empty output directory.")
    (destination / "README.txt").write_text(
        "The .crate files are the corresponding Rust source in tar.gz format. "
        "They can be extracted with tar -xzf. These components are available under MPL-2.0. "
        "Their license texts and attributions are in THIRD-PARTY-NOTICES.txt in the parent directory.\n",
        encoding="utf-8",
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", help="Rust target triple (defaults to this build host)")
    parser.add_argument("--notices", type=Path, help="Write collected dependency license and NOTICE texts to this file")
    parser.add_argument("--covered-sources", type=Path, help="Copy checksum-verified MPL-only Rust source archives")
    args = parser.parse_args()
    host = re.search(r"^host: (.+)$", output("rustc", "-vV"), re.MULTILINE)
    target = args.target or host[1]
    # 'normal' selects the runtime dependency graph. Native code embedded by
    # build scripts, system webviews and target installer materials need their
    # own audit alongside this package-level report.
    tree = output("cargo", "tree", "--locked", "--target", target, "--edges",
                  "normal", "--prefix", "none", "--format", "{p}")
    selected = {tuple(line.split(" ", 2)[:2]) for line in tree.splitlines()}
    metadata = json.loads(output("cargo", "metadata", "--locked", "--format-version", "1",
                                 "--filter-platform", target))
    packages = []
    selected_crates = []
    for pkg in metadata["packages"]:
        if (pkg["name"], "v" + pkg["version"]) in selected:
            selected_crates.append(pkg)
            is_fork_source = pkg["source"] is None and Path(pkg["manifest_path"]).is_relative_to(ROOT)
            # The combined upstream root license covers its first-party crates,
            # with the exceptions in docs/LICENSING.md. Retain the manifest's
            # actual declaration so missing crate metadata stays visible.
            packages.append({"name": pkg["name"], "version": pkg["version"], "license": pkg["license"],
                             "source": "fork source" if is_fork_source else pkg["source"]})
    ui = json.loads((DESKTOP / "target/ui-packages.json").read_text(encoding="utf-8"))
    if not ui or not packages:
        raise SystemExit("Dependency evidence is empty. Build the UI and resolve the Cargo graph first.")
    if args.covered_sources:
        include_mpl_sources(args.covered_sources, selected_crates)
    if args.notices:
        write_notices(args.notices, target, selected_crates, ui)
    for pkg in [*packages, *ui]:
        pkg["license_review"] = ("listed expression" if pkg["license"] in APPROVED_EXPRESSIONS
                                 else "manual review")
    print(json.dumps({"target": target, "mode": "default desktop features",
                      "coverage": "Cargo normal dependencies and npm inputs that contributed UI bytes. Native bundled code, fonts, OS and installer requirements need separate review.",
                      "rust": sorted(packages, key=lambda pkg: (pkg["name"], pkg["version"])),
                      "javascript": ui}, indent=2))


if __name__ == "__main__":
    main()
