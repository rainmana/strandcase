#!/usr/bin/env python3
"""Exercise a disposable Linux `strandcase workspace` with native Foundry, MySQL and S3 object storage."""

import argparse
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.ci import local_titles, review_evidence
from native.smoke import cypher, request
from scripts.check_foundry_mcp import FoundryClient, ProbeError, check

PORTS = (16969, 16970, 18083, 15061, 18333, 19333, 18888, 18080,
         28333, 29333, 28888, 28080, 8097, 8098, 8099, 8100, 8101, 8102, 8103, 50068)
CONTENT = review_evidence.TEXT.encode()


def phase(message):
    print(message, flush=True)


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def require_ports_free(ports):
    for port in ports:
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as error:
                raise RuntimeError(f"Workspace port {port} is already in use") from error


def darwin_processes(pid=None):
    # BSD ps reports PPID plus the process's original start time. No process command
    # lines or environments are requested: either can contain private workspace data.
    selection = ["-p", str(pid)] if pid is not None else ["-A"]
    result = subprocess.run(
        ["/bin/ps", *selection, "-o", "pid=", "-o", "ppid=", "-o", "lstart="], capture_output=True,
        text=True, env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"}, timeout=10,
    )
    if result.returncode != 0 and not (pid is not None and result.returncode == 1):
        raise RuntimeError(f"Could not inspect macOS processes (ps exit {result.returncode})")
    table = {}
    for line in result.stdout.splitlines():
        if not line.strip():
            continue
        fields = line.split(maxsplit=2)
        if len(fields) != 3 or not all(field.isdigit() for field in fields[:2]):
            raise RuntimeError("macOS ps returned an incomplete process identity")
        proc, parent, started = fields
        table[int(proc)] = (int(parent), started)
    return table


def process_identity(pid):
    if sys.platform == "darwin":
        return darwin_processes(pid).get(pid)
    # Linux /proc fields after "(comm)" start at field 3. PPID is 4, starttime is 22.
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(fields[1]), int(fields[19])
    except (FileNotFoundError, ProcessLookupError, PermissionError):
        return None


def descendants(supervisor):
    by_parent = {}
    if sys.platform == "darwin":
        identities = darwin_processes().items()
    else:
        pids = (int(p.name) for p in Path("/proc").glob("[0-9]*"))
        identities = ((pid, process_identity(pid)) for pid in pids)
    for pid, identity in identities:
        if identity:
            by_parent.setdefault(identity[0], []).append((pid, identity))
    tracked = {}
    pending = [supervisor]
    while pending:
        for pid, identity in by_parent.get(pending.pop(), []):
            if pid != supervisor and pid not in tracked:
                tracked[pid] = identity
                pending.append(pid)
    return tracked


def still_exists(pid, saved):
    identity = process_identity(pid)
    return identity is not None and identity[1] == saved[1]


def remaining(tracked):
    if sys.platform == "darwin":
        current = darwin_processes()
        return [pid for pid, (_, started) in tracked.items() if pid in current and current[pid][1] == started]
    return [pid for pid, identity in tracked.items() if still_exists(pid, identity)]


def diagnostic_tail(file):
    fd = file.fileno()
    offset = max(0, os.fstat(fd).st_size - 64 * 1024)
    if hasattr(os, "pread"):
        data = os.pread(fd, 64 * 1024, offset)
    else:
        # Windows has no pread. The diagnostic is only used after a startup failure.
        os.lseek(fd, offset, os.SEEK_SET)
        data = os.read(fd, 64 * 1024)
    return data.decode(errors="replace").lower()


