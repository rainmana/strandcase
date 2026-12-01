#!/usr/bin/env python3
"""Evaluate opt-in, hosted decision models on six synthetic ontology claims."""

import argparse
import http.client
import json
import os
import sys
import time
from urllib import error, request
from typing import NamedTuple


class Provider(NamedTuple):
    host: str
    path: str
    env_key: str
    model: str


PROVIDERS = {
    "typesafe": Provider("api.typesafe.ai", "/v1/systemone", "TYPESAFE_API_KEY", "jev-1.14.0"),
    "openai": Provider("api.openai.com", "/v1/decisions", "OPENAI_API_KEY", "gpt-6-luna"),
    "venice": Provider("api.venice.ai", "/api/v1/decisions", "VENICE_API_KEY", "jev-latest"),
}
MAX_RESPONSE_BYTES = 64 * 1024
EVIDENCE = (
    "Fictional case records. Aster Lab's signed roster lists Nia Pell as a member. "
    "An inventory receipt says Sable Unit delivered crate K7 to East Library on May 3. "
    "The April register explicitly states that Mira Vale was never employed by Ember Works in April. "
    "The May 7 minutes state that Rowan Ilex attended the meeting and did not sign the agreement. "
    "Two separate workshop accounts, Fern Studio and Fern Archive, both use the alias Finch. "
    "A separate log records only that Finch submitted packet P2. "
    "The Blue Mill register lists Elm Field as the contact for room R8 and leaves the owner field blank."
)
LABELS = {
    "supported": "The records directly establish the claim.",
    "contradicted": "The records directly rule out the claim.",
    "insufficient": "The records neither establish nor rule out the claim. Abstain.",
}
# Gold labels are local and never included in the vendor request.
CASES = {
    "roster": ("Nia Pell is a member of Aster Lab.", "supported"),
    "receipt": ("Sable Unit delivered crate K7 to East Library on May 3.", "supported"),
    "employment": ("Mira Vale was employed by Ember Works during April.", "contradicted"),
    "signature": ("Rowan Ilex signed the agreement at the May 7 meeting.", "contradicted"),
    "alias": ("Fern Studio submitted packet P2.", "insufficient"),
    "ownership": ("Elm Field owns room R8 at Blue Mill.", "insufficient"),
}


class EvaluationError(Exception):
    """Only locally authored messages may be displayed."""


def request_body(vendor):
    model = PROVIDERS[vendor].model
    questions = {
        name: {"type": "choice", "instructions": "Using only the case records, classify this claim: " + claim}
        for name, (claim, _) in CASES.items()
    }
    if vendor == "openai":
        choices = [{"value": label, "description": description} for label, description in LABELS.items()]
        return {"model": model, "input": EVIDENCE,
                "questions": [dict(q, name=name, choices=choices) for name, q in questions.items()]}
    return {"model": model, "state": EVIDENCE,
            "questions": {name: dict(q, criteria=LABELS) for name, q in questions.items()}}


def unique_fields(pairs):
    fields = {}
    for key, value in pairs:
        if key in fields:
            raise EvaluationError("Response has duplicate JSON fields.")
        fields[key] = value
    return fields


class RefuseRedirects(request.HTTPRedirectHandler):
    def http_error_302(self, req, fp, code, msg, headers):
        raise error.HTTPError(req.full_url, code, "Redirect refused", headers, fp)

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302


