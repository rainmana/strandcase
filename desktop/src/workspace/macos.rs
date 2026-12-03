// SPDX-License-Identifier: Apache-2.0
use crate::Result;
use std::fs::{File, OpenOptions};
use std::io::{self, Read, Write};
use std::os::unix::fs::{MetadataExt, OpenOptionsExt};
use std::os::unix::process::CommandExt;
use std::path::Path;
use std::process::{Child, Command, Stdio};
use std::time::{Duration, Instant};

// A fixed name coordinates workspaces with different data directories. Leave
// the file in place so a concurrent opener cannot lock a replacement inode.
pub(super) fn port_guard() -> Result<File> {
    // SAFETY: geteuid has no preconditions.
    let uid = unsafe { libc::geteuid() };
    let path = Path::new("/tmp").join(format!("strandcase-workspace-{uid}.lock"));
    let file = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let meta = file.metadata()?;
    if !meta.is_file() || meta.uid() != uid || meta.mode() & 0o7777 != 0o600 || meta.nlink() != 1 {
        return Err("the workspace service lock must be a private file owned by this user".into());
    }
    file.try_lock()
        .map_err(|e| format!("workspace service ports already in use: {e}"))?;
    Ok(file)
}

// Darwin has no parent-death signal. Put every service in the guard's process
// group *before exec*. Its pipe closes on supervisor death even between spawns.
pub(super) struct ProcessGroup(Child);

impl ProcessGroup {
    pub(super) fn start() -> Result<Self> {
        let child = Command::new(std::env::current_exe()?)
            .arg("__workspace-watchdog")
            .process_group(0)
            .env_clear()
            .stdin(Stdio::piped())
            .stdout(Stdio::null())
            .stderr(Stdio::null())
            .spawn()?;
        let mut group = Self(child);
        group
            .0
            .stdin
            .as_mut()
            .expect("piped watchdog stdin")
            .write_all(b"A")?;
        Ok(group)
    }

    pub(super) fn join(&self, cmd: &mut Command) {
        cmd.process_group(self.0.id() as libc::pid_t);
    }

    pub(super) fn check(&mut self) -> Result<()> {
        if self.0.try_wait()?.is_some() {
            return Err("workspace process watchdog exited".into());
        }
        Ok(())
    }
}

impl Drop for ProcessGroup {
    fn drop(&mut self) {
        // Services drops and reaps the children first. A normal exit has no
        // group to drain. The watchdog's own PID keeps the group ID reserved.
        if let Some(mut pipe) = self.0.stdin.take() {
            let _ = pipe.write_all(b"Q");
        }
        let _ = self.0.wait();
    }
}

pub(crate) fn watchdog() -> Result<()> {
    // SAFETY: getpid/getpgrp have no preconditions. Never signal a group that
    // this guard did not create (including an invoking shell's process group).
    let pid = unsafe { libc::getpid() };
    if unsafe { libc::getpgrp() } != pid {
        return Err("workspace watchdog requires its own process group".into());
    }
    let mut pipe = io::stdin().lock();
    let mut byte = [0; 1];
    if pipe.read_exact(&mut byte).is_err() || byte != *b"A" {
        return Ok(());
    }
    if pipe.read_exact(&mut byte).is_ok() && byte == *b"Q" {
        return Ok(());
    }
    // The supervisor vanished. Let the services flush first, then put a hard
    // bound on stragglers. Signals stay within this dedicated process group.
    unsafe {
        libc::signal(libc::SIGTERM, libc::SIG_IGN);
        libc::kill(0, libc::SIGTERM);
    }
    let deadline = Instant::now() + Duration::from_secs(120);
    while Instant::now() < deadline {
        let mut members = [0i32; 2];
        // SAFETY: libproc writes PIDs within the supplied buffer of two pid_t.
        let n = unsafe {
            libc::proc_listpgrppids(
                pid,
                members.as_mut_ptr().cast(),
                std::mem::size_of_val(&members) as i32,
            )
        };
        if n > 0 && members.contains(&pid) && members.iter().all(|p| *p == pid || *p == 0) {
            return Ok(());
        }
        std::thread::sleep(Duration::from_millis(150));
    }
    unsafe { libc::kill(0, libc::SIGKILL) };
    Ok(())
}

#[cfg(feature = "desktop")]
pub(super) fn show_missing_mysql() {
    // Finder does not attach a terminal. The script and dialog contain only
    // static installation instructions, never a user-controlled path or error.
    let _ = Command::new("/usr/bin/osascript").args([
        "-e",
        r#"display alert "Strandcase needs MySQL 8.4" message "In Terminal, run brew install mysql@8.4, then reopen Strandcase. Strandcase starts its own private database." as critical buttons {"OK"} default button "OK""#,
    ]).stdin(Stdio::null()).status();
}
