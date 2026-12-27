//! Supervise a single owner's native Foundry services.
#[cfg(all(target_os = "macos", target_arch = "aarch64"))]
mod apple_vm;
mod decision;
#[cfg(all(any(target_os = "macos", windows), feature = "desktop"))]
mod finder;
mod installation;
#[cfg(all(target_os = "linux", target_arch = "x86_64"))]
mod linux_addon;
#[cfg(target_os = "macos")]
mod macos;
#[cfg(target_os = "macos")]
pub(crate) use macos::watchdog;
#[cfg(feature = "desktop")]
mod managed;
mod ontology;
mod site;
#[cfg_attr(windows, path = "windows_state.rs")]
mod state;
#[cfg(windows)]
mod windows_mysql;
#[cfg(windows)]
mod windows_process;
#[cfg(windows)]
pub(crate) use windows_process::console_break;
mod storage;
#[cfg(all(windows, feature = "desktop"))]
mod windows_ui;

use crate::Result;
use clap::{CommandFactory, FromArgMatches, Parser};
use installation::{Installation, default_data_dir};
use reqwest::blocking::{Client, Response};
use state::WorkspaceState;
use std::env;
use std::ffi::OsString;
use std::fs;
#[cfg(unix)]
use std::fs::OpenOptions;
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, TcpListener};
use std::num::NonZeroU16;
#[cfg(target_os = "linux")]
use std::os::linux::net::SocketAddrExt;
#[cfg(unix)]
use std::os::unix::fs::OpenOptionsExt;
#[cfg(target_os = "linux")]
use std::os::unix::net::{SocketAddr as UnixAddr, UnixListener};
#[cfg(unix)]
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
#[cfg(unix)]
use std::process::Child;
use std::process::{Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};
#[cfg(windows)]
use windows_process::Process as Child;

const CONFIG: &[u8] = include_bytes!("../../../upstream/foundry/backend/cmd/foundry/foundry.yaml");
const LOCAL_TITLE_PORT: u16 = 50052;
const OLLAMA_PORT: u16 = 11434;
#[cfg(target_os = "macos")]
type PortGuard = fs::File;
#[cfg(target_os = "linux")]
type PortGuard = UnixListener;
#[cfg(windows)]
type PortGuard = std::os::windows::io::OwnedHandle;
const POLL: Duration = Duration::from_millis(150);
static STOP: AtomicBool = AtomicBool::new(false);

/// Start HelixDB and the Foundry API/MCP with persistent local SQL and object storage.
#[derive(Parser)]
#[command(bin_name = "strandcase workspace")]
struct Options {
    /// Private workspace directory (the Strandcase workspace under the user’s application data directory by default).
    #[arg(long, value_name = "DIR")]
    data_dir: Option<PathBuf>,
    /// Override the installed Foundry API executable.
    #[arg(long, value_name = "EXECUTABLE")]
    foundry: Option<PathBuf>,
    /// Override the system MySQL server.
    #[arg(long, value_name = "EXECUTABLE")]
    mysqld: Option<PathBuf>,
    /// Override the system MySQL command-line client.
    #[arg(long, value_name = "EXECUTABLE")]
    mysql: Option<PathBuf>,
    /// Use an external SeaweedFS server (required for existing SeaweedFS workspaces).
    #[arg(long, conflicts_with = "versitygw", value_name = "EXECUTABLE")]
    weed: Option<PathBuf>,
    /// Use this VersityGW executable for POSIX object storage.
    #[arg(long, value_name = "EXECUTABLE")]
    versitygw: Option<PathBuf>,
    /// MySQL installation prefix (for an unpacked distribution).
    #[arg(long)]
    mysql_basedir: Option<PathBuf>,
    /// MySQL directory containing english/errmsg.sys.
    #[arg(long)]
    mysql_messages: Option<PathBuf>,
    /// Loopback port for Foundry REST and MCP.
    #[arg(long, default_value = "8081")]
    mcp_port: NonZeroU16,
    /// Supervise this full ontology agent on loopback. Its GetInfo must match Foundry's contract.
    #[arg(long, value_name = "EXECUTABLE")]
    ontology_agent: Option<PathBuf>,
    /// Run the official ARM64 agent in an Apple Linux VM using the Image and initramfs.cpio.gz in DIR.
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    #[arg(long, value_name = "DIR", conflicts_with_all = ["ontology_agent", "draft_model", "no_ontology_agent"])]
    ontology_agent_vm: Option<PathBuf>,
    /// Skip the optional installed HelixDB ontology agent and leave its service externally managed.
    #[cfg(any(
        all(target_os = "linux", target_arch = "x86_64"),
        all(target_os = "macos", target_arch = "aarch64")
    ))]
    #[arg(long, conflicts_with_all = ["ontology_agent", "draft_model"])]
    no_ontology_agent: bool,
    /// Draft from local documents with this Ollama model, or revise a saved portable draft offline.
    #[arg(long, value_name = "MODEL", conflicts_with_all = ["ontology_agent", "ollama_model", "title_agent_port"])]
    draft_model: Option<String>,
    /// Loopback port of an independently running read title agent.
    #[arg(long, value_name = "PORT")]
    title_agent_port: Option<NonZeroU16>,
    /// Probe an installed model on local Ollama (127.0.0.1:11434) for titles when a workspace has no AI setting.
    #[arg(long, value_name = "MODEL")]
    ollama_model: Option<String>,
    #[command(flatten)]
    decision: decision::Settings,
    /// Serve the installed Foundry site on localhost:3000, or specify a standalone server.js.
    #[arg(long, num_args = 0..=1, value_name = "SERVER.JS")]
    site: Option<Option<PathBuf>>,
    /// Node executable for the optional site.
    #[arg(long, value_name = "EXECUTABLE")]
    node: Option<PathBuf>,
}

