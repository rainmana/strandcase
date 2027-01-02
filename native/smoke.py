"""Exercise a packaged Strandcase executable against a temporary disk database."""

import contextlib
import hashlib
from http.client import HTTPConnection, HTTPException
import json
import pathlib
import re
import socket
import subprocess
import sys
import tempfile
import time


def unused_ports():
    with socket.socket() as http, socket.socket() as grpc:
        http.bind(("127.0.0.1", 0))
        grpc.bind(("127.0.0.1", 0))
        return http.getsockname()[1], grpc.getsockname()[1]


def request(port, path, body=None, headers=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        method = "GET" if body is None else "POST"
        conn.request(method, path, body, headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@contextlib.contextmanager
def running(binary, directory):
    http, grpc = unused_ports()
    proc = subprocess.Popen(
        [str(binary), "serve", "--data-dir", str(directory),
         "--http-port", str(http), "--grpc-port", str(grpc),
         "--shutdown-on-stdin-close"],
        stdin=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                raise RuntimeError(f"Server exited at startup (code {proc.returncode})")
            try:
                status, body = request(http, "/readyz")
                if status == 200 and json.loads(body)["ready"]:
                    with socket.create_connection(("127.0.0.1", grpc), timeout=2):
                        break
            except (OSError, HTTPException):
                pass
            time.sleep(0.15)
        else:
            raise TimeoutError("Database did not become ready")
        yield http
    finally:
        proc.stdin.close()
        try:
            code = proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise RuntimeError("Database did not shut down after stdin closed")
        if code:
            raise RuntimeError(f"Database exited with code {code}")


def cypher(port, query, durable=False):
    headers = {"Content-Type": "application/json"}
    if durable:
        headers["X-Helix-Await-Durable"] = "true"
    status, body = request(port, "/v2/cypher", json.dumps({"query": query}), headers)
    if status != 200:
        raise RuntimeError(f"Cypher request returned {status}: {body!r}")
    return json.loads(body)


def smoke_evidence(binary, directory):
    fixture = pathlib.Path(__file__).with_name("fixtures") / "evidence.json"
    original = fixture.read_text(encoding="utf-8")
    changed = original.replace("West", "East")  # Same byte lengths, valid citations.
    second = changed.replace('"trial"', '"second"')

    def run(action, *args, payload="", reject=False):
        proc = subprocess.run(
            [binary, "evidence", action, "--data-dir", directory, *args],
            input=payload.encode("utf-8"), capture_output=True, timeout=60,
        )
        if reject:
            if proc.returncode != 1 or proc.stdout or not proc.stderr:
                raise RuntimeError(f"Expected a clean evidence refusal: {proc!r}")
            return proc.stderr
        if proc.returncode:
            raise RuntimeError(f"Failed evidence {action}: {proc.stderr!r}")
        return json.loads(proc.stdout.decode("utf-8"))

    def verify(payload, digest):
        batch = json.loads(payload)
        result = run("get", "--load", batch["load"], "--expect-sha256", digest)
        if result["sha256"] != digest or result["batch"] != batch:
            raise RuntimeError("Evidence changed across processes")
        sources = {s["id"]: s["text"].encode("utf-8") for s in result["batch"]["sources"]}
        for group in ("rows", "facts"):
            for i, item in enumerate(batch[group]):
                c = item["citation"]
                source = sources[c["source"]]
                quoted = source[c["start"]:c["end"]]
                if quoted != c["quote"].encode("utf-8") or result["pins"][group][i] != {
                    "source_sha256": hashlib.sha256(source).hexdigest(),
                    "range_sha256": hashlib.sha256(quoted).hexdigest(),
                    "byte_offset": c["start"], "byte_length": len(quoted),
                }:
                    raise RuntimeError("Evidence range lost original UTF-8 bytes or line endings")

    run("put", payload=original.replace('"start": 10', '"start": 2'), reject=True)
    receipt = run("put", payload=original)
    digest = receipt["sha256"]
    if receipt["load"] != "trial" or receipt["created"] is not True or not re.fullmatch("[0-9a-f]{64}", digest):
        raise RuntimeError(f"Unexpected evidence receipt: {receipt!r}")
    replay = run("put", payload=original)
    if replay["created"] is not False or replay["sha256"] != digest:
        raise RuntimeError("Identical evidence retry changed the load")
    run("put", payload=changed, reject=True)
    later = run("put", payload=second)
    if later["created"] is not True or later["sha256"] == digest:
        raise RuntimeError("Second load did not get a distinct receipt")
    verify(original, digest)
    run("get", "--load", "trial", "--expect-sha256", later["sha256"], reject=True)
    with running(binary, directory) as http:
        error = run("put", payload=original, reject=True)
        if b"Could not lock database" not in error:
            raise RuntimeError(f"Evidence writer missed the server lock: {error!r}")
        changed_rows = cypher(http, "MATCH (s:FoundrySection {foundry_load: 'trial'}) "
                              "SET s.text = 'altered' RETURN s.text AS text", durable=True)
        if changed_rows["rows"] != [["altered"]]:
            raise RuntimeError("Expected to alter exactly one stored section")
    run("get", "--load", "trial", reject=True)
    verify(second, later["sha256"])
    with running(binary, directory) as http:
        cypher(http, "MATCH (n:FoundryEvidence {foundry_load: 'second'})-[:FOUNDRY_FROM_SECTION]->() "
               "CREATE (n)-[:FOUNDRY_FROM_SECTION]->(:FoundrySection {foundry_load: 'other', ordinal: 99})",
               durable=True)
    run("get", "--load", "second", "--expect-sha256", later["sha256"], reject=True)
    print("Native evidence preserved both sources and rejected conflicts, wrong receipts and a modified section.")


def smoke(binary):
    with tempfile.TemporaryDirectory() as temp:
        root = pathlib.Path(temp) / "case data"
        with running(binary, root) as http:
            # A second process must reject the same store before opening its writer.
            other_http, other_grpc = unused_ports()
            second = subprocess.run(
                [str(binary), "serve", "--data-dir", str(root),
                 "--http-port", str(other_http), "--grpc-port", str(other_grpc),
                 "--shutdown-on-stdin-close"],
                input=b"", capture_output=True, timeout=30,
            )
            if second.returncode == 0 or b"Could not lock database" not in second.stderr:
                raise RuntimeError(f"Second writer was not rejected by the data lock: {second.stderr!r}")
            for headers in ({"Host": "outside.invalid"}, {"Origin": "https://outside.invalid"}):
                status, _ = request(http, "/readyz", headers=headers)
                if status != 403:
                    raise RuntimeError(f"Expected 403 for {headers!r}, received {status}")
            created = cypher(http, "CREATE (:Case {name: 'Archive'})-[:CONTAINS]->(:Note {title: 'Source'})", True)
            if created["rows"]:
                raise RuntimeError(f"Unexpected rows for write: {created!r}")
        with running(binary, root) as http:
            rows = cypher(http, "MATCH (c:Case)-[:CONTAINS]->(n:Note) RETURN c.name AS caseName, n.title AS title")
            if rows != {"columns": ["caseName", "title"], "rows": [["Archive", "Source"]]}:
                raise RuntimeError(f"Graph changed across restart: {rows!r}")
        smoke_evidence(binary, pathlib.Path(temp) / "evidence data")
    print("Native HelixDB accepted a durable edge and returned it after restart.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python native/smoke.py PATH_TO_STRANDCASE")
    smoke(pathlib.Path(sys.argv[1]).resolve(strict=True))
