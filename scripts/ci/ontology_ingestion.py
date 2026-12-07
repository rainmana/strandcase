"""Build an ontology from documents and optionally a synced table through the owner's public APIs."""

from dataclasses import dataclass
from http.client import HTTPConnection
import json
import time
from urllib.parse import urlsplit

from scripts.ci import review_evidence, smoke_foundry_workspace as workspace
from scripts.ci.registry_connector import Registry, sync_registry

GOAL = ("Track which Lab sponsors which Observatory in the uploaded exhibit notes. "
        "Read the named labs and observatories from both documents, and record each sponsors "
        "relationship with its original quotation and the year when given.")


@dataclass(frozen=True)
class ExhibitNote:
    filename: str
    observatory: str
    quote: str
    text: str


CEDAR_QUOTE = "Alder Lab sponsors Cedar Observatory in 2027."
NOTES = (
    ExhibitNote("source.txt", "Birch Observatory", review_evidence.QUOTE, review_evidence.TEXT),
    ExhibitNote("funding-register.txt", "Cedar Observatory", CEDAR_QUOTE,
                "Grant register – archivist’s entry.\n" + CEDAR_QUOTE + "\nEnd of entry.\n"),
)


@dataclass(frozen=True)
class WorkspaceCase:
    workspace_id: str
    ontology_id: str
    document_set_id: str
    document_ids: dict[str, str]
    version_id: str
    load_id: str
    registry: Registry | None = None


class OwnerAPI:
    def __init__(self, port, token):
        self.port = port
        self.headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}

    def call(self, method, path, body=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=20)
        try:
            conn.request(method, path, None if body is None else json.dumps(body), self.headers)
            res = conn.getresponse()
            data = json.load(res)
            if not 200 <= res.status < 300:
                raise RuntimeError(f"{method} {path} returned HTTP {res.status}, API code {data.get('code')}")
            return data
        finally:
            conn.close()


def configure_model(api, ws, origin, model, timeout=180):
    # This acceptance flow uses only an explicit, local, keyless Ollama endpoint.
    url = urlsplit(origin)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or not url.port or
            url.username or url.password or url.query or url.fragment or url.path not in ("", "/")):
        raise ValueError("The test requires an HTTP origin on 127.0.0.1")
    path = f"/v1/workspaces/{ws}/foundry/ai"
    current = api.call("GET", path)["ai"]
    if current.get("active") or current.get("pending"):
        raise RuntimeError("Model setup requires a fresh workspace")
    settings = {
        "provider": {"ollama": {"baseUrl": origin, "contextTokens": 65536}},
        "models": {role: {"name": model, "free": {}} for role in ("draft", "ask", "extract", "verify")},
    }
    pending = api.call("PUT", path, settings)["ai"]["pending"]["id"]
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ai = api.call("GET", path)["ai"]
        active = ai.get("active") or {}
        if active.get("id") == pending:
            if active.get("probeState") != "FOUNDRY_AI_PROBE_STATE_PASSED":
                raise RuntimeError("The active model setting did not pass its probe")
            return
        failed = ai.get("lastFailed") or {}
        if failed.get("id") == pending:
            raise RuntimeError("The workspace model probe failed: " +
                               str(failed.get("probeFailure")) + " / " + str(failed.get("probeDetail")))
        time.sleep(0.5)
    raise TimeoutError("Timed out waiting for the workspace model probe")


def upload_notes(client, api, ws, notes):
    ontology = workspace.action(client, "create_ontology", "workspace:" + ws, {
        "name": "Observatory sponsorship", "database": {"name": "Observatory records", "slug": "observatory-records",
                                                        "project_name": "Exhibit investigation"},
    })["id"]
    target = f"ontology:{ws}/{ontology}"
    docset = workspace.action(client, "create_document_set", target, {"name": "Exhibit notes"})["id"]
    document_ids = {}
    for note in notes:
        doc, _ = workspace.upload_document(client, target, docset, note.text.encode("utf-8"), name=note.filename)
        path = f"/v1/workspaces/{ws}/foundry/documents/{doc}"
        completed = api.call("POST", path + ":complete", {})["document"]
        if (completed["id"] != doc or completed["setId"] != docset or completed["name"] != note.filename
                or completed["status"] != "uploaded" or api.call("GET", path + ":content").get("text") != note.text):
            raise RuntimeError(f"The completed upload differs from {note.filename}")
        document_ids[note.filename] = doc
    if len(set(document_ids.values())) != len(notes):
        raise RuntimeError("Each exhibit note must have a distinct document ID")
    return ontology, docset, document_ids