#[cfg(windows)]
use windows_process::watch_signals;

#[cfg(unix)]
extern "C" fn request_shutdown(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}

#[cfg(unix)]
fn watch_signals() -> io::Result<()> {
    // Installed only for the foreground workspace command, before any services are started.
    // SAFETY: an initialized sigaction with an empty mask and our signal-safe handler.
    unsafe {
        let mut action: libc::sigaction = std::mem::zeroed();
        action.sa_sigaction = request_shutdown as *const () as usize;
        libc::sigemptyset(&mut action.sa_mask);
        for sig in [libc::SIGINT, libc::SIGTERM] {
            if libc::sigaction(sig, &action, std::ptr::null_mut()) != 0 {
                return Err(io::Error::last_os_error());
            }
        }
    }
    Ok(())
}

fn check_stop() -> io::Result<()> {
    if STOP.load(Ordering::Relaxed) {
        return Err(io::ErrorKind::Interrupted.into());
    }
    Ok(())
}

fn workspace_ports(
    site: bool,
    mcp_port: u16,
    title_agent_port: Option<NonZeroU16>,
    local_title: bool,
    agent: Option<ontology::Agent<'_>>,
    backend: storage::Backend,
) -> Result<Vec<u16>> {
    let mut ports = vec![
        15061, 18083, 16969, 16970, 8097, 8098, 8099, 8100, 8101, 8102, 8103, 50068,
    ];
    #[cfg(windows)]
    ports.push(windows_mysql::PORT);
    ports.extend_from_slice(backend.ports());
    if site {
        ports.push(3000);
    }
    if agent.is_some() {
        ports.push(ontology::PORT);
    }
    if local_title {
        ports.push(LOCAL_TITLE_PORT);
    }
    if (local_title || agent.is_some_and(ontology::Agent::uses_local_model_port))
        && (mcp_port == OLLAMA_PORT || title_agent_port.is_some_and(|p| p.get() == OLLAMA_PORT))
    {
        return Err(format!("port {OLLAMA_PORT} is required by local Ollama").into());
    }
    if ports.contains(&mcp_port) {
        return Err(format!("MCP port {mcp_port} conflicts with another workspace service").into());
    }
    ports.push(mcp_port);
    if let Some(port) = title_agent_port.map(NonZeroU16::get)
        && ports.contains(&port)
    {
        return Err(format!("title agent port {port} conflicts with a workspace service").into());
    }
    Ok(ports)
}

