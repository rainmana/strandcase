"""Locate the packaged executable and resources for the runner's native smoke tests."""

import os
import plistlib
import subprocess
import sys
import tempfile
from pathlib import Path


def single(directory, pattern):
    matches = list(directory.glob(pattern))
    if len(matches) != 1:
        raise RuntimeError(f"Expected one {pattern} in {directory}, found {matches}")
    return matches[0]


def unpack(bundle):
    if sys.platform == "darwin":
        package = single(bundle / "macos", "*.app")
        contents = package / "Contents"
        with (contents / "Info.plist").open("rb") as stream:
            name = plistlib.load(stream)["CFBundleExecutable"]
        return contents / "MacOS" / name, contents / "Resources" / "licenses"

    # Subsequent workflow steps need the extracted files until the runner exits.
    root = Path(tempfile.mkdtemp(prefix="strandcase-package-", dir=os.getenv("RUNNER_TEMP")))
    if sys.platform == "win32":
        installer = single(bundle / "nsis", "*-setup.exe")
        # NSIS requires an unquoted /D= path as its last argument, even with
        # spaces. This is a Windows process command line, run without a shell.
        subprocess.run(f'"{installer}" /S /D={root}', check=True, timeout=180)
        return root / "strandcase.exe", root / "licenses"
    if sys.platform == "linux":
        package = single(bundle / "deb", "*.deb")
        subprocess.run(["dpkg-deb", "--extract", package, root], check=True)
        return root / "usr/bin/strandcase", root / "usr/lib/Strandcase/licenses"
    raise RuntimeError(f"Unsupported packaging platform {sys.platform}")


def main(bundle, github_env):
    binary, licenses = unpack(Path(bundle).resolve(strict=True))
    binary = binary.resolve(strict=True)
    for source, filename in [
        ("license-inventory.json", "dependency-inventory.json"),
        ("THIRD-PARTY-NOTICES.txt", "THIRD-PARTY-NOTICES.txt"),
        ("NOTICE", "NOTICE"),
        ("LICENSE", "LICENSE"),
    ]:
        if (licenses / filename).read_bytes() != Path(source).read_bytes():
            raise RuntimeError(f"Packaged {filename} differs from {source}")
    with Path(github_env).open("a", encoding="utf-8") as stream:
        stream.write(f"STRANDCASE_BINARY={binary.as_posix()}\n")
    print(f"Using packaged executable {binary}")


if __name__ == "__main__":
    main(*sys.argv[1:])
