"""Acceptance fixture for a cited held claim in a disposable native Foundry workspace."""

import contextlib
import hashlib
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import threading

from native.smoke import request

MODEL = "fixture-jev"
LINK = "sponsors"
QUOTE = "Alder Lab sponsors Birch Observatory in 2026."
TEXT = "Exhibit A – field note.\n" + QUOTE + "\nUnrelated private appendix.\n"
START = TEXT.encode().index(QUOTE.encode())
END = START + len(QUOTE.encode())
STATEMENT = {"subject": {"type": "Lab", "name": "Alder Lab"},
             "object": {"type": "Observatory", "name": "Birch Observatory"}, "props": {"year": 2026}}
STORED = json.dumps(STATEMENT, separators=(",", ":"))
STATEMENT_HASH = hashlib.sha256((LINK + "\x1f" + STORED).encode()).hexdigest()
QUOTE_HASH = hashlib.sha256(QUOTE.encode()).hexdigest()
CLAIM_KEY = hashlib.sha256(b"Strandcase synthetic held claim").hexdigest()
VERSION = "01K00000000000000000000001"
LOAD = "01K00000000000000000000002"
REVIEW = "fixture-held-sponsorship"
RULE = "/v1/strandcase/review-evidence"


def require(ok, detail):
    if not ok:
        raise RuntimeError("Cited review: " + detail)


class Site:
    """Use the same-origin site proxy, with the CSRF handshake used in the browser."""

    def __init__(self):
        self.headers = {"Host": "localhost:3000", "Origin": "http://localhost:3000"}
        conn = HTTPConnection("127.0.0.1", 3000, timeout=10)
        try:
            conn.request("GET", "/papi/csrf", headers=self.headers)
            response = conn.getresponse()
            require(response.status == 200, "owner site refused the CSRF handshake")
            token = json.load(response)["token"]
            cookie = (response.getheader("Set-Cookie") or "").split(";", 1)[0]
            require(cookie.startswith("foundry-csrf="), "site omitted the owner CSRF cookie")
            self.headers.update({"Cookie": cookie, "x-helix-csrf": token, "Content-Type": "application/json"})
        finally:
            conn.close()

    def call(self, path, payload=None, status=200):
        code, body = request(3000, "/papi" + path, None if payload is None else json.dumps(payload), self.headers)
        require(code == status, f"{'GET' if payload is None else 'POST'} {path} returned {code}, expected {status}")
        return json.loads(body)


@contextlib.contextmanager
def provider():
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            size = int(self.headers.get("Content-Length", "0"))
            valid = self.path == "/check" and not self.headers.get("Authorization") and 0 < size <= 65536
            wire = json.loads(self.rfile.read(size)) if valid else {}
            server.requests.append(wire)
            response = {"answers": {"verdict": {"type": "choice", "choice": server.verdict, "confidence": 0.98}}}
            data = json.dumps(response).encode()
            self.send_response(200 if valid else 400)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.requests = []
        server.verdict = "insufficient"
        server.flags = ["--decision-provider", "compatible", "--decision-model", MODEL,
                        "--decision-endpoint", f"http://127.0.0.1:{server.server_port}/check"]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


class Store:
    def __init__(self, mysql, directory, pids, env):
        # Select the mysqld this test's supervisor owns by its disposable datadir.
        # Use its private socket/config. No password is passed on the command line.
        for pid in pids:
            try:
                args = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            except (PermissionError, FileNotFoundError, ProcessLookupError):
                continue
            if f"--datadir={directory / 'mysql'}".encode() in args:
                socket = Path(next(a for a in args if a.startswith(b"--socket="))[9:].decode())
                break
        else:
            raise RuntimeError("Cited review: failed to locate the supervised disposable MySQL")
        self.command = [str(mysql or "mysql"), "--defaults-file=" + str(socket.parent / "mysql-client.cnf"),
                        "--protocol=socket", "--socket=" + str(socket), "--database=foundry",
                        "--batch", "--skip-column-names"]
        self.env = env

    def sql(self, query):
        result = subprocess.run(self.command, input=query, text=True, capture_output=True,
                                env=self.env, timeout=15)
        require(result.returncode == 0, "disposable MySQL query failed")
        return result.stdout.strip()


