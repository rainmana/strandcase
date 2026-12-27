#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check the staged metadata port through the native Linux workspace and owner MCP."""

import argparse
import os
from pathlib import Path
import signal
import stat
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci.review_evidence import Store
from scripts.ci.smoke_foundry_workspace import require, running, tool

PORT = 18983
EXECUTE = "helix_foundry_execute_operation"


def prepare(client, request):
    receipt = tool(client, "helix_foundry_prepare_operation", request)
    return {**request, **{key: receipt[key] for key in ("confirmation_id", "confirmation_token")}}


def refuse(client, request, reason):
    reply = client.call("tools/call", {"name": EXECUTE, "arguments": request})
    require(reply.get("isError") and any(reason in part.get("text", "") for part in reply["content"]),
            f"Expected MCP refusal containing {reason!r}")


def smoke(binary, backend, mysql_dir=None):
    with tempfile.TemporaryDirectory(prefix="strandcase-turso-") as temp:
        folder = Path(temp) / "workspace"
        env = {k: os.environ[k] for k in ("PATH", "LD_LIBRARY_PATH") if k in os.environ}
        env["HOME"] = temp
        command = [str(binary), "workspace", "--data-dir", str(folder), "--mcp-port", str(PORT)]
        mysql = None
        if mysql_dir:
            mysql = mysql_dir / "bin/mysql"
            command.extend(["--mysql", str(mysql), "--mysqld", str(mysql_dir / "sbin/mysqld"),
                            "--mysql-basedir", str(mysql_dir), "--mysql-messages", str(mysql_dir / "share/mysql")])
        tagged = [*command, "--foundry", str(backend)]
        count = "SELECT COUNT(*), COUNT(consumed_at) FROM foundry_local_mcp_confirmations"
        with running(command, env, folder, signal.SIGTERM, PORT, with_site=False) as (client, _, pids):
            ws = tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
            payload = {"name": "Registry", "database": {"name": "Lab DB", "slug": "lab-db", "project_name": "Labs"}}
            request = {"operation": "create_ontology", "target": "workspace:" + ws, "payload": payload}
            previous = prepare(client, request)
            require(Store(mysql, folder, pids, env).sql(count) == "1\t0", "Expected one pending MySQL confirmation")
        require(not list(folder.glob("metadata-*.db")), "Standard service unexpectedly initialized Turso")
        with running(tagged, env, folder, signal.SIGTERM, PORT, with_site=False) as (client, _, pids):
            refuse(client, previous, "prepare it again")
            args = prepare(client, request)
            refuse(client, {**args, "payload": {**payload, "name": "Changed"}}, "prepare it again")
            require(Store(mysql, folder, pids, env).sql(count) == "1\t0", "MCP wrote a MySQL confirmation")
        db, = folder.glob("metadata-*.db")
        require(db.stat().st_size > 0 and stat.S_IMODE(db.stat().st_mode) == 0o600,
                "Expected a private, persistent metadata file")
        with running(tagged, env, folder, signal.SIGTERM, PORT, with_site=False) as (client, _, pids):
            ontology = tool(client, EXECUTE, args)["result"]["id"]
            require(Store(mysql, folder, pids, env).sql(count) == "1\t0", "MCP touched the old confirmation table")
        scope = {"workspace_id": ws, "ontology_id": ontology}
        with running(tagged, env, folder, signal.SIGTERM, PORT, with_site=False) as (client, _, _):
            refuse(client, args, "already consumed")
            require(tool(client, "helix_foundry_get_ontology", scope)["ontology"]["name"] == "Registry",
                    "Owner mutation was not preserved across restart")
        # The packaged service can still open this workspace and has no
        # access to confirmations issued by the tagged backend.
        with running(command, env, folder, signal.SIGTERM, PORT, with_site=False) as (client, _, _):
            refuse(client, args, "prepare it again")
            require(tool(client, "helix_foundry_get_ontology", scope)["ontology"]["id"] == ontology,
                    "Standard service lost access to the workspace")
        print("Verified Turso-only confirmation storage, changed payload refusal, restart, replay and rollback.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("backend", type=Path, help="Foundry built with -tags strandcase_turso")
    parser.add_argument("--mysql-dir", type=Path, help="Optional unpacked MySQL prefix")
    args = parser.parse_args()
    smoke(args.binary.resolve(strict=True), args.backend.resolve(strict=True), args.mysql_dir)
