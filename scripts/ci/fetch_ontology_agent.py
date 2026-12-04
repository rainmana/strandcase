"""Fetch the pinned official Linux amd64 agent into a disposable CI workspace."""

import argparse
import os
from pathlib import Path
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "packaging"))
from install_ontology_agent import install


def fetch(output):
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        installed = install(Path(temp) / "agent")
        os.link(installed / "ontology-agent", output)  # Preserve the original no-overwrite contract.


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New executable in an existing directory")
    fetch(parser.parse_args().output)
