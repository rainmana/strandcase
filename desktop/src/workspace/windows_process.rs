//! Each workspace owns one non-inheritable job. Closing its last handle (even
//! if the supervisor crashes) terminates all services and their descendants.
mod spawn;

use std::{
    env,
    fs::File,
    io::{self, PipeWriter},
    mem::size_of,
    os::windows::{
        io::{AsRawHandle, FromRawHandle, OwnedHandle},
        process::ExitStatusExt,
    },
    process::{Command, ExitStatus},
    ptr::null,
    sync::{Arc, Weak, atomic::Ordering},
};
use windows_sys::Win32::{
    Foundation::{ERROR_INVALID_HANDLE, WAIT_FAILED, WAIT_OBJECT_0, WAIT_TIMEOUT},
    System::{
        Console::{
            AttachConsole, CTRL_BREAK_EVENT, CTRL_C_EVENT, GenerateConsoleCtrlEvent, GetStdHandle,
            STD_INPUT_HANDLE, SetConsoleCtrlHandler,
        },
        JobObjects::{
            CreateJobObjectW, JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE,
            JOBOBJECT_EXTENDED_LIMIT_INFORMATION, JobObjectExtendedLimitInformation,
            SetInformationJobObject,
        },
        Threading::{
            CREATE_NEW_CONSOLE, DETACHED_PROCESS, GetExitCodeProcess, GetProcessId, INFINITE,
            PROCESS_QUERY_LIMITED_INFORMATION, TerminateProcess, WaitForSingleObject,
        },
    },
};

fn check(result: i32) -> io::Result<()> {
    if result == 0 {
        Err(io::Error::last_os_error())
    } else {
        Ok(())
    }
}

pub(super) struct Job(Arc<OwnedHandle>);

impl Job {
    pub(super) fn new() -> io::Result<Self> {
        // No SECURITY_ATTRIBUTES: the job itself is never inheritable.
        let raw = unsafe { CreateJobObjectW(null(), null()) };
        if raw.is_null() {
            return Err(io::Error::last_os_error());
        }
        let job = unsafe { OwnedHandle::from_raw_handle(raw) };
        let mut limits = JOBOBJECT_EXTENDED_LIMIT_INFORMATION::default();
        limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
        check(unsafe {
            SetInformationJobObject(
                raw,
                JobObjectExtendedLimitInformation,
                (&raw const limits).cast(),
                size_of::<JOBOBJECT_EXTENDED_LIMIT_INFORMATION>() as u32,
            )
        })?;
        Ok(Self(Arc::new(job)))
    }

    pub(super) fn spawn(
        &self,
        command: &Command,
        output: &File,
        pipe_stdin: bool,
    ) -> io::Result<Process> {
        let (input, writer): (OwnedHandle, _) = if pipe_stdin {
            let (read, write) = io::pipe()?;
            (read.into(), Some(write))
        } else {
            (File::open("NUL")?.into(), None)
        };
        let child = spawn::spawn(
            &self.0,
            command,
            input.as_raw_handle(),
            None,
            output,
            CREATE_NEW_CONSOLE,
        )?;
        Ok(Process {
            child,
            job: Arc::downgrade(&self.0),
            stdin: writer,
        })
    }
}

struct RawProcess {
    id: u32,
    handle: OwnedHandle,
}

impl RawProcess {
    fn status(&self, milliseconds: u32) -> io::Result<Option<ExitStatus>> {
        // Test the kernel object first: 259 (STILL_ACTIVE) is also a valid exit code.
        match unsafe { WaitForSingleObject(self.handle.as_raw_handle(), milliseconds) } {
            WAIT_OBJECT_0 => {
                let mut code = 0;
                check(unsafe { GetExitCodeProcess(self.handle.as_raw_handle(), &mut code) })?;
                Ok(Some(ExitStatus::from_raw(code)))
            }
            WAIT_TIMEOUT => Ok(None),
            WAIT_FAILED => Err(io::Error::last_os_error()),
            _ => Err(io::Error::other("unexpected process wait result")),
        }
    }

    fn kill(&self) -> io::Result<()> {
        if let Err(error) = check(unsafe { TerminateProcess(self.handle.as_raw_handle(), 1) })
            && self.status(0)?.is_none()
        {
            return Err(error);
        }
        Ok(())
    }
}

