# SPDX-License-Identifier: Apache-2.0
"""A deterministic Ollama endpoint for two source documents and the real ontology agent's probe.

The agent owns the tools, document reads, ontology validation, extraction and graph writes.
Only model answers are synthetic. Unexpected prompts or schemas fail the acceptance test.
"""

import json
import re
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread

from scripts.ci.ontology_ingestion import NOTES

QUOTE = NOTES[0].quote


def draft_items(set_id, evidence_ids, registry=None):
    route = (
        f'[extractions.sponsorships]\ndocuments = [{json.dumps(set_id)}]\nlinks = ["sponsors"]\n'
        "[extractions.sponsorships.types.Lab]\ncreate = true\n"
        "[extractions.sponsorships.types.Observatory]\ncreate = true"
    )
    items = [
        ("cq.CQ1", 'cq.CQ1 = { question = "Which labs sponsor which observatories?", path = ["Lab", "sponsors>", "Observatory"] }'),
        ("type.Lab", '[types.Lab]\ndescription = "A research laboratory."'),
        ("type.Observatory", '[types.Observatory]\ndescription = "An observing institution."'),
        ("link.sponsors", '[links.sponsors]\nfrom = "Lab"\nto = "Observatory"\ndescription = "A lab sponsors an observatory."'),
        ("extraction.sponsorships", route),
    ]
    proposed = [
        {
            "id": name, "toml": toml, "serves": [] if name == "cq.CQ1" else ["cq.CQ1"],
            "rationale": "Each note states a sponsorship. The preview holds both for an analyst to review.",
            "evidence_ids": evidence_ids,
        }
        for name, toml in items
    ]
    if registry:
        source_id, row_evidence = registry
        lab = next(item for item in proposed if item["id"] == "type.Lab")
        lab["toml"] += '\nprops = { registry_id = "string", city = "string" }'
        lab["rationale"] = "Both documents name the lab. Its registry row gives its identifier and city."
        lab["evidence_ids"] = [*evidence_ids, row_evidence]
        proposed.append({
            "id": "mapping.labs",
            "toml": (f'[mappings.labs]\nsource = {json.dumps(source_id)}\nrow_key = ["lab_id"]\n'
                     '[mappings.labs.bind.lab]\ntype = "Lab"\nname = "name"\n'
                     'props = { registry_id = "lab_id", city = "city" }\nmissing = "create"'),
            "serves": ["cq.CQ1"], "evidence_ids": [row_evidence],
            "rationale": "The registry identifies a lab by its row key and records its city.",
        })
    return proposed


def tool_data(content):
    # Tool results wrap untrusted JSON in a fresh <data-...> or <preview_extraction-...> tag.
    for line in content.splitlines():
        if line.startswith("{"):
            return json.loads(line)
    raise ValueError("agent did not return the expected tool result")


def tool_results(messages, name):
    return [m["content"] for m in messages if m["role"] == "tool" and m["tool_name"] == name]


