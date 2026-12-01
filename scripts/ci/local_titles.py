"""Exercise the installed title CLI and FoundryRead with an optional loopback Ollama fixture."""

import contextlib
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import shutil
import subprocess
import threading
import time

MODEL = "strandcase-fixture:titles"
MISSING = "strandcase-missing:fixture"
GOAL = "Catalog museum objects, their donors, and their exhibitions."
TITLE = "Museum collections and donors"
DIGEST = hashlib.sha256(b"strandcase CI text-only model fixture").hexdigest()


class TitleFixture(BaseHTTPRequestHandler):
    def send_json(self, status, value):
        body = json.dumps(value).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):
        if self.path == "/api/tags":
            self.send_json(200, {"models": [{"name": MODEL, "model": MODEL, "digest": DIGEST}]})
        else:
            self.send_json(404, {"error": "unknown route"})

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.headers.get("Authorization") or req.get("model") != MODEL:
            self.send_json(404, {"error": "unknown model"})
        elif self.path == "/api/show":
            self.send_json(200, {"capabilities": ["completion"], "model_info": {
                "general.architecture": "llama", "llama.context_length": 65536,
            }})
        elif self.path == "/api/chat" and req.get("stream") is False and not req.get("tools"):
            self.send_json(200, {"model": MODEL, "done": True, "done_reason": "stop",
                                 "message": {"role": "assistant", "content": TITLE},
                                 "prompt_eval_count": 24, "eval_count": 4})
        else:
            self.send_json(400, {"error": "only local text titles are supported"})


@contextlib.contextmanager
def fixture():
    with ThreadingHTTPServer(("127.0.0.1", 11434), TitleFixture) as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield
        finally:
            server.shutdown()
            thread.join()


def probe_cli(model, env):
    helper = shutil.which("strandcase-title-agent", path=env["PATH"])
    if not helper:
        raise RuntimeError("Installed strandcase-title-agent is missing")
    args = [helper, "-model", model]
    passed = subprocess.run([*args, "-probe-title"], env=env, capture_output=True, timeout=65)
    if passed.returncode:
        raise RuntimeError("The installed CLI rejected the selected Ollama title model")
    report = json.loads(passed.stdout)
    if (report.get("model") != model or "passed" not in report.get("outcome", {})
            or not re.fullmatch(r"sha256:[a-f0-9]{64}", report.get("digest", ""))
            or report.get("tested_context_tokens", 0) <= 0 or report.get("usage", {}).get("output", 0) <= 0):
        raise RuntimeError("The installed CLI did not report a verified title-model pass")
    print(f"Title probe passed at {report['tested_context_tokens']} context tokens "
          f"in {report['outcome']['passed']['seconds']:.3f} s", flush=True)
    missing = subprocess.run([helper, "-model", MISSING, "-probe-title"],
                             env=env, capture_output=True, timeout=65)
    failure = json.loads(missing.stdout).get("outcome", {}).get("failed", {})
    if missing.returncode == 0 or failure.get("failure") != "not_found":
        raise RuntimeError("The installed CLI did not report the missing Ollama model")
    print("Missing model rejected as not_found", flush=True)
    generated = subprocess.run([*args, "-title-stdin"], input=(GOAL + "\n").encode(), env=env,
                               capture_output=True, timeout=65)
    if generated.returncode:
        raise RuntimeError("The installed CLI could not title its standard input")
    check_title(generated.stdout, model, "CLI")


def check_title(output, model, origin):
    title = output.decode().strip()
    if not title or (model == MODEL and title != TITLE):
        raise RuntimeError(f"{origin} returned an unexpected title")
    # All goals passed by this test are synthetic. Never print a provider request or headers.
    print(f"{origin} title: {title.splitlines()[0][:100]}", flush=True)


def verify_workspace(read_client, ws, model, env, settings):
    def general_ai_is_unset():
        current = settings()
        if any(current.get(key) for key in ("in_force", "pending", "last_failed")):
            raise RuntimeError("Selecting a title model changed the workspace's general AI settings")

    general_ai_is_unset()
    start = time.monotonic()
    generated = subprocess.run([str(read_client), ws, GOAL], env=env, capture_output=True, timeout=8)
    if generated.returncode:
        raise RuntimeError("FoundryRead.Title did not produce a model title within Foundry's deadline")
    check_title(generated.stdout, model, f"FoundryRead ({time.monotonic() - start:.3f} s)")
    general_ai_is_unset()