def startup_error(reason, stderr, directory):
    # Report only known categories, never log lines, environment or signed URLs.
    output = diagnostic_tail(stderr)
    logs = ("mysql-init", "mysql", "mysql-check", "graph", "storage", "foundry", "site", "ollama-title")
    named = [name for name in logs if (name + ".log") in output]
    categories = ("permission denied", "operation not permitted", "no space left on device",
                  "address already in use", "access denied", "error while loading shared libraries",
                  "workspace parent can be replaced by another user", "owned by this user with mode 0700",
                  "owned by this user with mode 0600", "mysql 8.4 is required", "missing executable",
                  "missing foundry site", "workspace service ports already in use")
    hints = [phrase for phrase in categories if phrase in output]
    for name in named or logs:
        path = directory / "logs" / (name + ".log")
        if path.is_file():
            with path.open("rb") as file:
                content = diagnostic_tail(file)
            hints.extend(f"{name}: {phrase}" for phrase in categories if phrase in content)
    detail = ", ".join(hints or named) or "check the native service binaries and workspace ports"
    return RuntimeError(f"Workspace startup failed ({reason}): {detail}")


def wait_for_owner(proc, stderr, directory, mcp_port):
    token_file = directory / "secrets/site-token"
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise startup_error(f"exit {proc.returncode}", stderr, directory)
        try:
            if (token_file.is_file() and request(18083, "/readyz")[0] == 200
                    and request(mcp_port, "/v1/whoami")[0] == 401):
                break
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    else:
        raise startup_error("readiness timed out", stderr, directory)
    if os.name != "nt":
        require(stat.S_IMODE(directory.stat().st_mode) == 0o700, "Workspace must be owner-only")
        require(stat.S_IMODE(token_file.stat().st_mode) == 0o600, "Owner bearer must be private")
    token = token_file.read_text().strip()
    require(bool(token), "Owner bearer is empty")
    client = FoundryClient(f"http://127.0.0.1:{mcp_port}/mcp", token)
    phase("Backend ready; checking owner MCP discovery and authorization")
    check(client)
    status, _ = request(mcp_port, "/mcp", headers={
        "Accept": "text/event-stream", "Authorization": "Bearer invalid",
    })
    require(status == 401, "Owner endpoint accepted an invalid bearer")
    return client, token


@contextlib.contextmanager
def running(command, env, directory, stop_signal, mcp_port, *, with_site):
    ports = (*PORTS, mcp_port, 3000) if with_site else (*PORTS, mcp_port)
    require_ports_free(ports)
    phase("Starting the workspace and waiting for backend readiness")
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as stderr:
        proc = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=stderr, start_new_session=True)
        tracked = {}
        try:
            client, token = wait_for_owner(proc, stderr, directory, mcp_port)
            if with_site:
                phase("Checking the packaged site, owner session and production assets")
                verify_site()
            phase("Recording supervised processes")
            tracked = descendants(proc.pid)
            require(len(tracked) >= (5 if with_site else 4), "Expected supervised services are missing")
            yield client, token, tracked
            require(proc.poll() is None, "Workspace exited before the shutdown signal")
        finally:
            try:
                # Inspection itself can fail. Still stop the supervisor before propagating the error.
                status = None
                try:
                    tracked.update(descendants(proc.pid))
                finally:
                    if proc.poll() is None:
                        phase(f"Stopping the supervisor with {stop_signal.name}")
                        proc.send_signal(stop_signal)
                        status = proc.wait(timeout=90)
                if status is not None:
                    expected = -signal.SIGKILL if stop_signal == signal.SIGKILL else 0
                    require(status == expected, "Supervisor returned an unexpected exit status")
                if stop_signal == signal.SIGKILL:
                    # The macOS guardian observes EOF only after the supervisor has died.
                    # Allow its documented grace period before asserting that every child exited.
                    deadline = time.monotonic() + 145
                    phase("Waiting for the macOS guardian to release its services")
                    while time.monotonic() < deadline and remaining(tracked):
                        time.sleep(0.25)
                require(not remaining(tracked),
                        "A native service survived supervisor shutdown")
                require_ports_free(ports)
                phase("All tracked processes and workspace listeners are gone")
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=10)
                if tracked:
                    for pid in remaining(tracked):
                        with contextlib.suppress(ProcessLookupError):
                            os.kill(pid, signal.SIGKILL)


