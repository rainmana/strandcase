#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Ask HelixDB's Linux 0.1.5 agent to read the native writer's graph after restart."""

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from smoke import running, unused_ports

HERE = Path(__file__).resolve().parent
# Executable digests from the amd64 installer and the ARM64 guest builder.
AGENTS = {
    "edcf0024b927064fe126db2ad744449c1e4cba08b2d3b6d0a71f71f32b4af3b7",
    "835a6febeea8d3e1e650634ae76ef20e1a82cdccb40202432143126aaec7224a",
}
ONTOLOGY = """version = "demo"
[types.Lab]
description = "A lab."
props = { city = "string" }
[types.School]
description = "A school."
[links.supports]
from = "Lab"
to = "School"
description = "A lab supports a school."
"""
MAPPINGS = """version = "demo"
ontology = "demo"
[mappings.labs]
source = "lab_table"
row_key = ["id"]
[mappings.labs.bind.lab]
type = "Lab"
name = "name"
props = { city = "city" }
missing = "create"
"""


def verify(client, port, graph):
    lab = {"type": "Lab", "name": "Fir Lab"}
    fact = {"link": "supports", "subject": lab, "object": {"type": "School", "name": "Oak School"}}
    request = {
        "request_id": "read-1", "database": "synthetic", "load": "trial",
        "ontology_toml": ONTOLOGY, "mappings_toml": MAPPINGS,
        "ontology_version": "demo", "asked_at": "2026-12-15",
        "helix": {"url": f"http://127.0.0.1:{graph}", "token": "synthetic",
                  "timeout_secs": 5, "max_request_bytes": 15728640},
        "reads": [{"entity": lab}, {"evidence": {"entity": lab, "prop": "city"}},
                  {"evidence": {"fact": fact}}],
    }
    reply = subprocess.check_output([client, str(port)], input=json.dumps(request).encode(), timeout=40)
    entity, row, quote = [read["ok"] for read in json.loads(reply)["results"]]
    if entity["entity"] != {"type": "Lab", "id": "fir lab"}:
        raise RuntimeError(f"Unexpected lab {entity}")
    if row["items"] != [{"kind": "row", "confidence": 1.0, "mapping": "labs",
                         "source": "lab_table", "row_key": "a"}]:
        raise RuntimeError(f"Unexpected city evidence {row}")
    if quote["items"] != [{"kind": "quote", "confidence": 0.98, "doc_id": "fixture.md",
                           "section": 0, "start": 10, "end": 38,
                           "quote": "Fir Lab supports Oak School."}]:
        raise RuntimeError(f"Unexpected relationship evidence {quote}")


def smoke(binary, agent):
    with agent.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() not in AGENTS:
            raise ValueError("Expected the pinned 0.1.5 Linux ontology-agent")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        client = root / "read-evidence"
        subprocess.run(["go", "build", "-mod=readonly", "-buildvcs=false", "-o", client,
                        HERE / "read_evidence.go"], cwd=HERE.parent / "upstream/foundry/backend",
                       check=True, timeout=300)
        db = root / "db"
        subprocess.run([binary, "evidence", "put", "--data-dir", db], check=True, timeout=120,
                       input=(HERE / "fixtures/evidence.json").read_bytes())
        with running(binary, db) as graph:
            port, _ = unused_ports()
            args = [agent, "serve", "--files-root", root, "--responses", root / "cache.redb",
                    "--addr", f"127.0.0.1:{port}", "--drain-secs", "2"]
            env = {"HOME": tmp, "TMPDIR": tmp, "PATH": "/usr/bin:/bin"}
            if "LD_LIBRARY_PATH" in os.environ:
                env["LD_LIBRARY_PATH"] = os.environ["LD_LIBRARY_PATH"]
            with subprocess.Popen(args, cwd=root, env=env, stdin=subprocess.DEVNULL) as process:
                try:
                    verify(client, port, graph)
                finally:
                    process.terminate()
                    try:
                        process.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        raise
    print("The upstream Read RPC recovered the CSV row and exact UTF-8 quote after restart.")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        raise SystemExit("Usage: python3 native/smoke_evidence_agent.py STRANDCASE ONTOLOGY_AGENT")
    smoke(*(Path(arg).resolve(strict=True) for arg in sys.argv[1:]))