def post_once(provider, token, payload):
    # Keep the system's HTTPS proxy and trusted CAs. The credential belongs to only
    # the original first-party endpoint, even if the service redirects to the same host.
    req = request.Request(f"https://{provider.host}{provider.path}", method="POST",
                          data=json.dumps(payload).encode("utf-8"),
                          headers={"Content-Type": "application/json", "Accept": "application/json"})
    req.add_unredirected_header("Authorization", "Bearer " + token)
    opener = request.build_opener(RefuseRedirects())
    try:
        with opener.open(req, timeout=30) as response:
            if response.status != 200:
                raise EvaluationError(f"Provider returned HTTP {response.status}.")
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise EvaluationError("Response exceeds the size limit.")
    except error.HTTPError as exc:
        exc.close()
        if 300 <= exc.code < 400:
            raise EvaluationError("Redirect refused.") from None
        raise EvaluationError(f"Provider returned HTTP {exc.code}.") from None
    except (OSError, http.client.HTTPException):
        raise EvaluationError("HTTPS request failed or timed out.") from None
    try:
        return json.loads(body, object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        raise EvaluationError("Provider returned invalid JSON.") from None


def parse_answers(vendor, data):
    if not isinstance(data, dict):
        raise EvaluationError("Response is not a JSON object.")
    answers = data.get("answers")
    if vendor == "openai":
        if not isinstance(answers, list):
            raise EvaluationError("Expected a list of named answers.")
        named = {}
        for item in answers:
            name = item.get("name") if isinstance(item, dict) else None
            if not isinstance(name, str) or name not in CASES or name in named:
                raise EvaluationError("Missing, unknown or duplicated question name.")
            named[name] = item
        answers = named
    if not isinstance(answers, dict) or answers.keys() != CASES.keys():
        raise EvaluationError("Answer names differ from the requested questions.")
    labels = {}
    for name, answer in answers.items():
        if not isinstance(answer, dict) or answer.get("type") != "choice":
            raise EvaluationError("Expected a typed choice answer for each question.")
        choice = answer.get("choice")
        if not isinstance(choice, str) or choice not in LABELS:
            raise EvaluationError("Answer has an unknown or missing choice.")
        labels[name] = choice
    return labels


def token_usage(data):
    values = data.get("usage")
    if not isinstance(values, dict) or "input_tokens" not in values:
        raise EvaluationError("Response lacks input token usage.")
    counts = {}
    for key in ("input_tokens", "output_tokens"):
        if key in values:
            value = values[key]
            if type(value) is not int or value < 0:
                raise EvaluationError("Invalid token usage.")
            counts[key] = value
    return counts


def evaluate(vendor, token):
    started = time.monotonic()
    data = post_once(PROVIDERS[vendor], token, request_body(vendor))
    latency_ms = round((time.monotonic() - started) * 1000)
    answers = parse_answers(vendor, data)
    usage = token_usage(data)
    cases = {name: {"expected": expected, "answer": answers[name], "correct": answers[name] == expected}
             for name, (_, expected) in CASES.items()}
    correct = sum(case["correct"] for case in cases.values())
    return {"requested_model": PROVIDERS[vendor].model, "latency_ms": latency_ms, "usage": usage,
            "correct": correct, "total": len(cases), "accuracy": correct / len(cases),
            "abstentions": sum(answer == "insufficient" for answer in answers.values()),
            "correct_abstentions": sum(case["correct"] and case["expected"] == "insufficient"
                                       for case in cases.values()), "cases": cases}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Each selected provider receives one paid request with the same fixed synthetic evidence. "
        "A failed request is never retried."))
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--provider", action="append", choices=PROVIDERS,
                      help="Select a paid provider. Repeat this flag to compare providers.")
    mode.add_argument("--show-fixture", action="store_true", help="Print the local fixture and labels without network access.")
    args = parser.parse_args(argv)
    if args.show_fixture:
        print(json.dumps({"evidence": EVIDENCE, "labels": LABELS,
                          "cases": {k: {"claim": v[0], "expected": v[1]} for k, v in CASES.items()}}, indent=2))
        return 0
    if len(set(args.provider)) != len(args.provider):
        parser.error("Select each provider only once.")
    credentials = {}
    for vendor in args.provider:
        key = PROVIDERS[vendor].env_key
        token = os.environ.get(key, "")
        if not token or not token.isascii() or not all(33 <= ord(c) <= 126 for c in token):
            parser.error(f"Set a valid {key} before running the evaluation.")
        credentials[vendor] = token
    results = {}
    failed = False
    for vendor, token in credentials.items():
        try:
            results[vendor] = evaluate(vendor, token)
        except EvaluationError as error:
            results[vendor] = {"error": str(error)}
            failed = True
    print(json.dumps({"fixture": "synthetic-ontology-triage-v1", "providers": results}, indent=2))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
