//! Oracle MySQL 8.4 for a private Windows workspace. MySQL is installed separately.
use super::{MYSQL_TIME_ZONE, Services, command, file_arg};
use crate::Result;
use std::env;
use std::fs::{self, File};
use std::io::{self, Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::Duration;
use windows_sys::Win32::Foundation::CloseHandle;
use windows_sys::Win32::System::Threading::{EVENT_MODIFY_STATE, OpenEventW, SetEvent};

pub(super) const PORT: u16 = 13306;

/// The Oracle MSI location, or an explicitly selected unpacked 8.4 distribution.
pub(super) fn installed(name: &str) -> Result<PathBuf> {
    let root = if let Some(value) = env::var_os("STRANDCASE_MYSQL_HOME") {
        PathBuf::from(value)
    } else {
        PathBuf::from(
            env::var_os("ProgramFiles")
                .ok_or("cannot locate Program Files; specify --mysql-basedir DIR")?,
        )
        .join("MySQL")
        .join("MySQL Server 8.4")
    };
    let binary = root.join("bin").join(format!("{name}.exe"));
    if !root.is_absolute() || !binary.is_file() {
        return Err(format!("Oracle MySQL Community Server 8.4 (x64) is required. Install MySQL Server 8.4 separately or set STRANDCASE_MYSQL_HOME to its absolute installation directory. Missing {}", binary.display()).into());
    }
    Ok(binary)
}

// The monitorless server owns its PID throughout its life. Oracle uses this
// process-specific auto-reset event for an orderly shutdown on Windows
// (mysql-server/sql/mysqld.cc, create_shutdown_and_restart_thread).
pub(super) fn request_shutdown(pid: u32) -> io::Result<()> {
    let name: Vec<u16> = format!("MYSQLShutdown{pid}")
        .encode_utf16()
        .chain([0])
        .collect();
    // SAFETY: the terminated UTF-16 name lives through the call. The handle
    // belongs to us and is closed on both the success and error paths.
    unsafe {
        let event = OpenEventW(EVENT_MODIFY_STATE, 0, name.as_ptr());
        if event.is_null() {
            return Err(io::Error::last_os_error());
        }
        let result = if SetEvent(event) == 0 {
            Err(io::Error::last_os_error())
        } else {
            Ok(())
        };
        CloseHandle(event);
        result
    }
}

fn mysql84(output: &str) -> bool {
    output
        .split_ascii_whitespace()
        .skip_while(|word| !word.eq_ignore_ascii_case("ver"))
        .nth(1)
        .is_some_and(|version| {
            version
                .strip_prefix("8.4.")
                .is_some_and(|patch| patch.starts_with(|ch: char| ch.is_ascii_digit()))
        })
}

// Check the server *before* it sees a durable datadir; an accidental major
// version upgrade could otherwise change files even if startup later failed.
fn verify_server(services: &mut Services<'_>, mysqld: &Path) -> Result<()> {
    let log = services.state.logs.join("mysql-version.log");
    let offset = match fs::metadata(&log) {
        Ok(file) => file.len(),
        Err(err) if err.kind() == io::ErrorKind::NotFound => 0,
        Err(err) => return Err(err.into()),
    };
    let mut cmd = command(mysqld, services.state);
    cmd.args(["--no-defaults", "--version"]);
    let result = services.once(cmd, "mysql-version", Duration::from_secs(15))?;
    let mut file = File::open(log)?;
    file.seek(SeekFrom::Start(offset))?;
    let mut version = Vec::new();
    file.take(4096).read_to_end(&mut version)?;
    if !result.success() || !mysql84(&String::from_utf8_lossy(&version)) {
        return Err(
            "MySQL 8.4 is required. Select the Oracle 8.4 server before opening this workspace."
                .into(),
        );
    }
    Ok(())
}

pub(super) fn start(
    services: &mut Services<'_>,
    mysqld: &Path,
    mysql: &Path,
    basedir: Option<&Path>,
    messages: Option<&Path>,
) -> Result<String> {
    verify_server(services, mysqld)?;
    let state = services.state;
    let basedir = basedir
        .or_else(|| mysqld.parent()?.parent())
        .ok_or("cannot determine MySQL installation directory")?;
    let server = |data: &Path| -> Command {
        let mut cmd = command(mysqld, state);
        cmd.args([
            "--no-defaults",
            "--no-monitor",
            "--console",
            "--mysqlx=OFF",
            "--secure-file-priv=NULL",
        ])
        .arg(file_arg("--basedir=", basedir))
        .arg(file_arg("--datadir=", data));
        if let Some(dir) = messages {
            cmd.arg(file_arg("--lc-messages-dir=", dir));
        }
        cmd
    };

    if let Some(stage) = state.mysql_init_staging()? {
        // --initialize and --init-file execute synchronously in the same
        // bootstrap thread. MySQL exits on any SQL error and never accepts
        // connections in this mode. Publish only the credentialled datadir.
        let mut init = server(&stage);
        init.args(["--initialize-insecure", "--skip-networking"])
            .arg(file_arg(
                "--init-file=",
                &state.runtime.join("bootstrap.sql"),
            ));
        if !services
            .once(init, "mysql-init", Duration::from_secs(300))?
            .success()
        {
            return Err(format!(
                "MySQL initialization failed; see {}",
                state.logs.join("mysql-init.log").display()
            )
            .into());
        }
        state.publish_mysql(&stage)?;
    }

    let mut db = server(&state.mysql);
    db.args([
        MYSQL_TIME_ZONE,
        "--bind-address=127.0.0.1",
        "--skip-name-resolve",
        "--named-pipe=OFF",
        "--shared-memory=OFF",
    ])
    .arg(format!("--port={PORT}"))
    .arg(file_arg("--pid-file=", &state.runtime.join("mysql.pid")));
    services.start(db, "mysql", 60)?;
    services.ready("MySQL", |services| {
        let mut probe = command(mysql, state);
        probe
            .arg(file_arg(
                "--defaults-file=",
                &state.runtime.join("mysql-client.cnf"),
            ))
            .args(["--no-login-paths", "--protocol=TCP", "--host=127.0.0.1"])
            .arg(format!("--port={PORT}"))
            .args([
                "--database=foundry",
                "--connect-timeout=2",
                "--execute=SELECT 1",
            ]);
        Ok(services
            .once(probe, "mysql-check", Duration::from_secs(5))?
            .success())
    })?;
    if state.mysql_needs_bootstrap()? {
        state.finish_mysql_bootstrap()?;
    }
    Ok(format!(
        "foundry@tcp(127.0.0.1:{PORT})/foundry?parseTime=true&multiStatements=true"
    ))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn selects_only_mysql_84_server_versions() {
        assert!(mysql84(
            r"C:\MySQL Server 8.4\bin\mysqld.exe  Ver 8.4.9 for Win64 on x86_64 (MySQL Community Server - GPL)"
        ));
        assert!(!mysql84(
            r"C:\MySQL Server 8.4\bin\mysqld.exe  Ver 9.2.0 for Win64 on x86_64"
        ));
        assert!(!mysql84("mysqld Ver 8.4.invalid"));
    }
}
