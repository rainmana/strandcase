#!/usr/bin/env python3
"""Exercise a fresh document, human approval and cited graph read on Ubuntu."""

import argparse
import json
import os
from pathlib import Path
import signal
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import ontology_ingestion, review_evidence
from scripts.ci.ontology_model_fixture import OntologyModelFixture
from scripts.ci.smoke_foundry_workspace import action, require, running, tool


SUBJECT = {"type": "Lab", "name": "Alder Lab"}
OBJECT = {"type": "Observatory", "name": "Birch Observatory"}
LINK = "sponsors"


def scope(case):
    return {"workspace_id": case.workspace_id, "ontology_id": case.ontology_id}


def read(client, case, reads):
    reply = tool(client, "helix_foundry_read_graph", {**scope(case), "load_id": case.load_id, "reads": reads})
    require(reply["load_id"] == case.load_id, "Graph read returned another load")
    return reply["result"]["results"]


def relationship():
    return {"pattern": {"pred": "link:" + LINK, "args": [SUBJECT, OBJECT]}}


def original_text(api, case):
    path = f"/v1/workspaces/{case.workspace_id}/foundry/documents/{case.document_id}:content"
    text = api.call("GET", path)["text"]
    require(text == review_evidence.TEXT, "Reopened document differs from the uploaded bytes")
    return text.encode("utf-8")


def verify_quote(item, source, case):
    require(item["doc_id"] == case.document_id and item["quote"] == review_evidence.QUOTE,
            "Quote does not identify the uploaded document and its stated relationship")
    start, end = item["start"], item["end"]
    # This small .txt is one section. A multibyte en dash precedes the quote.
    require(item["section"] == 0 and 0 <= start < end <= len(source)
            and source[start:end] == item["quote"].encode("utf-8"),
            "Stored citation does not select the quoted bytes of the uploaded document")


def approve(client, case, source):
    reviews = tool(client, "helix_foundry_list_reviews", scope(case))
    require(reviews["load_id"] == case.load_id, "Review belongs to another load")
    claims = [r for r in reviews["reviews"] if r.get("settle") == "release" and r.get("link") == LINK
              and r.get("doc_id") == case.document_id]
    require(len(claims) == 1, "Expected exactly one extracted sponsorship held for approval")
    claim = claims[0]
    verify_quote(claim, source, case)
    statement = json.loads(claim["statement"]) if isinstance(claim["statement"], str) else claim["statement"]
    for key, expected in (("subject", SUBJECT), ("object", OBJECT)):
        require(all(statement[key].get(k) == v for k, v in expected.items()),
                "Held claim names different participants")

    before, = read(client, case, [relationship()])
    require(before.get("error", {}).get("code") == "unknown_entity" or
            (before.get("ok", {}).get("kind") == "pattern" and not before["ok"]["rows"]),
            "Graph already contains the held relationship or failed to evaluate the read")
    decisions = tool(client, "helix_foundry_list_review_decisions", scope(case))
    require(not decisions["decisions"], "Freshly extracted claim already has an owner decision")
    saved = action(client, "settle_review", f"ontology:{case.workspace_id}/{case.ontology_id}", {
        "review_id": claim["review_key"], "decision": {"release": {"statement_hash": claim["statement_hash"]}},
    })
    require(saved["kind"] == "release" and saved["doc_id"] == case.document_id
            and saved["statement_hash"] == claim["statement_hash"] and saved["decided_by_user_id"],
            "Approval did not record an owner and the reviewed claim")
    return saved


def wait_written(client, case, saved):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        rows = tool(client, "helix_foundry_list_review_decisions", scope(case))["decisions"]
        require(len(rows) == 1 and rows[0]["id"] == saved["id"]
                and rows[0]["statement_hash"] == saved["statement_hash"], "Decision history changed")
        state = rows[0].get("applied", {}).get("status")
        if state == "written":
            return
        require(state in (None, "pending", "carried"), f"Approval replay ended with status {state}")
        time.sleep(0.5)
    raise TimeoutError("The graph worker did not report the approved relationship as written")


def verify_graph(client, case, source):
    fact = {"link": LINK, "subject": SUBJECT, "object": OBJECT}
    matches, evidence = read(client, case, [relationship(), {"evidence": {"fact": fact}}])
    pattern = matches.get("ok", {})
    require(pattern.get("kind") == "pattern" and len(pattern["rows"]) == 1
            and pattern["rows"][0]["holder"] == "link:" + LINK
            and pattern["rows"][0]["basis"] in ("stated", "both"),
            "Graph did not return exactly one stated sponsorship between the named entities")
    result = evidence.get("ok", {})
    require(result.get("kind") == "evidence", "Agent did not return evidence for the relationship")
    quotes = [item for item in result["items"] if item.get("kind") == "quote"]
    require(len(quotes) == 1, "Graph fact does not have its single document citation")
    verify_quote(quotes[0], source, case)


def check_supervised_agent(processes, expected):
    # Compare the kernel's executable identity to the installation we intended
    # to qualify, without reading process command lines or their credentials.
    for pid in processes:
        try:
            if (Path("/proc") / str(pid) / "exe").samefile(expected):
                return
        except (FileNotFoundError, ProcessLookupError, PermissionError):
            continue
    raise RuntimeError("The installed workspace did not supervise the expected ontology agent")


def smoke(binary, agent=None, extra_workspace_args=(), *, expected_agent=None):
    if agent is None and expected_agent is None:
        raise ValueError("Specify the upstream executable or the installed path to verify")
    with tempfile.TemporaryDirectory(prefix="strandcase-ontology-") as temp, OntologyModelFixture() as model:
        directory = Path(temp) / "workspace"
        port = 18982
        command = [str(binary), "workspace", "--data-dir", str(directory), "--mcp-port", str(port)]
        if agent is not None:
            command.extend(("--ontology-agent", str(agent)))
        command.extend(extra_workspace_args)
        env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH", "XDG_DATA_HOME") if key in os.environ}
        env["HOME"] = temp
        with running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, tracked):
            check_supervised_agent(tracked, expected_agent or agent)
            case = ontology_ingestion.prepare(client, port, token, model.origin, model.model)
            source = original_text(ontology_ingestion.OwnerAPI(port, token), case)
            decision = approve(client, case, source)
            wait_written(client, case, decision)
            verify_graph(client, case, source)
        with running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, tracked):
            check_supervised_agent(tracked, expected_agent or agent)
            wait_written(client, case, decision)
            verify_graph(client, case, original_text(ontology_ingestion.OwnerAPI(port, token), case))
        model.verify_role_calls()
        print("Verified document generation, extraction, owner approval, a written sponsorship and its "
              "original UTF-8 citation after a full workspace restart.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("strandcase", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("agent", nargs="?", type=Path, help="Pass this executable explicitly to Strandcase")
    mode.add_argument("--expect-installed", type=Path, help="Check automatic discovery of this installed executable")
    args = parser.parse_args()
    smoke(args.strandcase.resolve(strict=True), args.agent, expected_agent=args.expect_installed)