def draft_reply(messages):
    replies = {m["tool_name"]: m["content"] for m in messages if m["role"] == "tool"}
    if "list_sources" not in replies:
        return "list_sources", {}
    sources = tool_data(replies["list_sources"])["sources"]
    tables = [s for s in sources if isinstance(s["route"], dict) and s["source"] != "foundry_enrichment"]
    registry = None
    if tables:
        table, = tables
        obj, = table["objects"]
        if obj["object"] != "file" or not {"lab_id", "name", "city"} <= {f["field"] for f in obj["fields"]}:
            raise ValueError("expected the staged lab registry table")
        if "sample_rows" not in replies:
            return "sample_rows", {"source": table["source"], "object": obj["object"],
                                   "fields": ["lab_id", "name", "city"], "n": 2}
        sample = replies["sample_rows"]
        evidence = re.match(r"Evidence (e\d+):", sample)
        sample_data = tool_data(sample)
        fields = [f["field"] for f in sample_data["fields"]]
        rows = [dict(zip(fields, row, strict=True)) for row in sample_data["rows"]]
        expected = {"lab_id": "LAB-001", "name": "Alder Lab", "city": "Northport"}
        decoy = {"lab_id": "LAB-002", "name": "Spruce Lab", "city": "Westport"}
        if not evidence or len(rows) != 2 or expected not in rows or decoy not in rows:
            raise ValueError("the sampled registry does not contain the two expected records")
        registry = table["source"], evidence[1]
    source, = (s for s in sources if s["route"] == "extraction")
    docs = {doc["title"]: doc["doc"] for doc in source["documents"]}
    if set(docs) != {note.filename for note in NOTES}:
        raise ValueError("expected both uploaded notes in the selected document set")
    if "put_items" not in replies:
        reads = {tool_data(content)["doc"]: content for content in tool_results(messages, "read_text")}
        evidence_ids = []
        for note in NOTES:
            alias = docs[note.filename]
            if alias not in reads:
                return "read_text", {"source": source["set"], "doc": alias}
            content = reads[alias]
            evidence = re.match(r"Evidence (e\d+):", content)
            if not evidence or note.quote not in tool_data(content)["text"]:
                raise ValueError("the document read did not contain its source passage")
            evidence_ids.append(evidence[1])
        if len(set(evidence_ids)) != len(NOTES):
            raise ValueError("the two document reads did not return distinct evidence IDs")
        return "put_items", {"items": draft_items(source["set"], evidence_ids, registry)}
    if "applied" not in tool_data(replies["put_items"]):
        raise ValueError("agent rejected the fixture draft")
    if registry and "dry_run" not in replies:
        return "dry_run", {"scope": {"connected": {"seed_type": "Lab", "seeds": 2}}}
    if registry:
        mapped, = tool_data(replies["dry_run"])["mappings"]
        if (mapped["mapping"] != "labs" or mapped["rows"] != 2
                or mapped["entities"]["Lab"].get("created") != 2):
            raise ValueError("the draft did not map both registry records to labs")
    if "preview_extraction" not in replies:
        return "preview_extraction", {"set": source["set"], "docs": len(NOTES)}
    outcome = tool_data(replies["preview_extraction"])["counts"]["links"]["sponsors"]
    if outcome["held"] != len(NOTES) or outcome["accepted"] != 0:
        raise ValueError("expected both sponsorships to be held in the real preview")
    if "check_draft" not in replies:
        return "check_draft", {}
    check = tool_data(replies["check_draft"])
    if not check["clean"]:
        findings = [finding["id"] for finding in check["open"]]
        if findings != ["extraction.sponsorships#preview_none_written"]:
            raise ValueError("unexpected draft finding")
        return "check_draft", {"acknowledge": findings}
    return "finish", {"summary": "Document sponsorship draft."}


def cited_ask_reply(messages):
    replies = {m["tool_name"]: m["content"] for m in messages if m["role"] == "tool"}
    if "find_entities" not in replies:
        return "find_entities", {"by": "name", "type": "Lab", "value": "Alder Lab"}
    lab, = tool_data(replies["find_entities"])["found"]
    if "get_entity" not in replies:
        return "get_entity", {"entity": lab["entity"]}
    details = tool_data(replies["get_entity"])
    outgoing, = [group for group in details["facts"]
                 if group["link"] == "sponsors" and group["end"] == "out"]
    evidence = [(tool_data(content), content) for content in tool_results(messages, "evidence")]
    blocks, citations = [], []
    for i, note in enumerate(NOTES, start=1):
        sponsorship, = [row for row in outgoing["facts"] if row["other"]["type"] == "Observatory"
                        and note.observatory.casefold() in row["other"]["name"]["untrusted"].casefold().splitlines()]
        fact = sponsorship["fact"]
        matches = [(data, content) for data, content in evidence if data["of"].get("fact") == fact]
        if not matches:
            return "evidence", {"target": {"fact": fact}}
        (data, content), = matches
        evidence_id = re.match(r"(e\d+) ", content)
        item, = [entry for entry in data["evidence"] if note.quote in entry["text"]["untrusted"].splitlines()]
        if not evidence_id:
            raise ValueError("the agent did not identify the retrieved evidence")
        marker = f"c{i}"
        citations.append({"marker": marker, "evidence_id": evidence_id[1], "target": {"quote": item["quote"]}})
        blocks.append({"para": f"Alder Lab sponsors {note.observatory} [{marker}]."})
    cities = [p for p in details.get("props", []) if p["prop"] == "city"]
    if cities and any(m["role"] == "user" and "registry" in m["content"].lower() for m in messages):
        matches = [(data, content) for data, content in evidence if data["of"].get("entity") == lab["entity"]]
        if not matches:
            return "evidence", {"target": {"entity": lab["entity"]}, "prop": "city"}
        (data, content), = matches
        row, = [entry["row"] for entry in data["evidence"] if "row" in entry]
        evidence_id = re.match(r"(e\d+) ", content)
        city, = cities
        if not evidence_id or {"row": row} not in city["evidence"]:
            raise ValueError("the lab's city or its row evidence is missing")
        marker = f"c{len(citations) + 1}"
        citations.append({"marker": marker, "evidence_id": evidence_id[1], "target": {"row": row}})
        blocks.append({"para": f"The registry lists Alder Lab in {city['value']} [{marker}]."})
    return "answer", {"blocks": blocks, "citations": citations}