// Reserve the fixed service group across workspace directories, then detect unrelated listeners.
fn check_ports(
    site: bool,
    mcp_port: u16,
    title_agent_port: Option<NonZeroU16>,
    local_title: bool,
    agent: Option<ontology::Agent<'_>>,
    backend: storage::Backend,
) -> Result<PortGuard> {
    #[cfg(windows)]
    let guard = state::port_guard()?;
    let ports = workspace_ports(
        site,
        mcp_port,
        title_agent_port,
        local_title,
        agent,
        backend,
    )?;
    #[cfg(target_os = "macos")]
    let guard = macos::port_guard()?;
    #[cfg(target_os = "linux")]
    let guard = UnixListener::bind_addr(&UnixAddr::from_abstract_name(
        b"strandcase-foundry-workspace",
    )?)
    .map_err(|e| format!("workspace service ports already in use: {e}"))?;
    for port in ports {
        TcpListener::bind((Ipv4Addr::LOCALHOST, port))
            .map_err(|e| format!("workspace port 127.0.0.1:{port} is unavailable: {e}"))?;
    }
    Ok(guard)
}

struct Process {
    child: Child,
    log: PathBuf,
    grace: Duration,
    #[cfg(windows)]
    mysql: bool,
}

impl Drop for Process {
    fn drop(&mut self) {
        if self.child.try_wait().is_ok_and(|s| s.is_some()) {
            return;
        }
        // The graph also responds to its supervisor closing stdin.
        #[cfg(unix)]
        drop(self.child.stdin.take());
        // SAFETY: this still-unreaped child owns the PID.
        #[cfg(unix)]
        unsafe {
            libc::kill(self.child.id() as libc::pid_t, libc::SIGTERM)
        };
        #[cfg(windows)]
        let mut mysql_stopping = false;
        #[cfg(windows)]
        if !self.mysql {
            let _ = self.child.request_stop();
        }
        let deadline = Instant::now() + self.grace;
        while Instant::now() < deadline {
            // A quit during startup may precede creation of MySQL's shutdown event.
            #[cfg(windows)]
            if self.mysql && !mysql_stopping {
                mysql_stopping = windows_mysql::request_shutdown(self.child.id()).is_ok();
            }
            if self.child.try_wait().is_ok_and(|s| s.is_some()) {
                return;
            }
            thread::sleep(POLL);
        }
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

struct Services<'a> {
    state: &'a WorkspaceState,
    running: Vec<Process>,
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    vm: Option<apple_vm::Session>,
    #[cfg(target_os = "macos")]
    group: macos::ProcessGroup,
    #[cfg(windows)]
    job: windows_process::Job,
}

impl Drop for Services<'_> {
    fn drop(&mut self) {
        // The API can persist in-flight work while MySQL and object storage are still up.
        while let Some(process) = self.running.pop() {
            drop(process);
        }
    }
}

