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
def registry_database(mysql_dir=None):
    """Yield a server factory. Its data, credentials and port survive each shutdown."""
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
        command = [mysqld, *server_options, "--bind-address=127.0.0.1", f"--port={port}",
                   f"--socket={unix_socket}", f"--pid-file={root / 'mysql.pid'}"]
        check = [mysql, f"--defaults-file={credentials}", "--protocol=TCP", "--host=127.0.0.1",
                 f"--port={port}", "--connect-timeout=2", "--ssl-mode=DISABLED", "--get-server-public-key",
                 "--batch", "--skip-column-names", "--execute=SELECT lab_id, name, city FROM registry.labs ORDER BY lab_id"]
        config = {"mysql": {"host": "127.0.0.1", "port": port, "database": "registry", "user": "registry_reader",
                            "password": password, "disableTls": True, "tables": ["labs"]}}

        @contextmanager
        def serve_registry(*, change=None):
            spruce = b"LAB-002\tSpruce Lab\tWestport\n"
            if change is None:
                sql = None
                rows = b"LAB-001\tAlder Lab\tNorthport\n" + spruce
            elif change == "relocate":
                sql = ("UPDATE registry.labs SET city = 'Southport' "
                       "WHERE lab_id = 'LAB-001' AND city = 'Northport';\n")
                rows = b"LAB-001\tAlder Lab\tSouthport\n" + spruce
            elif change == "replace":
                sql = ("START TRANSACTION;\n"
                       "DELETE FROM registry.labs WHERE lab_id = 'LAB-001' AND city = 'Southport';\n"
                       "INSERT INTO registry.labs VALUES ('LAB-003', 'Maple Lab', 'Eastport');\n"
                       "COMMIT;\n")
                rows = spruce + b"LAB-003\tMaple Lab\tEastport\n"
            else:
                raise ValueError(f"Unknown registry change: {change}")
            credentials.write_text(f"[client]\nuser=registry_reader\npassword={password}\n", encoding="ascii")
            credentials.chmod(0o600)
            startup = command.copy()
            if sql:
                # MySQL applies this private startup file before accepting clients.
                # The connector keeps its original SELECT-only account on every visit.
                edit = root / "change.sql"
                edit.write_text(sql, encoding="ascii")
                startup.append(f"--init-file={edit}")
            with _running_registry(startup, check, rows, quiet):
                credentials.unlink()
                unix_socket.chmod(0o600)
                yield config

        yield serve_registry


@contextmanager
def _running_registry(command, check, expected_rows, quiet):
    server = subprocess.Popen(command, **quiet)
    try:
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if server.poll() is not None:
                raise RuntimeError(f"The registry MySQL process exited during startup ({server.returncode})")
            result = subprocess.run(check, timeout=5, **(quiet | {"stdout": subprocess.PIPE}))
            if result.returncode == 0:
                if result.stdout != expected_rows:
                    raise RuntimeError("The registry reader returned unexpected lab records")
                break
            time.sleep(0.25)
        else:
            raise RuntimeError("The registry reader could not query the labs table within 60 seconds")
        yield
    finally:
        if server.poll() is None:
            server.terminate()
            try:
                server.wait(timeout=20)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=10)


@contextmanager
def registry_server(mysql_dir=None):
    """Serve the initial snapshot for a single sync."""
    with registry_database(mysql_dir) as serve_registry, serve_registry() as config:
        yield config
