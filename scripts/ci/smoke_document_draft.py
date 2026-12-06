#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Generate a cited portable draft, revise it offline through owner MCP, and reopen its saved versions."""

import argparse
import base64
from contextlib import contextmanager
from dataclasses import dataclass, replace
import hashlib
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.check_foundry_mcp import ProbeError
from scripts.ci import ontology_ingestion as owner
from scripts.ci import smoke_foundry_workspace as workspace
from scripts.ci.ontology_model_fixture import OntologyModelFixture, QUOTE
from scripts.ci.smoke_ontology_agent import saved_version, submit_revision

GOAL = "Describe the organizations, their relationship, and the signing of the order form in the selected documents."
PDF_FIXTURE = (Path(__file__).resolve().parents[2] / "upstream/foundry/backend/sample/acme"
               / "Brightmoor Facilities order form.pdf")
PDF_QUOTE = "Signed 24 November 2025"
UNSELECTED = "Unselected exhibit: the redwood archive is closed."


@dataclass(frozen=True)
class SavedDraft:
    workspace_id: str
    ontology_id: str
    document_set_id: str
    note_id: str
    pdf_id: str
    pdf_text: str
    generation_id: str
    version_id: str
    parent_version_id: str = ""


class DraftModel(OntologyModelFixture):
    def __init__(self):
        super().__init__(port=11434)
        self.note_id = None
        self.pdf_id = None
        self.pdf_text = None

    def chat_reply(self, body):
        messages = {m["role"]: m["content"] for m in body["messages"]}
        if UNSELECTED in json.dumps(body):
            raise ValueError("The model received document content outside the selected set")
        if body.get("stream") is not False or body.get("tools"):
            raise ValueError("Expected a plain local completion")
        if body.get("format") != "json":
            if "title" in messages["system"].lower():
                return "title", "Observatory sponsorship"
            raise ValueError("Unexpected model operation")
        prompt = json.loads(messages["user"])
        documents = {doc["doc_id"]: doc["text"] for doc in prompt["documents"]}
        if documents == {"probe-note": "Harbor Lab monitors Beacon Station."}:
            return "draft-probe", {
                "types": [{"name": "Lab", "description": "A research lab.", "doc_id": "probe-note",
                           "quote": documents["probe-note"]}],
                "links": [],
            }
        expected = {self.note_id: workspace.CONTENT.decode("utf-8"), self.pdf_id: self.pdf_text}
        if len(prompt["documents"]) != len(expected) or documents != expected:
            raise ValueError("The draft request must contain the selected note and the PDF's exact extracted text")
        source = {"doc_id": self.note_id, "quote": QUOTE}
        return "document-draft", {
            "types": [{"name": "Lab", "description": "A research lab.", **source},
                      {"name": "Observatory", "description": "An observing institution.", **source},
                      {"name": "Signature", "description": "A dated signature on an order form.",
                       "doc_id": self.pdf_id, "quote": PDF_QUOTE}],
            "links": [{"name": "sponsors", "from": "Lab", "to": "Observatory",
                       "description": "A lab sponsors an observatory.", **source}],
        }


@contextmanager
def installed_workspace(command, env, directory, port):
    if os.name != "nt":
        with workspace.running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, _):
            yield client, token
        return
    ports = (port, 50051, 13306, 16969, 16970, 18083, 15061, 18333)
    workspace.require_ports_free(ports)
    with tempfile.TemporaryFile() as stderr:
        proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=stderr)
        try:
            yield workspace.wait_for_owner(proc, stderr, directory, port)
            workspace.require(proc.poll() is None, "The installed workspace exited during the draft check")
        finally:
            # Popen retains this supervisor's process HANDLE. Closing only its process
            # exercises the Windows Job Object without signaling unrelated console users.
            proc.kill()
            proc.wait(timeout=30)
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if not any(listener_alive(p) for p in ports):
                    break
                time.sleep(0.2)
            else:
                raise RuntimeError("A workspace listener survived termination of the installed Windows process")


