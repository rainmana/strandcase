#!/usr/bin/env python3
"""Build the Ubuntu installer from a Tauri package produced from the same checkout."""

import argparse
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from build_linux_installer import DOCS, RUNTIME


HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FOUNDRY = ROOT / "upstream/foundry"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-deb", type=Path, required=True, help="Tauri amd64 Debian package from this build")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True, help="Scratch space for the package and pinned gateway checkout")
    parser.add_argument("--cache-dir", type=Path, required=True, help="Cache for verified runtime and license inputs")
    parser.add_argument("--site-dist", type=Path, help="Reuse a cold local-mode production webpack build from "
                        "this checkout. Set STRANDCASE_PACKAGE_SITE=1 when running next build --webpack "
                        "so the license inventory includes every processed dependency.")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, CGO_ENABLED="0", GOTOOLCHAIN="local", NEXT_PUBLIC_FOUNDRY_MODE="local",
               NEXT_PUBLIC_APP_ENV="prod", NEXT_TELEMETRY_DISABLED="1")
    site = args.site_dist
    if site is None:
        build_env = dict(env, STRANDCASE_PACKAGE_SITE="1", NEXT_DIST_DIR=".next")
        for command in (["pnpm", "install", "--frozen-lockfile", "--ignore-scripts"],
                        ["pnpm", "run", "postinstall"], ["pnpm", "exec", "next", "build", "--webpack"]):
            subprocess.run(command, cwd=FOUNDRY, env=build_env, check=True)
        site = FOUNDRY / ".next"
    with tempfile.TemporaryDirectory(dir=work, prefix="workspace-") as temp:
        stage = Path(temp)
        runtime = stage / RUNTIME
        runtime.mkdir(parents=True)
        foundry = runtime / "foundry"
        subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false", "-ldflags=-s -w",
                        "-o", foundry, "./cmd/foundry"], cwd=FOUNDRY / "backend", env=env, check=True)
        subprocess.run([sys.executable, HERE / "foundry_licenses.py", "--binary", foundry,
                        "--output", stage / DOCS / "foundry"], cwd=ROOT, env=env, check=True)
        agent = runtime / "strandcase-title-agent"
        subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false", "-ldflags=-s -w",
                        "-o", agent, "./cmd/strandcase-agent"], cwd=FOUNDRY / "backend", env=env, check=True)
        subprocess.run([sys.executable, HERE / "foundry_licenses.py", "--binary", agent, "--module-dir",
                        FOUNDRY / "backend", "--entry", "./cmd/strandcase-agent",
                        "--output", stage / DOCS / "title-agent"], env=env, check=True)
        subprocess.run(["bash", HERE / "store_build.sh", work / "versitygw", stage], env=env, check=True)
        subprocess.run([sys.executable, HERE / "site_stage.py", "--dist-dir", site.resolve(strict=True),
                        "--package-root", stage, "--cache-dir", args.cache_dir.resolve()], env=env, check=True)
        subprocess.run([sys.executable, HERE / "build_linux_installer.py", "--base-deb", args.base_deb,
                        "--staged-root", stage, "--output", args.output], check=True)


if __name__ == "__main__":
    main()
