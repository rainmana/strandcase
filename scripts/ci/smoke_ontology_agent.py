#!/usr/bin/env python3
"""Exercise ontology revision, owner approval and cited graph replay with the installed full agent."""

import argparse
from contextlib import nullcontext
from dataclasses import dataclass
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
import tomllib

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import ontology_ingestion
from scripts.ci.ontology_ingestion import NOTES
from scripts.ci.ontology_model_fixture import OntologyModelFixture
from scripts.ci.mysql_registry import registry_database
from scripts.ci.registry_connector import resync_registry, verify_registry
from scripts.ci.registry_load import refreshed_registry_load, reload_registry, verify_load_snapshot
from scripts.ci.smoke_foundry_workspace import action, phase, require, require_ports_free, running, tool


SUBJECT = {"type": "Lab", "name": "Alder Lab"}
LINK = "sponsors"


def scope(case):
    return {"workspace_id": case.workspace_id, "ontology_id": case.ontology_id}


def read(client, case, reads):
    reply = tool(client, "helix_foundry_read_graph", {**scope(case), "load_id": case.load_id, "reads": reads})
    require(reply["load_id"] == case.load_id, "Graph read returned another load")
    return reply["result"]["results"]


def observatory(note):
    return {"type": "Observatory", "name": note.observatory}


def relationship(note):
    return {"pattern": {"pred": "link:" + LINK, "args": [SUBJECT, observatory(note)]}}


def original_sources(api, case):
    sources = {}
    for note in NOTES:
        doc_id = case.document_ids[note.filename]
        path = f"/v1/workspaces/{case.workspace_id}/foundry/documents/{doc_id}:content"
        text = api.call("GET", path)["text"]
        require(text == note.text, f"Reopened document differs from {note.filename}")
        sources[doc_id] = text.encode("utf-8")
    return sources


def verify_quote_target(target, note, case, sources):
    doc_id = case.document_ids[note.filename]
    source = sources[doc_id]
    start, end = target["start"], target["end"]
    require(target["doc_id"] == doc_id and target["section"] == 0 and 0 <= start < end <= len(source)
            and source[start:end] == note.quote.encode("utf-8"),
            f"The citation for {note.observatory} did not select its original UTF-8 passage in {note.filename}")


def verify_quote(item, note, case, sources):
    require(item["quote"] == note.quote, "Quote differs from the uploaded sponsorship statement")
    verify_quote_target(item, note, case, sources)


def approve(client, case, sources):
    reviews = tool(client, "helix_foundry_list_reviews", scope(case))
    require(reviews["load_id"] == case.load_id, "Review belongs to another load")
    claims = [r for r in reviews["reviews"] if r.get("settle") == "release" and r.get("link") == LINK]
    require(len(claims) == len(NOTES) and {r["doc_id"] for r in claims} == set(sources),
            "Expected exactly one held sponsorship per uploaded source")
    decisions = tool(client, "helix_foundry_list_review_decisions", scope(case))
    require(not decisions["decisions"], "Freshly extracted claims already have an owner decision")
    receipts = {}
    for note in NOTES:
        doc_id = case.document_ids[note.filename]
        claim = next(r for r in claims if r["doc_id"] == doc_id)
        verify_quote(claim, note, case, sources)
        statement = json.loads(claim["statement"]) if isinstance(claim["statement"], str) else claim["statement"]
        for key, expected in (("subject", SUBJECT), ("object", observatory(note))):
            require(all(statement[key].get(k) == v for k, v in expected.items()),
                    "Held claim names different participants")
        before, = read(client, case, [relationship(note)])
        require(before.get("error", {}).get("code") == "unknown_entity" or
                (before.get("ok", {}).get("kind") == "pattern" and not before["ok"]["rows"]),
                "Graph already contains the held relationship or failed to evaluate the read")
        saved = action(client, "settle_review", f"ontology:{case.workspace_id}/{case.ontology_id}", {
            "review_id": claim["review_key"], "decision": {"release": {"statement_hash": claim["statement_hash"]}},
        })
        require(saved["kind"] == "release" and saved["doc_id"] == doc_id
                and saved["statement_hash"] == claim["statement_hash"] and saved["decided_by_user_id"],
                "Approval did not record an owner and the reviewed claim")
        receipts[saved["id"]] = (doc_id, claim["statement_hash"])
    return receipts