def listener_alive(port):
    with socket.socket() as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def report_generation_failure(directory, model):
    # Worker logs and model requests can contain owner data. Emit only fixed
    # labels and database error numbers, never a line, URL, path or prompt.
    labels = (
        "claim ontology generation failed", "ontology generation attempt failed",
        "finish ontology generation failed", "ontology generation lease lost",
        "could not read the documents", "could not read the synced data",
        "the ontology agent is unavailable", "generation staging is unavailable",
        "generation staging directory unavailable", "staged document is unavailable",
        "staged document changed", "staged document set fingerprint changed",
        "data too long for column 'lease_owner'", "operation not permitted",
        "permission denied", "no such file or directory", "connection refused",
    )
    found = set()
    path = directory / "logs" / "foundry.log"
    if path.is_file():
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                line = line.lower()
                matches = [label for label in labels if label in line]
                if matches:
                    found.update(matches)
                    found.update("MySQL " + code for code in re.findall(r"\berror (\d{4}) \([0-9a-z]{5}\)", line))
    calls = sorted(set(model.calls) & {"title", "draft-probe", "document-draft", "unexpected"})
    workspace.phase(f"Generation diagnostics: worker observations={sorted(found)}, "
                    f"model calls={calls}, hostname bytes={len(socket.gethostname().encode())}")


def upload_pdf(client, api, ws, target, docset):
    data = PDF_FIXTURE.read_bytes()
    # Its raw file exceeds the draft allowance, while its two extracted pages fit.
    workspace.require(len(data) > 24 * 1024, "Expected a PDF larger than the portable text budget")
    doc, _ = workspace.upload_document(client, target, docset, data, name=PDF_FIXTURE.name)
    path = f"/v1/workspaces/{ws}/foundry/documents/{doc}"
    api.call("POST", path + ":complete", {})
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        row = api.call("GET", path)["document"]
        read = row["read"]
        if read["state"] == "FOUNDRY_FILE_READ_STATE_READY":
            workspace.require(read["kind"] == "FOUNDRY_READ_KIND_PDF" and read["pages"] == 2
                              and row["sha256"] == hashlib.sha256(data).hexdigest(),
                              "The PDF read did not retain the two-page source and its upload digest")
            return doc
        workspace.require(read["state"] == "FOUNDRY_FILE_READ_STATE_READING", "The uploaded PDF could not be read")
        time.sleep(0.25)
    raise TimeoutError("Timed out waiting for the uploaded PDF's text to become ready")


def source_text(api, ws, doc):
    return api.call("GET", f"/v1/workspaces/{ws}/foundry/documents/{doc}:content")["text"]


