#!/usr/bin/env python3
"""Read-only probe for the pinned local Foundry MCP owner interface."""

import argparse
import http.client
import json
import os
import sys
from urllib.parse import urlsplit


CLIENT = {"name": "strandcase-parity", "version": "1"}
TASKS = "io.modelcontextprotocol/tasks"
ANSWER = "ui://helix-foundry/answer"
ANSWER_MIME = "text/html;profile=mcp-app"
MAX_REPLY = 16 * 1024 * 1024

# Foundry 17144c4, local owner, default configuration (automations enabled).
REQUIRED = {
    "helix_list_workspaces", "helix_list_projects", "helix_list_databases",
} | {
    "helix_foundry_" + suffix for suffix in (
        "list_ontologies", "get_ontology", "get_version", "get_context", "read_guide",
        "get_generation", "get_load", "list_documents", "list_connectors",
        "list_connector_kinds", "get_sync", "get_ai_settings", "get_assistant_runtime",
        "list_dashboards", "get_dashboard", "preview_dashboard_tile", "list_workflows",
        "get_workflow", "list_workflow_runs", "get_workflow_run", "connect", "read_graph",
        "ask", "get_question", "list_questions", "cancel_question", "list_reviews",
        "list_review_decisions", "create_use_case", "list_use_cases", "start_use_case_run",
        "finish_use_case_run", "get_use_case_run", "prepare_operation", "execute_operation",
        "complete_document_upload",
    )
}


class ProbeError(Exception):
    pass


def read_response(response, request_id):
    """Return the JSON-RPC response to this request, ignoring SSE heartbeats/notifications."""
    media = (response.getheader("Content-Type") or "").split(";", 1)[0].lower().strip()
    if media == "application/json":
        raw = response.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ProbeError("JSON response exceeded the size limit")
        message = json.loads(raw)
    elif media == "text/event-stream":
        data = []
        remaining = MAX_REPLY
        while True:
            raw = response.readline(remaining + 1)
            if not raw or len(raw) > remaining:
                raise ProbeError("SSE response ended or exceeded the limit before its result")
            remaining -= len(raw)
            line = raw.decode("utf-8").rstrip("\r\n")
            if line.startswith("data:"):
                data.append(line[5:].removeprefix(" "))
            elif not line and data:
                message = json.loads("\n".join(data))
                if isinstance(message, dict) and message.get("id") == request_id:
                    break
                data.clear()
    else:
        raise ProbeError("expected JSON or an SSE response")
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or message.get("id") != request_id:
        raise ProbeError("invalid JSON-RPC response or mismatched request id")
    if "error" in message or not isinstance(message.get("result"), dict):
        raise ProbeError("server returned a JSON-RPC error or missing result")
    return message["result"]


class FoundryClient:
    def __init__(self, url, token):
        parts = urlsplit(url)
        if (parts.scheme not in ("http", "https") or parts.hostname not in ("localhost", "127.0.0.1", "::1")
                or parts.path != "/mcp" or parts.username is not None or parts.password is not None
                or parts.query or parts.fragment):
            raise ProbeError("use a loopback http(s) URL with path /mcp and no URL credentials")
        self.connection = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
        self.host, self.port = parts.hostname, parts.port
        self.token = token
        self.session = None
        self.version = None
        self.next_id = 1

    def check_anonymous_access(self):
        conn = self.connection(self.host, self.port, timeout=10)
        try:
            conn.request("GET", "/mcp", headers={"Accept": "text/event-stream"})
            if conn.getresponse().status != 401:
                raise ProbeError("the local owner endpoint must return HTTP 401 without a bearer")
        finally:
            conn.close()

    def call(self, method, params=None, *, notification=False, modern=False):
        params = dict(params or {})
        headers = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json",
                   "Authorization": "Bearer " + self.token}
        if modern:
            # The 2026-07-28 protocol sends client capabilities with each stateless request.
            version = "2026-07-28"
            headers.update({"MCP-Protocol-Version": version, "Mcp-Method": method})
            if method == "tools/call":
                headers["Mcp-Name"] = params["name"]
            params["_meta"] = {
                "io.modelcontextprotocol/protocolVersion": version,
                "io.modelcontextprotocol/clientInfo": CLIENT,
                "io.modelcontextprotocol/clientCapabilities": {"extensions": {TASKS: {}}},
            }
        else:
            if self.session:
                headers["Mcp-Session-Id"] = self.session
            if self.version:
                headers["MCP-Protocol-Version"] = self.version
        envelope = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notification:
            envelope["id"] = self.next_id
            self.next_id += 1
        conn = self.connection(self.host, self.port, timeout=15)
        try:
            conn.request("POST", "/mcp", json.dumps(envelope).encode(), headers)
            response = conn.getresponse()
            if notification and response.status == 202:
                return
            if response.status != 200 or notification:
                raise ProbeError(f"{method} returned HTTP {response.status}")
            if method == "initialize":
                self.session = response.getheader("Mcp-Session-Id")
            return read_response(response, envelope["id"])
        finally:
            conn.close()

    def list_items(self, kind, key):
        items = {}
        seen = set()
        params = {}
        while True:
            result = self.call(f"{kind}/list", params)
            if not isinstance(result.get(kind), list):
                raise ProbeError(f"invalid {kind}/list result")
            for item in result[kind]:
                if not isinstance(item, dict) or not isinstance(item.get(key), str) or item[key] in items:
                    raise ProbeError(f"malformed or duplicate {kind} entry")
                items[item[key]] = item
            cursor = result.get("nextCursor")
            if cursor is None:
                return items
            if not isinstance(cursor, str) or not cursor or cursor in seen or len(seen) >= 1024:
                raise ProbeError(f"invalid or repeating {kind} pagination cursor")
            seen.add(cursor)
            params = {"cursor": cursor}


