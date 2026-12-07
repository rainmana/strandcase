# SPDX-License-Identifier: Apache-2.0
"""A deterministic Ollama endpoint for one document and the real ontology agent's probe.

The agent owns the tools, document reads, ontology validation, extraction and graph writes.
Only model answers are synthetic. Unexpected prompts or schemas fail the acceptance test.
"""

import json
import re
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Thread


QUOTE = "Alder Lab sponsors Birch Observatory in 2026."


def draft_items(set_id, evidence_id):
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
    return [
        {
            "id": name, "toml": toml, "serves": [] if name == "cq.CQ1" else ["cq.CQ1"],
            "rationale": "The note states the relationship. The preview holds it for an analyst to review before publication.",
            "evidence_ids": [evidence_id],
        }
        for name, toml in items
    ]


def tool_data(content):
    # Tool results wrap untrusted JSON in a fresh <data-...> or <preview_extraction-...> tag.
    for line in content.splitlines():
        if line.startswith("{"):
            return json.loads(line)
    raise ValueError("agent did not return the expected tool result")


def draft_reply(messages):
    replies = {m["tool_name"]: m["content"] for m in messages if m["role"] == "tool"}
    if "list_sources" not in replies:
        return "list_sources", {}
    sources = tool_data(replies["list_sources"])["sources"]
    source, = (s for s in sources if s["route"] == "extraction")
    doc, = source["documents"]
    if "read_text" not in replies:
        return "read_text", {"source": source["set"], "doc": doc["doc"]}
    if "put_items" not in replies:
        content = replies["read_text"]
        evidence = re.match(r"Evidence (e\d+):", content)
        if not evidence or QUOTE not in tool_data(content)["text"]:
            raise ValueError("missing the cited field note")
        return "put_items", {"items": draft_items(source["set"], evidence[1])}
    if "applied" not in tool_data(replies["put_items"]):
        raise ValueError("agent rejected the fixture draft")
    if "preview_extraction" not in replies:
        return "preview_extraction", {"set": source["set"], "docs": 1}
    outcome = tool_data(replies["preview_extraction"])["counts"]["links"]["sponsors"]
    if outcome["held"] != 1 or outcome["accepted"] != 0:
        raise ValueError("expected one held sponsorship in the real preview")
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
        return "find_entities", {"by": "name", "type": "Observatory", "value": "Birch Observatory"}
    observatory, = tool_data(replies["find_entities"])["found"]
    if "get_entity" not in replies:
        return "get_entity", {"entity": observatory["entity"]}
    if "evidence" not in replies:
        incoming, = [group for group in tool_data(replies["get_entity"])["facts"]
                     if group["link"] == "sponsors" and group["end"] == "in"]
        sponsorship, = incoming["facts"]
        return "evidence", {"target": {"fact": sponsorship["fact"]}}

    result = replies["evidence"]
    evidence_id = re.match(r"(e\d+) ", result)
    item, = [entry for entry in tool_data(result)["evidence"] if QUOTE in entry["text"]["untrusted"].splitlines()]
    if not evidence_id:
        raise ValueError("the agent did not identify the retrieved evidence")
    return "answer", {
        "blocks": [{"para": "Alder Lab sponsors Birch Observatory [c1]."}],
        "citations": [{"marker": "c1", "evidence_id": evidence_id[1], "target": {"quote": item["quote"]}}],
    }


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
    if "entities" in schema:
        kinds = schema["entities"]["items"]["properties"]["type"]["enum"]
        if set(kinds) == {"Lab", "Observatory"} and QUOTE in user:
            entities = [
                {"name": name, "type": kind, "aliases": [], "descriptions": [], "identifiers": []}
                for kind, name in (("Lab", "Alder Lab"), ("Observatory", "Birch Observatory"))
            ]
            return "document.entities", {"entities": entities}
        if kinds == ["Customer"] and "ACME-0042" in user:
            return "probe.extract", {"entities": [{"name": "Acme Corp", "type": "Customer", "aliases": ["Acme"],
                                                  "descriptions": [], "identifiers": [{"prop": "account_id", "value": "ACME-0042"}]}]}

    if "facts" in schema and QUOTE in user:
        # Roster IDs are assigned by the agent. Return only IDs appearing in this actual request.
        subject = re.search(r'^- (E\d+) Lab "Alder Lab"$', user, re.M)
        obj = re.search(r'^- (E\d+) Observatory "Birch Observatory"$', user, re.M)
        if subject and obj and "sponsors" in schema["facts"]["items"]["properties"]["link"]["enum"]:
            fact = {"link": "sponsors", "subject": subject[1], "object": obj[1], "quote": QUOTE}
            return "document.fact", {"facts": [fact], "unmatched": []}

    if "judgements" in schema and '<claim id="C1">' in user:
        if QUOTE in user and "Relationship: sponsors" in user:
            # The agent interprets this confidence and persists the held review.
            return "document.verify", {"judgements": [{"claim": "C1", "probability": 0.70}]}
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
            missing = {"document.entities", "document.fact", "document.verify"}.difference(calls)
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