def wait_written(client, case, receipts):
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        rows = tool(client, "helix_foundry_list_review_decisions", scope(case))["decisions"]
        require(len(rows) == len(NOTES) and {r["id"]: (r["doc_id"], r["statement_hash"]) for r in rows} == receipts,
                "Decision history changed")
        states = {r.get("applied", {}).get("status") for r in rows}
        if states == {"written"}:
            return
        require(states <= {None, "pending", "carried", "written"}, f"Approval replay ended with statuses {states}")
        time.sleep(0.5)
    raise TimeoutError("The graph worker did not report both approved relationships as written")


def verify_graph(client, case, sources, *, city="Northport"):
    for note in NOTES:
        fact = {"link": LINK, "subject": SUBJECT, "object": observatory(note)}
        matches, evidence = read(client, case, [relationship(note), {"evidence": {"fact": fact}}])
        pattern = matches.get("ok", {})
        require(pattern.get("kind") == "pattern" and len(pattern["rows"]) == 1
                and pattern["rows"][0]["holder"] == "link:" + LINK
                and pattern["rows"][0]["basis"] in ("stated", "both"),
                f"Graph did not return exactly one stated sponsorship for {note.observatory}")
        result = evidence.get("ok", {})
        require(result.get("kind") == "evidence", "Agent did not return evidence for the relationship")
        items = result["items"]
        require(len(items) == 1 and items[0]["kind"] == "quote",
                "Graph fact does not have its single document citation")
        verify_quote(items[0], note, case, sources)
    if case.registry:
        version = tool(client, "helix_foundry_get_version", {**scope(case), "version_id": case.version_id})["version"]
        registry = case.registry
        expected_table = {"source_id": registry.source_id, "connector_id": registry.connector_id, "table": registry.table}
        require(version.get("tables") == [expected_table], "The saved version lost its selected connector table")
        verify_registry_graph(client, case, city)


def verify_registry_graph(client, case, city):
    expected = [("Spruce Lab", "LAB-002", "Westport")]
    if city is None:
        # The notes still identify Alder Lab, but neither supplies a registry ID or city.
        expected.extend([("Alder Lab", None, None), ("Maple Lab", "LAB-003", "Eastport")])
    else:
        expected.append(("Alder Lab", "LAB-001", city))
    columns = [{"at": 0, "prop": prop} for prop in ("name", "registry_id", "city")]
    query = {"start": {"type": "Lab"}, "return": {"rows": {"columns": columns}}}
    values, = read(client, case, [{"query": query}])
    result = values.get("ok", {}).get("result", {})
    require(result.get("kind") == "rows" and result["total"] == len(expected)
            and {tuple(row["cells"]) for row in result["rows"]} == set(expected),
            f"Graph load {case.load_id} did not match the expected lab names, registry IDs and cities")
    for name, row_key, _ in expected:
        entity = {"type": "Lab", "name": name}
        # A null property asks for the rows establishing the entity itself.
        fields = (None, "registry_id", "city")
        evidence = read(client, case, [{"evidence": {"entity": entity, "prop": prop}} for prop in fields])
        for prop, reply in zip(fields, evidence, strict=True):
            target = f"{name}'s {prop}" if prop else name
            result = reply.get("ok", {})
            require(result.get("kind") == "evidence", f"Could not read evidence for {target}")
            items = result["items"]
            if row_key is None:
                require(items == [], f"{target} retained evidence from a deleted row")
            else:
                require(len(items) == 1 and items[0]["kind"] == "row", f"Expected one row for {target}")
                verify_registry_row(items[0], case.registry, row_key=row_key)


