use std::{env, io, path::Path, process::Command};

/// Run the owner's prepared standalone site against this workspace's API.
pub(super) fn command(
    node: &Path,
    entry: &Path,
    token_file: &Path,
    mcp_port: u16,
) -> crate::Result<Command> {
    let entry = entry.canonicalize().map_err(|err| {
        io::Error::new(
            err.kind(),
            format!("cannot open --site {}: {err}", entry.display()),
        )
    })?;
    if !entry.is_file() {
        return Err("--site must be the standalone Foundry server.js file".into());
    }
    let root = entry.parent().ok_or("--site has no containing directory")?;
    let mut command = Command::new(node);
    command
        .arg(&entry)
        .current_dir(root)
        .stdin(std::process::Stdio::null())
        .env_clear();
    super::set_platform_environment(&mut command);
    // A portable Node distribution may use these for its executable or libraries.
    for key in ["PATH", "LD_LIBRARY_PATH"] {
        if let Some(value) = env::var_os(key) {
            command.env(key, value);
        }
    }
    #[cfg(target_os = "macos")]
    command.env("STRANDCASE_MACOS_SITE", "1");
    command
        .env("HOSTNAME", "127.0.0.1")
        .env("PORT", "3000")
        .env("NODE_ENV", "production")
        .env("NEXT_PUBLIC_FOUNDRY_MODE", "local")
        .env("NEXT_TELEMETRY_DISABLED", "1")
        .env("FOUNDRY_ORIGIN", "http://localhost:3000")
        .env("HELIX_WFE_ORIGIN", format!("http://127.0.0.1:{mcp_port}"))
        .env("FOUNDRY_LOCAL_TOKEN_FILE", token_file);
    Ok(command)
}
