use std::{env, error::Error, net::Ipv4Addr, process::ExitCode};

use axum::{Router, http::header, response::IntoResponse, routing::get};

mod models;
#[cfg(all(
    any(target_os = "linux", target_os = "macos", windows),
    feature = "database"
))]
mod workspace;

type Result<T> = std::result::Result<T, Box<dyn Error + Send + Sync>>;

const HELP: &str = "Strandcase\n\n  strandcase                         Open the installed desktop app\n  strandcase viewer                  Open the Foundry schema viewer\n  strandcase foundry [--port PORT]   Open a running local Foundry site (default 3000)\n  strandcase web [--port PORT]       Serve the viewer on 127.0.0.1 (default 8787)\n  strandcase model decide|chat|info  Query a chosen model endpoint (see model --help)\n  strandcase evidence put|get        Store or verify cited evidence offline (see evidence --help)\n  strandcase serve --data-dir DIR    Start the HelixDB engine (see serve --help)\n  strandcase workspace [--site]      Start a persistent Foundry API and MCP server (see workspace --help)\n  strandcase desktop                 Start the local workspace and open its Foundry window";

fn asset(mime: &'static str, contents: &'static [u8]) -> impl IntoResponse {
    (
        [
            (header::CONTENT_TYPE, mime),
            (header::X_CONTENT_TYPE_OPTIONS, "nosniff"),
            (header::CACHE_CONTROL, "no-store"),
            (
                header::CONTENT_SECURITY_POLICY,
                "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
            ),
        ],
        contents,
    )
}

async fn web(port: u16) -> Result<()> {
    // Only compiled assets are routable. Opened files are read in the viewer.
    let site = Router::new()
        .route(
            "/",
            get(async || {
                asset(
                    "text/html; charset=utf-8",
                    include_bytes!("../dist/index.html"),
                )
            }),
        )
        .route(
            "/app.js",
            get(async || {
                asset(
                    "text/javascript; charset=utf-8",
                    include_bytes!("../dist/app.js"),
                )
            }),
        )
        .route(
            "/app.css",
            get(async || asset("text/css; charset=utf-8", include_bytes!("../dist/app.css"))),
        );
    let listener = tokio::net::TcpListener::bind((Ipv4Addr::LOCALHOST, port)).await?;
    println!("http://{}", listener.local_addr()?);
    axum::serve(listener, site)
        .with_graceful_shutdown(async {
            // A supervisor can start web mode without an attached Windows console.
            if tokio::signal::ctrl_c().await.is_err() {
                std::future::pending::<()>().await;
            }
        })
        .await?;
    Ok(())
}

#[cfg(feature = "desktop")]
struct FoundryWindow {
    config: tauri::utils::config::WindowConfig,
    site: tauri::Url,
}

#[cfg(feature = "desktop")]
impl FoundryWindow {
    fn prepare(context: &mut tauri::Context<tauri::Wry>, port: u16) -> Result<Self> {
        // Foundry verifies the localhost hostname against its configured site origin.
        let site: tauri::Url = format!("http://localhost:{port}/").parse()?;
        let config = context
            .config_mut()
            .app
            .windows
            .first_mut()
            .ok_or("missing window configuration")?;
        config.create = false;
        config.url = tauri::WebviewUrl::External(site.clone());
        config.title = "Strandcase · Helix Foundry".into();
        Ok(Self {
            config: config.clone(),
            site,
        })
    }

    fn open(self, handle: &tauri::AppHandle) -> tauri::Result<()> {
        tauri::WebviewWindowBuilder::from_config(handle, &self.config)?
            .on_navigation(move |destination| destination.origin() == self.site.origin())
            .on_new_window(|_, _| tauri::webview::NewWindowResponse::Deny)
            .build()?;
        Ok(())
    }
}

