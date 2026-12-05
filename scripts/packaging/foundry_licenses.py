#!/usr/bin/env python3
"""Collect redistribution evidence for a Go executable built from a local module.

Foundry also needs the frozen pnpm install to reproduce its embedded JavaScript.
Run with the same Go toolchain and module cache used to build the executable.
"""
import argparse
import base64
import hashlib
import json
import mmap
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[2]
FOUNDRY = ROOT / "upstream/foundry/backend"
GO_FILES = ("GoFiles", "CgoFiles", "CFiles", "CXXFiles", "MFiles", "HFiles", "FFiles",
            "SFiles", "SwigFiles", "SwigCXXFiles", "SysoFiles")
NOTICE = re.compile(r"^(licen[cs]es?|copying|copyrights?|notices?|patents?|authors|third[-_ ]party[-_ ](?:notices?|licenses?))([._ -]|$)", re.I)
ARCHIVE_PATH = re.compile(r"^[a-z0-9_./@+~-]+$", re.I)
MPL = re.compile(rb"\b(?:Mozilla Public License[,\s]+(?:version\s+|v\.?\s*)?2\.0|MPL-2\.0)\b", re.I)


def run(args, cwd, env):
    return subprocess.check_output(args, cwd=cwd, env=env, text=True)


def objects(raw):
    decoder = json.JSONDecoder()
    position = 0
    while position < len(raw):
        if raw[position].isspace():
            position += 1
            continue
        value, position = decoder.raw_decode(raw, position)
        yield value


def sha(data):
    return hashlib.sha256(data).hexdigest()


def path_key(name):
    if not ARCHIVE_PATH.fullmatch(name) or name.startswith("/") or ".." in name.split("/"):
        raise ValueError(f"Invalid archive path {name!r}")
    return name


def add_bytes(archive, name, content):
    info = zipfile.ZipInfo(name)
    info.external_attr = 0o100644 << 16
    archive.writestr(info, content, compress_type=zipfile.ZIP_DEFLATED, compresslevel=3)


def collect_notices(dirs, root):
    ancestors = set()
    for directory in dirs:
        directory.relative_to(root)
        while directory not in ancestors:
            ancestors.add(directory)
            if directory == root:
                break
            directory = directory.parent
    result = set()
    for directory in ancestors:
        for item in directory.iterdir():
            if NOTICE.match(item.name):
                if item.is_file():
                    result.add(item)
                elif item.is_dir():
                    result.update(p for p in item.rglob("*") if p.is_file())
    return sorted(result)


def copy_notices(archive, prefix, root, dirs):
    records = []
    for file in collect_notices(dirs, root):
        data = file.read_bytes()
        dest = f"{prefix}/{file.relative_to(root).as_posix()}"
        add_bytes(archive, dest, data)
        records.append({"path": dest, "sha256": sha(data)})
    return records


def license_family(data):
    """Identify common full-text grants. A match covers this text, not every file in a module."""
    if MPL.search(data[:2048]):
        return "MPL-2.0"
    if b"Apache License" in data[:600] and b"Version 2.0" in data[:650]:
        return "Apache-2.0"
    if b"Permission is hereby granted, free of charge" in data:
        return "MIT"
    if re.search(rb"Permission to use, copy, modify, and/or distribute", data, re.I):
        return "ISC"
    if re.search(rb"Redistribution and use in source and binary forms", data, re.I):
        return "BSD family (see conditions in the supplied text)"
    return "Review the supplied text"


def verify_go_zip(archive, expected):
    # Go's h1 is a hash of sorted entry names and their *uncompressed* SHA-256s.
    digest = hashlib.sha256()
    with zipfile.ZipFile(archive) as data:
        for name in sorted(data.namelist()):
            if "\n" in name:
                raise ValueError("Invalid newline in module archive filename")
            digest.update(f"{sha(data.read(name))}  {name}\n".encode())
    if "h1:" + base64.b64encode(digest.digest()).decode() != expected:
        raise ValueError(f"Go module archive content does not match {expected}")


def covered_module(output, module, cwd, env):
    path, version = module["Path"], module["Version"]
    downloaded = json.loads(run(["go", "mod", "download", "-json", f"{path}@{version}"], cwd, env))
    if downloaded["Sum"] != module["Sum"]:
        raise ValueError(f"Embedded and downloaded module checksums differ for {path}")
    source = Path(downloaded["Zip"])
    verify_go_zip(source, module["Sum"])
    dest = f"covered-source/{path_key(path + '@' + version)}.zip"
    (output / dest).parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, output / dest)
    return {"path": dest, "sha256": sha(source.read_bytes()), "go_sum": module["Sum"]}


