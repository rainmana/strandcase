"""Exercise both model protocols through the installed CLI, using only loopback."""
import json
import os
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit


def main(binary):
    calls = []
    prompt = "The museum guide lists 12 exhibits. How many exhibits does it list?"
    chat_body = {"model": "chat-latest", "messages": [{"role": "user", "content": prompt}]}
    completion = {"choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "12"}}]}
    question = {"type": "choice", "instructions": "Does the guide list twelve exhibits?",
                "criteria": {"supported": "Evidence supports the claim.", "unknown": "Evidence is insufficient."}}
    decision = {"state": ["The museum guide lists 12 exhibits."], "questions": {"exhibits": question}}
    answer = {"answers": {"exhibits": {"type": "choice", "choice": "supported", "confidence": 0.97}},
              "usage": {"input_tokens": 43}, "model": "museum-jev"}
    key = "fixture-only"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, value):
            data = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            path = urlsplit(self.path).path
            calls.append((self.command, path, self.headers.get("Authorization")))
            if path == "/v1/models":
                self.reply(200, {"data": [{"id": "museum-chat", "context_length": 65536,
                                           "model_spec": {"maxCompletionTokens": 4096}},
                                          {"id": "chat-latest"}]})
            else:
                self.reply(404, {"error": {"code": "not_found"}})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.command, self.path, self.headers.get("Authorization")))
            if self.path == "/v1/chat/completions" and body == chat_body:
                self.reply(200, completion)
            elif self.path == "/model/decide" and body == {**decision, "model": "museum-jev"}:
                self.reply(200, answer)
            else:
                self.reply(400, {"error": {"message": "Unexpected request parameters"}})

    env = dict(os.environ, NO_PROXY="*", no_proxy="*", VENICE_API_KEY="fixture-hosted-key",
               TYPESAFE_API_KEY="fixture-hosted-key", OPENAI_API_KEY="fixture-hosted-key",
               STRANDCASE_FIXTURE_KEY=key)

    def run(*args, stdin=""):
        return subprocess.run([str(binary), "model", *args], input=stdin, text=True, encoding="utf-8",
                              capture_output=True, check=True, timeout=15, env=env).stdout.strip()

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            root = f"http://127.0.0.1:{server.server_port}"
            base = ["--base-url", root + "/v1"]
            assert run("chat", *base, "--model", "chat-latest", stdin=prompt) == "12"
            assert calls == [("POST", "/v1/chat/completions", None)], calls
            for model, context, output in [("museum-chat", 65536, 4096), ("chat-latest", None, None)]:
                meta = json.loads(run("info", *base, "--model", model))
                assert (meta["model"], meta["context_window"], meta["max_output_tokens"]) == (model, context, output)
            assert all(auth is None for _, _, auth in calls), calls
            result = run("decide", "--endpoint", root + "/model/decide", "--model", "museum-jev",
                         "--api-key-env", "STRANDCASE_FIXTURE_KEY", stdin=json.dumps(decision))
            assert json.loads(result) == answer
            assert calls[-1] == ("POST", "/model/decide", "Bearer " + key)
        finally:
            server.shutdown()
            worker.join()
    print("Packaged model CLI passed Jev decisions, cap-free chat and model-limit discovery on loopback.")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve(strict=True))