def verify_registry_row(row, registry, *, row_key="LAB-001"):
    require((row["source"], row["mapping"], row["row_key"]) == (registry.source_id, "labs", row_key),
            f"The citation did not identify {row_key} in the synced registry table")


def saved_version(api, case, version_id):
    path = f"/v1/workspaces/{case.workspace_id}/foundry/ontologies/{case.ontology_id}/versions/{version_id}"
    return api.call("GET", path)["version"]


def verify_history(client, case, *version_ids):
    overview = tool(client, "helix_foundry_get_ontology", scope(case))
    ontology = overview["ontology"]
    require({v["id"] for v in overview["versions"]} == set(version_ids), "Unexpected ontology version history")
    require(ontology["current_version_id"] == case.version_id and overview["current_version"]["id"] == case.version_id,
            "Revision changed the current schema")
    load, = overview["loads"]
    require(ontology["current_load"]["id"] == load["id"] == case.load_id and load["current"]
            and load["version_id"] == case.version_id, "Revision replaced the current graph or its source version")


def submit_revision(client, case, item_id, toml, *, dry_run):
    generation = action(client, "revise_version", f"ontology:{case.workspace_id}/{case.ontology_id}", {
        "version_id": case.version_id, "edits": [{"put": {"item_id": item_id, "toml": toml}}], "dry_run": dry_run,
    })
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        row = tool(client, "helix_foundry_get_generation", {**scope(case), "generation_id": generation["id"]})["generation"]
        if row["status"] in ("queued", "running"):
            time.sleep(0.5)
            continue
        require(row["id"] == generation["id"] and row["revision"]["parent_version_id"] == case.version_id
                and row["revision"]["dry_run"] is dry_run, "Revision report describes a different request")
        return row
    raise TimeoutError(f"The revision of {item_id} did not finish")


def revise_extraction(client, api, case):
    parent = saved_version(api, case, case.version_id)
    verify_history(client, case, case.version_id)

    denied = submit_revision(client, case, "type.Lab", '[types.Lab]\ndescription = "A laboratory in the exhibit."',
                             dry_run=True)
    report = denied["revision"]["result"]
    require(denied["status"] == "failed" and not denied.get("result_version_id") and report["status"] == "refused"
            and any(f.get("code") == "EditNotAllowed" and f.get("item_id") == "type.Lab" for f in report["findings"]),
            "Expected the full agent to refuse a type description edit")
    verify_history(client, case, case.version_id)

    # The exhibit still names both entities. The edited route may only create new observatories.
    route = f"""[extractions.sponsorships]
documents = [{json.dumps(case.document_set_id)}]
links = ["sponsors"]
[extractions.sponsorships.types.Lab]
create = false
[extractions.sponsorships.types.Observatory]
create = true"""
    preview = submit_revision(client, case, "extraction.sponsorships", route, dry_run=True)
    require(preview["status"] == "succeeded" and preview["revision"]["result"]["status"] == "revised"
            and not preview.get("result_version_id"), "Preview did not finish without creating a version")
    verify_history(client, case, case.version_id)
    require(saved_version(api, case, case.version_id) == parent, "Preview modified the parent version")

    applied = submit_revision(client, case, "extraction.sponsorships", route, dry_run=False)
    require(applied["status"] == "succeeded" and applied["revision"]["result"]["status"] == "revised"
            and applied.get("result_version_id") and applied["result_version_id"] != case.version_id,
            "Applying the previewed edit did not produce a new version")
    child = saved_version(api, case, applied["result_version_id"])
    require(child["id"] == applied["result_version_id"] and child["generationId"] == applied["id"]
            and child["source"] == "ONTOLOGY_SOURCE_MANUAL" and child["documentSetIds"] == [case.document_set_id]
            and child["definition"]["parent_version_id"] == case.version_id, "Edited version lost its parent or sources")
    expected = tomllib.loads(parent["definition"]["mappings_toml"])
    route_before = expected["extractions"]["sponsorships"]
    require(route_before["types"]["Lab"]["create"] is True and route_before["types"]["Observatory"]["create"] is True
            and route_before["documents"] == [case.document_set_id] and route_before["links"] == [LINK],
            "The parent lacks the expected sponsorship route")
    route_before["types"]["Lab"]["create"] = False
    require(tomllib.loads(child["definition"]["mappings_toml"]) == expected,
            "Saved mappings changed beyond the requested Lab creation setting")
    verify_history(client, case, case.version_id, child["id"])
    require(saved_version(api, case, case.version_id) == parent, "Applying the edit modified the parent version")
    return parent, child