def verify_version(api, client, draft):
    ws, ontology = draft.workspace_id, draft.ontology_id
    docset, note_id, pdf_id = draft.document_set_id, draft.note_id, draft.pdf_id
    generation, version_id = draft.generation_id, draft.version_id
    base = f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}"
    workflows = workspace.tool(client, "helix_foundry_list_workflows", {"workspace_id": ws})
    workspace.require(workflows.get("workflows") == [], "Owner MCP did not return an empty workflow list")
    history = api.call("GET", f"/v1/workspaces/{ws}/foundry/automations")
    workspace.require(history.get("canCreate", False) is False and history.get("automations", []) == [],
                      "The portable owner must see empty workflow history with creation disabled")
    note = source_text(api, ws, note_id).encode("utf-8")
    pdf = source_text(api, ws, pdf_id).encode("utf-8")
    workspace.require(pdf == draft.pdf_text.encode("utf-8"), "Restored PDF extraction differs from the text sent for drafting")
    raw = api.call("GET", f"/v1/workspaces/{ws}/foundry/documents/{pdf_id}:bytes")
    workspace.require(raw["mediaType"] == "application/pdf" and base64.b64decode(raw["data"], validate=True) == PDF_FIXTURE.read_bytes(),
                      "The stored PDF differs from the file uploaded by the owner")
    workspace.require(note == workspace.CONTENT, "The cited text note differs from the uploaded bytes")
    first_page, separator, second_page = pdf.partition(b"\f")
    workspace.require(separator and PDF_QUOTE.encode() not in first_page and PDF_QUOTE.encode() in second_page
                      and not first_page.isascii() and len(pdf) + len(note) <= 24 * 1024,
                      "The normalized PDF must contain its signature on page two after multibyte text")
    row = api.call("GET", f"{base}/generations/{generation}")["generation"]
    workspace.require(row.get("resultVersionId") == version_id and row.get("documentSetIds") == [docset]
                      and not row.get("sample") and not row.get("loadWhenReady"),
                      "The generation lost its result or selected document set")
    value = saved_version(api, draft, version_id)
    if draft.parent_version_id:
        revision = row["revision"]
        workspace.require(revision["parentVersionId"] == draft.parent_version_id and not revision.get("dryRun"),
                          "The generation lost the applied edit's parent")
    version_source = "ONTOLOGY_SOURCE_MANUAL" if draft.parent_version_id else "ONTOLOGY_SOURCE_GENERATED"
    workspace.require(value["id"] == version_id and value.get("generationId") == generation and value.get("documentSetIds") == [docset]
                      and value.get("format") == "ONTOLOGY_FORMAT_AGENT_BUNDLE"
                      and value.get("source") == version_source and not value.get("isCurrent"),
                      "The version does not have the generated draft's source selection")
    definition = value["definition"]
    workspace.require(definition.get("parent_version_id", "") == draft.parent_version_id,
                      "The saved version points to a different parent")
    mcp = workspace.tool(client, "helix_foundry_get_version", {
        "workspace_id": ws, "ontology_id": ontology, "version_id": version_id,
    })["version"]
    workspace.require(mcp["id"] == version_id and mcp["generation_id"] == generation
                      and mcp["document_reads"]["read_set_ids"] == [docset]
                      and mcp["definition"]["ontology_toml"] == definition["ontology_toml"]
                      and mcp["definition"]["mappings_toml"] == definition["mappings_toml"],
                      "Owner MCP returned a different saved version, schema or source set")
    items = definition["draft"]["draft"]["items"]
    evidence = definition["draft"]["strandcase_document_draft"]
    workspace.require(evidence["version"] == 1 and evidence["set_id"] == docset,
                      "The draft did not retain its source set and evidence format")
    note_source = (note_id, note, QUOTE)
    for item, (doc, source_bytes, quote) in {
        "type.Lab": note_source, "type.Observatory": note_source, "link.sponsors": note_source,
        "type.Signature": (pdf_id, pdf, PDF_QUOTE),
    }.items():
        passage = evidence["passages"][item]
        quote_bytes = quote.encode("utf-8")
        start = source_bytes.index(quote_bytes)
        end = start + len(quote_bytes)
        workspace.require(passage["doc_id"] == doc and passage["quote"] == quote
                          and passage["sha256"] == hashlib.sha256(source_bytes).hexdigest()
                          and (passage["start_byte"], passage["end_byte"]) == (start, end)
                          and source_bytes[passage["start_byte"]:passage["end_byte"]] == quote_bytes,
                          f"The source digest and UTF-8 offsets must resolve the {item} proposal to its exact quote")
        rationale = items[item]["rationale"]
        workspace.require(doc in rationale and quote in rationale, f"The {item} proposal lost its source citation")
    schema = tomllib.loads(definition["ontology_toml"])
    types = schema["types"]
    link = schema["links"]["sponsors"]
    route = tomllib.loads(items["extraction.documents"]["toml"])["extractions"]["documents"]
    workspace.require(set(types) == {"Lab", "Observatory", "Signature"} and (link["from"], link["to"]) == ("Lab", "Observatory")
                      and route.get("documents") == [docset],
                      "The version could not be read as the proposed types, link and selected document route")
    workspace.require(not api.call("GET", base + "/loads").get("loads"), "Generating a draft created a data load")
    return definition


