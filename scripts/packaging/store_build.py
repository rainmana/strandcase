#!/usr/bin/env python3
"""Build the pinned community S3 gateway and its matching redistribution materials."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TAG = "v1.11.0"
REVISION = "e42ae7ab8107201e64e52ee024824e8cab3683b3"


def build(source, stage, target):
    goos, goarch = target.split("-")
    cpu = {"GOAMD64": "v1"} if goarch == "amd64" else {"GOARM64": "v8.0"}
    env = dict(os.environ, GOENV="off", GOWORK="off", GOTOOLCHAIN="local", CGO_ENABLED="0",
               GOFLAGS="", GOEXPERIMENT="", GOOS=goos, GOARCH=goarch, **cpu)
    if not source.exists():
        subprocess.run(["git", "clone", "--quiet", "--config", "core.autocrlf=false", "--depth", "1",
                        "--branch", TAG, "https://github.com/versity/versitygw.git", source], check=True)

    def output(*command):
        return subprocess.check_output(command, cwd=source, env=env, text=True).strip()

    if (Path(output("git", "rev-parse", "--show-toplevel")).resolve() != source
            or output("git", "rev-parse", "HEAD") != REVISION
            or output("git", "rev-parse", "--verify", TAG + "^{commit}") != REVISION
            or output("git", "status", "--porcelain", "--ignored", "--untracked-files=all")):
        raise ValueError(f"Expected a clean VersityGW {TAG} checkout at {REVISION}")
    if output("go", "env", "GOVERSION") != "go1.26.3":
        raise ValueError("Use the Foundry build toolchain, Go 1.26.3, to build the workspace gateway")

    name = "versitygw.exe" if goos == "windows" else "versitygw"
    binary = stage / "usr/lib/strandcase/workspace" / name
    docs = stage / "usr/share/doc/strandcase/versitygw"
    if binary.exists() or docs.exists():
        raise ValueError("Use a fresh staging destination for the VersityGW component")
    binary.parent.mkdir(parents=True, exist_ok=True)
    docs.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=stage) as scratch:
        work = Path(scratch)
        subprocess.run(["go", "build", "-mod=readonly", "-buildvcs=true", "-trimpath",
                        "-ldflags", f"-s -w -X=main.Build={REVISION} -X=main.Version={TAG[1:]}",
                        "-o", work / name, "./cmd/versitygw"], cwd=source, env=env, check=True)
        if goos == "darwin" and sys.platform == "darwin":
            subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none",
                            "--identifier", "io.github.rainmana.strandcase.versitygw", work / name], check=True)
        notices = work / "docs"
        notices.mkdir()
        subprocess.run([sys.executable, HERE / "foundry_licenses.py", "--module-dir", source,
                        "--entry", "./cmd/versitygw", "--binary", work / name, "--output", notices / "go"],
                       cwd=source, env=env, check=True)
        for file in ("LICENSE", "NOTICE"):
            shutil.copy2(source / file, notices / file)
        shutil.copy2(source / "webui/web/assets/LICENSES.txt", notices / "WEB-ASSET-LICENSES.txt")
        shutil.copy2(HERE / "store_asset_notices.txt", notices / "ADDITIONAL-NOTICES.txt")
        (notices / "SOURCE.txt").write_text(
            f"VersityGW {TAG}\nSource: https://github.com/versity/versitygw/tree/{REVISION}\n"
            f"Target: {goos}/{goarch}, CGO_ENABLED=0\n", encoding="utf-8")
        notices.rename(docs)
        (work / name).rename(binary)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("stage", type=Path)
    parser.add_argument("target", choices=("linux-amd64", "darwin-arm64", "windows-amd64"),
                        default="linux-amd64", nargs="?")
    args = parser.parse_args()
    build(args.source.resolve(), args.stage.resolve(), args.target)
