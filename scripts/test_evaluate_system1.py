"""Offline tests for the optional hosted decision-model benchmark."""

import io
import json
import os
import unittest
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from email.message import Message
from unittest.mock import patch
from urllib.response import addinfourl

if __package__:
    from . import evaluate_system1 as benchmark
else:
    import evaluate_system1 as benchmark


def fixture_response(vendor, selected):
    def answer(value):
        return {"type": "choice", "choice": value, "confidence": 0.9}

    if vendor == "openai":
        answers = [dict(answer(choice), name=name) for name, choice in reversed(list(selected.items()))]
    else:
        answers = {name: answer(choice) for name, choice in selected.items()}
    return json.dumps({"answers": answers, "usage": {"input_tokens": 420, "output_tokens": 25},
                       "ignored": "private-value"}).encode()


@contextmanager
def offline(*responses, environment_proxy=False):
    """Run urllib's real redirect and HTTP error processing with an in-memory transport."""
    calls = []
    replies = iter(responses)
    real_builder = benchmark.request.build_opener

    class OfflineHTTPS(benchmark.request.HTTPSHandler):
        def https_open(self, req):
            calls.append(req)
            reply = next(replies, None)
            if reply is None:
                raise AssertionError("Unexpected outbound request")
            if isinstance(reply, Exception):
                raise reply
            code, payload, location = reply
            headers = Message()
            if location:
                headers["Location"] = location
            response = addinfourl(io.BytesIO(payload), headers, req.full_url, code)
            response.msg = "private-value"
            return response

    def make_opener(*handlers):
        proxy = [] if environment_proxy else [benchmark.request.ProxyHandler({})]
        return real_builder(*proxy, OfflineHTTPS(), *handlers)

    with patch.object(benchmark.request, "build_opener", side_effect=make_opener):
        yield calls