def get_question(client, case, question_id):
    return tool(client, "helix_foundry_get_question", {**scope(case), "question_id": question_id})


def ask_arguments(case, client_token):
    question = ("Which observatories does Alder Lab sponsor, and which city does its registry list?"
                if case.registry else "Which observatories does Alder Lab sponsor?")
    return {
        **scope(case), "load_id": case.load_id, "client_token": client_token,
        "question": question,
    }


def start_ask_task(client, case, client_token):
    reply = client.call("tools/call", {"name": "helix_foundry_ask", "arguments": ask_arguments(case, client_token)},
                        modern=True)
    require(reply.get("resultType") == "task" and reply["status"] == "working" and reply["taskId"],
            "Ask did not return a live MCP task")
    return reply["taskId"]


def poll_ask(client, task_id):
    state = client.call("tasks/get", {"taskId": task_id}, modern=True)
    require(state["resultType"] == "complete" and state["taskId"] == task_id,
            "MCP returned a different task")
    if state["status"] == "working":
        require("result" not in state and state["pollIntervalMs"] == 2000,
                "Live Ask task differs from the upstream polling contract")
    return state


def completed_question(state):
    require(state["status"] == "completed" and not state["result"].get("isError"),
            "Expected a completed Ask task with a question result")
    return state["result"]["structuredContent"]


def wait_for_question(client, task_id):
    deadline = time.monotonic() + 90
    while time.monotonic() < deadline:
        state = poll_ask(client, task_id)
        if state["status"] == "completed":
            return completed_question(state)
        require(state["status"] == "working", "Unexpected Ask task state")
        time.sleep(state["pollIntervalMs"] / 1000)
    raise TimeoutError("The Ask task did not finish")


def verify_cited_answer(result, case, sources, *, city="Northport"):
    citations = result["citations"]
    blocks = result["answer"]["blocks"]
    expect_row = case.registry is not None and city is not None
    count = len(NOTES) + int(expect_row)
    require(len(citations) == len(blocks) == count
            and len({c["marker"] for c in citations}) == count
            and len({c["evidence_id"] for c in citations if c["evidence_id"]}) == count,
            "Expected a separate citation for every source")
    for note in NOTES:
        doc_id = case.document_ids[note.filename]
        matches = [c for c in citations if c["target"].get("quote", {}).get("doc_id") == doc_id]
        require(len(matches) == 1, f"Answer must cite {note.filename} once")
        citation, = matches
        require({"para": f"Alder Lab sponsors {note.observatory} [{citation['marker']}]."} in blocks,
                f"The answer attributed {note.observatory} to the wrong document")
        verify_quote_target(citation["target"]["quote"], note, case, sources)
    row_citations = [c for c in citations if "row" in c["target"]]
    if expect_row:
        require(len(row_citations) == 1, "The city statement must cite one registry row")
        citation, = row_citations
        verify_registry_row(citation["target"]["row"], case.registry)
        require({"para": f"The registry lists Alder Lab in {city} [{citation['marker']}]."} in blocks,
                f"The answer for load {case.load_id} did not cite its expected city, {city}")
    else:
        require(not row_citations, "A document-only answer cited a registry row")


