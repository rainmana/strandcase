//! Supervise a single owner's native Foundry services on Linux.
mod site;
mod state;

use crate::Result;
use clap::Parser;
use reqwest::blocking::{Client, Response};
use state::WorkspaceState;
use std::env;
use std::ffi::OsString;
use std::fs::{self, OpenOptions};
use std::io::{self, Read, Write};
use std::net::{Ipv4Addr, TcpListener};
use std::num::NonZeroU16;
use std::os::linux::net::SocketAddrExt;
use std::os::unix::fs::{OpenOptionsExt, PermissionsExt};
use std::os::unix::net::{SocketAddr as UnixAddr, UnixListener};
use std::os::unix::process::CommandExt;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, ExitStatus, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::thread;
use std::time::{Duration, Instant};

const CONFIG: &[u8] = include_bytes!("../../../upstream/foundry/backend/cmd/foundry/foundry.yaml");
const POLL: Duration = Duration::from_millis(150);
static STOP: AtomicBool = AtomicBool::new(false);

/// Start HelixDB and the Foundry API/MCP with persistent local SQL and object storage.
#[derive(Parser)]
#[command(bin_name = "strandcase workspace")]
struct Options {
    /// Private directory for this owner's database, documents, keys and logs.
    #[arg(long, value_name = "DIR")]
    data_dir: PathBuf,
    #[arg(long, default_value = "foundry")]
    foundry: PathBuf,
    #[arg(long, default_value = "mysqld")]
    mysqld: PathBuf,
    #[arg(long, default_value = "mysql")]
    mysql: PathBuf,
    #[arg(long, default_value = "weed")]
    weed: PathBuf,
    /// MySQL installation prefix (for an unpacked distribution).
    #[arg(long)]
    mysql_basedir: Option<PathBuf>,
    /// MySQL directory containing english/errmsg.sys.
    #[arg(long)]
    mysql_messages: Option<PathBuf>,
    /// Loopback port for Foundry REST and MCP.
    #[arg(long, default_value = "8081")]
    mcp_port: NonZeroU16,
    /// Also serve the local Foundry standalone site on localhost:3000.
    #[arg(long, value_name = "SERVER.JS")]
    site: Option<PathBuf>,
    /// Node executable for the optional site.
    #[arg(long, requires = "site")]
    node: Option<PathBuf>,
}

fn executable(input: &Path) -> Result<PathBuf> {
    let candidates = if input.components().count() == 1 && !input.starts_with(".") {
        env::split_paths(&env::var_os("PATH").unwrap_or_default())
            .map(|dir| dir.join(input))
            .collect()
    } else {
        vec![input.to_owned()]
    };
    for path in candidates {
        if fs::metadata(&path).is_ok_and(|m| m.is_file() && m.permissions().mode() & 0o111 != 0) {
            return Ok(fs::canonicalize(path)?);
        }
    }
    Err(format!("missing executable: {}", input.display()).into())
}

extern "C" fn request_shutdown(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}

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

// Reserve the fixed service group across workspace directories, then detect unrelated listeners.
fn check_ports(site: bool, mcp_port: u16) -> Result<UnixListener> {
    let guard = UnixListener::bind_addr(&UnixAddr::from_abstract_name(
        b"strandcase-foundry-workspace",
    )?)
    .map_err(|e| format!("workspace service ports already in use: {e}"))?;
    let ports = [
        15061, 18083, 16969, 16970, 18333, 19333, 18888, 18080, 28333, 29333, 28888, 28080, 8097,
        8098, 8099, 8100, 8101, 8102, 8103, 50068,
    ];
    if ports.contains(&mcp_port) || (site && mcp_port == 3000) {
        return Err(format!("MCP port {mcp_port} conflicts with another workspace service").into());
    }
    for port in ports
        .into_iter()
        .chain([mcp_port])
        .chain(site.then_some(3000))
    {
        TcpListener::bind((Ipv4Addr::LOCALHOST, port))
            .map_err(|e| format!("workspace port 127.0.0.1:{port} is unavailable: {e}"))?;
    }
    Ok(guard)
}

