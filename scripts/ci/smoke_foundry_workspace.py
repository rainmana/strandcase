#!/usr/bin/env python3
"""Exercise a disposable Linux `strandcase workspace` with native Foundry, MySQL and SeaweedFS."""

import argparse
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from native.smoke import cypher, request
from scripts.check_foundry_mcp import FoundryClient, ProbeError, check

PORTS = (16969, 16970, 18083, 15061, 18333, 19333, 18888, 18080,
         28333, 29333, 28888, 28080, 8097, 8098, 8099, 8100, 8101, 8102, 8103, 50068)
CONTENT = b"Strandcase workspace acceptance\nSource: local test fixture.\n"


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def require_ports_free(ports):
    for port in ports:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as error:
                raise RuntimeError(f"Workspace port {port} is already in use") from error


@contextlib.contextmanager
def running(command, env, directory, stop_signal, mcp_port, *, with_site):
    ports = (*PORTS, mcp_port, 3000) if with_site else (*PORTS, mcp_port)
    require_ports_free(ports)
    # Signal the supervisor itself. Signalling the group here could disguise orphaned children.
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.DEVNULL, start_new_session=True) as proc:
        try:
            token_file = directory / "secrets/site-token"
            deadline = time.monotonic() + 180
            while time.monotonic() < deadline:
                require(proc.poll() is None, f"Workspace exited during startup (status {proc.returncode})")
                try:
                    if token_file.exists() and request(18083, "/readyz")[0] == 200:
                        break
                except (OSError, http.client.HTTPException):
                    pass
                time.sleep(0.2)
            else:
                raise RuntimeError("Workspace readiness timed out")
            require(stat.S_IMODE(directory.stat().st_mode) == 0o700, "Workspace must be owner-only")
            require(stat.S_IMODE(token_file.stat().st_mode) == 0o600, "Owner bearer must be private")
            token = token_file.read_text().strip()
            require(bool(token), "Owner bearer is empty")
            client = FoundryClient(f"http://127.0.0.1:{mcp_port}/mcp", token)
            check(client)
            status, _ = request(mcp_port, "/mcp", headers={
                "Accept": "text/event-stream", "Authorization": "Bearer invalid",
            })
            require(status == 401, "Owner endpoint accepted an invalid bearer")
            if with_site:
                verify_site()
            yield client, token
            require(proc.poll() is None, "Workspace exited before the shutdown signal")
        finally:
            try:
                if proc.poll() is None:
                    proc.send_signal(stop_signal)
                    require(proc.wait(timeout=90) == 0, "Supervisor returned a shutdown error")
                require_ports_free(ports)
                try:
                    os.killpg(proc.pid, 0)
                except ProcessLookupError:
                    pass
                else:
                    raise RuntimeError("A child survived supervisor shutdown")
            finally:
                # On a broken build, remove any survivors from this disposable test's process group.
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGKILL)


def verify_site():
    # This is the production Next server started by the workspace supervisor.
    headers = {"Host": "localhost:3000"}
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            status, body = request(3000, "/papi/v1/whoami", headers=headers)
            if status == 200 and json.loads(body)["user"]["displayName"] == "Owner":
                break
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    else:
        raise RuntimeError("Standalone site could not read the owner from the local backend")
    status, html = request(3000, "/ontology/sample", headers=headers)
    script = re.search(rb'src="(/_next/static/[^"]+\.js)"', html)
    require(status == 200 and script is not None, "Sample page did not return built site HTML")
    status, content = request(3000, script[1].decode(), headers=headers)
    require(status == 200 and bool(content), "Sample page failed to serve its production script")


def reject_second_writer(command, env):
    with subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                          stderr=subprocess.PIPE, start_new_session=True) as other:
        try:
            _, stderr = other.communicate(timeout=15)
            require(other.returncode != 0 and b"cannot lock workspace" in stderr.lower(),
                    "Concurrent launch did not fail on the workspace lock")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(other.pid, signal.SIGKILL)


def tool(client, name, arguments):
    reply = client.call("tools/call", {"name": name, "arguments": arguments})
    require(not reply.get("isError"), f"MCP tool {name} failed")
    return reply["structuredContent"]


def action(client, operation, target, payload):
    arguments = {"operation": operation, "target": target, "payload": payload}
    confirmation = tool(client, "helix_foundry_prepare_operation", arguments)
    receipt = {key: confirmation[key] for key in ("confirmation_id", "confirmation_token")}
    return tool(client, "helix_foundry_execute_operation", {**arguments, **receipt})["result"]