def ask_on_load(client, case, sources, model, client_token, *, city="Northport"):
    with model.pause_ask():
        task_id = start_ask_task(client, case, client_token)
        require(poll_ask(client, task_id)["status"] == "working", "Expected a pending Ask task")
    question = wait_for_question(client, task_id)
    require(question["status"] == "answered" and question["load_id"] == case.load_id,
            "Ask did not answer against the requested graph load")
    verify_cited_answer(question["result"], case, sources, city=city)
    return task_id, question


def verify_saved_ask(client, api, case, sources, task_id, question, *, city="Northport"):
    question_id = question["id"]
    saved = api.call("GET", f"/v1/workspaces/{case.workspace_id}/foundry/ontologies/{case.ontology_id}"
                     f"/questions/{question_id}")["question"]
    require((saved["id"], saved["loadId"], saved["versionId"]) == (question_id, case.load_id, case.version_id),
            "The saved question lost its original graph load or ontology version")
    recovered = completed_question(poll_ask(client, task_id))
    direct = get_question(client, case, question_id)
    for answer in (recovered, direct):
        require(answer["id"] == question_id and answer["status"] == "answered" and answer["load_id"] == case.load_id
                and answer["result"] == question["result"], "The stored question, answer or citations changed")
    verify_cited_answer(recovered["result"], case, sources, city=city)


def check_ask_tasks(client, case, sources, model):
    task_id, question = ask_on_load(client, case, sources, model, "qualify-sponsorship")

    with model.pause_ask():
        cancelled_id = start_ask_task(client, case, "cancel-sponsorship")
        require(cancelled_id != task_id, "Independent questions returned the same task")
        ack = client.call("tasks/cancel", {"taskId": cancelled_id}, modern=True)
        require(ack["resultType"] == "complete", "MCP did not acknowledge cancellation")
        cancelled = wait_for_question(client, cancelled_id)
        require(cancelled["id"] != question["id"] and cancelled["status"] == "cancelled",
                "Cancelling the task did not cancel its question")
    return task_id, question, cancelled_id


@dataclass(frozen=True)
class RegistryAnswer:
    case: ontology_ingestion.WorkspaceCase
    city: str | None
    task_id: str
    question: dict


def check_registry_changes(client, api, case, sources, receipts, model, serve_registry):
    # A refresh can modify the current load in place. Keep the first answer's load for comparison.
    phase("Retaining the first load and making a second load current")
    staged = reload_registry(client, api, case)
    phase("Changing Alder Lab's city and syncing the same MySQL connector")
    with serve_registry(change="relocate"):
        moved = resync_registry(client, api, case.workspace_id, case.registry, change="relocate")
    phase("Waiting for the current graph to reflect the second sync")
    updated = refreshed_registry_load(client, api, staged, moved)
    wait_written(client, updated, receipts)
    verify_graph(client, updated, sources, city="Southport")
    updated_task, updated_question = ask_on_load(client, updated, sources, model, "qualify-resynced-sponsorship",
                                                 city="Southport")

    # Move off the Southport load before syncing, then explicitly load the new snapshot
    # so this comparison doesn't depend on the next scheduled refresh interval.
    phase("Deleting Alder Lab's row, inserting Maple Lab and reloading the same ontology version")
    staged = reload_registry(client, api, updated)
    with serve_registry(change="replace"):
        replaced = resync_registry(client, api, case.workspace_id, moved, change="replace")
    current = reload_registry(client, api, staged, registry=replaced)
    wait_written(client, current, receipts)
    verify_graph(client, current, sources, city=None)
    current_task, current_question = ask_on_load(client, current, sources, model, "qualify-deleted-sponsorship",
                                                 city=None)
    return [RegistryAnswer(updated, "Southport", updated_task, updated_question),
            RegistryAnswer(current, None, current_task, current_question)]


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


