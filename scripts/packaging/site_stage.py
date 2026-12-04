#!/usr/bin/env python3
"""Stage the local Foundry standalone UI, Node runtime and their redistribution materials."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile
import zipfile
from urllib.request import urlopen

from site_licenses import collect

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY = ROOT / "upstream/foundry"
INPUTS = Path(__file__).with_name("site_inputs.json")
NODE_DISTRIBUTIONS = {
    "linux-amd64": "node-v24.22.3-linux-x64.tar.xz",
    "darwin-arm64": "node-v24.22.3-darwin-arm64.tar.xz",
    "windows-amd64": "node-v24.22.3-win-x64.zip",
}
FONT_SOURCE = "fonts-liberation_1.07.4.orig.tar.gz"
PDFJS = "6.4.299"
PDFJS_COMMIT = "d0991a0d53f3bb3a7307e3b83f279c1d117aafb3"
# SHA-256 of the files in Mozilla's tagged external/ tree, before npm repackaging.
PDFJS_DECODERS = {
    "jbig2/jbig2.wasm": "466f45c2a61a698152fb5400c27e56ff2ceb73dcb71fde3fc366a502308eaab0",
    "jbig2/jbig2_nowasm_fallback.js": "68686ced624a48c42f84cdaa482ec44b72b0de4dc84a0df903af1fb7b45b5d9a",
    "openjpeg/openjpeg.wasm": "95e5002597af0824004aa57b1900fe019715db389e37640b1e58395e42f00cc5",
    "openjpeg/openjpeg_nowasm_fallback.js": "9047b34b6bc142d85e4b0aa1b08b0b9baad4c6f8b7ac87641b9e8f90eb6fd23e",
    "qcms/qcms_bg.wasm": "663d86126d5f5fcb1c61490f94353e2a8375660b8c5498ab3ebab5a34b08800e",
    "quickjs/quickjs-eval.js": "fe7930418e869791ce892567dbd0bc4698152b7e550b5cefa553992c56ddc325",
    "quickjs/quickjs-eval.wasm": "7bcacc9f22cacf7e9b23866d2a6d1639693d40c7f144e41b7c69ed37ba9cbe8f",
}
# From pdf.js v6.4.299 external/standard_fonts. PDFJS-FONTS.md in the
# pinned inputs identifies these four upstream binaries as Liberation 1.07.4.
LIBERATION_FONTS = {
    "LiberationSans-Bold.ttf": "361c61b82d575c5c35fd9157fda8b0194bcfcd0d88ea8521a4fb5dd53d33dddc",
    "LiberationSans-BoldItalic.ttf": "a224075ac17495ad0a3af3bc0a419ac0704a8b3fd1095456201fb9b095fc281d",
    "LiberationSans-Italic.ttf": "832b4406dbef23628800d3aaad21048534ac84d7e3ad955be83b8172ed8ef512",
    "LiberationSans-Regular.ttf": "f8ace1f892b2bd9dc1792ba7f097fa7588f84fed48321480e04de5390828221f",
}
# The Foundry UI uses ordinary image URLs; sharp and its libvips binaries are
# traced by Next's optional general-purpose image optimization endpoint.
OPTIMIZER_PACKAGES = ("@img+sharp-", "@img+colour@", "sharp@")
# Mach-O and universal binaries can have arbitrary names in npm packages.
NATIVE_HEADERS = {bytes.fromhex(magic) for magic in (
    "7f454c46", "feedface", "cefaedfe", "feedfacf", "cffaedfe",
    "cafebabe", "bebafeca", "cafebabf", "bfbafeca",
)}
# These connector marks have identifiable redistributable source terms in
# public/connectors/README.md. The other slots receive original neutral initials.
CONNECTOR_MARKS = {"postgresql", "planetscale", "stripe", "github", "linear",
                   "slack", "notion", "google", "s3"}


def digest(file):
    h = hashlib.sha256()
    with file.open("rb") as f:
        for block in iter(lambda: f.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def inputs(cache, offline, node):
    records = json.loads(INPUTS.read_text(encoding="utf-8"))
    for other in set(NODE_DISTRIBUTIONS.values()) - {node}:
        del records[other]
    cache.mkdir(parents=True, exist_ok=True)
    for name, record in records.items():
        dest = cache / name
        if not dest.is_file():
            if offline:
                raise ValueError(f"Offline packaging input missing: {dest}")
            with tempfile.NamedTemporaryFile(dir=cache, delete=False) as temp:
                tmp = Path(temp.name)
            try:
                with urlopen(record["url"], timeout=120) as src, tmp.open("wb") as out:
                    shutil.copyfileobj(src, out)
                if digest(tmp) != record["sha256"]:
                    raise ValueError(f"Checksum mismatch: {name}")
                os.replace(tmp, dest)
            finally:
                tmp.unlink(missing_ok=True)
        if digest(dest) != record["sha256"]:
            raise ValueError(f"Checksum mismatch: {dest}")
    return records


def stage_node(cache, runtime, docs, node):
    if node.endswith(".zip"):
        prefix = node.removesuffix(".zip") + "/"
        with zipfile.ZipFile(cache / node) as archive:
            for member, dest in (("node.exe", runtime / "node.exe"), ("LICENSE", docs / "Node-LICENSE.txt")):
                with archive.open(prefix + member) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
        return

    files = {"bin/node": runtime / "node", "LICENSE": docs / "Node-LICENSE.txt"}
    prefix = node.removesuffix(".tar.xz") + "/"
    with tarfile.open(cache / node, mode="r|xz") as archive:
        for entry in archive:
            rel = entry.name.removeprefix(prefix)
            if entry.name.startswith(prefix) and rel in files and entry.isfile():
                dest = files.pop(rel)
                with archive.extractfile(entry) as src, dest.open("xb") as out:
                    shutil.copyfileobj(src, out)
    if files:
        raise ValueError("Pinned Node archive is missing its runtime or combined license")
    (runtime / "node").chmod(0o755)


def omitted(directory, names):
    path = Path(directory)
    if path.name == ".pnpm":
        return [name for name in names if name.startswith(OPTIMIZER_PACKAGES)]
    if path.name == "node_modules" and "sharp" in names:
        return ["sharp"]
    if path.name == "standalone":
        return [name for name in names if name == "public"]
    return []


def linked(path):
    # Directory junctions (including pnpm installations without Developer Mode)
    # carry a Windows reparse tag and may not be reported as symbolic links.
    return path.is_symlink() or (os.name == "nt" and
                                 bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT))


def flat_copy(directory, names):
    for name in names:
        path = Path(directory) / name
        if linked(path):
            raise ValueError(f"Unexpected link within a Windows site file tree: {path}")
    return []


def flatten_windows_packages(standalone, site, source_modules):
    # NSIS installs ordinary files. The pinned trace has a single resolved copy
    # per package, so Node can use its standard flat node_modules lookup. Refuse
    # an ambiguous future dependency graph instead of silently picking a peer.
    modules = standalone / "node_modules"
    store = modules / ".pnpm"
    packages = {}
    aliases = []
    source_targets = {}
    traces = []

    def entries(parent):
        if linked(parent):
            raise ValueError(f"Unexpected link for package container: {parent}")
        for path in parent.iterdir():
            if path.name.startswith("@") and path.is_dir():
                if linked(path):
                    raise ValueError(f"Unexpected link for package scope: {path}")
                yield from path.iterdir()
            else:
                yield path

    if linked(store) or linked(modules):
        raise ValueError(f"Expected a regular standalone pnpm tree: {store}")
    for group in sorted(store.iterdir()):
        if group.name.startswith(OPTIMIZER_PACKAGES):
            continue
        if linked(group) or not group.is_dir():
            raise ValueError(f"Unexpected pnpm store entry: {group}")
        for package in entries(group / "node_modules"):
            name = package.relative_to(group / "node_modules")
            if name.as_posix() == "sharp":
                continue
            if linked(package):
                aliases.append((package, name))
                continue
            if not package.is_dir() or name in packages:
                raise ValueError(f"Cannot flatten standalone dependency {name} from {group.name}")
            packages[name] = package
            traces.append(package.relative_to(standalone).as_posix())

    for alias in entries(modules):
        if alias != store:
            aliases.append((alias, alias.relative_to(modules)))
    for alias, name in aliases:
        target = alias.resolve(strict=True)
        if name not in packages:
            raise ValueError(f"No traced package for {alias} pointing to {target}")
        traced = packages[name]
        if target.samefile(traced):
            continue
        # Webpack NFT traces can preserve pnpm's absolute Windows junction to
        # the build checkout. Accept only the corresponding locked store entry.
        # Its full package can contain untraced files; ship the traced subset.
        source_store = (source_modules / ".pnpm").resolve(strict=True)
        expected = source_store / traced.relative_to(store)
        if expected.resolve(strict=True) != expected or not target.samefile(expected):
            raise ValueError(f"Unexpected package target {alias} -> {target}; expected {traced} or {expected}")
        source_targets[name] = expected
    for name, package in packages.items():
        dest = site / "node_modules" / name
        dest.parent.mkdir(exist_ok=True, parents=True)
        shutil.copytree(package, dest, ignore=flat_copy)
        if name in source_targets:
            source = source_targets[name]
            for file in dest.rglob("*"):
                if file.is_file():
                    original = (source / file.relative_to(dest)).resolve(strict=True)
                    if not original.is_relative_to(source) or digest(original) != digest(file):
                        raise ValueError(f"Traced file differs from its locked package: {file}")
    return traces


def stage_site(dist, site, windows=False):
    config = json.loads((dist / "required-server-files.json").read_text(encoding="utf-8"))["config"]
    if (config.get("output") != "standalone" or config["env"].get("NEXT_PUBLIC_DEFAULT_WORKSPACE_REGION") != "local"
            or config["env"].get("NEXT_PUBLIC_HELIX_EVENTS_URL") != "" or config["distDir"] != dist.name):
        raise ValueError("Expected a standalone local Foundry build with the original dist directory name")
    standalone = dist / "standalone"
    if windows:
        def skip_modules(directory, names):
            if Path(directory) == standalone:
                flat_copy(directory, set(names) - {"public", "node_modules"})
                return ["public", "node_modules"]
            return flat_copy(directory, names)
        shutil.copytree(standalone, site, symlinks=True, ignore=skip_modules)
        traces = flatten_windows_packages(standalone, site, FOUNDRY / "node_modules")
    else:
        shutil.copytree(standalone, site, symlinks=True, ignore=omitted)
        traces = []
    # An upstream build may already have copied these static assets into standalone.
    shutil.copytree(dist / "static", site / dist.name / "static", dirs_exist_ok=True)
    shutil.copytree(FOUNDRY / "public", site / "public")
    for f in site.rglob("*"):
        if linked(f):
            if windows:
                raise ValueError(f"The Windows workspace requires regular site files: {f}")
            target = f.resolve(strict=True)
            if not target.is_relative_to(site):
                raise ValueError(f"Site symlink escapes the payload: {f}")
        elif f.is_file():
            with f.open("rb") as payload:
                header = payload.read(4)
                native_header = header in NATIVE_HEADERS or header[:2] == b"MZ"
            if native_header or ".so" in f.suffixes or f.suffix in {".node", ".dylib", ".bundle", ".dll", ".exe"}:
                raise ValueError(f"Unexpected native site dependency: {f}")
    return traces


def verify_pdfjs_decoders(wasm):
    expected = {Path(path).name for path in PDFJS_DECODERS} | {
        "LICENSE_JBIG2", "LICENSE_OPENJPEG", "LICENSE_QCMS",
        "LICENSE_PDFJS_JBIG2", "LICENSE_PDFJS_OPENJPEG", "LICENSE_PDFJS_QCMS",
    }
    actual = {entry.name for entry in wasm.iterdir()}
    if actual != expected:
        raise ValueError(f"PDF.js decoder file set changed: {sorted(actual ^ expected)}")
    records = {}
    for path, sha256 in PDFJS_DECODERS.items():
        name = Path(path).name
        if digest(wasm / name) != sha256:
            raise ValueError(f"PDF.js decoder differs from Mozilla's published file: {name}")
        records[name] = {
            "sha256": sha256,
            "source": f"https://raw.githubusercontent.com/mozilla/pdf.js/{PDFJS_COMMIT}/external/{path}",
        }
    return {"package": f"pdfjs-dist@{PDFJS}", "git_commit": PDFJS_COMMIT, "files": records}


def public_assets(site, docs, cache, records, node):
    pdf = site / "public/pdfjs" / PDFJS
    fonts = pdf / "standard_fonts"
    if {p.name: digest(p) for p in fonts.glob("*.ttf")} != LIBERATION_FONTS:
        raise ValueError("Recheck PDF.js font sources after a dependency change")
    decoders = verify_pdfjs_decoders(pdf / "wasm")
    sources = docs / "sources"
    sources.mkdir()
    shutil.copy2(cache / FONT_SOURCE, sources / FONT_SOURCE)
    notices = docs / "assets"
    notices.mkdir()
    (notices / "PDFJS-decoder-provenance.json").write_text(json.dumps(decoders, indent=2) + "\n")
    for name in ["cmaps", "standard_fonts", "wasm"]:
        target = notices / name
        target.mkdir()
        for f in sorted((pdf / name).glob("LICENSE*")):
            shutil.copy2(f, target / f.name)
    for f in records:
        if f not in {FONT_SOURCE, node, "victory-vendor-LICENSE"}:
            shutil.copy2(cache / f, notices / f)
    shutil.copy2(FOUNDRY / "src/web/fonts/helix-mono/OFL.txt", notices / "HelixMono-OFL.txt")
    for group in ["connectors", "providers"]:
        for filename in ["README.md", "LICENSE"]:
            shutil.copy2(site / "public" / group / filename, notices / f"{group}-{filename}")
    replacements = []
    for icon in sorted((site / "public/connectors").glob("*.svg")):
        name = icon.stem.removesuffix("-dark")
        if name in CONNECTOR_MARKS:
            continue
        # Original neutral monograms for artwork with separate brand terms.
        letters = {"mysql-wordmark": "MY", "postgres": "PG"}.get(name, name[:2].upper())
        if not letters.isascii() or not letters.isalpha():
            raise ValueError(f"Unexpected connector asset: {icon.name}")
        icon.write_text(
            '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
            '<rect width="32" height="32" rx="5" fill="#49566b"/>'
            '<text x="16" y="21" text-anchor="middle" font-family="sans-serif" '
            f'font-size="13" fill="white">{letters}</text></svg>\n'
        )
        replacements.append(icon.name)
    return replacements


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dist-dir", type=Path, default=FOUNDRY / ".next")
    parser.add_argument("--target", choices=NODE_DISTRIBUTIONS, default="linux-amd64")
    parser.add_argument("--package-root", type=Path, help="Package staging root")
    parser.add_argument("--cache-dir", type=Path, required=True)
    parser.add_argument("--offline", action="store_true", help="Require every pinned input in the cache")
    parser.add_argument("--prepare-only", action="store_true", help="Fetch/verify inputs and exit")
    args = parser.parse_args()
    if not args.prepare_only and not args.package_root:
        parser.error("--package-root is required when staging")
    cache = args.cache_dir.resolve()
    node = NODE_DISTRIBUTIONS[args.target]
    executable = "node.exe" if args.target == "windows-amd64" else "node"
    records = inputs(cache, args.offline, node)
    if args.prepare_only:
        return
    package = args.package_root.resolve()
    if package == Path("/"):
        parser.error("--package-root must be a package staging directory")
    dist = args.dist_dir.resolve()
    runtime = package / "usr/lib/strandcase/workspace"
    docs = package / "usr/share/doc/strandcase/workspace-site"
    runtime.mkdir(exist_ok=True, parents=True)
    docs.parent.mkdir(exist_ok=True, parents=True)
    if any(p.exists() or p.is_symlink() for p in (runtime / "site", runtime / executable, docs)):
        raise ValueError("Site staging paths already exist; use a fresh staging root")
    with tempfile.TemporaryDirectory(dir=package) as tmp:
        staging = Path(tmp)
        docs_tmp = staging / "notices"
        docs_tmp.mkdir()
        site = staging / "site"
        stage_node(cache, staging, docs_tmp, node)
        traces = stage_site(dist, site, args.target == "windows-amd64")
        replacements = public_assets(site, docs_tmp, cache, records, node)
        count = collect(FOUNDRY, dist, site, docs_tmp, cache, traces)
        for name in ["LICENSE", "NOTICE"]:
            shutil.copy2(FOUNDRY / name, docs_tmp / ("Foundry-" + name))
        (docs_tmp / "inputs.json").write_text(json.dumps(records, indent=2) + "\n")
        shutil.copy2(Path(__file__).with_name("site_notices.txt"), docs_tmp / "README.txt")
        (docs_tmp / "connector-replacements.txt").write_text("\n".join(replacements) + "\n")
        # Include checksums for all shipped site files and the runtime, without
        # repeating the contents of pnpm's internal symlinks.
        with (docs_tmp / "SHA256SUMS").open("w") as f:
            for path in [staging / executable, *sorted(site.rglob("*"))]:
                if path.is_file() and not path.is_symlink():
                    print(digest(path), " " + path.relative_to(staging).as_posix(), file=f)
        os.rename(site, runtime / "site")
        os.rename(staging / executable, runtime / executable)
        os.rename(docs_tmp, docs)
    print(f"Staged {node}, {count} npm package records and {len(records)} verified inputs")


if __name__ == "__main__":
    main()
