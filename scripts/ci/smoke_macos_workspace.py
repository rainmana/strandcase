#!/usr/bin/env python3
"""Exercise a packaged, model-free Foundry workspace using public owner APIs."""

import argparse
import faulthandler
import hashlib
import http.client
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from native.smoke import cypher, request
from scripts.check_foundry_mcp import ProbeError
from scripts.ci import review_evidence
from scripts.ci.smoke_foundry_workspace import (
    CONTENT, action, phase, reject_second_writer, require, running, tool, upload_document,
)


def check_document(client, scope, selector, port, token):
    phase("Completing the signed upload and checking access to its original bytes")
    complete = tool(client, "helix_foundry_complete_document_upload", selector)
    doc = complete["document"]
    require(doc["id"] == selector["document_id"] and doc["status"] == "uploaded",
            "Foundry did not confirm the uploaded document")
    require(not complete.get("reads"), "Completing an unrouted document unexpectedly scheduled model work")
    documents = tool(client, "helix_foundry_list_documents", {**scope, "set_id": doc["set_id"]})["documents"]
    require(len(documents) == 1 and documents[0]["id"] == doc["id"]
            and documents[0]["status"] == "uploaded" and documents[0]["size_bytes"] == len(CONTENT)
            and documents[0]["sha256"] == hashlib.sha256(CONTENT).hexdigest(),
            "The original document identity, status or checksum changed")
    path = f"/v1/workspaces/{scope['workspace_id']}/foundry/documents/{doc['id']}:content"
    for bearer in ("", "invalid"):
        headers = {"Authorization": "Bearer " + bearer} if bearer else {}
        require(request(port, path, headers=headers)[0] == 401, "Document content was accessible without the owner")
    status, body = request(port, path, headers={"Authorization": "Bearer " + token})
    require(status == 200 and json.loads(body)["text"].encode("utf-8") == CONTENT,
            "The original document bytes were not returned by the authenticated Foundry API")
    site = review_evidence.Site()
    require(site.call(path)["text"].encode("utf-8") == CONTENT,
            "The packaged site's owner session could not reopen the original bytes")
    status, _ = request(3000, "/papi" + path, headers={"Host": "offsite.example"})
    require(status in (400, 403, 421), "The local site accepted an untrusted Host")


def smoke(binary, extra_args=()):
    with tempfile.TemporaryDirectory(prefix="strandcase-mac-workspace-") as temp:
        data = Path(temp) / "workspace"
        port = 18985
        command = [str(binary), "workspace", "--data-dir", str(data), "--mcp-port", str(port), "--site", *extra_args]
        if sys.platform == "darwin":
            # Apply Seatbelt to Strandcase and every spawned service; the test's process
            # inspector runs outside it and requests only PID, parent and start time.
            profile = ('(version 1)(allow default)(deny network-outbound (remote ip "*:*"))'
                       '(allow network-outbound (remote ip "localhost:*"))')
            command = ["/usr/bin/sandbox-exec", "-p", profile, *command]
        env = {name: os.environ[name] for name in ("PATH", "LD_LIBRARY_PATH") if name in os.environ}
        env["HOME"] = temp
        with running(command, env, data, signal.SIGINT, port, with_site=True) as (client, owner, _):
            phase("Checking the single-writer lock and creating the ontology and document set")
            reject_second_writer(command, env)
            ws = tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
            ontology = action(client, "create_ontology", "workspace:" + ws, {
                "name": "Mac field notes", "database": {"name": "Archive", "slug": "archive", "project_name": "Exhibits"},
            })["id"]
            scope = {"workspace_id": ws, "ontology_id": ontology}
            target = f"ontology:{ws}/{ontology}"
            doc_set = action(client, "create_document_set", target, {"name": "Unrouted field notes"})["id"]
            phase("Requesting and using a signed document upload")
            doc, _ = upload_document(client, target, doc_set)
            selector = {**scope, "document_id": doc}
            check_document(client, scope, selector, port, owner)
            cypher(16969, "CREATE (:Exhibit {name:'Archive'})-[:CONTAINS]->(:Note {name:'Record'})", durable=True)

        phase("Reopening the saved workspace and checking durable state")
        second_stop = signal.SIGKILL if sys.platform == "darwin" else signal.SIGTERM
        with running(command, env, data, second_stop, port, with_site=True) as (client, token, _):
            require(token == owner, "Owner bearer changed across restart")
            saved = tool(client, "helix_foundry_get_ontology", scope)
            require(saved["ontology"]["id"] == ontology and any(s["id"] == doc_set for s in saved["other_document_sets"]),
                    "The saved ontology or document set did not survive restart")
            # Check the saved state before the idempotent completion call.
            docs = tool(client, "helix_foundry_list_documents", {**scope, "set_id": doc_set})["documents"]
            require(any(d["id"] == doc and d["status"] == "uploaded" for d in docs),
                    "The completion state did not survive restart")
            check_document(client, scope, selector, port, token)
            graph = cypher(16969, "MATCH (e:Exhibit)-[:CONTAINS]->(n:Note) RETURN e.name AS exhibit, n.name AS note")
            require(graph == {"columns": ["exhibit", "note"], "rows": [["Archive", "Record"]]},
                    "The graph relationship did not survive restart")
        if sys.platform == "darwin":
            phase("Reopening the workspace after the supervisor crash")
            with running(command, env, data, signal.SIGTERM, port, with_site=True) as (client, token, _):
                require(token == owner, "Owner bearer changed after supervisor crash")
                check_document(client, scope, selector, port, token)
            print("macOS guardian released supervised services after SIGKILL; the workspace reopened cleanly.")
    print("Verified authenticated MCP, signed and completed upload, original UTF-8 bytes in the "
          "site and backend after restart, a persisted graph relationship and clean shutdown.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Strandcase executable inside the installed .app")
    args = parser.parse_args()
    # Stack traces contain source locations only and identify the wait if CI stalls.
    faulthandler.dump_traceback_later(75, repeat=True)
    try:
        smoke(args.binary.resolve(strict=True))
    except (RuntimeError, ProbeError) as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        # Transport exceptions can contain a signed URL or owner headers.
        sys.exit(f"macOS workspace smoke failed ({type(error).__name__})")
    finally:
        faulthandler.cancel_dump_traceback_later()