def upload(client, api, ws):
    # The portable draft adds its own PDF alongside the original exhibit note.
    ontology, docset, document_ids = upload_notes(client, api, ws, NOTES[:1])
    return ontology, docset, document_ids[NOTES[0].filename]


def generate_version(api, base, goal, docset, *, load, timeout, registry=None):
    connectors = {"connectorIds": [registry.connector_id]} if registry else {"noConnectors": True}
    generation = api.call("POST", base + ":generate", {
        "goal": goal, **connectors, "documentSetIds": [docset], "loadWhenReady": load,
    })["generation"]["id"]
    path = f"{base}/generations/{generation}"
    deadline = time.monotonic() + timeout
    answered = set()
    last = None
    while time.monotonic() < deadline:
        row = api.call("GET", path)["generation"]
        state = row["status"].removeprefix("ONTOLOGY_GENERATION_STATUS_")
        if state not in {"QUEUED", "RUNNING", "NEEDS_INPUT", "SUCCEEDED", "FAILED", "CANCELLED"}:
            raise RuntimeError("Ontology generation returned an unknown state")
        attempts = int(row.get("attempts", 0))
        if (state, attempts) != last:
            workspace.phase(f"Ontology generation {state} (attempts {attempts})")
            last = (state, attempts)
        if state == "SUCCEEDED":
            return generation, row["resultVersionId"]
        if state == "NEEDS_INPUT":
            round_id = row["questionRound"]
            if round_id not in answered:
                api.call("POST", path + ":answer", {"round": round_id, "useDefaults": True})
                answered.add(round_id)
        elif state not in ("QUEUED", "RUNNING"):
            raise RuntimeError(f"Ontology generation {generation} ended {state}")
        time.sleep(0.5)
    raise RuntimeError(f"Ontology generation did not finish within {timeout}s")


def generate_and_load(api, ws, ontology, docset, document_ids, timeout=420, *, registry=None):
    base = f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}"
    deadline = time.monotonic() + timeout
    goal = GOAL
    if registry:
        goal += " Map each registry lab by name and retain its ID and city from the synced table."
    _, version_id = generate_version(api, base, goal, docset, load=True, timeout=timeout, registry=registry)
    while time.monotonic() < deadline:
        loads = api.call("GET", base + "/loads").get("loads", [])
        load = next((r for r in loads if r["versionId"] == version_id), None)
        if load and load["status"] != "writing":
            if load["status"] != "ready" or not load.get("current"):
                raise RuntimeError(f"Native document load {load['id']} ended {load['status']}")
            result = api.call("GET", f"{base}/loads/{load['id']}")["load"]
            if not any(s.get("setId") == docset and s.get("routed") and s.get("read") == len(document_ids)
                       for s in result.get("documentSets", [])):
                raise RuntimeError("The generated version did not route and read every exhibit note")
            for filename, doc in document_ids.items():
                review_doc = api.call("GET", f"{base}/documents/{doc}")["document"]
                if review_doc["id"] != doc or (review_doc.get("extraction") or {}).get("status") != "extracted":
                    raise RuntimeError(f"{filename} has no successful extraction in the current load")
            return WorkspaceCase(ws, ontology, docset, document_ids, version_id, load["id"], registry)
        time.sleep(0.5)
    raise TimeoutError(f"Generated version {version_id} did not finish loading")


def prepare(client, backend_port, owner_token, model_url, model_name, registry_source=None):
    ws = workspace.tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
    api = OwnerAPI(backend_port, owner_token)
    configure_model(api, ws, model_url, model_name)
    ontology, docset, document_ids = upload_notes(client, api, ws, NOTES)
    registry = None
    if registry_source is not None:
        with registry_source as config:
            registry = sync_registry(client, api, ws, config)
        # From here on the agent can only use the snapshot copied into this workspace.
    return generate_and_load(api, ws, ontology, docset, document_ids, registry=registry)
