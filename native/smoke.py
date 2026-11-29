"""Exercise a packaged Strandcase executable against a temporary disk database."""

import contextlib
from http.client import HTTPConnection, HTTPException
import json
import pathlib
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
    print("Native HelixDB accepted a durable edge and returned it after restart.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python native/smoke.py PATH_TO_STRANDCASE")
    smoke(pathlib.Path(sys.argv[1]).resolve(strict=True))