def matching_packages(binary, cwd, entry, env):
    binary_info = json.loads(run(["go", "version", "-m", "-json", str(binary)], cwd, env))
    go = json.loads(run(["go", "env", "-json", "GOVERSION", "GOROOT"], cwd, env))
    if go["GOVERSION"] != binary_info["GoVersion"]:
        raise ValueError(f"Run with {binary_info['GoVersion']} to collect its runtime source")
    settings = {s["Key"]: s.get("Value", "") for s in binary_info["Settings"]}
    for key in ("GOOS", "GOARCH", "GOAMD64", "GOARM", "GOARM64", "GOEXPERIMENT", "CGO_ENABLED"):
        if key in settings:
            env[key] = settings[key]
    flags = []
    if "-tags" in settings:
        flags.append("-tags=" + settings["-tags"])
    fields = ("Dir", "ImportPath", "Module", "Standard", "EmbedFiles", *GO_FILES)
    packages = list(objects(run(["go", "list", "-mod=readonly", "-deps", "-json=" + ",".join(fields),
                                 *flags, entry], cwd, env)))
    main = packages[-1]
    if main["ImportPath"] != binary_info["Path"] or main["Module"]["Path"] != binary_info["Main"]["Path"]:
        raise ValueError("Executable entry point does not match the supplied source")
    deps = {m["Path"]: m for m in binary_info.get("Deps", [])}
    modules = {p["Module"]["Path"]: p["Module"] for p in packages if p.get("Module") and not p["Module"].get("Main")}
    if set(deps) != set(modules):
        raise ValueError(f"Module set differs between source and binary: {sorted(set(deps) ^ set(modules))}")
    for name, dep in deps.items():
        if dep.get("Replace") or modules[name].get("Replace"):
            raise ValueError(f"Review the source of replacement module {name} before packaging")
        if not dep.get("Sum") or any(dep.get(k) != modules[name].get(k) for k in ("Version", "Sum")):
            raise ValueError(f"Version or checksum mismatch for {name}")
    # Ensure cached Go module files used to collect notices still match their verified downloads.
    run(["go", "mod", "verify"], cwd, env)
    return packages, binary_info, Path(go["GOROOT"]), settings


def answer_app(notices, env):
    script = Path(__file__).with_name("foundry_answer_licenses.mjs")
    evidence = json.loads(run(["node", str(script)], ROOT, env))
    add_bytes(notices, "answer-app/inline-notices.txt", evidence["legalComments"].encode())
    packages = []
    gaps = []
    for package in evidence["packages"]:
        directory = Path(package.pop("dir"))
        key = path_key(f"{package['name']}@{package['version']}")
        # Some bundles include vendored JS with its upstream license under a subdirectory.
        dirs = [directory]
        for subdir in ("vendor", "lib-vendor", "vendored", "third_party"):
            vendor = directory / subdir
            if vendor.is_dir():
                dirs.extend(p.parent for p in vendor.rglob("*") if p.is_file() and NOTICE.match(p.name))
        package["notices"] = copy_notices(notices, "answer-app/" + key, directory, dirs)
        if key == "victory-vendor@37.3.6":
            # npm's SLSA attestation identifies this commit. The npm tarball includes
            # vendor ISC files but omits the MIT text from its monorepo root.
            data = (Path(__file__).parent / "licenses/victory-vendor-37.3.6-MIT.txt").read_bytes()
            digest = sha(data)
            if digest != "34dee5fd5e5cc756efb5ad4d64652bce719bdf5e900ca5d7538253e737930bc4":
                raise ValueError("Unexpected Victory license contents")
            dest = "answer-app/" + key + "/LICENSE.txt"
            add_bytes(notices, dest, data)
            package["notices"].append({
                "path": dest, "sha256": digest,
                "source": "https://github.com/FormidableLabs/victory/blob/d9d9ca2d5038d6ef9de91f2cef39e6fb2733baa6/LICENSE.txt",
                "attestation": "https://registry.npmjs.org/-/npm/v1/attestations/victory-vendor@37.3.6",
            })
        if not package["notices"]:
            gaps.append(f"MCP answer app npm component {key} lacks a separate package license/notice file.")
        packages.append(package)
    return packages, gaps


