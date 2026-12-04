#!/usr/bin/env python3
"""Exercise a packaged, model-free Foundry workspace using public owner APIs."""

import argparse
import faulthandler
import http.client
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.check_foundry_mcp import ProbeError
from scripts.ci.smoke_foundry_workspace import (
    create_model_free_evidence, phase, reject_second_writer, require, running, verify_model_free_evidence,
)


def smoke(binary, extra_args=()):
    with tempfile.TemporaryDirectory(prefix="strandcase-mac-workspace-") as temp:
        data = Path(temp) / "workspace"
        port = 18985
        command = [str(binary), "workspace", "--data-dir", str(data), "--mcp-port", str(port), "--site", *extra_args]
        if sys.platform == "darwin":
            # Apply Seatbelt to Strandcase and every spawned service; the test's process
            # inspector runs outside it and requests only PID, parent and start time.
            profile = ('(version 1)(allow default)(deny network-outbound (remote ip "*:*"))'
                       '(allow network-outbound (remote ip "localhost:*"))')
            command = ["/usr/bin/sandbox-exec", "-p", profile, *command]
        env = {name: os.environ[name] for name in ("PATH", "LD_LIBRARY_PATH") if name in os.environ}
        env["HOME"] = temp
        with running(command, env, data, signal.SIGINT, port, with_site=True) as (client, owner, _):
            phase("Checking the single-writer lock and creating the ontology and document set")
            reject_second_writer(command, env)
            saved_ids = create_model_free_evidence(client, port, owner)

        phase("Reopening the saved workspace and checking durable state")
        second_stop = signal.SIGKILL if sys.platform == "darwin" else signal.SIGTERM
        with running(command, env, data, second_stop, port, with_site=True) as (client, token, _):
            require(token == owner, "Owner bearer changed across restart")
            verify_model_free_evidence(client, port, token, saved_ids)
        if sys.platform == "darwin":
            phase("Reopening the workspace after the supervisor crash")
            with running(command, env, data, signal.SIGTERM, port, with_site=True) as (client, token, _):
                require(token == owner, "Owner bearer changed after supervisor crash")
                verify_model_free_evidence(client, port, token, saved_ids)
            print("macOS guardian released supervised services after SIGKILL; the workspace reopened cleanly.")
    print("Verified authenticated MCP, signed and completed upload, original UTF-8 bytes in the "
          "site and backend after restart, a persisted graph relationship and clean shutdown.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path, help="Strandcase executable inside the installed .app")
    args = parser.parse_args()
    # Stack traces contain source locations only and identify the wait if CI stalls.
    faulthandler.dump_traceback_later(75, repeat=True)
    try:
        smoke(args.binary.resolve(strict=True))
    except (RuntimeError, ProbeError) as error:
        sys.exit(str(error))
    except (OSError, subprocess.SubprocessError, http.client.HTTPException, ValueError, KeyError, TypeError) as error:
        # Transport exceptions can contain a signed URL or owner headers.
        sys.exit(f"macOS workspace smoke failed ({type(error).__name__})")
    finally:
        faulthandler.cancel_dump_traceback_later()