pub(super) struct Process {
    child: RawProcess,
    // Observing a child must never extend the job's lifetime.
    job: Weak<OwnedHandle>,
    stdin: Option<PipeWriter>,
}

impl Process {
    pub(super) fn id(&self) -> u32 {
        self.child.id
    }
    pub(super) fn try_wait(&mut self) -> io::Result<Option<ExitStatus>> {
        self.child.status(0)
    }
    pub(super) fn wait(&mut self) -> io::Result<ExitStatus> {
        self.child
            .status(INFINITE)?
            .ok_or_else(|| io::Error::other("unexpected process wait timeout"))
    }
    pub(super) fn kill(&mut self) -> io::Result<()> {
        self.child.kill()
    }

    pub(super) fn request_stop(&mut self) -> io::Result<()> {
        // The graph explicitly watches its stdin. EOF lets it drain pending writes.
        if self.stdin.take().is_some() || self.try_wait()?.is_some() {
            return Ok(());
        }
        let job = self
            .job
            .upgrade()
            .ok_or_else(|| io::Error::other("workspace job is closed"))?;
        // Attaching the GUI or CLI supervisor itself to a service console would
        // detach the user's shell. Use a short-lived helper in the same job.
        let exe = env::current_exe()?;
        let mut command = Command::new(&exe);
        command
            .current_dir(
                exe.parent()
                    .ok_or_else(|| io::Error::other("missing executable directory"))?,
            )
            .arg("__workspace-console-break")
            .env_clear();
        if let Some(root) = env::var_os("SystemRoot") {
            command.env("SystemRoot", root);
        }
        let helper = spawn::spawn(
            &job,
            &command,
            self.child.handle.as_raw_handle(),
            Some(PROCESS_QUERY_LIMITED_INFORMATION),
            &File::options().write(true).open("NUL")?,
            DETACHED_PROCESS,
        )?;
        match helper.status(2_000)? {
            Some(s) if s.success() => Ok(()),
            Some(_) if self.try_wait()?.is_some() => Ok(()),
            Some(_) => Err(io::Error::other(
                "service console did not accept a stop request",
            )),
            None => {
                helper.kill()?;
                Err(io::Error::new(
                    io::ErrorKind::TimedOut,
                    "service console stop request timed out",
                ))
            }
        }
    }
}

// Private executable entrypoint. The supplied std handle is a query-only
// process handle inherited at birth, not a PID that could be reused or mistyped.
pub(crate) fn console_break() -> io::Result<()> {
    unsafe extern "system" fn ignore_own_break(event: u32) -> i32 {
        i32::from(event == CTRL_BREAK_EVENT)
    }
    let target = unsafe { GetProcessId(GetStdHandle(STD_INPUT_HANDLE)) };
    if target == 0 {
        return Err(io::Error::last_os_error());
    }
    check(unsafe { AttachConsole(target) })?;
    check(unsafe { SetConsoleCtrlHandler(Some(ignore_own_break), 1) })?;
    // This one-shot process exits immediately. Leave the handler installed
    // until exit, since the console delivers its own broadcast asynchronously.
    check(unsafe { GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, 0) })
}