def saved_ids(client, draft):
    overview = workspace.tool(client, "helix_foundry_get_ontology", {
        "workspace_id": draft.workspace_id, "ontology_id": draft.ontology_id,
    })
    workspace.require(not overview["ontology"].get("current_version_id") and not overview["ontology"].get("current_load")
                      and not overview.get("current_version") and not overview.get("loads"),
                      "A portable revision made a schema current or created a graph load")
    return {v["id"] for v in overview["versions"]}


def revise_offline(api, client, parent, definition, *, create_lab):
    # Submit the whole route through the same owner confirmation flow as the full agent.
    route = f"""[extractions.documents]
documents = [{json.dumps(parent.document_set_id)}]
links = ["sponsors"]
[extractions.documents.types.Lab]
create = {str(create_lab).lower()}
[extractions.documents.types.Observatory]
create = true
[extractions.documents.types.Signature]
create = true"""
    ids = saved_ids(client, parent)
    preview = submit_revision(client, parent, "extraction.documents", route, dry_run=True)
    workspace.require(preview["status"] == "succeeded" and preview["revision"]["result"]["status"] == "revised"
                      and not preview.get("result_version_id") and saved_ids(client, parent) == ids,
                      "Offline preview did not succeed without saving a version")
    applied = submit_revision(client, parent, "extraction.documents", route, dry_run=False)
    workspace.require(applied["status"] == "succeeded" and applied["revision"]["result"]["status"] == "revised"
                      and applied.get("result_version_id") and applied["result_version_id"] not in ids,
                      "Applying the portable route edit did not create a new version")
    child = replace(parent, generation_id=applied["id"], version_id=applied["result_version_id"],
                    parent_version_id=parent.version_id)
    workspace.require(saved_ids(client, parent) == ids | {child.version_id}
                      and saved_version(api, parent, parent.version_id)["definition"] == definition,
                      "The revision modified the parent or created unexpected versions")
    revised = verify_version(api, client, child)
    expected = tomllib.loads(definition["mappings_toml"])
    lab = expected["extractions"]["documents"]["types"]["Lab"]
    workspace.require(lab["create"] is (not create_lab), "Parent route lacks the expected creation setting")
    lab["create"] = create_lab
    child_view = revised["draft"]
    edited_item = child_view["draft"]["items"]["extraction.documents"]
    edited_route = tomllib.loads(edited_item["toml"])
    workspace.require(tomllib.loads(revised["mappings_toml"]) == expected
                      and edited_item["status"] == "user_edited" and edited_item["basis"] == "process"
                      and edited_route["extractions"] == expected["extractions"]
                      and child_view["mappings_toml"] == revised["mappings_toml"],
                      "Saved route and review item differ from the previewed edit")
    original_view = definition["draft"]
    workspace.require(revised.get("strandcase_portable_revision") is True
                      and revised["ontology_toml"] == definition["ontology_toml"]
                      and child_view["draft"]["rev"] == original_view["draft"]["rev"] + 1
                      and all(child_view["draft"]["items"][key] == original_view["draft"]["items"][key]
                              for key in original_view["strandcase_document_draft"]["passages"])
                      and child_view["strandcase_document_draft"] == original_view["strandcase_document_draft"],
                      "Revising the route changed the ontology or its source passages")
    return child, revised