def upload_document(client, target, set_id):
    result = action(client, "upload_document", target, {
        "name": "source.txt", "set_id": set_id, "size_bytes": len(CONTENT),
        "sha256": hashlib.sha256(CONTENT).hexdigest(),
    })
    upload = result["upload"]
    url = urlsplit(upload["url"])
    require(url.scheme == "http" and url.netloc == "127.0.0.1:18333" and upload["method"] == "PUT",
            "Foundry did not return a signed upload to the workspace object store")
    conn = http.client.HTTPConnection("127.0.0.1", 18333, timeout=15)
    try:
        conn.request("PUT", f"{url.path}?{url.query}", CONTENT, upload["headers"])
        require(200 <= conn.getresponse().status < 300, "Signed document upload failed")
    finally:
        conn.close()
    return result["document"]["id"], url.path


def verify_object(directory, path):
    # Foundry requires a configured AI provider to complete an upload. Read the pending
    # object's original bytes from the local S3 service. Supply credentials over stdin.
    secret = (directory / "secrets/s3-secret").read_text().strip()
    result = subprocess.run(
        ["curl", "--disable", "--config", "-", "--noproxy", "*", "--silent", "--fail",
         "--max-time", "15", "--aws-sigv4", "aws:amz:us-east-1:s3", "http://127.0.0.1:18333" + path],
        input=("user = " + json.dumps("foundry:" + secret) + "\n").encode(),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    require(result.returncode == 0 and result.stdout == CONTENT, "Persisted S3 document bytes differ")


def smoke(args):
    binary = str(args.binary.resolve(strict=True))
    with tempfile.TemporaryDirectory(prefix="strandcase-ci-") as temp:
        directory = Path(temp) / "workspace"
        command = [binary, "workspace", "--data-dir", str(directory)]
        if args.mcp_port != 8081:
            command.extend(("--mcp-port", str(args.mcp_port)))
        for option in ("foundry", "mysqld", "mysql", "weed", "mysql_basedir", "mysql_messages", "site", "node"):
            value = getattr(args, option)
            if value:
                command.extend(("--" + option.replace("_", "-"), str(value.resolve(strict=True))))
        # Do not pass cloud/model keys or configuration from the machine running the test.
        env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH") if key in os.environ}
        env["HOME"] = temp
        with running(command, env, directory, signal.SIGINT, args.mcp_port, with_site=bool(args.site)) as (client, original_token):
            reject_second_writer(command, env)
            ws = tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
            ontology = action(client, "create_ontology", "workspace:" + ws, {
                "name": "Evidence", "database": {"name": "Evidence DB", "slug": "evidence-db",
                                                 "project_name": "Investigation"},
            })["id"]
            target = f"ontology:{ws}/{ontology}"
            set_id = action(client, "create_document_set", target, {"name": "Collected sources"})["id"]
            doc_id, path = upload_document(client, target, set_id)
            verify_object(directory, path)
            cypher(16969, "CREATE (:Case {name:'Archive'})-[:CONTAINS]->(:Note {name:'Source'})", durable=True)

        with running(command, env, directory, signal.SIGTERM, args.mcp_port, with_site=bool(args.site)) as (client, token):
            require(original_token == token, "Owner token changed across restart")
            scope = {"workspace_id": ws, "ontology_id": ontology}
            saved = tool(client, "helix_foundry_get_ontology", scope)
            require(saved["ontology"]["id"] == ontology and saved["ontology"]["name"] == "Evidence",
                    "Created ontology did not survive restart")
            require(any(s["id"] == set_id and s["name"] == "Collected sources"
                        for s in saved["other_document_sets"]), "Document set did not survive restart")
            documents = tool(client, "helix_foundry_list_documents", {**scope, "set_id": set_id})["documents"]
            require(any(d["id"] == doc_id and d["set_id"] == set_id and d["name"] == "source.txt"
                        and d["sha256"] == hashlib.sha256(CONTENT).hexdigest()
                        for d in documents), "Document metadata did not survive restart")
            verify_object(directory, path)
            graph = cypher(16969, "MATCH (c:Case)-[:CONTAINS]->(n:Note) RETURN c.name AS c, n.name AS n")
            require(graph == {"columns": ["c", "n"], "rows": [["Archive", "Source"]]},
                    "Durable graph edge did not survive restart")
    print("Workspace preserved its owner, MCP ontology, document set, original bytes and graph edge. "
          "Concurrent access was rejected and both shutdowns released the listeners.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Strandcase executable built with the database feature")
    parser.add_argument("--mcp-port", type=int, default=8081, help="Loopback Foundry REST/MCP port (default 8081)")
    for name in ("foundry", "mysqld", "mysql", "weed", "mysql-basedir", "mysql-messages", "site", "node"):
        parser.add_argument("--" + name, type=Path, help="Pass this path to strandcase workspace")
    try:
        smoke(parser.parse_args())
    except (RuntimeError, ProbeError) as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError,
            IndexError, TypeError) as error:
        # Transport and subprocess messages can include private headers or presigned query strings.
        sys.exit(f"Workspace smoke failed ({type(error).__name__})")


if __name__ == "__main__":
    main()