struct Process {
    child: Child,
    log: PathBuf,
    grace: Duration,
}

impl Drop for Process {
    fn drop(&mut self) {
        if self.child.try_wait().is_ok_and(|s| s.is_some()) {
            return;
        }
        // The graph also responds to its supervisor closing stdin.
        drop(self.child.stdin.take());
        // SAFETY: this still-unreaped child owns the PID.
        unsafe { libc::kill(self.child.id() as libc::pid_t, libc::SIGTERM) };
        let deadline = Instant::now() + self.grace;
        while Instant::now() < deadline {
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
    fn spawn(&self, mut cmd: Command, name: &str, grace_secs: u64) -> Result<Process> {
        check_stop()?;
        let log = self.state.logs.join(format!("{name}.log"));
        let output = OpenOptions::new()
            .create(true)
            .append(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&log)?;
        if !output.metadata()?.is_file() {
            return Err(format!("expected a regular service log at {}", log.display()).into());
        }
        cmd.stdout(output.try_clone()?)
            .stderr(output)
            .process_group(0);
        let supervisor = std::process::id() as libc::pid_t;
        // SAFETY: the post-fork closure uses only syscalls. The parent check closes
        // the race between fork and installing the Linux parent-death signal.
        unsafe {
            cmd.pre_exec(move || {
                libc::umask(0o077);
                if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGTERM) == -1 {
                    return Err(io::Error::last_os_error());
                }
                if libc::getppid() != supervisor {
                    return Err(io::Error::from_raw_os_error(libc::ESRCH));
                }
                Ok(())
            });
        }
        let child = cmd
            .spawn()
            .map_err(|e| format!("could not start {name}: {e}"))?;
        Ok(Process {
            child,
            log,
            grace: Duration::from_secs(grace_secs),
        })
    }

    fn start(&mut self, cmd: Command, name: &str, grace_secs: u64) -> Result<()> {
        let process = self.spawn(cmd, name, grace_secs)?;
        self.running.push(process);
        Ok(())
    }

    fn check(&mut self) -> Result<()> {
        check_stop()?;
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
    for key in ["PATH", "LD_LIBRARY_PATH"] {
        if let Some(value) = env::var_os(key) {
            cmd.env(key, value);
        }
    }
    cmd
}

// Keep filesystem paths as native arguments. Some MySQL/Seaweed options require a single flag=value.
fn file_arg(prefix: &str, path: &Path) -> OsString {
    let mut arg = OsString::from(prefix);
    arg.push(path);
    arg
}

fn start_workspace(opts: Options) -> Result<()> {
    let foundry = executable(&opts.foundry)?;
    let mysql = executable(&opts.mysql)?;
    let mysqld = executable(&opts.mysqld)?;
    let weed = executable(&opts.weed)?;
    let basedir = opts.mysql_basedir.map(fs::canonicalize).transpose()?;
    let messages = opts.mysql_messages.map(fs::canonicalize).transpose()?;
    let site = opts
        .site
        .map(|entry| -> Result<_> {
            Ok((
                executable(opts.node.as_deref().unwrap_or(Path::new("node")))?,
                fs::canonicalize(entry)?,
            ))
        })
        .transpose()?;
    let state = WorkspaceState::open(&opts.data_dir)?;
    let mcp_port = opts.mcp_port.get();
    let _ports = check_ports(site.is_some(), mcp_port)?;
    let client = Client::builder()
        .no_proxy()
        .redirect(reqwest::redirect::Policy::none())
        .timeout(Duration::from_secs(2))
        .build()?;
    let mut services = Services {
        state: &state,
        running: Vec::new(),
    };
    let socket = state.runtime.join("mysql.sock");
    let server = |dir: &Path| {
        let mut cmd = command(&mysqld, &state);
        cmd.arg("--no-defaults")
            .arg(file_arg("--datadir=", dir))
            .arg("--secure-file-priv=NULL");
        if let Some(dir) = &basedir {
            cmd.arg(file_arg("--basedir=", dir));
        }
        if let Some(dir) = &messages {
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
    db.args(["--skip-networking", "--mysqlx=off"])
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
        let mut cmd = command(&mysql, &state);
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

    let mut storage = command(&weed, &state);
    storage
        .arg("server")
        .arg(file_arg("-dir=", &state.objects))
        .args([
            "-ip=127.0.0.1",
            "-ip.bind=127.0.0.1",
            "-s3",
            "-s3.ip.bind=127.0.0.1",
            "-s3.port=18333",
            "-master.port=19333",
            "-filer.port=18888",
            "-volume.port=18080",
            "-master.telemetry=false",
            "-s3.allowedOrigins=http://localhost:3000",
            "-filer.allowedOrigins=http://localhost:3000",
            "-filer.exposeDirectoryData=false",
            "-master.volumeSizeLimitMB=128",
            "-volume.max=0",
        ])
        .arg(file_arg("-s3.config=", &state.runtime.join("s3.json")));
    services.start(storage, "storage", 60)?;
    services.ready("SeaweedFS S3", |_| {
        Ok(status(&client, 18333, "/") == Some(403))
    })?;

    let mut graph = command(&env::current_exe()?, &state);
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
    api.arg("-config")
        .arg(&config)
        .env(
            "HELIX_DB_DSN",
            format!(
                "foundry@unix({})/foundry?parseTime=true&multiStatements=true",
                socket.display()
            ),
        )
        .env("HELIX_LOCAL__SECRETS_DIR", &state.secrets)
        .env("HELIX_LOCAL__S3__ENDPOINT", "http://127.0.0.1:18333")
        .env("HELIX_LOCAL__MCP_PORT", mcp_port.to_string())
        .env("HELIX_LOCAL__LISTEN__REST", format!("127.0.0.1:{mcp_port}"))
        .env("HELIX_LOCAL__LISTEN__GRPC", "127.0.0.1:15061")
        .env("HELIX_LOCAL__LISTEN__HEALTH", "127.0.0.1:18083")
        .env("HELIX_LOCAL__HELIX_URL", "http://127.0.0.1:16969")
        .env("HELIX_FOUNDRY__GRAPH__AGENT__WORK_DIR", &work)
        .env("HELIX_FOUNDRY__ONTOLOGY__AGENT__WORK_DIR", &work)
        .env("HELIX_FOUNDRY__AI__DEFAULT__PROVIDER", "none")
        .env("HELIX_FOUNDRY__SLACK__ENABLED", "false");
    // The linked Foundry local command gives its workers 30 seconds to drain.
    services.start(api, "foundry", 40)?;
    services.ready("Foundry", |_| {
        Ok(status(&client, 18083, "/readyz") == Some(200)
            && status(&client, mcp_port, "/v1/whoami") == Some(401))
    })?;

    let token = state.secrets.join("site-token");
    if let Some((node, entry)) = site {
        services.start(site::command(&node, &entry, &token, mcp_port)?, "site", 30)?;
        services.ready("Foundry site", |_| Ok(site_owner_ready(&client)))?;
        println!("Foundry site: http://localhost:3000");
    }
    println!(
        "MCP: http://localhost:{mcp_port}/mcp\nFOUNDRY_LOCAL_TOKEN_FILE={}",
        token.display()
    );
    io::stdout().flush()?;
    loop {
        services.check()?;
        thread::sleep(POLL);
    }
}

pub(crate) fn run(args: impl Iterator<Item = OsString>) -> Result<()> {
    let opts =
        Options::parse_from(std::iter::once(OsString::from("strandcase workspace")).chain(args));
    watch_signals()?;
    match start_workspace(opts) {
        Err(_) if STOP.load(Ordering::Relaxed) => Ok(()),
        result => result,
    }
}
