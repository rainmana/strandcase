#!/usr/bin/env python3
"""Build the Ubuntu installer from a Tauri package produced from the same checkout."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

from workspace_runtime import HERE, build_payload


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-deb", type=Path, required=True, help="Tauri amd64 Debian package from this build")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--work-dir", type=Path, required=True, help="Scratch space for the package and pinned gateway checkout")
    parser.add_argument("--cache-dir", type=Path, required=True, help="Cache for verified runtime and license inputs")
    parser.add_argument("--site-dist", type=Path, help="Reuse a cold local-mode production webpack build from "
                        "this checkout. Set STRANDCASE_PACKAGE_SITE=1 when running next build --webpack "
                        "so the license inventory includes every processed dependency.")
    parser.add_argument("--with-ontology-agent", action="store_true",
                        help="Include the pinned upstream Linux agent for a local offline installation")
    args = parser.parse_args()
    work = args.work_dir.resolve()
    work.mkdir(parents=True, exist_ok=True)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work, prefix="workspace-") as temp:
        stage = Path(temp)
        build_payload(stage, work, args.cache_dir.resolve(), args.site_dist, "linux-amd64")
        command = [sys.executable, HERE / "build_linux_installer.py", "--base-deb", args.base_deb,
                   "--staged-root", stage, "--output", args.output]
        if args.with_ontology_agent:
            command.append("--with-ontology-agent")
        subprocess.run(command, check=True)


if __name__ == "__main__":
    main()