impl Services<'_> {
    fn spawn(&self, cmd: Command, name: &str, grace_secs: u64) -> Result<Process> {
        check_stop()?;
        let log = self.state.logs.join(format!("{name}.log"));
        #[cfg(windows)]
        let child = self
            .job
            .spawn(&cmd, &state::open_log(&log)?, name == "graph")
            .map_err(|e| format!("could not start {name}: {e}"))?;
        #[cfg(unix)]
        let child = {
            let mut cmd = cmd;
            let output = OpenOptions::new()
                .create(true)
                .append(true)
                .mode(0o600)
                .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
                .open(&log)?;
            if !output.metadata()?.is_file() {
                return Err(format!("expected a regular service log at {}", log.display()).into());
            }
            cmd.stdout(output.try_clone()?).stderr(output);
            #[cfg(target_os = "macos")]
            self.group.join(&mut cmd);
            #[cfg(target_os = "linux")]
            cmd.process_group(0);
            #[cfg(target_os = "linux")]
            let supervisor = std::process::id() as libc::pid_t;
            // SAFETY: the post-fork closure uses only syscalls. The parent check closes
            // the race between fork and installing the Linux parent-death signal.
            unsafe {
                cmd.pre_exec(move || {
                    libc::umask(0o077);
                    #[cfg(target_os = "linux")]
                    if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM) == -1 {
                        return Err(io::Error::last_os_error());
                    }
                    #[cfg(target_os = "linux")]
                    if libc::getppid() != supervisor {
                        return Err(io::Error::from_raw_os_error(libc::ESRCH));
                    }
                    Ok(())
                });
            }
            cmd.spawn()
                .map_err(|e| format!("could not start {name}: {e}"))?
        };
        Ok(Process {
            child,
            log,
            grace: Duration::from_secs(grace_secs),
            #[cfg(windows)]
            mysql: name == "mysql",
        })
    }

    fn start(&mut self, cmd: Command, name: &str, grace_secs: u64) -> Result<()> {
        let process = self.spawn(cmd, name, grace_secs)?;
        self.running.push(process);
        Ok(())
    }

    fn check(&mut self) -> Result<()> {
        check_stop()?;
        #[cfg(target_os = "macos")]
        self.group.check()?;
        #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
        if let Some(vm) = &self.vm {
            vm.check()?;
        }
        for proc in &mut self.running {
            if let Some(status) = proc.child.try_wait()? {
                return Err(format!(
                    "workspace service exited ({status}); see {}",
                    proc.log.display()
                )
                .into());
            }
        }
        Ok(())
    }

    fn once(&mut self, cmd: Command, name: &str, timeout: Duration) -> Result<ExitStatus> {
        let mut proc = self.spawn(cmd, name, 10)?;
        let deadline = Instant::now() + timeout;
        loop {
            self.check()?;
            if let Some(status) = proc.child.try_wait()? {
                return Ok(status);
            }
            if Instant::now() >= deadline {
                return Err(format!("{name} timed out; see {}", proc.log.display()).into());
            }
            thread::sleep(POLL);
        }
    }

    fn ready(
        &mut self,
        name: &str,
        mut probe: impl FnMut(&mut Self) -> Result<bool>,
    ) -> Result<()> {
        let deadline = Instant::now() + Duration::from_secs(120);
        loop {
            self.check()?;
            if probe(self)? {
                self.check()?;
                return Ok(());
            }
            if Instant::now() >= deadline {
                return Err(format!(
                    "{name} did not become ready; see {}",
                    self.state.logs.display()
                )
                .into());
            }
            thread::sleep(POLL);
        }
    }
}

fn response(client: &Client, port: u16, path: &str, host: &str) -> Option<Response> {
    client
        .get(format!("http://127.0.0.1:{port}{path}"))
        .header(reqwest::header::HOST, format!("{host}:{port}"))
        .send()
        .ok()
}

fn status(client: &Client, port: u16, path: &str) -> Option<u16> {
    response(client, port, path, "127.0.0.1").map(|r| r.status().as_u16())
}

fn site_owner_ready(client: &Client) -> bool {
    let Some(response) = response(client, 3000, "/papi/v1/whoami", "localhost") else {
        return false;
    };
    if response.status() != reqwest::StatusCode::OK {
        return false;
    }
    // The gateway includes workspace memberships. Bound the readiness response
    // while checking the local directory's stable owner email and generated ID.
    serde_json::from_reader::<_, serde_json::Value>(response.take(16 * 1024 * 1024)).is_ok_and(
        |who| {
            who["user"]["email"] == "owner@localhost"
                && who["user"]["id"].as_str().is_some_and(|id| !id.is_empty())
        },
    )
}

fn command(program: &Path, state: &WorkspaceState) -> Command {
    let mut cmd = Command::new(program);
    cmd.env_clear()
        .current_dir(&state.runtime)
        .env("HOME", &state.runtime)
        .env("TMPDIR", &state.runtime)
        .stdin(Stdio::null());
    set_platform_environment(&mut cmd);
    for key in ["PATH", "LD_LIBRARY_PATH"] {
        if let Some(value) = env::var_os(key) {
            cmd.env(key, value);
        }
    }
    cmd
}

// Child environments deliberately omit credentials and unrelated user configuration.
fn set_platform_environment(_cmd: &mut Command) {
    #[cfg(windows)]
    for key in [
        "SystemRoot",
        "WINDIR",
        "SystemDrive",
        "TEMP",
        "TMP",
        "USERPROFILE",
        "LOCALAPPDATA",
    ] {
        if let Some(value) = env::var_os(key) {
            _cmd.env(key, value);
        }
    }
}