def model_reply(body):
    messages = body["messages"]
    system, user = messages[0]["content"], messages[-1]["content"]
    tools = {t["function"]["name"] for t in body.get("tools", [])}
    if (tools == {"record_word"} and system == "You check that tool calls work. Answer only by calling the tool."
            and user == 'Call record_word with the word "ready".'
            and body.get("stream") is True and body.get("options", {}).get("num_predict") == 8192):
        return "assistant.check_tools", ("record_word", {"word": "ready"})
    if system.startswith("This is a test of tool calling."):
        for message in messages:
            if message["role"] == "tool" and message.get("tool_name") in {"get_draft", "describe_type"}:
                return "probe.followup." + message["tool_name"], "done"
        if "Call `get_draft`" in system and "get_draft" in tools:
            return "probe.draft", ("get_draft", {"items": ["type.Plane", "mapping.planes"]})
        if "Call `describe_type`" in system and "describe_type" in tools:
            return "probe.ask", ("describe_type", {"type": "Customer"})

    schema = body.get("format", {}).get("properties", {})
    note = next((source for source in NOTES if source.quote in user), None)
    if "entities" in schema:
        kinds = schema["entities"]["items"]["properties"]["type"]["enum"]
        if set(kinds) == {"Lab", "Observatory"} and note is not None:
            entities = [
                {"name": name, "type": kind, "aliases": [], "descriptions": [], "identifiers": []}
                for kind, name in (("Lab", "Alder Lab"), ("Observatory", note.observatory))
            ]
            return "document.entities." + note.filename, {"entities": entities}
        if kinds == ["Customer"] and "ACME-0042" in user:
            return "probe.extract", {"entities": [{"name": "Acme Corp", "type": "Customer", "aliases": ["Acme"],
                                                  "descriptions": [], "identifiers": [{"prop": "account_id", "value": "ACME-0042"}]}]}

    if "facts" in schema and note is not None:
        # Roster IDs are assigned by the agent. Return only IDs appearing in this actual request.
        subject = re.search(r'^- (E\d+) Lab "Alder Lab"$', user, re.M)
        obj = re.search(rf'^- (E\d+) Observatory "{re.escape(note.observatory)}"$', user, re.M)
        if subject and obj and "sponsors" in schema["facts"]["items"]["properties"]["link"]["enum"]:
            fact = {"link": "sponsors", "subject": subject[1], "object": obj[1], "quote": note.quote}
            return "document.fact." + note.filename, {"facts": [fact], "unmatched": []}

    if "judgements" in schema and '<claim id="C1">' in user:
        if note is not None and "Relationship: sponsors" in user:
            # The agent interprets this confidence and persists the held review.
            return "document.verify." + note.filename, {"judgements": [{"claim": "C1", "probability": 0.70}]}
        if "Acme Corp" in user and "industry is rockets" in user:
            return "probe.verify", {"judgements": [{"claim": "C1", "probability": 0.98}]}

    if not tools and not schema and "<goal>" in user:
        return "title", "Observatory sponsorship records"
    if {"list_sources", "put_items", "check_draft", "finish"} <= tools:
        reply = draft_reply(messages)
        return "draft." + reply[0], reply
    if {"find_entities", "get_entity", "evidence", "answer"} <= tools:
        reply = cited_ask_reply(messages)
        return "ask." + reply[0], reply
    raise ValueError("unexpected model request")


