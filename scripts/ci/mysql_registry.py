# SPDX-License-Identifier: Apache-2.0
"""Disposable loopback MySQL source for the Ubuntu mixed-source acceptance test."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sysconfig
from tempfile import TemporaryDirectory
import time


@contextmanager
def registry_server(mysql_dir=None):
    env = {key: os.environ[key] for key in ("PATH", "LD_LIBRARY_PATH") if key in os.environ}
    mysqld, mysql = "mysqld", "mysql"
    with TemporaryDirectory(prefix="strandcase-registry-") as temp:
        root = Path(temp).resolve()
        env["HOME"] = str(root)
        unix_socket = root / "mysql.sock"
        server_options = ["--no-defaults", f"--datadir={root / 'data'}", "--mysqlx=OFF",
                          "--secure-file-priv=NULL", "--skip-log-bin", "--skip-name-resolve"]
        if mysql_dir is not None:
            prefix = Path(mysql_dir).resolve(strict=True)
            mysqld, mysql = prefix / "sbin/mysqld", prefix / "bin/mysql"
            server_options += [f"--basedir={prefix}", f"--lc-messages-dir={prefix / 'share/mysql'}"]
            libdir = str(prefix / "lib" / sysconfig.get_config_var("MULTIARCH"))
            env["LD_LIBRARY_PATH"] = os.pathsep.join(filter(None, (libdir, env.get("LD_LIBRARY_PATH"))))

        password = secrets.token_hex(32)
        bootstrap = root / "seed.sql"
        bootstrap.write_text(
            "ALTER USER 'root'@'localhost' ACCOUNT LOCK;\n"
            "CREATE DATABASE registry;\n"
            "CREATE TABLE registry.labs (lab_id VARCHAR(16) PRIMARY KEY, name VARCHAR(100) NOT NULL, "
            "city VARCHAR(100) NOT NULL);\n"
            "INSERT INTO registry.labs VALUES ('LAB-001', 'Alder Lab', 'Northport'), "
            "('LAB-002', 'Spruce Lab', 'Westport');\n"
            f"CREATE USER 'registry_reader'@'127.0.0.1' IDENTIFIED BY '{password}';\n"
            "GRANT SELECT ON registry.labs TO 'registry_reader'@'127.0.0.1';\n", encoding="ascii")
        bootstrap.chmod(0o600)
        quiet = dict(cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # Provision credentials before the server can accept a TCP connection.
        subprocess.run([mysqld, *server_options, "--initialize-insecure", "--skip-networking",
                        f"--init-file={bootstrap}"], check=True, timeout=120, **quiet)
        bootstrap.unlink()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        credentials = root / "reader.cnf"
        credentials.write_text(f"[client]\nuser=registry_reader\npassword={password}\n", encoding="ascii")
        credentials.chmod(0o600)
        command = [mysqld, *server_options, "--bind-address=127.0.0.1", f"--port={port}",
                   f"--socket={unix_socket}", f"--pid-file={root / 'mysql.pid'}"]
        server = subprocess.Popen(command, **quiet)
        try:
            check = [mysql, f"--defaults-file={credentials}", "--protocol=TCP", "--host=127.0.0.1",
                     f"--port={port}", "--connect-timeout=2", "--ssl-mode=DISABLED", "--get-server-public-key",
                     "--execute=SELECT lab_id FROM registry.labs"]
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if server.poll() is not None:
                    raise RuntimeError(f"The registry MySQL process exited during startup ({server.returncode})")
                if subprocess.run(check, timeout=5, **quiet).returncode == 0:
                    break
                time.sleep(0.25)
            else:
                raise RuntimeError("The registry reader could not query the labs table within 60 seconds")
            credentials.unlink()
            unix_socket.chmod(0o600)
            yield {"mysql": {"host": "127.0.0.1", "port": port, "database": "registry", "user": "registry_reader",
                             "password": password, "disableTls": True, "tables": ["labs"]}}
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=10)
