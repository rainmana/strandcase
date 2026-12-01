#!/usr/bin/env python3
"""Check an application artifact for known upstream product tracker signatures."""

import argparse
from pathlib import Path

SIGNATURES = [
    b"telemetry.helix-db.com",
    b"basket.databuddy.cc",
    b"cdn.databuddy.cc",
    b"telemetry.nextjs.org/api/v1/record",
    b"foundry.analytics.first-touch.v1",
]
CHUNK = 1024 * 1024


def signatures(path):
    found = set()
    carry = b""
    with path.open("rb") as stream:
        while data := stream.read(CHUNK):
            window = carry + data
            found.update(token for token in SIGNATURES if token in window)
            carry = window[-(max(map(len, SIGNATURES)) - 1):]
    return sorted(token.decode() for token in found)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("paths", type=Path, nargs="+")
    args = parser.parse_args()
    files = []
    for path in args.paths:
        if path.is_dir():
            files.extend(p for p in path.rglob("*") if not p.is_symlink() and p.is_file())
        else:
            files.append(path)
    violations = {path: names for path in files if (names := signatures(path))}
    if violations:
        for path, names in violations.items():
            print(f"{path}: {', '.join(names)}")
        raise SystemExit(1)
    print("Known upstream product telemetry endpoints absent from scanned artifact bytes.")


if __name__ == "__main__":
    main()