#[cfg(feature = "desktop")]
fn desktop_app(site_port: Option<u16>) -> Result<tauri::App> {
    let mut context = tauri::generate_context!();
    let mut builder = tauri::Builder::default();
    if let Some(port) = site_port {
        let address = std::net::SocketAddr::from((Ipv4Addr::LOCALHOST, port));
        std::net::TcpStream::connect_timeout(&address, std::time::Duration::from_secs(2))
            .map_err(|e| format!("local Foundry site at localhost:{port} is unavailable: {e}"))?;
        let window = FoundryWindow::prepare(&mut context, port)?;
        builder = builder.setup(move |app| Ok(window.open(app.handle())?));
    }
    Ok(builder.build(context)?)
}

#[cfg(feature = "desktop")]
fn desktop(site_port: Option<u16>) -> Result<()> {
    desktop_app(site_port)?.run(|_, _| {});
    Ok(())
}

fn port_option(mut args: impl Iterator<Item = std::ffi::OsString>, default: u16) -> Result<u16> {
    match (args.next(), args.next(), args.next()) {
        (None, None, None) => Ok(default),
        (Some(flag), Some(value), None) if flag == "--port" => {
            Ok(value.to_str().ok_or("invalid port")?.parse::<u16>()?)
        }
        _ => Err("expected --port PORT".into()),
    }
}

fn run() -> Result<()> {
    let mut args = env::args_os().skip(1);
    let command = args.next();
    let command = command
        .as_ref()
        .map(|arg| arg.to_str().ok_or("invalid command"))
        .transpose()?;
    match command {
        #[cfg(all(target_os = "macos", feature = "database"))]
        Some("__workspace-watchdog") => workspace::watchdog(),
        #[cfg(all(windows, feature = "database"))]
        Some("__workspace-console-break") if args.next().is_none() => {
            Ok(workspace::console_break()?)
        }
        None => {
            #[cfg(all(
                any(target_os = "macos", windows),
                feature = "desktop",
                feature = "database"
            ))]
            if workspace::installed_app()? {
                return workspace::installed_desktop(args);
            }
            #[cfg(feature = "desktop")]
            return desktop(None);
            #[cfg(not(feature = "desktop"))]
            return Err("this build has no desktop shell; use 'strandcase web'".into());
        }
        Some("viewer") => {
            if args.next().is_some() {
                return Err("usage: strandcase viewer".into());
            }
            #[cfg(feature = "desktop")]
            return desktop(None);
            #[cfg(not(feature = "desktop"))]
            return Err("this build has no desktop shell; use 'strandcase web'".into());
        }
        Some("serve" | "evidence") => {
            #[cfg(feature = "database")]
            return strandcase_native::run_from_env();
            #[cfg(not(feature = "database"))]
            return Err("this build was compiled without the database feature".into());
        }
        Some("desktop") => {
            #[cfg(all(
                any(target_os = "linux", target_os = "macos", windows),
                feature = "database",
                feature = "desktop"
            ))]
            return workspace::desktop(args);
            #[cfg(not(all(any(target_os = "linux", target_os = "macos", windows), feature = "database", feature = "desktop")))]
            return Err("the managed Foundry desktop requires a native build with desktop and database features".into());
        }
        Some("workspace") => {
            #[cfg(all(
                any(target_os = "linux", target_os = "macos", windows),
                feature = "database"
            ))]
            return workspace::run(args);
            #[cfg(not(all(
                any(target_os = "linux", target_os = "macos", windows),
                feature = "database"
            )))]
            return Err("workspace requires a native build with the database feature".into());
        }
        Some("foundry") => {
            #[cfg(feature = "desktop")]
            return desktop(Some(port_option(args, 3000)?));
            #[cfg(not(feature = "desktop"))]
            return Err("the foundry window requires the desktop feature".into());
        }
        Some("model") => models::run(args),
        Some("web") => {
            let port = port_option(args, 8787)?;
            tokio::runtime::Runtime::new()?.block_on(web(port))
        }
        Some("--help" | "-h" | "help") => {
            println!("{HELP}");
            Ok(())
        }
        _ => Err(format!("unknown command\n\n{HELP}").into()),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(err) => {
            eprintln!("strandcase: {err}");
            ExitCode::FAILURE
        }
    }
}