def seed(store, ws, ontology, doc, docset):
    # Fixture IDs come only from Foundry. Hex literals keep the JSON bytes out
    # of MySQL escape processing. Model the completed extraction boundary while
    # using the real uploaded document, generated by the ordinary MCP API.
    require(all(re.fullmatch("[0-9A-HJKMNP-TV-Z]{26}", value, re.I) for value in (ws, ontology, doc, docset)),
            "unexpected ID format in the local fixture")
    schema = '[types.Lab]\n[types.Observatory]\n[links.sponsors]\nfrom="Lab"\nto="Observatory"\n'
    definition = json.dumps({"format": "agent_bundle", "ontology_toml": schema, "mappings_toml": ""})
    store.sql(f"""
START TRANSACTION;
INSERT INTO foundry_ontology_versions (id, workspace_id, ontology_id, version, format, definition, source, document_set_ids)
VALUES ('{VERSION}', '{ws}', '{ontology}', 1, 'agent_bundle', CONVERT(0x{definition.encode().hex()} USING utf8mb4), 'manual', JSON_ARRAY('{docset}'));
INSERT INTO foundry_loads (id, workspace_id, ontology_id, version_id, status, finished_at)
VALUES ('{LOAD}', '{ws}', '{ontology}', '{VERSION}', 'ready', NOW(6));
UPDATE foundry_ontologies SET current_load_id='{LOAD}', current_version_id='{VERSION}' WHERE id='{ontology}';
UPDATE foundry_documents SET status='uploaded', uploaded_at=NOW(6) WHERE id='{doc}' AND workspace_id='{ws}';
INSERT INTO foundry_load_extractions (load_id, document_id, ontology_id, workspace_id, job_id, status, sections, reviews)
VALUES ('{LOAD}', '{doc}', '{ontology}', '{ws}', '{LOAD}', 'extracted', 1, 1);
COMMIT;
""")
    tenant = store.sql(f"SELECT tenant_id FROM foundry_ontologies WHERE id='{ontology}'")
    query = """CREATE (:FoundryReview {foundry_load:$load,review_key:$review,reason:'unverified',
                   doc_id:$doc,section:0,start:$start,end:$end,quote:$quote,claim_key:$claim,
                   suggested_link:$link,statement:$statement})
              -[:FOUNDRY_FROM_SECTION {foundry_load:$load}]->
              (:FoundrySection {foundry_load:$load,ordinal:0,text:$text})
              -[:FOUNDRY_IN_DOCUMENT {foundry_load:$load}]->
              (:FoundryDocument {foundry_load:$load,doc_id:$doc})"""
    params = {"load": LOAD, "review": REVIEW, "doc": doc, "start": START, "end": END, "quote": QUOTE,
              "claim": CLAIM_KEY, "link": LINK, "statement": STORED, "text": TEXT}
    code, _ = request(16969, "/v2/cypher", json.dumps({"query": query, "parameters": params}),
                      {"Content-Type": "application/json", "X-Helix-Tenant-ID": tenant,
                       "X-Helix-Await-Durable": "true"})
    require(code == 200, f"native tenant graph refused the held-claim fixture ({code})")


def selector(ws, ontology):
    return {"workspaceId": ws, "ontologyId": ontology, "loadId": LOAD, "reviewId": REVIEW,
            "statementHash": STATEMENT_HASH, "quoteHash": QUOTE_HASH}


def check_disabled(site, ws, ontology, backend_port, receiver):
    code, _ = request(backend_port, RULE)
    require(code == 401, f"direct endpoint accepted an unauthenticated status request ({code})")
    require(site.call(RULE) == {"configured": False}, "workspace enabled inference without configuration")
    site.call(RULE, {**selector(ws, ontology), "provider": "compatible", "model": MODEL, "routeId": "0" * 32}, 503)
    require(not receiver.requests, "unconfigured workspace contacted a provider")


def decisions(site, ws, ontology):
    return site.call(f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}/review-decisions").get("decisions", [])


def unchanged(site, store, ws, ontology):
    require(not decisions(site, ws, ontology), "advice made a decision visible")
    count = store.sql(f"""SELECT
(SELECT COUNT(*) FROM foundry_review_decisions WHERE ontology_id='{ontology}') +
(SELECT COUNT(*) FROM foundry_load_decisions WHERE load_id='{LOAD}') +
(SELECT COUNT(*) FROM foundry_load_jobs WHERE load_id='{LOAD}' AND kind='resend')""")
    require(count == "0", "advice wrote an analyst decision or scheduled a graph change")