class SystemOneEvaluationTests(unittest.TestCase):
    def setUp(self):
        self.expected = {name: value[1] for name, value in benchmark.CASES.items()}
        self.env = {"TYPESAFE_API_KEY": "typesafe-example-key", "OPENAI_API_KEY": "openai-example-key",
                    "VENICE_API_KEY": "venice-example-key"}

    def test_each_wire_format_and_scoring(self):
        endpoints = {
            "typesafe": ("https://api.typesafe.ai/v1/systemone", "TYPESAFE_API_KEY", "jev-1.14.0"),
            "openai": ("https://api.openai.com/v1/decisions", "OPENAI_API_KEY", "gpt-6-luna"),
            "venice": ("https://api.venice.ai/api/v1/decisions", "VENICE_API_KEY", "jev-latest"),
        }
        for vendor, (url, env_key, model) in endpoints.items():
            selected = dict(self.expected, signature="insufficient", alias="supported")
            with self.subTest(vendor=vendor), offline((200, fixture_response(vendor, selected), None)) as calls, \
                    patch.object(benchmark.time, "monotonic", side_effect=[4.0, 4.375]), \
                    patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(benchmark.main(["--provider", vendor]), 0)
                self.assertEqual(len(calls), 1)
                req, = calls
                self.assertEqual((req.get_method(), req.full_url, req.timeout), ("POST", url, 30))
                self.assertEqual(req.unredirected_hdrs["Authorization"], "Bearer " + self.env[env_key])
                self.assertNotIn("Authorization", req.headers)
                body = json.loads(req.data)
                self.assertNotIn('"expected"', req.data.decode())
                self.assertEqual(body["model"], model)
                if vendor == "openai":
                    self.assertEqual(body["input"], benchmark.EVIDENCE)
                    self.assertNotIn("state", body)
                    questions = {q["name"]: q for q in body["questions"]}
                    for q in questions.values():
                        self.assertEqual({c["value"]: c["description"] for c in q["choices"]}, benchmark.LABELS)
                else:
                    self.assertEqual(body["state"], benchmark.EVIDENCE)
                    self.assertNotIn("input", body)
                    questions = body["questions"]
                    for q in questions.values():
                        self.assertEqual(q["criteria"], benchmark.LABELS)
                self.assertEqual(questions.keys(), self.expected.keys())
                for name, q in questions.items():
                    self.assertEqual(q["type"], "choice")
                    self.assertIn(benchmark.CASES[name][0], q["instructions"])
                report = json.loads(out.getvalue())["providers"][vendor]
                self.assertEqual((report["correct"], report["total"], report["accuracy"]), (4, 6, 4 / 6))
                self.assertEqual(report["latency_ms"], 375)
                self.assertEqual(report["usage"], {"input_tokens": 420, "output_tokens": 25})
                self.assertEqual((report["abstentions"], report["correct_abstentions"]), (2, 1))
                self.assertFalse(report["cases"]["alias"]["correct"])
                self.assertNotIn("example-key", out.getvalue())
                self.assertNotIn("private-value", out.getvalue())

    def test_show_fixture_without_network_or_credentials(self):
        with patch.dict(os.environ, {}, clear=True), offline() as calls, redirect_stdout(io.StringIO()) as out:
            self.assertEqual(benchmark.main(["--show-fixture"]), 0)
            self.assertEqual(json.loads(out.getvalue())["cases"]["alias"]["expected"], "insufficient")
            self.assertFalse(calls)

    def test_cross_host_redirects_and_server_errors_stop_without_forwarding_bearer(self):
        for status in (301, 302, 303, 307, 308, 429):
            with self.subTest(status=status), offline((status, b"private-value", "https://other.invalid/receive")) as calls, \
                    patch.dict(os.environ, self.env, clear=True), redirect_stdout(io.StringIO()) as out:
                self.assertEqual(benchmark.main(["--provider", "typesafe"]), 1)
                expected = "Redirect refused." if status < 400 else "Provider returned HTTP 429."
                self.assertEqual(json.loads(out.getvalue())["providers"]["typesafe"]["error"], expected)
                self.assertNotIn("private-value", out.getvalue())
                self.assertNotIn(self.env["TYPESAFE_API_KEY"], out.getvalue())
                self.assertEqual([req.full_url for req in calls], ["https://api.typesafe.ai/v1/systemone"])

    def test_system_proxy_and_no_proxy_apply_to_the_fixed_https_endpoint(self):
        for bypass, first_hop in (("", "egress.invalid:18080"), ("api.openai.com", "api.openai.com")):
            env = {"HTTPS_PROXY": "http://egress.invalid:18080", "no_proxy": bypass}
            with self.subTest(bypass=bypass), patch.dict(os.environ, env, clear=True), \
                    offline((200, b"{}", None), environment_proxy=True) as calls:
                benchmark.post_once(benchmark.PROVIDERS["openai"], "test-key", {})
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0].host, first_hop)
                self.assertEqual(calls[0].full_url, "https://api.openai.com/v1/decisions")

    def test_missing_credentials_duplicate_selection_and_arbitrary_input_fail_before_billing(self):
        for argv in (["--provider", "openai", "--provider", "venice"],
                     ["--provider", "openai", "--provider", "openai"],
                     ["--provider", "openai", "/tmp/a-real-case.txt"], []):
            with self.subTest(argv=argv), patch.dict(os.environ, {"OPENAI_API_KEY": "test-key"}, clear=True), \
                    offline() as calls, redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):
                    benchmark.main(argv)
                self.assertFalse(calls)

    def test_one_provider_can_fail_while_another_succeeds(self):
        good = (200, fixture_response("venice", self.expected), None)
        with patch.dict(os.environ, self.env, clear=True), offline(OSError("private-value"), good) as calls, \
                redirect_stdout(io.StringIO()) as out:
            self.assertEqual(benchmark.main(["--provider", "openai", "--provider", "venice"]), 1)
            self.assertEqual([req.host for req in calls], ["api.openai.com", "api.venice.ai"])
            self.assertNotIn("private-value", out.getvalue())
            results = json.loads(out.getvalue())["providers"]
            self.assertIn("error", results["openai"])
            self.assertEqual(results["venice"]["correct"], 6)

    def test_reject_invalid_response_and_large_or_duplicate_json(self):
        p = benchmark.PROVIDERS["openai"]
        for data in (b'{"error":', b'{"answers":{},"answers":{}}', b"-" * (benchmark.MAX_RESPONSE_BYTES + 1)):
            with self.subTest(length=len(data)), offline((200, data, None)) as calls:
                with self.assertRaises(benchmark.EvaluationError):
                    benchmark.post_once(p, "test-key", {})
                self.assertEqual(len(calls), 1)
        for data in (None, {"answers": []}, {"answers": {"alias": {"choice": "insufficient"}}}):
            with self.assertRaises(benchmark.EvaluationError):
                benchmark.parse_answers("typesafe", data)
        for update in ({"type": "score"}, {"choice": []}, {"choice": "provider-free-text"}):
            invalid = json.loads(fixture_response("openai", self.expected))
            invalid["answers"][0].update(update)
            with self.assertRaises(benchmark.EvaluationError):
                benchmark.parse_answers("openai", invalid)
        for invalid_name in ("alias", None, "unknown"):
            invalid = json.loads(fixture_response("openai", self.expected))
            # First entry is ownership and alias already exists later in the answer list.
            invalid["answers"][0]["name"] = invalid_name
            with self.assertRaises(benchmark.EvaluationError):
                benchmark.parse_answers("openai", invalid)
        for usage in (None, {}, {"input_tokens": True}, {"input_tokens": -3}, {"input_tokens": 99, "output_tokens": []}):
            with self.assertRaises(benchmark.EvaluationError):
                benchmark.token_usage({"usage": usage})


if __name__ == "__main__":
    unittest.main()