// Keep filesystem paths as native arguments. Some MySQL/Seaweed options require a single flag=value.
fn file_arg(prefix: &str, path: &Path) -> OsString {
    let mut arg = OsString::from(prefix);
    arg.push(path);
    arg
}

// Foundry records job deadlines in UTC and compares them with the database's NOW().
const MYSQL_TIME_ZONE: &str = "--default-time-zone=+00:00";

#[cfg(unix)]
fn start_unix_mysql(
    services: &mut Services<'_>,
    mysqld: &Path,
    mysql: &Path,
    basedir: Option<&Path>,
    messages: Option<&Path>,
) -> Result<String> {
    let state = services.state;
    let socket = state.runtime.join("mysql.sock");
    let server = |dir: &Path| {
        let mut cmd = command(mysqld, state);
        cmd.arg("--no-defaults")
            .arg(file_arg("--datadir=", dir))
            .arg("--secure-file-priv=NULL");
        if let Some(dir) = basedir {
            cmd.arg(file_arg("--basedir=", dir));
        }
        if let Some(dir) = messages {
            cmd.arg(file_arg("--lc-messages-dir=", dir));
        }
        cmd
    };
    if let Some(stage) = state.mysql_init_staging()? {
        let mut cmd = server(&stage);
        cmd.arg("--initialize-insecure");
        let status = services.once(cmd, "mysql-init", Duration::from_secs(300))?;
        if !status.success() {
            return Err(format!(
                "MySQL initialization failed ({status}); see {}",
                state.logs.join("mysql-init.log").display()
            )
            .into());
        }
        state.publish_mysql(&stage)?;
    }
    let mut db = server(&state.mysql);
    db.args([MYSQL_TIME_ZONE, "--skip-networking", "--mysqlx=off"])
        .arg(file_arg("--socket=", &socket))
        .arg(file_arg("--pid-file=", &state.runtime.join("mysql.pid")));
    if state.mysql_needs_bootstrap()? {
        db.arg(file_arg(
            "--init-file=",
            &state.runtime.join("bootstrap.sql"),
        ));
    }
    services.start(db, "mysql", 60)?;
    services.ready("MySQL", |services| {
        let mut cmd = command(mysql, state);
        cmd.arg(file_arg(
            "--defaults-file=",
            &state.runtime.join("mysql-client.cnf"),
        ))
        .arg("--protocol=socket")
        .arg(file_arg("--socket=", &socket))
        .args([
            "--database=foundry",
            "--connect-timeout=2",
            "--execute=SELECT 1",
        ]);
        Ok(services
            .once(cmd, "mysql-check", Duration::from_secs(5))?
            .success())
    })?;
    state.finish_mysql_bootstrap()?;
    Ok(format!(
        "foundry@unix({})/foundry?parseTime=true&multiStatements=true",
        socket.display()
    ))
}