def smoke(binary, agent=None, extra_workspace_args=(), *, expected_agent=None, macos_vm=None, serve_registry=None):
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
            case = ontology_ingestion.prepare(client, port, token, model.origin, model.model,
                                              serve_registry() if serve_registry else None)
            api = ontology_ingestion.OwnerAPI(port, token)
            sources = original_sources(api, case)
            receipts = approve(client, case, sources)
            wait_written(client, case, receipts)
            verify_graph(client, case, sources)
            parent, child = revise_extraction(client, api, case)
            task_id, question, cancelled_id = check_ask_tasks(client, case, sources, model)
        if use_vm:
            require_ports_free((50051,))
        with running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, tracked):
            if use_vm:
                check_vm_agent()
            else:
                check_supervised_agent(tracked, expected_agent or agent)
            wait_written(client, case, receipts)
            api = ontology_ingestion.OwnerAPI(port, token)
            if case.registry:
                verify_registry(client, api, case.workspace_id, case.registry)
            verify_history(client, case, case.version_id, child["id"])
            require(saved_version(api, case, case.version_id) == parent and saved_version(api, case, child["id"]) == child,
                    "Saved parent or child version changed after the workspace restarted")
            sources = original_sources(api, case)
            verify_graph(client, case, sources)
            verify_saved_ask(client, api, case, sources, task_id, question)
            retry = tool(client, "helix_foundry_ask", ask_arguments(case, "qualify-sponsorship"))
            require(retry["id"] == question["id"] and retry["result"] == question["result"],
                    "Retrying the same Ask request from a client without Tasks changed its answer")
            require(completed_question(poll_ask(client, cancelled_id))["status"] == "cancelled",
                    "A cancelled question resumed after restart")
            if serve_registry:
                history = [RegistryAnswer(case, "Northport", task_id, question)]
                history.extend(check_registry_changes(client, api, case, sources, receipts, model, serve_registry))
                require(len({a.case.load_id for a in history}) == 3
                        and len({a.case.registry.sync_id for a in history}) == 3
                        and len({a.task_id for a in history}) == 3
                        and len({a.question["id"] for a in history}) == 3,
                        "Expected a distinct sync, load, task and question for each registry state")
        if serve_registry:
            with running(command, env, directory, signal.SIGTERM, port, with_site=False) as (client, token, _):
                api = ontology_ingestion.OwnerAPI(port, token)
                current = history[-1].case
                overview = tool(client, "helix_foundry_get_ontology", scope(current))
                require(overview["ontology"]["current_load"]["id"] == current.load_id,
                        "The graph with the replacement registry row is no longer current")
                verify_registry(client, api, case.workspace_id, current.registry)
                sources = original_sources(api, case)
                for answer in history:
                    verify_load_snapshot(api, answer.case)
                    verify_graph(client, answer.case, sources, city=answer.city)
                    verify_saved_ask(client, api, answer.case, sources, answer.task_id, answer.question, city=answer.city)
        if use_vm:
            require_ports_free((50051,))
        model.verify_role_calls()
        print("Verified document generation, extraction, owner approvals and two written sponsorships with their "
              "original UTF-8 citations after a full workspace restart.")
        print("Verified that previewing and saving a revision preserved the current schema and graph.")
        print("Verified MCP Ask task polling, cancellation and recovery of both source passages in the same answer after restart.")
        if case.registry:
            print("Verified both earlier cities on their retained loads and Maple Lab on the newest load. "
                  "After deletion, Alder Lab kept both cited sponsorships and had no registry value or row citation.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("strandcase", type=Path)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("agent", nargs="?", type=Path, help="Pass this executable explicitly to Strandcase")
    mode.add_argument("--expect-installed", type=Path, help="Check automatic discovery of this installed executable")
    mode.add_argument("--macos-vm", nargs="?", const="", metavar="DIR",
                      help="Qualify a Mac's installed VM assets, or pass the explicit guest directory")
    parser.add_argument("--with-registry", action="store_true",
                        help="Check a MySQL update, deletion and insertion alongside two notes")
    args = parser.parse_args()
    with (registry_database() if args.with_registry else nullcontext()) as serve_registry:
        smoke(args.strandcase.resolve(strict=True), args.agent, expected_agent=args.expect_installed,
              macos_vm=args.macos_vm, serve_registry=serve_registry)