def smoke(binary, extra_workspace_args=()):
    with tempfile.TemporaryDirectory(prefix="strandcase-draft-") as temp:
        directory = Path(temp) / "workspace"
        env = {k: v for k, v in os.environ.items() if k.upper() in {
            "PATH", "LD_LIBRARY_PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "LOCALAPPDATA",
            "USERPROFILE", "TEMP", "TMP", "PROGRAMFILES", "STRANDCASE_MYSQL_HOME",
        }}
        env["HOME"] = temp
        port = 18984
        model = DraftModel()
        command = [str(binary), "workspace", "--data-dir", str(directory), "--mcp-port", str(port),
                   "--draft-model", model.model, *extra_workspace_args]
        with model, installed_workspace(command, env, directory, port) as (client, token):
            api = owner.OwnerAPI(port, token)
            ws = workspace.tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
            ai = api.call("GET", f"/v1/workspaces/{ws}/foundry/ai")["ai"]
            workspace.require(ai["default"]["models"]["draft"]["name"] == model.model and not ai.get("active"),
                              "The owner AI setting does not show the explicitly selected draft model")
            workspace.phase("Uploading and completing the selected and unselected documents")
            ontology, docset, doc = owner.upload(client, api, ws)
            target = f"ontology:{ws}/{ontology}"
            other_set = workspace.action(client, "create_document_set", target, {"name": "Unselected notes"})["id"]
            other_doc, _ = workspace.upload_document(client, target, other_set, UNSELECTED.encode())
            api.call("POST", f"/v1/workspaces/{ws}/foundry/documents/{other_doc}:complete", {})
            workspace.phase("Reading a two-page PDF in the selected set")
            pdf = upload_pdf(client, api, ws, target, docset)
            model.note_id = doc
            model.pdf_id = pdf
            model.pdf_text = source_text(api, ws, pdf)
            base = f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}"
            workspace.phase("Requesting the document draft and waiting for its saved version")
            try:
                generation, version = owner.generate_version(api, base, GOAL, docset, load=False, timeout=120)
            except (RuntimeError, OSError, HTTPException):
                report_generation_failure(directory, model)
                raise
            parent = SavedDraft(ws, ontology, docset, doc, pdf, model.pdf_text, generation, version)
            original = verify_version(api, client, parent)
            workspace.require("document-draft" in model.calls and "unexpected" not in model.calls,
                              "The installed agent did not draft from the uploaded document")
        # Keep the model offline through both revisions and the final restart.
        workspace.require_ports_free((11434,))
        with installed_workspace(command, env, directory, port) as (client, restarted_token):
            workspace.require(restarted_token == token, "Owner identity changed across the workspace restart")
            api = owner.OwnerAPI(port, restarted_token)
            workspace.require(verify_version(api, client, parent) == original, "Original draft changed after restart")
            workspace.phase("Previewing and saving two successive route edits with Ollama offline")
            child, revised = revise_offline(api, client, parent, original, create_lab=False)
            grandchild, restored = revise_offline(api, client, child, revised, create_lab=True)
            workspace.require(tomllib.loads(restored["mappings_toml"]) == tomllib.loads(original["mappings_toml"]),
                              "The second revision did not restore the original route")
        with installed_workspace(command, env, directory, port) as (client, restarted_token):
            workspace.require(restarted_token == token, "Owner identity changed across the second restart")
            api = owner.OwnerAPI(port, restarted_token)
            for draft, expected in ((parent, original), (child, revised), (grandchild, restored)):
                workspace.require(verify_version(api, client, draft) == expected, "Saved draft changed after restart")
            workspace.require(saved_ids(client, parent) == {parent.version_id, child.version_id, grandchild.version_id},
                              "Offline revision history changed after restart")
    print("Verified two offline portable revisions, all three saved versions, exact PDF and text citations, and zero loads.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    args = parser.parse_args()
    try:
        smoke(args.binary.resolve(strict=True))
    except (RuntimeError, ProbeError) as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError, HTTPException, ValueError, KeyError, TypeError) as error:
        # A transport error can include a signed upload URL or an owner credential.
        sys.exit(f"Portable document draft check failed ({type(error).__name__})")
