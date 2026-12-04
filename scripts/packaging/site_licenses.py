"""Collect notices for packages present in the production webpack trace and standalone tree."""
import hashlib
import json
import os
from pathlib import Path
import re

PNPM_PACKAGE = re.compile(r"(?:^|/)node_modules/\.pnpm/([^/?!]+)/node_modules/((?:@[\w.+-]+/)?[\w.+-]+)")
NOTICE = re.compile(r"(?:^|[._ -])(?:licen[cs]es?|notices?|patents?|copying|copyrights?|third.party.notices?|unlicense|ofl)(?:$|[._ -])", re.I)
SOURCE_TYPE = {".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".css", ".c", ".h"}
COMMENT = re.compile(rb"/\*[^*]*(?:\*(?!/)[^*]*)*\*/|(?m:^[ \t]*//[^\n]*(?:\n[ \t]*//[^\n]*)*)")
LICENSE_MARK = re.compile(rb"copyright|@license|SPDX-License-Identifier|licensed under", re.I)
BLOCKED_SDK = {"@anthropic-ai/claude-agent-sdk"}
SPECIAL = {
    "@next/env": ("next", "license.md"),
    "client-only": ("react", "LICENSE"),
    "server-only": ("react", "LICENSE"),
}


def package_paths(site, dist, traces):
    records = {}
    def record(text, source):
        for store, name in PNPM_PACKAGE.findall(text.replace("\\", "/")):
            key = Path("node_modules/.pnpm") / store / "node_modules" / name
            records.setdefault(key, set()).add(source)
    for path in traces:
        record(path, "standalone")
    # Webpack records every processed module, including those later tree-shaken.
    for line in (dist / "trace").read_text(encoding="utf-8").splitlines():
        for event in json.loads(line):
            if event["name"].startswith("build-module"):
                record(event.get("tags", {}).get("name", ""), "webpack")
    required = {"next", "react", "react-query", "lucide-react", "pdfjs-dist", "smol-toml"}
    if not required.issubset({path.name for path in records}):
        raise ValueError("Incomplete webpack module trace; build the local site with next build --webpack")
    for file in site.rglob("*"):
        if not file.is_symlink() and file.is_file():
            record(file.relative_to(site).as_posix(), "standalone")
    return records


def package_notices(root):
    for current, dirs, files in os.walk(root):
        dirs[:] = sorted(d for d in dirs if d not in {"node_modules", ".git"})
        current = Path(current)
        for name in sorted(files):
            if NOTICE.search(name) or current.name.lower() in {"licenses", "licences"}:
                f = current / name
                if f.is_file() and not f.is_symlink() and f.suffix.lower() not in {".js", ".mjs", ".ts", ".map", ".json"}:
                    yield f


def collect(foundry, dist, site, docs, cache, traces=()):
    packages = []
    texts_dir = docs / "npm-texts"
    texts_dir.mkdir()
    def store(content):
        digest = hashlib.sha256(content).hexdigest()
        dest = texts_dir / (digest + ".txt")
        if not dest.exists():
            dest.write_bytes(content)
        return "npm-texts/" + dest.name
    def save(path):
        return store(path.read_bytes())

    for path, evidence in sorted(package_paths(site, dist, traces).items()):
        root = foundry / path
        if not root.resolve().is_relative_to((foundry / "node_modules/.pnpm").resolve()):
            raise ValueError(f"Unexpected package path in build trace: {path}")
        meta = json.loads((root / "package.json").read_text(encoding="utf-8"))
        name = meta["name"]
        if name in BLOCKED_SDK:
            raise ValueError(f"Unexpected agent SDK in packaged site: {name}")
        sources = {f.relative_to(root).as_posix(): save(f) for f in package_notices(root)}
        # Several packages carry third-party grants and attributions only in
        # source comments, which production minification can strip.
        headers = {}
        for parent, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in {".git", "node_modules"})
            for filename in sorted(files):
                f = Path(parent) / filename
                if f.suffix.lower() not in SOURCE_TYPE or f.is_symlink():
                    continue
                raw = f.read_bytes()
                if not LICENSE_MARK.search(raw):
                    continue
                for comment in COMMENT.finditer(raw):
                    data = comment.group()
                    if len(data) <= 64 * 1024 and LICENSE_MARK.search(data):
                        ref = store(data)
                        headers.setdefault(ref, set()).add(f.relative_to(root).as_posix())
        declared = meta.get("license")
        if name in SPECIAL:
            parent, filename = SPECIAL[name]
            sources[parent + "/" + filename] = save(foundry / "node_modules" / parent / filename)
        if name == "format":
            sources["format.js"] = save(root / "format.js")
            sources["Readme.md"] = save(root / "Readme.md")
            sources["MIT.txt"] = save(foundry.parents[1] / "docs/licenses/MIT.txt")
            declared = "MIT (format.js header and upstream Readme.md)"
        if name == "victory-vendor":
            sources["Victory repository license"] = save(cache / "victory-vendor-LICENSE")
        if not sources or not declared:
            raise ValueError(f"Missing source licensing evidence for {name}@{meta['version']}")
        packages.append({"package": name, "version": meta["version"], "license": declared,
                         "evidence": sorted(evidence), "notices": sources,
                         "source_headers": {k: sorted(v) for k, v in headers.items()}})
    (docs / "npm-packages.json").write_text(json.dumps(packages, indent=2, sort_keys=True) + "\n")
    return len(packages)
