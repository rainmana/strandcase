//! Local graph storage, offline evidence and HelixDB transports.

pub mod evidence;

use std::fs::{self, File};
use std::io;
use std::net::{Ipv4Addr, SocketAddr};
use std::num::NonZeroU16;
use std::path::{Path, PathBuf};

use clap::{Args, Parser, Subcommand};
use server::{CacheConfig, ServerConfig, ServerResult, StorageConfig};

#[derive(Parser)]
#[command(
    name = "strandcase",
    version,
    about = "Run a local Strandcase database"
)]
struct Cli {
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    /// Start the disk-backed HelixDB HTTP and gRPC APIs on IPv4 loopback.
    Serve(Serve),
    /// Store or verify a resolved batch of row and quotation evidence offline.
    #[command(subcommand)]
    Evidence(evidence::Command),
}

#[derive(Args)]
struct Serve {
    /// Storage directory. Defaults to Strandcase in the user's local data directory.
    #[arg(long, value_name = "DIRECTORY")]
    data_dir: Option<PathBuf>,

    /// Port for local HTTP clients.
    #[arg(long, default_value = "6969")]
    http_port: NonZeroU16,

    /// Port for local gRPC clients.
    #[arg(long, default_value = "6970")]
    grpc_port: NonZeroU16,

    /// Close the database when a supervising process closes its stdin pipe.
    #[arg(long)]
    shutdown_on_stdin_close: bool,
}

/// Dispatch `strandcase serve` or `strandcase evidence` using process arguments. Call on the main
/// thread before starting another async runtime or a desktop event loop.
pub fn run_from_env() -> ServerResult<()> {
    let args = match Cli::parse().command {
        Command::Serve(args) => args,
        Command::Evidence(command) => return evidence::run(command),
    };
    if args.http_port == args.grpc_port {
        return Err("HTTP and gRPC must use distinct ports".into());
    }
    let root = args
        .data_dir
        .or_else(|| local_data_dir().map(|p| p.join("Strandcase")))
        .ok_or("Could not locate your local data directory. Use --data-dir DIRECTORY.")?;
    let _lock = lock_data_dir(&root)?;
    let config = ServerConfig {
        http_addr: SocketAddr::from((Ipv4Addr::LOCALHOST, args.http_port.get())),
        grpc_addr: SocketAddr::from((Ipv4Addr::LOCALHOST, args.grpc_port.get())),
        db_path: String::from("db/"),
        storage: StorageConfig::Disk {
            root: root.clone(),
            cache: CacheConfig::Memory,
        },
        index_operation_queue: Default::default(),
        wal_flush_interval_ms: None,
        sst_compression: Default::default(),
        vector_bulk_build_memory: Default::default(),
    };

    eprintln!(
        "Database: {}\nHTTP: http://{}\ngRPC: {}",
        root.display(),
        config.http_addr,
        config.grpc_addr
    );
    server::init_tracing_from_env();
    let runtime = tokio::runtime::Builder::new_multi_thread()
        .enable_all()
        .build()?;
    runtime.block_on(server::run_with_shutdown(
        config,
        shutdown(args.shutdown_on_stdin_close),
    ))
}

fn local_data_dir() -> Option<PathBuf> {
    #[cfg(windows)]
    let root = std::env::var_os("LOCALAPPDATA").map(PathBuf::from);
    #[cfg(target_os = "macos")]
    let root = std::env::home_dir().map(|home| home.join("Library").join("Application Support"));
    #[cfg(all(unix, not(target_os = "macos")))]
    let root = std::env::var_os("XDG_DATA_HOME")
        .map(PathBuf::from)
        .filter(|p| p.is_absolute())
        .or_else(|| std::env::home_dir().map(|home| home.join(".local").join("share")));
    root.filter(|p| p.is_absolute())
}

fn lock_data_dir(root: &Path) -> io::Result<File> {
    let mut directory = fs::DirBuilder::new();
    directory.recursive(true);
    #[cfg(unix)]
    {
        use std::os::unix::fs::DirBuilderExt;
        directory.mode(0o700);
    }
    directory.create(root)?;
    // Keep the same inode on disk across runs; dropping the open file releases the lock.
    let lock = File::options()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .open(root.join(".strandcase.lock"))?;
    lock.try_lock().map_err(|error| {
        io::Error::other(format!(
            "Could not lock database directory {}: {error}",
            root.display()
        ))
    })?;
    Ok(lock)
}

async fn shutdown(supervised: bool) {
    // A detached blocking reader can die with the process. Tokio's async stdin
    // reader would keep its runtime waiting if Ctrl-C arrives before EOF.
    let stdin_closed = async {
        if !supervised {
            return std::future::pending::<()>().await;
        }
        let (tx, rx) = tokio::sync::oneshot::channel();
        std::thread::spawn(move || {
            let _ = io::copy(&mut io::stdin().lock(), &mut io::sink());
            let _ = tx.send(());
        });
        let _ = rx.await;
    };
    #[cfg(unix)]
    let terminate = async {
        use tokio::signal::unix::{SignalKind, signal};
        if let Ok(mut signal) = signal(SignalKind::terminate()) {
            signal.recv().await;
        } else {
            std::future::pending::<()>().await;
        }
    };
    #[cfg(not(unix))]
    let terminate = std::future::pending::<()>();
    // A service launched without an attached console may have no Ctrl-C
    // handler. Continue serving until its supervisor closes the pipe.
    let interrupt = async {
        if tokio::signal::ctrl_c().await.is_err() {
            std::future::pending::<()>().await;
        }
    };
    tokio::select! {
        _ = interrupt => {}
        _ = terminate => {}
        _ = stdin_closed => {}
    }
}