class OntologyModelFixture:
    model = "strandcase-fixture:local"

    chat_reply = staticmethod(model_reply)

    def __init__(self, port=0):
        self.calls = []
        self.port = port
        self.allow_ask_reply = Event()
        self.allow_ask_reply.set()

    @contextmanager
    def pause_ask(self):
        """Hold the first Ask model reply so the client can observe a live task."""
        self.allow_ask_reply.clear()
        try:
            yield
        finally:
            self.allow_ask_reply.set()

    def verify_role_calls(self):
        """Require the actual agent's role probes, draft preview and subsequent load."""
        expected = {
            "probe.draft", "probe.ask", "probe.followup.get_draft", "probe.followup.describe_type",
            "probe.extract", "probe.verify", "assistant.check_tools", "title", "draft.list_sources", "draft.read_text",
            "draft.put_items", "draft.preview_extraction", "draft.check_draft", "draft.finish",
        }
        missing = expected.difference(self.calls)
        if missing or "unexpected" in self.calls:
            raise AssertionError(f"Ontology model calls missing {sorted(missing)} or unexpected: {self.calls}")
        finish = self.calls.index("draft.finish")
        for phase, calls in (("preview", self.calls[:finish]), ("load", self.calls[finish + 1:])):
            required = {f"document.{role}.{note.filename}" for note in NOTES for role in ("entities", "fact", "verify")}
            missing = required.difference(calls)
            if missing:
                raise AssertionError(f"Agent {phase} missed model calls {sorted(missing)}: {calls}")

    def __enter__(self):
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def respond(self):
                try:
                    size = int(self.headers.get("Content-Length", 0))
                    if not 0 <= size <= 2 << 20:
                        raise ValueError("unexpected fixture request size")
                    body = json.loads(self.rfile.read(size) or b"{}")
                    reply = fixture.reply(self.path, body)
                    if self.path == "/api/chat" and body.get("stream") is True:
                        # Ollama writes NDJSON. The Assistant consumes tool_calls and then a final
                        # usage chunk; the ontology agent's own role probes are non-streaming.
                        chunk = {"model": fixture.model, "message": reply.pop("message"), "done": False}
                        raw = (json.dumps(chunk) + "\n" + json.dumps(reply) + "\n").encode()
                        content_type = "application/x-ndjson"
                    else:
                        raw = json.dumps(reply).encode()
                        content_type = "application/json"
                    self.send_response(200)
                except (ValueError, KeyError, TypeError, IndexError):
                    fixture.calls.append("unexpected")
                    self.send_response(400)
                    raw = b'{"error":"unsupported ontology fixture request"}'
                    content_type = "application/json"
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            do_GET = do_POST = respond

        self.server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        return self

    def __exit__(self, *_):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def reply(self, path, body):
        if path == "/api/tags":
            return {"models": [{"model": self.model, "name": self.model, "digest": "1" * 64, "size": 128}]}
        if path == "/api/version":
            return {"version": "0.14.0"}
        if body.get("model") != self.model:
            raise ValueError("unexpected fixture model")
        if path == "/api/show":
            return {"capabilities": ["completion", "tools", "thinking"], "details": {"family": "qwen3", "families": ["qwen3"]},
                    "model_info": {"general.architecture": "qwen3", "qwen3.context_length": 65536}}
        if path != "/api/chat":
            raise ValueError("unexpected fixture route")
        kind, answer = self.chat_reply(body)
        self.calls.append(kind)
        if kind == "ask.find_entities" and not self.allow_ask_reply.wait(timeout=45):
            raise ValueError("timed out waiting for the client's Ask task check")
        message = {"role": "assistant", "content": ""}
        if isinstance(answer, tuple):
            name, args = answer
            message["tool_calls"] = [{"function": {"name": name, "arguments": args}}]
        else:
            message["content"] = answer if isinstance(answer, str) else json.dumps(answer)
        return {"model": self.model, "message": message, "done": True, "done_reason": "stop", "eval_count": 5, "prompt_eval_count": 13}
