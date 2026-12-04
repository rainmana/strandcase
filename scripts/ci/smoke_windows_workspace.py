#!/usr/bin/env python3
"""Check public Foundry and graph APIs for one launch of the installed Windows shortcut."""

import argparse
import hashlib
import http.client
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from native.smoke import request
from scripts.check_foundry_mcp import FoundryClient, ProbeError, check
from scripts.ci.smoke_foundry_workspace import (
    create_model_free_evidence, require, verify_model_free_evidence, verify_site,
)


def exercise(phase, workspace, record):
    token = (workspace / "secrets/site-token").read_text(encoding="utf-8").strip()
    require(bool(token), "Owner bearer is empty")
    client = FoundryClient("http://127.0.0.1:8081/mcp", token)
    check(client)
    status, _ = request(8081, "/mcp", headers={"Accept": "text/event-stream", "Authorization": "Bearer invalid"})
    require(status == 401, "MCP accepted an invalid owner bearer")
    verify_site()
    digest = hashlib.sha256(token.encode()).hexdigest()
    if phase == "create":
        ids = create_model_free_evidence(client, 8081, token)
        with record.open("x", encoding="utf-8") as file:
            json.dump({"owner_digest": digest, "ids": ids}, file)
    else:
        previous = json.loads(record.read_text(encoding="utf-8"))
        require(previous["owner_digest"] == digest, "Owner bearer changed across restart")
        verify_model_free_evidence(client, 8081, token, previous["ids"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("create", "verify"))
    parser.add_argument("workspace", type=Path)
    parser.add_argument("record", type=Path, help="Temporary file containing fixture IDs and owner digest")
    args = parser.parse_args()
    try:
        exercise(args.phase, args.workspace, args.record)
    except (RuntimeError, ProbeError) as error:
        sys.exit(str(error))
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError, IndexError) as error:
        # Transport and exception details can include owner headers or a signed upload URL.
        sys.exit(f"Windows workspace check failed ({type(error).__name__})")
