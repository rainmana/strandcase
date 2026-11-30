#!/usr/bin/env python3
"""Start the local Foundry MCP in a disposable directory using native Linux binaries."""

import argparse
import base64
import contextlib
import http.client
import json
import os
from pathlib import Path
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time


ROOT = Path(__file__).resolve().parents[1]
URL = "http://127.0.0.1:18081/mcp"


def executable(name):
    path = shutil.which(name)
    if not path:
        raise ValueError(f"missing executable {name}")
    return str(Path(path).resolve())


def stop(proc):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def start(stack, directory, name, args, env):
    log = stack.enter_context((directory / (name + ".log")).open("wb"))
    proc = subprocess.Popen(args, env=env, cwd=directory, stdout=log, stderr=subprocess.STDOUT)
    stack.callback(stop, proc)
    return proc


def wait_ready(proc, name, check):
    for attempt in range(120):
        if proc.poll() is not None:
            raise RuntimeError(f"{name} exited with status {proc.returncode} during startup")
        try:
            if check():
                return
        except (OSError, http.client.HTTPException):
            pass
        time.sleep(0.5)
    raise RuntimeError(f"{name} did not become ready within 60 seconds")


def status(port, path):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", path)
        return conn.getresponse().status
    finally:
        conn.close()


def run(args):
    foundry, mysqld, mysql, weed = map(executable, (args.foundry, args.mysqld, args.mysql, args.weed))
    # Check before startup to avoid mistaking another service's response for readiness.
    for port in (18081, 15061, 18083, 18333, 19333, 18888, 18080, 28333, 29333, 28888, 28080,
                 8097, 8098, 8099, 8100, 8101, 8102, 8103, 50068):
        with socket.socket() as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(("127.0.0.1", port))
            except OSError as error:
                raise RuntimeError(f"local test port {port} is unavailable") from error
    env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH") if key in os.environ}
    with tempfile.TemporaryDirectory(prefix="strandcase-mcp-") as temp, contextlib.ExitStack() as stack:
        directory = Path(temp).resolve()
        sql_dir, store_dir = directory / "mysql", directory / "objects"
        sql_dir.mkdir()
        store_dir.mkdir()
        db_socket = str(directory / "mysql.sock")
        server = [mysqld, "--no-defaults", f"--datadir={sql_dir}", "--secure-file-priv=NULL"]
        if args.mysql_basedir:
            server.append(f"--basedir={Path(args.mysql_basedir).resolve()}")
        if args.mysql_messages:
            server.append(f"--lc-messages-dir={Path(args.mysql_messages).resolve()}")
        # Passwordless bootstrap is confined to a socket in the 0700 temporary directory.
        subprocess.run([*server, "--initialize-insecure"], cwd=temp, env=env, check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        db = start(stack, directory, "mysql", [*server, "--skip-networking", "--mysqlx=off",
                   f"--socket={db_socket}", f"--pid-file={directory}/mysql.pid"], env)
        cli = [mysql, "--no-defaults", "--protocol=socket", f"--socket={db_socket}", "--user=root"]
        wait_ready(db, "MySQL", lambda: subprocess.run([*cli, "--execute=SELECT 1"], env=env,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0)
        subprocess.run([*cli, "--execute=CREATE DATABASE foundry"], env=env, check=True)
        secret = secrets.token_urlsafe(32)
        config_file = directory / "s3.json"
        config_file.write_text(json.dumps({"identities": [{"name": "foundry",
            "credentials": [{"accessKey": "foundry", "secretKey": secret}],
            "actions": ["Admin", "Read", "Write", "List", "Tagging"]}]}))
        storage = start(stack, directory, "storage", [weed, "server", f"-dir={store_dir}",
            "-ip=127.0.0.1", "-ip.bind=127.0.0.1", "-s3", "-s3.ip.bind=127.0.0.1",
            "-s3.port=18333", f"-s3.config={config_file}", "-master.port=19333",
            "-filer.port=18888", "-volume.port=18080", "-master.telemetry=false", "-master.volumeSizeLimitMB=32",
            "-volume.max=8"], env)
        wait_ready(storage, "SeaweedFS S3", lambda: status(18333, "/") == 403)
        token = secrets.token_urlsafe(32)
        backend_env = {
            **env,
            "HELIX_DB_DSN": f"root@unix({db_socket})/foundry?parseTime=true&multiStatements=true",
            "HELIX_LOCAL__S3__ENDPOINT": "http://127.0.0.1:18333",
            "HELIX_LOCAL__S3__SECRET_ACCESS_KEY": secret,
            "HELIX_LOCAL__SITE_TOKEN": token,
            "HELIX_FOUNDRY__CONNECTORS__CURRENT_KEY": base64.b64encode(secrets.token_bytes(32)).decode(),
            "HELIX_LOCAL__MCP_PORT": "18081",
            "HELIX_LOCAL__LISTEN__REST": "127.0.0.1:18081",
            "HELIX_LOCAL__LISTEN__GRPC": "127.0.0.1:15061",
            "HELIX_LOCAL__LISTEN__HEALTH": "127.0.0.1:18083",
            "HELIX_LOCAL__HELIX_URL": "http://127.0.0.1:16969",
            "HELIX_FOUNDRY__SLACK__ENABLED": "false",
        }
        backend = start(stack, directory, "foundry", [foundry, "-config",
            str(ROOT / "upstream/foundry/backend/cmd/foundry/foundry.yaml")], backend_env)
        wait_ready(backend, "Foundry", lambda: status(18083, "/readyz") == 200)
        subprocess.run([sys.executable, str(ROOT / "scripts/check_foundry_mcp.py"), "--url", URL],
                       env={**env, "FOUNDRY_LOCAL_TOKEN": token}, check=True)
        if args.serve:
            token_file = directory / "owner-token"
            with open(token_file, "x", opener=lambda p, flags: os.open(p, flags, 0o600)) as output:
                output.write(token)
            print(f"MCP is serving {URL}.\nFOUNDRY_LOCAL_TOKEN_FILE={token_file}\n"
                  "Press Ctrl-C to stop and delete this temporary workspace.", flush=True)
            while all(proc.poll() is None for proc in (backend, storage, db)):
                time.sleep(1)
            raise RuntimeError("a native service stopped unexpectedly")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--foundry", default="foundry")
    parser.add_argument("--mysqld", default="mysqld")
    parser.add_argument("--mysql", default="mysql")
    parser.add_argument("--weed", default="weed")
    parser.add_argument("--mysql-basedir", help="MySQL installation prefix for an unpacked distribution")
    parser.add_argument("--mysql-messages", help="MySQL directory containing english/errmsg.sys")
    parser.add_argument("--serve", action="store_true", help="keep the verified temporary workspace open")
    args = parser.parse_args()
    def interrupt(signum, frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, interrupt)
    try:
        run(args)
    except KeyboardInterrupt:
        return
    except (ValueError, OSError, RuntimeError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