def check_configured(site, store, ws, ontology, doc, receiver, backend_port, owner_token):
    # The site renders a materialized card index. Read the original held review
    # directly by key so this fixture does not depend on the indexer's schedule.
    code, raw = request(backend_port, f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}/reviews?reviewKeys={REVIEW}",
                        headers={"Authorization": "Bearer " + owner_token})
    require(code == 200, f"original owner review lookup returned {code}")
    original = json.loads(raw)
    card, = original["reviews"]
    require(original["loadId"] == LOAD and card["reviewKey"] == REVIEW and card["reason"] == "unverified"
            and card["docId"] == doc and card["quote"] == QUOTE and card["statementHash"] == STATEMENT_HASH,
            "the original Foundry review card does not match the seeded claim and citation")
    status = site.call(RULE)
    provider_name = f"compatible (http://127.0.0.1:{receiver.server_port})"
    require(status["configured"] and status["provider"] == provider_name and status["model"] == MODEL,
            "site did not disclose the configured recipient")
    target = {key: status[key] for key in ("model", "provider", "routeId")}
    body = {"workspaceId": ws, "ontologyId": ontology, "loadId": original["loadId"], "reviewId": card["reviewKey"],
            "statementHash": card["statementHash"], "quoteHash": hashlib.sha256(card["quote"].encode()).hexdigest(), **target}
    for key in ("loadId", "statementHash", "quoteHash", "routeId"):
        moved = ("1" if body[key][0] == "0" else "0") + body[key][1:]
        site.call(RULE, {**body, key: moved}, 409)
    require(not receiver.requests, "stale analyst preview was sent to the provider")

    citation = {"documentId": doc, "section": 0, "start": START, "end": END, "quote": QUOTE}
    for count, verdict in enumerate(("insufficient", "supported"), start=1):
        receiver.verdict = verdict
        result = site.call(RULE, body)
        require(len(receiver.requests) == count, "expected exactly one request per explicit assessment")
        require(result.get("verdict") == verdict and result.get("provider") == provider_name
                and result.get("model") == MODEL and result["loadId"] == LOAD and result["reviewId"] == REVIEW
                and result.get("statementHash") == STATEMENT_HASH
                and all(result["citation"].get(k) == v for k, v in citation.items()), "verdict or citation mismatch")
        wire = receiver.requests[-1]
        require(wire.get("model") == MODEL and set(wire.get("questions", {})) == {"verdict"},
                "model fixture received the wrong request")
        state = wire["state"]
        require(state["quote"] == QUOTE and state["relationship"] == LINK and state["statement"] == STATEMENT
                and set(state) == {"statement", "relationship", "quote"}, "model received the wrong evidence")
        unchanged(site, store, ws, ontology)

    # Follow the approved owner's document route back to actual S3 content.
    source = site.call(f"/v1/workspaces/{ws}/foundry/documents/{doc}:content")["text"]
    require(source == TEXT and source.encode()[START:END].decode() == QUOTE, "citation failed to open its original bytes")
    return body


def settle(site, store, ws, ontology, doc):
    path = f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}/reviews/{REVIEW}:settle"
    saved = site.call(path, {"decision": {"release": {"statementHash": STATEMENT_HASH}}})["decision"]
    owner = site.call("/v1/whoami")["user"]["id"]
    require(saved["kind"] == "release" and saved["decidedByUserId"] == owner and saved["docId"] == doc
            and saved["statementHash"] == STATEMENT_HASH and saved["applied"]["status"] == "pending",
            "explicit approval did not return a pending release for its reviewer")
    bundle = store.sql(f"""SELECT d.id, l.applied_status FROM foundry_review_decisions d
JOIN foundry_load_decisions l ON l.id=d.id AND l.load_id='{LOAD}' WHERE d.ontology_id='{ontology}'""")
    require(bundle == saved["id"] + "\tpending", "approval was not recorded as pending in the current load")
    return saved["id"]


def verify_saved(site, ws, ontology, decision_id):
    rows = decisions(site, ws, ontology)
    require(len(rows) == 1 and rows[0]["id"] == decision_id and rows[0]["statementHash"] == STATEMENT_HASH
            and rows[0]["kind"] == "release" and rows[0]["applied"]["status"] in {"pending", "unconfirmed", "refused"},
            "review history lost or incorrectly marked the human approval as materialized")