def verify_site():
    # This is the production Next server started by the workspace supervisor.
    headers = {"Host": "localhost:3000"}
    deadline = time.monotonic() + 40
    while time.monotonic() < deadline:
        try:
            status, body = request(3000, "/papi/v1/whoami", headers=headers)
            if status == 200 and json.loads(body)["user"]["displayName"] == "Owner":
                break
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.2)
    else:
        raise RuntimeError("Standalone site could not read the owner from the local backend")
    status, html = request(3000, "/ontology/sample", headers=headers)
    script = re.search(rb'src="(/_next/static/[^"]+\.js)"', html)
    require(status == 200 and script is not None, "Sample page did not return built site HTML")
    status, content = request(3000, script[1].decode(), headers=headers)
    require(status == 200 and bool(content), "Sample page failed to serve its production script")


def reject_second_writer(command, env):
    with tempfile.TemporaryFile("w+b") as stderr:
        other = subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                 stderr=stderr, start_new_session=True)
        try:
            code = other.wait(timeout=15)
            stderr.seek(0)
            require(code != 0 and b"cannot lock workspace" in stderr.read().lower(),
                    "Concurrent launch did not fail on the workspace lock")
        finally:
            if other.poll() is None:
                other.kill()
                other.wait(timeout=10)


def tool(client, name, arguments):
    reply = client.call("tools/call", {"name": name, "arguments": arguments})
    require(not reply.get("isError"), f"MCP tool {name} failed")
    return reply["structuredContent"]


def action(client, operation, target, payload):
    arguments = {"operation": operation, "target": target, "payload": payload}
    confirmation = tool(client, "helix_foundry_prepare_operation", arguments)
    receipt = {key: confirmation[key] for key in ("confirmation_id", "confirmation_token")}
    return tool(client, "helix_foundry_execute_operation", {**arguments, **receipt})["result"]


def upload_document(client, target, set_id, content=CONTENT, *, name="source.txt"):
    result = action(client, "upload_document", target, {
        "name": name, "set_id": set_id, "size_bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),
    })
    upload = result["upload"]
    url = urlsplit(upload["url"])
    require(url.scheme == "http" and url.netloc == "127.0.0.1:18333" and upload["method"] == "PUT",
            "Foundry did not return a signed upload to the workspace object store")
    conn = http.client.HTTPConnection("127.0.0.1", 18333, timeout=15)
    try:
        conn.request("PUT", f"{url.path}?{url.query}", content, upload["headers"])
        require(200 <= conn.getresponse().status < 300, "Signed document upload failed")
    finally:
        conn.close()
    return result["document"]["id"], url.path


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


def create_model_free_evidence(client, port, owner):
    ws = tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
    settings = tool(client, "helix_foundry_get_ai_settings", {"workspace_id": ws})
    require(not any(settings.get(key) for key in ("in_force", "pending", "last_failed")),
            "The workspace already has model settings")
    ontology = action(client, "create_ontology", "workspace:" + ws, {
        "name": "Archive field notes", "database": {"name": "Archive", "slug": "archive", "project_name": "Exhibits"},
    })["id"]
    scope = {"workspace_id": ws, "ontology_id": ontology}
    target = f"ontology:{ws}/{ontology}"
    doc_set = action(client, "create_document_set", target, {"name": "Unrouted field notes"})["id"]
    phase("Requesting and using a signed document upload")
    doc, _ = upload_document(client, target, doc_set)
    selector = {**scope, "document_id": doc}
    check_document(client, scope, selector, port, owner)
    cypher(16969, "CREATE (:Exhibit {name:'Archive'})-[:CONTAINS]->(:Note {name:'Record'})", durable=True)
    return {"scope": scope, "set": doc_set, "document": doc}


def verify_model_free_evidence(client, port, token, saved_ids):
    scope, doc_set, doc = saved_ids["scope"], saved_ids["set"], saved_ids["document"]
    ontology = scope["ontology_id"]
    selector = {**scope, "document_id": doc}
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


