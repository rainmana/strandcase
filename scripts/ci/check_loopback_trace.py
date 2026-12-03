"""Verify the IPv4 and IPv6 connect destinations in an strace -f -e trace=connect log."""

import argparse
from collections import Counter
from ipaddress import ip_address
from pathlib import Path
import re


def check(lines):
    counts = Counter()
    for line in lines:
        if "connect(" not in line or "sa_family=AF_INET" not in line:
            continue
        match = re.search(r'(?:inet_addr\("|inet_pton\(AF_INET6, ")([^"]+)"', line)
        if match is None:
            raise ValueError("Could not decode an IP connect destination")
        address = ip_address(match[1])
        address = getattr(address, "ipv4_mapped", None) or address
        if not address.is_loopback:
            raise ValueError(f"Workspace attempted a non-loopback connection to {address}")
        counts[str(address)] += 1
    if not counts:
        raise ValueError("Trace contains no IP connections from the workspace")
    return counts


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    with parser.parse_args().trace.open() as source:
        print(f"IP connect destinations during the workspace test: {dict(check(source))}")
