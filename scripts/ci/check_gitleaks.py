#!/usr/bin/env python3
"""Run pinned Gitleaks and check redacted finding locations against reviewed Git blobs."""

import argparse
import json
import re
import subprocess
import sys
import tempfile
from functools import lru_cache
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SHA = re.compile(r"[0-9a-f]{40}")
LINE_RANGE = re.compile(r"[1-9][0-9]*(?:-[1-9][0-9]*)?")


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT, text=True).strip()


def reviewed_locations():
    ledger = set()
    for number, row in enumerate((ROOT / ".gitleaks-reviewed.tsv").read_text().splitlines(), 1):
        if row.startswith("#") or not row.strip():
            continue
        path, rule, blob, locations = row.split("\t")
        for location in locations.split(","):
            if not SHA.fullmatch(blob) or not LINE_RANGE.fullmatch(location):
                raise ValueError(f"invalid review metadata on ledger line {number}")
            ledger.add((path, rule, blob, location))
    return ledger


@lru_cache(maxsize=None)
def historical_blob(commit, path):
    if not SHA.fullmatch(commit):
        raise ValueError("missing or invalid commit in a history finding")
    return git("rev-parse", "--verify", "--end-of-options", f"{commit}:{path}")


@lru_cache(maxsize=None)
def snapshot_blob(snapshot, path):
    file = (snapshot / path).resolve()
    if not file.is_relative_to(snapshot):
        raise ValueError("finding outside the tracked snapshot")
    # Match the bytes actually inspected, including any checkout transformations.
    return git("hash-object", "--no-filters", "--", str(file))


def check(scope, base):
    ledger = reviewed_locations()
    head = git("rev-parse", "HEAD")
    with tempfile.TemporaryDirectory(prefix="strandcase-gitleaks-") as tmp:
        work = Path(tmp).resolve()
        config = work / "defaults.toml"
        config.write_text("[extend]\nuseDefault = true\n")
        report = work / "report.json"
        cwd = ROOT
        if scope == "tree":
            cwd = work / "tracked"
            cwd.mkdir()
            git("checkout-index", "--all", f"--prefix={cwd}/")
            scan = ["dir"]
        else:
            if not base or not SHA.fullmatch(base):
                raise ValueError("history scans require a full base SHA")
            revision = head
            if base != "0" * 40:
                git("cat-file", "-e", f"{base}^{{commit}}")
                revision = f"{base}..{head}"
            scan = ["git", f"--log-opts=--full-history --diff-merges=first-parent {revision}"]

        result = subprocess.run([
            "gitleaks", *scan, "--redact=100", "--no-banner", "--exit-code=42",
            "--config", str(config), "--gitleaks-ignore-path", str(ROOT / ".gitleaksignore"),
            "--report-format=json", "--report-path", str(report), ".",
        ], cwd=cwd)
        if result.returncode not in (0, 42):
            raise RuntimeError(f"Gitleaks failed with status {result.returncode}")
        findings = json.loads(report.read_text())
        if not isinstance(findings, list) or bool(findings) != (result.returncode == 42):
            raise ValueError("Gitleaks status and report disagree")

        unknown = 0
        for finding in findings:
            path, rule = finding["File"], finding["RuleID"]
            start, end = finding["StartLine"], finding["EndLine"]
            lines = str(start) if start == end else f"{start}-{end}"
            commit = finding["Commit"] if scope == "history" else head
            blob = historical_blob(commit, path) if scope == "history" else snapshot_blob(cwd, path)
            if (path, rule, blob, lines) not in ledger:
                unknown += 1
                print(json.dumps({"file": path, "detector": rule, "lines": lines, "commit": commit}))
        print(f"{scope}: {len(findings) - unknown} reviewed fixture findings, {unknown} unreviewed")
        return int(bool(unknown))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scope", choices=("tree", "history"))
    parser.add_argument("--base", help="base commit, or forty zeros for an initial branch push")
    args = parser.parse_args()
    try:
        return check(args.scope, args.base)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError, RuntimeError) as error:
        print(f"Secret scan could not complete ({type(error).__name__}): {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