def verify_object(directory, path, phase):
    # This case verifies the original S3 bytes before document completion. Supply
    # credentials over stdin so process arguments contain no access keys.
    secret = (directory / "secrets/s3-secret").read_text().strip()
    result = subprocess.run(
        ["curl", "--disable", "--config", "-", "--noproxy", "*", "--silent",
         "--max-time", "15", "--write-out", "\n%{http_code}", "--aws-sigv4", "aws:amz:us-east-1:s3",
         "http://127.0.0.1:18333" + path],
        input=("user = " + json.dumps("foundry:" + secret) + "\n").encode(),
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )
    require(result.returncode == 0, f"S3 read {phase} failed with curl exit code {result.returncode}")
    body, _, status = result.stdout.rpartition(b"\n")
    if status != b"200":
        # Only report the S3 error category. The full XML can contain credentials or object paths.
        error = re.search(rb"<Code>([A-Za-z0-9]{1,64})</Code>", body)
        code = error[1].decode() if error else "unknown"
        raise RuntimeError(f"S3 read {phase} returned HTTP {int(status)} ({code})")
    require(body == CONTENT, f"S3 read {phase} returned unexpected document bytes ({len(body)} bytes)")


def smoke(args):
    binary = str(args.binary.resolve(strict=True))
    title_model = args.real_title_model or local_titles.MODEL
    ollama = local_titles.fixture() if args.title_client and not args.real_title_model else contextlib.nullcontext()
    provider = review_evidence.provider() if args.review_evidence else contextlib.nullcontext()
    with tempfile.TemporaryDirectory(prefix="strandcase-ci-") as temp, ollama, provider as receiver:
        directory = Path(temp) / "workspace"
        command = [binary, "workspace", "--data-dir", str(directory)]
        if args.mcp_port != 8081:
            command.extend(("--mcp-port", str(args.mcp_port)))
        if args.installed_site:
            command.append("--site")
        for option in ("foundry", "mysqld", "mysql", "weed", "versitygw", "mysql_basedir", "mysql_messages", "site", "node"):
            value = getattr(args, option)
            if value:
                command.extend(("--" + option.replace("_", "-"), str(value.resolve(strict=True))))
        # Do not pass cloud/model keys or configuration from the machine running the test.
        env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH") if key in os.environ}
        env["HOME"] = temp
        if args.title_client:
            local_titles.probe_cli(title_model, env)
            missing = Path(temp) / "missing-model"
            rejected = [str(missing) if arg == str(directory) else arg for arg in command]
            attempt = subprocess.run([*rejected, "--ollama-model", local_titles.MISSING], env=env,
                                     capture_output=True, timeout=120)
            require(attempt.returncode != 0 and b"ollama-title.log" in attempt.stderr,
                    "Managed workspace did not reject the missing local title model")
            command.extend(("--ollama-model", title_model))
        with_site = bool(args.site or args.installed_site)
        with running(command, env, directory, signal.SIGINT, args.mcp_port, with_site=with_site) as (client, original_token, pids):
            reject_second_writer(command, env)
            ws = tool(client, "helix_list_workspaces", {})["workspaces"][0]["id"]
            if args.title_client:
                local_titles.verify_workspace(
                    args.title_client.resolve(strict=True), ws, title_model, env,
                    lambda: tool(client, "helix_foundry_get_ai_settings", {"workspace_id": ws}),
                )
            ontology = action(client, "create_ontology", "workspace:" + ws, {
                "name": "Evidence", "database": {"name": "Evidence DB", "slug": "evidence-db",
                                                 "project_name": "Investigation"},
            })["id"]
            if args.title_client:
                url = f"/v1/workspaces/{ws}/foundry/ontologies/{ontology}:generate"
                status, body = request(args.mcp_port, url, json.dumps({"goal": local_titles.GOAL}),
                                       {"Authorization": "Bearer " + original_token, "Content-Type": "application/json"})
                require(400 <= status < 500 and b"FOUNDRY_AI_NOT_CONFIGURED" in body,
                        "Generation did not require a separate general AI setting")
                print("Owner settings remain empty and ontology drafting requires a general AI provider.", flush=True)
            target = f"ontology:{ws}/{ontology}"
            set_id = action(client, "create_document_set", target, {"name": "Collected sources"})["id"]
            doc_id, path = upload_document(client, target, set_id)
            verify_object(directory, path, "before shutdown")
            if receiver:
                store = review_evidence.Store(args.mysql, directory, pids, env)
                review_evidence.seed(store, ws, ontology, doc_id, set_id)
                site = review_evidence.Site()
                review_evidence.check_disabled(site, ws, ontology, args.mcp_port, receiver)
                review_evidence.unchanged(site, store, ws, ontology)
            cypher(16969, "CREATE (:Case {name:'Archive'})-[:CONTAINS]->(:Note {name:'Source'})", durable=True)

        if receiver:
            command.extend(receiver.flags)
        with running(command, env, directory, signal.SIGTERM, args.mcp_port, with_site=with_site) as (client, token, pids):
            require(original_token == token, "Owner token changed across restart")
            scope = {"workspace_id": ws, "ontology_id": ontology}
            saved = tool(client, "helix_foundry_get_ontology", scope)
            require(saved["ontology"]["id"] == ontology and saved["ontology"]["name"] == "Evidence",
                    "Created ontology did not survive restart")
            set_group = "document_sets" if receiver else "other_document_sets"
            require(any(s["id"] == set_id and s["name"] == "Collected sources"
                        for s in saved[set_group]), "Document set did not survive restart in the expected version scope")
            documents = tool(client, "helix_foundry_list_documents", {**scope, "set_id": set_id})["documents"]
            require(any(d["id"] == doc_id and d["set_id"] == set_id and d["name"] == "source.txt"
                        and d["sha256"] == hashlib.sha256(CONTENT).hexdigest()
                        for d in documents), "Document metadata did not survive restart")
            verify_object(directory, path, "after restart")
            graph = cypher(16969, "MATCH (c:Case)-[:CONTAINS]->(n:Note) RETURN c.name AS c, n.name AS n")
            require(graph == {"columns": ["c", "n"], "rows": [["Archive", "Source"]]},
                    "Durable graph edge did not survive restart")
            if receiver:
                store = review_evidence.Store(args.mysql, directory, pids, env)
                site = review_evidence.Site()
                previous = review_evidence.check_configured(site, store, ws, ontology, doc_id, receiver, args.mcp_port, token)
                decision = review_evidence.settle(site, store, ws, ontology, doc_id)
        if receiver:
            with running(command, env, directory, signal.SIGTERM, args.mcp_port, with_site=True):
                site = review_evidence.Site()
                site.call(review_evidence.RULE, previous, 409)
                review_evidence.verify_saved(site, ws, ontology, decision)
                require(len(receiver.requests) == 2, "Restart or stale preview contacted the model")
            print("Verified the cited source, two explicit model requests and durable human approval. "
                  "The approval was recorded as pending.", flush=True)
    print("Workspace preserved its owner, MCP ontology, document set, original bytes and graph edge. "
          "Concurrent access was rejected and every shutdown released the listeners.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Strandcase executable built with the database feature")
    parser.add_argument("--mcp-port", type=int, default=8081, help="Loopback Foundry REST/MCP port (default 8081)")
    parser.add_argument("--title-client", type=Path, help="Exercise managed local titles with the compiled FoundryRead smoke client")
    parser.add_argument("--real-title-model", help="Use this installed model on loopback Ollama instead of the title fixture")
    parser.add_argument("--review-evidence", action="store_true", help="Exercise the owner site's cited held-claim review and settlement")
    site = parser.add_mutually_exclusive_group()
    site.add_argument("--site", type=Path, help="Path to an external Foundry site")
    site.add_argument("--installed-site", action="store_true", help="Exercise automatic discovery in the installed package")
    for name in ("foundry", "mysqld", "mysql", "weed", "versitygw", "mysql-basedir", "mysql-messages", "node"):
        parser.add_argument("--" + name, type=Path, help="Pass this path to strandcase workspace")
    try:
        args = parser.parse_args()
        if args.real_title_model and not args.title_client:
            parser.error("--real-title-model requires --title-client")
        if args.review_evidence and not (args.site or args.installed_site):
            parser.error("--review-evidence requires --site or --installed-site")
        smoke(args)
    except (RuntimeError, ProbeError) as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError,
            IndexError, TypeError) as error:
        # Transport and subprocess messages can include private headers or presigned query strings.
        sys.exit(f"Workspace smoke failed ({type(error).__name__})")


if __name__ == "__main__":
    main()
