"""Locate the packaged executable and resources for the runner's native smoke tests."""

import hashlib
import json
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


def verify_workspace():
    runtime = Path("/usr/lib/strandcase/workspace")
    docs = Path("/usr/share/doc/strandcase")
    for executable, directory in (("foundry", "foundry"), ("versitygw", "versitygw/go"),
                                  ("strandcase-title-agent", "title-agent")):
        inventory = json.loads((docs / directory / "inventory.json").read_text())
        with (runtime / executable).open("rb") as stream:
            if hashlib.file_digest(stream, "sha256").hexdigest() != inventory["sha256"]:
                raise RuntimeError(f"Go inventory does not match installed {executable}")
    subprocess.run(["sha256sum", "--quiet", "-c", str(docs / "workspace-site/SHA256SUMS")],
                   cwd=runtime, check=True)
    subprocess.run(["/usr/bin/strandcase-title-agent", "--help"], check=True)


def install_macos_image(bundle):
    image = single(bundle / "dmg", "*.dmg")
    applications = Path.home() / "Applications"
    applications.mkdir(exist_ok=True)
    # Use a normal Launch Services application location and keep the installed path
    # distinct from both the build tree and any existing copy in this user account.
    install = Path(tempfile.mkdtemp(prefix="Strandcase install ", dir=applications))
    package = install / "Strandcase.app"
    with tempfile.TemporaryDirectory(prefix="strandcase-volume-") as mount:
        subprocess.run(["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", mount, image], check=True)
        try:
            volume = Path(mount)
            if (volume / "Applications").readlink() != Path("/Applications"):
                raise RuntimeError("The installer is missing its Applications shortcut")
            subprocess.run(["ditto", volume / package.name, package], check=True)
        finally:
            subprocess.run(["hdiutil", "detach", mount], check=True)
    subprocess.run([sys.executable, "scripts/packaging/prepare_macos_runtime.py",
                    "--verify", "--app", package], check=True)
    contents = package / "Contents"
    subprocess.run([contents / "Helpers/node", "scripts/ci/check_next_process_title.cjs",
                    contents / "Resources/workspace/site/server.js"], check=True)
    return package


def unpack(bundle):
    if sys.platform == "darwin":
        contents = install_macos_image(bundle) / "Contents"
        with (contents / "Info.plist").open("rb") as stream:
            name = plistlib.load(stream)["CFBundleExecutable"]
        return contents / "MacOS" / name, contents / "Resources" / "licenses"

    if sys.platform == "win32":
        root = Path(tempfile.mkdtemp(prefix="strandcase-package-", dir=os.getenv("RUNNER_TEMP")))
        installer = single(bundle / "nsis", "*-setup.exe")
        # NSIS requires an unquoted /D= path as its last argument, even with
        # spaces. This is a Windows process command line, run without a shell.
        subprocess.run(f'"{installer}" /S /D={root}', check=True, timeout=180)
        return root / "strandcase.exe", root / "licenses"
    if sys.platform == "linux":
        package = single(bundle / "deb", "*.deb")
        version = subprocess.check_output(["dpkg-deb", "-f", package, "Version"]).strip()
        installed = subprocess.check_output(["dpkg-query", "-W", "-f=${Version}", "strandcase"])
        if installed != version or subprocess.check_output(["dpkg", "--verify", "strandcase"]).strip():
            raise RuntimeError("Installed Linux package differs from the build")
        verify_workspace()
        return Path("/usr/bin/strandcase"), Path("/usr/lib/Strandcase/licenses")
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
    expected = Path("desktop/target/covered-sources")
    shipped = licenses / "covered-sources"
    if {p.name for p in expected.iterdir()} != {p.name for p in shipped.iterdir()}:
        raise RuntimeError("Packaged MPL source archive list differs from the build")
    for path in expected.iterdir():
        if (shipped / path.name).read_bytes() != path.read_bytes():
            raise RuntimeError(f"Packaged MPL source archive differs: {path.name}")
    with Path(github_env).open("a", encoding="utf-8") as stream:
        stream.write(f"STRANDCASE_BINARY={binary.as_posix()}\n")
    print(f"Using packaged executable {binary}")


if __name__ == "__main__":
    main(*sys.argv[1:])