def collect(binary, output, cwd, entry):
    env = dict(os.environ, GOWORK="off", GOTOOLCHAIN="local")
    packages, info, goroot, settings = matching_packages(binary, cwd, entry, env)
    foundry = cwd == FOUNDRY
    main_name = info["Main"]["Path"]
    groups = {}
    roots = {}
    records = {}
    embedded = []
    gaps = []
    module_dirs = {}
    for package in packages:
        module = package.get("Module")
        if package.get("Standard"):
            name, version, root = "Go runtime and standard library", info["GoVersion"], goroot
            prefix = "runtime/" + path_key(version)
        elif module:
            name, version = module["Path"], module.get("Version", info["Main"].get("Version", "(devel)"))
            root = Path(module["Dir"])
            if module.get("Main"):
                prefix = "application"
                if foundry or cwd == ROOT / "guest":
                    root = cwd.parent
            else:
                prefix = "modules/" + path_key(f"{name}@{version}")
                module_dirs[name] = root
        else:
            raise ValueError(f"Cannot identify module for {package['ImportPath']}")
        groups.setdefault(name, []).append(package)
        roots[name] = root
        records[name] = {"name": name, "version": version, "prefix": prefix}
        if module and module.get("Sum"):
            records[name]["go_sum"] = module["Sum"]
    with binary.open("rb") as executable, mmap.mmap(executable.fileno(), 0, access=mmap.ACCESS_READ) as image, \
            zipfile.ZipFile(output / "notices.zip", "w") as notices, \
            zipfile.ZipFile(output / "build-input-source.zip", "w") as sources:
        binary_sha = sha(image)
        for name in sorted(groups):
            record, root = records[name], roots[name]
            prefix = record["prefix"]
            dirs = set()
            files = set()
            for package in groups[name]:
                folder = Path(package["Dir"])
                dirs.add(folder)
                files.update(folder / f for kind in GO_FILES for f in package.get(kind, []))
                for f in package.get("EmbedFiles", []):
                    source = folder / f
                    dirs.add(source.parent)
                    data = source.read_bytes()
                    embedded.append({"module": name, "package": package["ImportPath"],
                                     "path": source.relative_to(root).as_posix(), "bytes": len(data),
                                     "sha256": sha(data), "exact_bytes_in_binary": image.find(data) != -1})
            record["packages"] = sorted(p["ImportPath"] for p in groups[name])
            record["notices"] = copy_notices(notices, prefix, root, dirs)
            if not record["notices"]:
                gaps.append(f"No package-level legal text found for {name}.")
            for file in sorted(files):
                add_bytes(sources, f"{prefix}/{file.relative_to(root).as_posix()}", file.read_bytes())
            record["build_input_files"] = len(files)
            root_legal = sorted(p for p in root.iterdir() if p.is_file()
                                and re.match(r"^(licen[cs]e|copying)(?:[._-]|$)", p.name, re.I))
            record["root_license_text_matches"] = {p.name: license_family(p.read_bytes()) for p in root_legal}
            if name in module_dirs and "MPL-2.0" in record["root_license_text_matches"].values():
                module = groups[name][0]["Module"]
                record["mpl_source"] = covered_module(output, module, cwd, env)
        embedded_answer = next((f for f in embedded if f["path"].endswith("integration/apps/answer.html")), None)
        if foundry and embedded_answer:
            if not embedded_answer["exact_bytes_in_binary"]:
                raise ValueError("The checked-out MCP answer app does not match the executable")
            answer, missing = answer_app(notices, env)
            gaps.extend(missing)
        else:
            answer = []
            if embedded:
                gaps.append("Review the origins and separate terms of embedded files recorded for this executable.")
    supplements = []
    if foundry:
        from foundry_assets import collect as collect_assets
        supplement_modules = {name: folder for name, folder in module_dirs.items() if
                              (name != "golang.org/x/net" or any(f["package"] == name + "/publicsuffix" for f in embedded))
                              and (name != "github.com/klippa-app/go-pdfium" or any(f["module"] == name for f in embedded))}
        if any(f["package"] == main_name + "/sample" for f in embedded):
            supplement_modules[main_name] = cwd
        supplements, missing = collect_assets(output, supplement_modules)
        gaps.extend(missing)
        if any(f["package"].startswith(main_name + "/sample") for f in embedded):
            gaps.append("Review rights for upstream sample fixtures, the RDS certificate bundle and vendored ontology contracts.")
    gaps.append("Review package-specific generated tables, translated algorithms, assembler and native code. The selected build inputs preserve file-level notices. Go's generated data and system libraries may require additional terms.")
    report = {"format": 1, "executable": info["Path"], "sha256": binary_sha,
              "toolchain": info["GoVersion"], "main_module": info["Main"], "settings": {
                  key: settings[key] for key in ("GOOS", "GOARCH", "CGO_ENABLED", "vcs.revision", "vcs.modified") if key in settings},
              "modules_and_runtime": [records[k] for k in sorted(records)], "embedded_inputs": embedded,
              "mcp_answer_npm": answer, "supplements": supplements, "release_review": gaps}
    (output / "inventory.json").write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    lines = [f"Redistribution materials for {main_name}", "", f"Executable SHA-256: {binary_sha}",
             f"Go toolchain: {info['GoVersion']}", "", "notices.zip contains upstream license, patent and attribution texts.",
             "build-input-source.zip preserves source comments and notices for compiled input files.",
             "inventory.json lists the Go modules and packages, embedded files, fingerprints and review items."]
    for record in records.values():
        if "mpl_source" in record:
            lines.append(f"Recipients can obtain the exact MPL-2.0 source for {record['name']} {record['version']} from the included {record['mpl_source']['path']}.")
    if supplements:
        lines.append("The supplements directory includes additional embedded-component materials and their provenance.")
    lines.extend(["", "Unresolved distribution review", "", *[f"- {gap}" for gap in gaps], ""])
    (output / "README.txt").write_text("\n".join(lines), encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--module-dir", type=Path, default=FOUNDRY)
    parser.add_argument("--entry", default="./cmd/foundry")
    args = parser.parse_args()
    out = args.output.resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        parser.error("choose a new or empty output directory")
    with tempfile.TemporaryDirectory(dir=out.parent) as temp:
        staged = Path(temp) / "evidence"
        staged.mkdir()
        collect(args.binary.resolve(strict=True), staged, args.module_dir.resolve(strict=True), args.entry)
        staged.replace(out)


if __name__ == "__main__":
    main()
