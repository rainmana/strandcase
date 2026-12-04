"""Build native Foundry workspace components and collect their matching redistribution materials."""
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
FOUNDRY = ROOT / "upstream/foundry"
# The intermediate tree is also the install layout for the Debian package.
RUNTIME = Path("usr/lib/strandcase/workspace")
DOCS = Path("usr/share/doc/strandcase")


def build_payload(stage, work, cache, site, target):
    goos, goarch = target.split("-")
    env = dict(os.environ, CGO_ENABLED="0", GOOS=goos, GOARCH=goarch, GOTOOLCHAIN="local",
               NEXT_PUBLIC_FOUNDRY_MODE="local", NEXT_PUBLIC_APP_ENV="prod", NEXT_TELEMETRY_DISABLED="1")
    if site is None:
        build_env = dict(env, STRANDCASE_PACKAGE_SITE="1", NEXT_DIST_DIR=".next")
        pnpm = shutil.which("pnpm") or "pnpm"
        for command in ([pnpm, "install", "--frozen-lockfile", "--ignore-scripts"],
                        [pnpm, "run", "postinstall"], [pnpm, "exec", "next", "build", "--webpack"]):
            subprocess.run(command, cwd=FOUNDRY, env=build_env, check=True)
        site = FOUNDRY / ".next"
    runtime = stage / RUNTIME
    runtime.mkdir(parents=True)
    for name, entry, report in (("foundry", "./cmd/foundry", "foundry"),
                                ("strandcase-title-agent", "./cmd/strandcase-agent", "title-agent")):
        binary = runtime / (name + ".exe" if goos == "windows" else name)
        subprocess.run(["go", "build", "-mod=readonly", "-trimpath", "-buildvcs=false", "-ldflags=-s -w",
                        "-o", binary, entry], cwd=FOUNDRY / "backend", env=env, check=True)
        if sys.platform == "darwin" and goos == "darwin":
            # Record the exact signed executable distributed inside the .app.
            subprocess.run(["/usr/bin/codesign", "--force", "--sign", "-", "--timestamp=none",
                            "--identifier", f"io.github.rainmana.strandcase.{name}", binary], check=True)
        subprocess.run([sys.executable, HERE / "foundry_licenses.py", "--binary", binary,
                        "--entry", entry, "--output", stage / DOCS / report], cwd=ROOT, env=env, check=True)
    subprocess.run([sys.executable, HERE / "store_build.py", work / "versitygw", stage, target], env=env, check=True)
    subprocess.run([sys.executable, HERE / "site_stage.py", "--dist-dir", site.resolve(strict=True),
                    "--package-root", stage, "--cache-dir", cache, "--target", target], env=env, check=True)