fn start_workspace(opts: Options, on_ready: impl FnOnce() -> Result<()>) -> Result<()> {
    if opts.node.is_some() && opts.site.is_none() {
        return Err("--node requires --site".into());
    }
    let program = env::current_exe()?;
    let decision_env = opts
        .decision
        .environment(&program, |key| env::var_os(key))?;
    let install = Installation::current()?;
    let foundry = install.bundled_program("foundry", opts.foundry.as_deref())?;
    #[cfg(all(target_os = "linux", target_arch = "x86_64"))]
    let installed_agent = linux_addon::installed(&opts)?;
    #[cfg(not(all(target_os = "linux", target_arch = "x86_64")))]
    let installed_agent: Option<PathBuf> = None;
    let agent = opts
        .ontology_agent
        .as_deref()
        .or(installed_agent.as_deref())
        .map(ontology::Agent::Upstream)
        .or_else(|| opts.draft_model.as_deref().map(ontology::Agent::Draft));
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    let vm_assets = apple_vm::discover(&opts, &install)?;
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    let agent = agent.or_else(|| vm_assets.as_deref().map(ontology::Agent::AppleVm));
    let local_title = opts
        .ollama_model
        .as_ref()
        .map(|model| -> Result<_> {
            Ok((
                install.bundled_program("strandcase-title-agent", None)?,
                model,
            ))
        })
        .transpose()?;
    let mysql = install.mysql(
        "mysql",
        opts.mysql.as_deref(),
        opts.mysql_basedir.as_deref(),
    )?;
    let mysqld = install.mysql(
        "mysqld",
        opts.mysqld.as_deref(),
        opts.mysql_basedir.as_deref(),
    )?;
    let basedir = opts.mysql_basedir.map(fs::canonicalize).transpose()?;
    #[cfg(target_os = "macos")]
    let basedir = basedir.or_else(|| installation::homebrew_basedir(&mysqld));
    let messages = opts.mysql_messages.map(fs::canonicalize).transpose()?;
    let site = opts
        .site
        .map(|entry| -> Result<_> {
            Ok((
                install.bundled_program("node", opts.node.as_deref())?,
                install.site(entry.as_deref())?,
            ))
        })
        .transpose()?;
    let root = opts.data_dir.map_or_else(default_data_dir, Ok)?;
    let selection =
        storage::Selection::new(&install, opts.weed.as_deref(), opts.versitygw.as_deref());
    let state = WorkspaceState::open(&root, selection.requested(), || selection.new_backend())?;
    let storage_program = selection.program(state.backend)?;
    let mcp_port = opts.mcp_port.get();
    let _ports = check_ports(
        site.is_some(),
        mcp_port,
        opts.title_agent_port,
        local_title.is_some(),
        agent,
        state.backend,
    )?;
    let client = Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(2))
        .build()?;
    let mut services = Services {
        state: &state,
        running: Vec::new(),
        #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
        vm: None,
        #[cfg(target_os = "macos")]
        group: macos::ProcessGroup::start()?,
        #[cfg(windows)]
        job: windows_process::Job::new()?,
    };
    if let Some(agent) = agent {
        ontology::start(agent, &install, &mut services)?;
    }
    if let Some((program, model)) = &local_title {
        let ready_file = state.runtime.join("ollama-title.ready");
        let mut cmd = command(program, &state);
        cmd.arg("-probe-on-start")
            .arg("-ready-file")
            .arg(&ready_file)
            .arg("-port")
            .arg(LOCAL_TITLE_PORT.to_string())
            .arg("-ollama-url")
            .arg(format!("http://127.0.0.1:{OLLAMA_PORT}"))
            .arg("-model")
            .arg(model);
        services.start(cmd, "ollama-title", 10)?;
        // The helper publishes this in our fresh private runtime directory
        // after both the title probe and listener bind succeed.
        services.ready("local Ollama title probe", |_| Ok(ready_file.try_exists()?))?;
    }
    #[cfg(unix)]
    let dsn = start_unix_mysql(
        &mut services,
        &mysqld,
        &mysql,
        basedir.as_deref(),
        messages.as_deref(),
    )?;
    #[cfg(windows)]
    let dsn = windows_mysql::start(
        &mut services,
        &mysqld,
        &mysql,
        basedir.as_deref(),
        messages.as_deref(),
    )?;

    services.start(
        state.backend.command(&storage_program, &state),
        "storage",
        60,
    )?;
    services.ready("S3 object storage", |_| Ok(state.backend.ready(&client)))?;

    let mut graph = command(&program, &state);
    graph
        .arg("serve")
        .arg("--data-dir")
        .arg(state.root.join("graph"))
        .args([
            "--http-port",
            "16969",
            "--grpc-port",
            "16970",
            "--shutdown-on-stdin-close",
        ])
        .stdin(Stdio::piped());
    services.start(graph, "graph", 60)?;
    services.ready("HelixDB", |_| {
        Ok(status(&client, 16969, "/readyz") == Some(200))
    })?;

    let config = state.runtime.join("foundry.yaml");
    fs::write(&config, CONFIG)?;
    let work = state.root.join("work");
    let mut api = command(&foundry, &state);
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    if let Some(vm) = &services.vm {
        api.env("STRANDCASE_VM_GRAPH_SOCKET", vm.graph_socket());
    }
    api.envs(decision_env)
        .arg("-config")
        .arg(&config)
        .env("HELIX_DB_DSN", dsn)
        .env("HELIX_LOCAL__SECRETS_DIR", &state.secrets)
        .env("HELIX_LOCAL__S3__ENDPOINT", "http://127.0.0.1:18333")
        .env("HELIX_LOCAL__MCP_PORT", mcp_port.to_string())
        .env("HELIX_LOCAL__LISTEN__REST", format!("127.0.0.1:{mcp_port}"))
        .env("HELIX_LOCAL__LISTEN__GRPC", "127.0.0.1:15061")
        .env("HELIX_LOCAL__LISTEN__HEALTH", "127.0.0.1:18083")
        .env("HELIX_LOCAL__HELIX_URL", "http://127.0.0.1:16969")
        .env("HELIX_BACKEND__FOUNDRY_READ__ADDRESS", "127.0.0.1:50068")
        .env("HELIX_FOUNDRY__GRAPH__AGENT__WORK_DIR", &work)
        .env("HELIX_FOUNDRY__ONTOLOGY__AGENT__WORK_DIR", &work)
        .env("HELIX_FOUNDRY__AI__DEFAULT__PROVIDER", "none")
        .env("HELIX_FOUNDRY__SLACK__ENABLED", "false");
    let title = if let Some(model) = opts.draft_model.as_deref() {
        api.env("HELIX_FOUNDRY__AI__PORTABLE_DRAFT_MODEL", model);
        Some((model, ontology::PORT))
    } else {
        local_title.map(|(_, model)| (model.as_str(), LOCAL_TITLE_PORT))
    };
    if let Some((model, port)) = title {
        api.env("HELIX_FOUNDRY__READ__LOCAL_TITLE__MODEL", model)
            .env(
                "HELIX_FOUNDRY__READ__LOCAL_TITLE__ADDR",
                format!("127.0.0.1:{port}"),
            );
    }
    if let Some(port) = opts.title_agent_port {
        api.env(
            "HELIX_FOUNDRY__READ__TITLE_AGENT_ADDR",
            format!("127.0.0.1:{port}"),
        );
    }
    // The linked Foundry local command gives its workers 30 seconds to drain.
    services.start(api, "foundry", 40)?;
    services.ready("Foundry", |_| {
        Ok(status(&client, 18083, "/readyz") == Some(200)
            && status(&client, mcp_port, "/v1/whoami") == Some(401))
    })?;

    let token = state.secrets.join("site-token");
    if let Some((node, entry)) = site {
        let mut web = site::command(&node, &entry, &token, mcp_port)?;
        if let Some(model) = opts.draft_model.as_deref() {
            web.env("STRANDCASE_DRAFT_MODEL", model);
        }
        services.start(web, "site", 30)?;
        services.ready("Foundry site", |_| Ok(site_owner_ready(&client)))?;
        println!("Foundry site: http://localhost:3000");
    }
    println!(
        "MCP: http://localhost:{mcp_port}/mcp\nFOUNDRY_LOCAL_TOKEN_FILE={}",
        token.display()
    );
    io::stdout().flush()?;
    on_ready()?;
    loop {
        services.check()?;
        thread::sleep(POLL);
    }
}