def check(client):
    client.check_anonymous_access()
    version = "2025-03-26"
    hello = client.call("initialize", {"protocolVersion": version, "clientInfo": CLIENT, "capabilities": {}})
    if hello.get("protocolVersion") != version:
        raise ProbeError("upstream's 2025-03-26 initialization contract is missing")
    client.version = version
    client.call("notifications/initialized", notification=True)
    tools = client.list_items("tools", "name")
    missing = REQUIRED - tools.keys()
    if missing:
        raise ProbeError("missing upstream tools: " + ", ".join(sorted(missing)))
    for name in ("helix_foundry_ask", "helix_foundry_get_question"):
        if tools[name].get("_meta", {}).get("ui", {}).get("resourceUri") != ANSWER:
            raise ProbeError(f"{name} lacks the upstream answer view")
    resources = client.list_items("resources", "uri")
    if resources.get(ANSWER, {}).get("mimeType") != ANSWER_MIME:
        raise ProbeError("the upstream MCP Apps answer resource is missing")
    contents = client.call("resources/read", {"uri": ANSWER}).get("contents")
    if not isinstance(contents, list) or not any(
        isinstance(item, dict) and item.get("uri") == ANSWER and item.get("mimeType") == ANSWER_MIME
        and isinstance(item.get("text"), str) and item["text"].strip() for item in contents
    ):
        raise ProbeError("the answer resource did not return an HTML document")
    workspaces = client.call("tools/call", {"name": "helix_list_workspaces", "arguments": {}})
    if workspaces.get("isError") or not isinstance(workspaces.get("structuredContent", {}).get("workspaces"), list):
        raise ProbeError("workspace discovery failed")
    discovered = client.call("server/discover", modern=True)
    if TASKS not in discovered.get("capabilities", {}).get("extensions", {}):
        raise ProbeError("the server did not advertise the MCP Tasks extension")
    print(f"Local Foundry MCP passed discovery checks for {len(REQUIRED)} required tools, "
          "workspace access, the answer view and Tasks advertisement.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", default="http://127.0.0.1:8081/mcp", help="local Foundry MCP URL")
    args = parser.parse_args()
    token = os.getenv("FOUNDRY_LOCAL_TOKEN")
    if not token or not token.isascii() or not all(33 <= ord(c) <= 126 for c in token):
        parser.exit(2, "Set FOUNDRY_LOCAL_TOKEN to the install's owner bearer.\n")
    try:
        check(FoundryClient(args.url, token))
    except ProbeError as error:
        sys.exit(str(error))
    except (OSError, http.client.HTTPException, ValueError, AttributeError, TypeError) as error:
        # A remote error body, header or data field could contain the bearer or workspace data.
        sys.exit(f"MCP transport or response failed ({type(error).__name__})")


if __name__ == "__main__":
    main()
