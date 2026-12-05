#!/usr/bin/env python3
"""Exercise extraction, owner approval and cited graph replay with the installed full agent."""

import argparse
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import ontology_ingestion, review_evidence
from scripts.ci.ontology_model_fixture import OntologyModelFixture
from scripts.ci.smoke_foundry_workspace import action, require, require_ports_free, running, tool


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


def verify_quote_target(target, source, case):
    start, end = target["start"], target["end"]
    # This small .txt is one section. A multibyte en dash precedes the quote.
    require(target["doc_id"] == case.document_id and target["section"] == 0 and 0 <= start < end <= len(source)
            and source[start:end] == review_evidence.QUOTE.encode("utf-8"),
            "Stored citation does not select the quoted bytes of the uploaded document")


def verify_quote(item, source, case):
    require(item["quote"] == review_evidence.QUOTE, "Quote differs from the uploaded sponsorship statement")
    verify_quote_target(item, source, case)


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


def get_question(client, case, question_id):
    return tool(client, "helix_foundry_get_question", {**scope(case), "question_id": question_id})


def ask_for_citation(client, case, source):
    question = tool(client, "helix_foundry_ask", {
        **scope(case), "load_id": case.load_id, "client_token": "qualify-sponsorship",
        "question": "Which lab sponsors Birch Observatory?",
    })
    deadline = time.monotonic() + 90
    while question["status"] in ("queued", "running") and time.monotonic() < deadline:
        time.sleep(0.25)
        question = get_question(client, case, question["id"])
    require(question["status"] == "answered" and question["load_id"] == case.load_id,
            "Ask did not answer against the approved load")
    result = question["result"]
    citation, = result["citations"]
    block, = result["answer"]["blocks"]
    expected = f"Alder Lab sponsors Birch Observatory [{citation['marker']}]."
    require(bool(citation["evidence_id"]) and block == {"para": expected},
            "Ask did not link the sponsorship answer to the retrieved evidence")
    verify_quote_target(citation["target"]["quote"], source, case)
    return question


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


def macos_vm_preflight(binary):
    require(sys.platform == "darwin" and platform.machine() == "arm64",
            "The VM qualification requires an Apple Silicon Mac and native arm64 Python")
    require(shutil.which("grpcurl") is not None, "Install grpcurl to run the hardware qualification")
    signature = subprocess.run(["/usr/bin/codesign", "--display", "--entitlements", "-", "--xml", str(binary)],
                               capture_output=True, check=True, timeout=10)
    require(plistlib.loads(signature.stdout).get("com.apple.security.virtualization") is True,
            "The installed Strandcase executable lacks the virtualization entitlement")


def check_vm_agent():
    proto = Path(__file__).resolve().parents[2] / "upstream/foundry/backend/pb/proto/ontology_agent/v1"
    result = subprocess.run(["grpcurl", "-plaintext", "-max-time", "5", "-import-path", str(proto),
                             "-proto", "agent.proto", "127.0.0.1:50051", "ontology_agent.v1.Agent/GetInfo"],
                            capture_output=True, check=True, timeout=10)
    info = json.loads(result.stdout)
    require(info.get("contractVersion") == "4.35.0" and info.get("build") == "0.1.0+edd11ed"
            and info.get("toolsVersion") and info.get("extractionPromptVersion"),
            "The workspace did not reach the pinned full Linux ontology agent through the VM")


def smoke(binary, agent=None, extra_workspace_args=(), *, expected_agent=None, macos_vm=None):
    use_vm = macos_vm is not None
    if use_vm:
        macos_vm_preflight(binary)
        require_ports_free((50051, 11434))
    elif agent is None and expected_agent is None:
        raise ValueError("Specify the upstream executable or the installed path to verify")
    with tempfile.TemporaryDirectory(prefix="strandcase-ontology-") as temp, OntologyModelFixture(
            port=11434 if use_vm else 0) as model:
        directory = Path(temp) / "workspace"
        port = 18982
        command = [str(binary), "workspace", "--data-dir", str(directory), "--mcp-port", str(port)]
        if agent is not None:
            command.extend(("--ontology-agent", str(agent)))
        elif macos_vm:
            command.extend(("--ontology-agent-vm", str(Path(macos_vm).resolve(strict=True))))
        command.extend(extra_workspace_args)
        env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH", "XDG_DATA_HOME") if key in os.environ}
        # Default VM discovery may use the owner's installed image. The workspace
        # and owner token are always created under the test's temporary --data-dir.
        env["HOME"] = str(Path.home()) if use_vm else temp
        with running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, tracked):
            if use_vm:
                check_vm_agent()
            else:
                check_supervised_agent(tracked, expected_agent or agent)
            case = ontology_ingestion.prepare(client, port, token, model.origin, model.model)
            source = original_text(ontology_ingestion.OwnerAPI(port, token), case)
            decision = approve(client, case, source)
            wait_written(client, case, decision)
            verify_graph(client, case, source)
            if use_vm:
                question = ask_for_citation(client, case, source)
        if use_vm:
            require_ports_free((50051,))
        with running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, tracked):
            if use_vm:
                check_vm_agent()
            else:
                check_supervised_agent(tracked, expected_agent or agent)
            wait_written(client, case, decision)
            verify_graph(client, case, original_text(ontology_ingestion.OwnerAPI(port, token), case))
            if use_vm:
                require(get_question(client, case, question["id"])["result"] == question["result"],
                        "The stored Ask answer or its citation changed after restarting the workspace")
        if use_vm:
            require_ports_free((50051,))
        model.verify_role_calls()
        print("Verified document generation, extraction, owner approval, a written sponsorship and its "
              "original UTF-8 citation after a full workspace restart.")
        if use_vm:
            print("Verified a cited Ask answer and recovered it after the VM and workspace restarted.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("strandcase", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("agent", nargs="?", type=Path, help="Pass this executable explicitly to Strandcase")
    mode.add_argument("--expect-installed", type=Path, help="Check automatic discovery of this installed executable")
    mode.add_argument("--macos-vm", nargs="?", const="", metavar="DIR",
                      help="Qualify a Mac's installed VM assets, or pass the explicit guest directory")
    args = parser.parse_args()
    smoke(args.strandcase.resolve(strict=True), args.agent, expected_agent=args.expect_installed, macos_vm=args.macos_vm)