fn parse(name: &'static str, args: impl Iterator<Item = OsString>) -> Options {
    let matches = Options::command()
        .bin_name(name)
        .get_matches_from(std::iter::once(OsString::from(name)).chain(args));
    Options::from_arg_matches(&matches).unwrap_or_else(|error| error.exit())
}

fn until_stopped(result: Result<()>) -> Result<()> {
    match result {
        Err(err)
            if STOP.load(Ordering::Relaxed)
                && err
                    .downcast_ref::<io::Error>()
                    .is_some_and(|e| e.kind() == io::ErrorKind::Interrupted) =>
        {
            Ok(())
        }
        result => result,
    }
}

pub(crate) fn run(args: impl Iterator<Item = OsString>) -> Result<()> {
    let opts = parse("strandcase workspace", args);
    watch_signals()?;
    until_stopped(start_workspace(opts, || Ok(())))
}

#[cfg(feature = "desktop")]
pub(crate) fn desktop(args: impl Iterator<Item = OsString>) -> Result<()> {
    let mut opts = parse("strandcase desktop", args);
    opts.site.get_or_insert(None);
    watch_signals()?;
    managed::session(
        &STOP,
        move |ready| until_stopped(start_workspace(opts, || Ok(ready.send(())?))),
        |on_exit| {
            let app = crate::desktop_app(Some(3000))?;
            let handle = app.handle().clone();
            on_exit
                .send(Box::new(move || {
                    // If the event loop has already exited, cleanup is already in progress.
                    let exit = handle.clone();
                    let _ = handle.run_on_main_thread(move || exit.exit(0));
                }))
                .map_err(|_| "workspace stopped while opening the Foundry window")?;
            #[cfg(target_os = "macos")]
            let code = app.run_return(|handle, event| {
                if matches!(
                    event,
                    tauri::RunEvent::WindowEvent {
                        event: tauri::WindowEvent::Destroyed,
                        ..
                    }
                ) {
                    handle.exit(0);
                }
            });
            #[cfg(any(target_os = "linux", windows))]
            let code = app.run_return(|_, _| {});
            if code != 0 {
                return Err(format!("Foundry window exited with status {code}").into());
            }
            Ok(())
        },
    )
}

