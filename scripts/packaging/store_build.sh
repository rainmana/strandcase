#!/usr/bin/env bash
# Preserve the existing shell entry point for local Unix builds.
set -euo pipefail
exec python3 "$(dirname -- "$0")/store_build.py" "$@"
