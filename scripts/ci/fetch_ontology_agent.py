"""Fetch the pinned Linux amd64 ontology agent for the disposable CI workspace."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import tarfile
import tempfile
from urllib.request import Request, urlopen


# HelixDB/helix-foundry@2ab3485 pins the 0.1.5 index. These digests identify
# the executable's compressed layer and its regular file in the amd64 manifest.
REPOSITORY = "helixdb/ontology-agent"
LAYER = "b3641926e128749432d114b80c30ec3a65584d2be69a3db35f2ddaa8a7247d0a"
BINARY = "edcf0024b927064fe126db2ad744449c1e4cba08b2d3b6d0a71f71f32b4af3b7"
BINARY_PATH = "usr/local/bin/ontology-agent"


def fetch(output):
    with urlopen(f"https://ghcr.io/token?service=ghcr.io&scope=repository:{REPOSITORY}:pull",
                 timeout=30) as response:
        token = json.load(response)["token"]
    request = Request(f"https://ghcr.io/v2/{REPOSITORY}/blobs/sha256:{LAYER}")
    # The registry can redirect to blob storage. Its token is for GHCR alone.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    with tempfile.TemporaryFile() as archive, urlopen(request, timeout=90) as response:
        shutil.copyfileobj(response, archive)
        archive.seek(0)
        if hashlib.file_digest(archive, "sha256").hexdigest() != LAYER:
            raise ValueError("Ontology agent layer digest differs from the upstream pin")
        archive.seek(0)
        with tarfile.open(fileobj=archive, mode="r:gz") as files:
            member = files.getmember(BINARY_PATH)
            if not member.isfile():
                raise ValueError("Ontology agent layer lacks its executable")
            with tempfile.TemporaryDirectory(dir=output.parent) as temp:
                staged = Path(temp) / "ontology-agent"
                with staged.open("xb") as target, files.extractfile(member) as source:
                    shutil.copyfileobj(source, target)
                with staged.open("rb") as target:
                    if hashlib.file_digest(target, "sha256").hexdigest() != BINARY:
                        raise ValueError("Ontology agent executable digest differs from the upstream pin")
                staged.chmod(0o700)
                os.link(staged, output)  # Publish only a verified file, never overwrite an existing one.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New file in an existing directory")
    fetch(parser.parse_args().output)