#[cfg(test)]
mod option_tests {
    use super::*;

    #[test]
    fn local_title_is_opt_in_and_preserves_the_external_title_route() {
        let defaults = Options::try_parse_from(["workspace"]).unwrap();
        assert!(defaults.ollama_model.is_none() && defaults.title_agent_port.is_none());
        let both = Options::try_parse_from([
            "workspace",
            "--ollama-model",
            "archive:local",
            "--title-agent-port",
            "51000",
        ])
        .unwrap();
        assert_eq!(both.ollama_model.as_deref(), Some("archive:local"));
        assert_eq!(both.title_agent_port.unwrap().get(), 51000);
    }

    #[test]
    fn managed_titles_reject_port_collisions() {
        for (mcp, title, error) in [
            (LOCAL_TITLE_PORT, None, "MCP port"),
            (8081, NonZeroU16::new(LOCAL_TITLE_PORT), "title agent port"),
            (OLLAMA_PORT, None, "required by local Ollama"),
            (
                8081,
                NonZeroU16::new(OLLAMA_PORT),
                "required by local Ollama",
            ),
        ] {
            let err = workspace_ports(false, mcp, title, true, None, storage::Backend::Versity)
                .unwrap_err();
            assert!(err.to_string().contains(error), "{err}");
        }
    }

    #[test]
    fn site_flag_accepts_an_installed_or_explicit_standalone_site() {
        assert_eq!(Options::try_parse_from(["workspace"]).unwrap().site, None);
        assert_eq!(
            Options::try_parse_from(["workspace", "--site", "--node", "node"])
                .unwrap()
                .site,
            Some(None)
        );
        assert_eq!(
            Options::try_parse_from(["workspace", "--site", "/custom/server.js"])
                .unwrap()
                .site,
            Some(Some(PathBuf::from("/custom/server.js")))
        );
    }
}

#[cfg(all(any(target_os = "macos", windows), feature = "desktop"))]
pub(crate) fn installed_app() -> Result<bool> {
    Ok(Installation::current()?.is_foundry_app())
}

#[cfg(all(any(target_os = "macos", windows), feature = "desktop"))]
pub(crate) fn installed_desktop(args: impl Iterator<Item = OsString>) -> Result<()> {
    let mut opts = parse("strandcase desktop", args);
    opts.site.get_or_insert(None);
    watch_signals()?;
    #[cfg(windows)]
    let from_explorer = windows_ui::hide_own_console();
    let result = finder::run(opts);
    #[cfg(windows)]
    if from_explorer && let Err(error) = &result {
        windows_ui::startup_error(error.as_ref());
    }
    #[cfg(target_os = "macos")]
    if let Err(error) = &result
        && error.is::<installation::MissingMysql>()
    {
        use std::io::IsTerminal;
        if !io::stderr().is_terminal() {
            macos::show_missing_mysql();
        }
    }
    result
}