pub(super) fn watch_signals() -> io::Result<()> {
    unsafe extern "system" fn watch(event: u32) -> i32 {
        if matches!(event, CTRL_C_EVENT | CTRL_BREAK_EVENT) {
            super::STOP.store(true, Ordering::Relaxed);
            return 1;
        }
        0
    }
    match check(unsafe { SetConsoleCtrlHandler(Some(watch), 1) }) {
        Err(e) if e.raw_os_error() == Some(ERROR_INVALID_HANDLE as i32) => Ok(()),
        result => result,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{
        fs,
        io::{Read, Write},
        path::{Path, PathBuf},
        thread,
        time::{Duration, Instant, SystemTime, UNIX_EPOCH},
    };
    use windows_sys::Win32::System::Threading::{OpenProcess, PROCESS_SYNCHRONIZE};

    const ROLE: &str = "STRANDCASE_TEST_JOB_ROLE";
    const DATA: &str = "STRANDCASE_TEST_JOB_DIR";

    fn fixture(dir: &Path, role: &str) -> Command {
        let mut cmd = Command::new(env::current_exe().unwrap());
        let name = module_path!().split_once("::").unwrap().1;
        cmd.args([
            "--exact",
            &format!("{name}::job_child"),
            "--ignored",
            "--nocapture",
        ])
        .env_clear()
        .env(ROLE, role)
        .env(DATA, dir)
        .current_dir(dir);
        cmd.env("SystemRoot", env::var_os("SystemRoot").unwrap());
        cmd
    }

    #[test]
    #[ignore = "child of the Windows job tests"]
    fn job_child() {
        let dir = PathBuf::from(env::var_os(DATA).unwrap());
        match env::var(ROLE).unwrap().as_str() {
            "pipe" => {
                let mut input = String::new();
                io::stdin().read_to_string(&mut input).unwrap();
                println!("received [{input}]");
            }
            "tree" => {
                let mut child = fixture(&dir, "leaf").spawn().unwrap();
                let _ = child.wait().unwrap();
            }
            "leaf" => {
                fs::write(dir.join("pid.tmp"), std::process::id().to_string()).unwrap();
                fs::rename(dir.join("pid.tmp"), dir.join("pid")).unwrap();
                thread::sleep(Duration::from_secs(30));
            }
            "watch" => {
                watch_signals().unwrap();
                fs::write(dir.join("ready"), "").unwrap();
                while !crate::workspace::STOP.load(Ordering::Relaxed) {
                    thread::sleep(Duration::from_millis(20));
                }
            }
            "send-break" => console_break().unwrap(),
            _ => panic!("unexpected test role"),
        }
    }

    struct WorkDir(PathBuf);

    impl WorkDir {
        fn new() -> Self {
            let stamp = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .unwrap()
                .as_nanos();
            let path =
                env::temp_dir().join(format!("strandcase job {} {stamp}", std::process::id()));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
        fn wait_for(&self, name: &str) {
            let path = self.0.join(name);
            let deadline = Instant::now() + Duration::from_secs(10);
            while !path.is_file() {
                assert!(Instant::now() < deadline, "fixture did not create {name}");
                thread::sleep(Duration::from_millis(20));
            }
        }
    }

    impl Drop for WorkDir {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn pipe_eof_finishes_child_and_captures_its_stdout() {
        let dir = WorkDir::new();
        let path = dir.0.join("child.log");
        let job = Job::new().unwrap();
        let mut child = job
            .spawn(
                &fixture(&dir.0, "pipe"),
                &File::create(&path).unwrap(),
                true,
            )
            .unwrap();
        child
            .stdin
            .as_mut()
            .unwrap()
            .write_all(b"a quoted path with spaces")
            .unwrap();
        child.request_stop().unwrap();
        assert!(child.child.status(10_000).unwrap().unwrap().success());
        assert!(
            fs::read_to_string(path)
                .unwrap()
                .contains("received [a quoted path with spaces]")
        );
    }

    #[test]
    fn closing_job_reaps_the_sidecar_and_its_grandchild() {
        let dir = WorkDir::new();
        let job = Job::new().unwrap();
        let child = job
            .spawn(
                &fixture(&dir.0, "tree"),
                &File::create(dir.0.join("child.log")).unwrap(),
                false,
            )
            .unwrap();
        dir.wait_for("pid");
        let pid = fs::read_to_string(dir.0.join("pid"))
            .unwrap()
            .parse()
            .unwrap();
        let raw = unsafe {
            OpenProcess(
                PROCESS_SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION,
                0,
                pid,
            )
        };
        assert!(!raw.is_null());
        let leaf = RawProcess {
            id: pid,
            handle: unsafe { OwnedHandle::from_raw_handle(raw) },
        };
        assert!(leaf.status(0).unwrap().is_none());
        drop(job);
        assert!(child.child.status(10_000).unwrap().is_some());
        assert!(leaf.status(10_000).unwrap().is_some());
    }

    #[test]
    fn detached_helper_signals_only_the_sidecar_console() {
        let dir = WorkDir::new();
        let job = Job::new().unwrap();
        let log = File::create(dir.0.join("console.log")).unwrap();
        let target = job.spawn(&fixture(&dir.0, "watch"), &log, false).unwrap();
        dir.wait_for("ready");
        let sender = spawn::spawn(
            &job.0,
            &fixture(&dir.0, "send-break"),
            target.child.handle.as_raw_handle(),
            Some(PROCESS_QUERY_LIMITED_INFORMATION),
            &log,
            DETACHED_PROCESS,
        )
        .unwrap();
        assert!(sender.status(5_000).unwrap().unwrap().success());
        assert!(target.child.status(5_000).unwrap().unwrap().success());
    }
}
