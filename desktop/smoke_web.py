"""Check the embedded web entry point using only the host Python standard library."""

import queue
import subprocess
import sys
import threading
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import build_opener, ProxyHandler


def main():
    binary = Path(sys.argv[1]).resolve(strict=True)
    client = build_opener(ProxyHandler({}))
    proc = subprocess.Popen(
        [binary, "web", "--port", "0"], stdout=subprocess.PIPE, text=True
    )
    first = queue.Queue()
    reader = threading.Thread(target=lambda: first.put(proc.stdout.readline()), daemon=True)
    reader.start()
    try:
        url = first.get(timeout=20).strip()
        if not url.startswith("http://127.0.0.1:"):
            raise RuntimeError(f"Expected a loopback listener, got {url!r}")
        for path, mime, fragment in [
            ("/", "text/html", b"Foundry schema viewer"),
            ("/app.js", "text/javascript", b"Acme billing"),
            ("/app.css", "text/css", b".so-canvas"),
        ]:
            with client.open(url + path, timeout=10) as response:
                assert response.status == 200
                assert response.headers.get_content_type() == mime
                assert "default-src 'none'" in response.headers["Content-Security-Policy"]
                assert fragment in response.read()
        try:
            client.open(url + "/Cargo.toml", timeout=10)
        except HTTPError as error:
            assert error.code == 404
        else:
            raise AssertionError("A file outside the compiled asset list was served")
        print("Passed embedded Foundry web asset and loopback checks.")
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        proc.stdout.close()


if __name__ == "__main__":
    main()
