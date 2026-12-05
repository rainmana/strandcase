// SPDX-License-Identifier: Apache-2.0
//! Host the optional Linux agent in this process. The only host services visible
//! to the guest are the two private Foundry callbacks in this workspace.
mod vz;

use super::{Installation, Options, WorkspaceState, default_data_dir, ontology};
use crate::Result;
use std::fs;
use std::io;
use std::net::{Ipv4Addr, TcpListener};
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tokio::runtime::Runtime;
use tokio::sync::Semaphore;
use tokio::task::JoinHandle;

const USER_ADDON: &str = "agents/0.1.5-linux-arm64";
const IMAGE: &str = "Image";
const INITRD: &str = "initramfs.cpio.gz";
const MAX_STREAMS: usize = 64;

pub(super) fn discover(opts: &Options, install: &Installation) -> Result<Option<PathBuf>> {
    if let Some(path) = &opts.ontology_agent_vm {
        return Ok(Some(checked_images(&path.canonicalize()?, false)?));
    }
    if opts.no_ontology_agent
        || opts.ontology_agent.is_some()
        || opts.draft_model.is_some()
        || opts
            .title_agent_port
            .is_some_and(|port| port.get() == ontology::PORT)
    {
        return Ok(None);
    }
    let user = default_data_dir()
        .ok()
        .and_then(|workspace| workspace.parent().map(|parent| parent.join(USER_ADDON)));
    for (path, per_user) in user
        .into_iter()
        .map(|p| (p, true))
        .chain(install.bundled_vm_assets().map(|p| (p, false)))
    {
        match fs::symlink_metadata(&path) {
            Ok(_) => return Ok(Some(checked_images(&path, per_user)?)),
            Err(err) if err.kind() == io::ErrorKind::NotFound => continue,
            Err(err) => return Err(err.into()),
        }
    }
    Ok(None)
}

fn checked_images(dir: &Path, per_user: bool) -> Result<PathBuf> {
    if !fs::symlink_metadata(dir)?.is_dir() {
        return Err(format!("expected a guest image directory at {}", dir.display()).into());
    }
    // SAFETY: geteuid has no preconditions.
    let uid = unsafe { libc::geteuid() };
    if per_user {
        for parent in dir.ancestors() {
            let m = fs::symlink_metadata(parent)?;
            if !m.is_dir() || (m.uid() != uid && m.uid() != 0) || m.mode() & 0o022 != 0 {
                return Err(format!("unsafe ownership or permissions on guest image directory {} (use --no-ontology-agent to skip it)", parent.display()).into());
            }
        }
    }
    for name in [IMAGE, INITRD] {
        let path = dir.join(name);
        let m = fs::symlink_metadata(&path)
            .map_err(|e| format!("guest image {}: {e}", path.display()))?;
        if !m.is_file() || m.len() == 0 || (per_user && (m.uid() != uid || m.mode() & 0o022 != 0)) {
            return Err(format!("invalid guest image file {}", path.display()).into());
        }
    }
    Ok(dir.to_owned())
}

pub(super) struct Session {
    // Drop the relay runtime and join in-flight VZ connect calls before stopping the VM.
    _runtime: Runtime,
    listener: JoinHandle<io::Result<()>>,
    machine: Arc<vz::Machine>,
    graph: PathBuf,
}

impl Session {
    pub(super) fn start(dir: &Path, state: &WorkspaceState) -> Result<Self> {
        let incoming = TcpListener::bind((Ipv4Addr::LOCALHOST, ontology::PORT))?;
        incoming.set_nonblocking(true)?;
        let runtime = tokio::runtime::Builder::new_multi_thread()
            .worker_threads(2)
            .enable_all()
            .build()?;
        let graph = state.runtime.join("vm-graph.sock");
        let machine = Arc::new(vz::Machine::start(
            &dir.join(IMAGE),
            &dir.join(INITRD),
            &state.root.join("work"),
            &graph,
            runtime.handle().clone(),
        )?);
        let listener = runtime.spawn(serve_agent(incoming, Arc::clone(&machine)));
        Ok(Self {
            _runtime: runtime,
            listener,
            machine,
            graph,
        })
    }

    pub(super) fn graph_socket(&self) -> &Path {
        &self.graph
    }

    pub(super) fn check(&self) -> Result<()> {
        if !self.machine.running() {
            return Err("the Linux ontology guest stopped unexpectedly".into());
        }
        if self.listener.is_finished() {
            return Err("the ontology guest's loopback gRPC listener stopped".into());
        }
        Ok(())
    }
}

async fn serve_agent(incoming: TcpListener, machine: Arc<vz::Machine>) -> io::Result<()> {
    let incoming = tokio::net::TcpListener::from_std(incoming)?;
    let slots = Arc::new(Semaphore::new(MAX_STREAMS));
    loop {
        let (mut host, _) = incoming.accept().await?;
        let Ok(permit) = slots.clone().try_acquire_owned() else {
            continue;
        };
        let vm = Arc::clone(&machine);
        tokio::spawn(async move {
            let _slot = permit;
            // connectToPort completes on the VM's dedicated dispatch queue.
            if let Ok(Ok(connection)) =
                tokio::task::spawn_blocking(move || vm.connect_agent()).await
                && let Ok(mut guest) = connection.stream()
            {
                let _ = tokio::io::copy_bidirectional(&mut host, &mut guest).await;
            }
        });
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;
    use std::os::unix::fs::symlink;

    #[test]
    fn explicit_vm_owns_the_agent_port_and_cannot_override_another_selected_agent() {
        for args in [
            vec!["--no-ontology-agent"],
            vec!["--ontology-agent", "other"],
            vec!["--draft-model", "model"],
        ] {
            assert!(
                Options::try_parse_from(
                    ["workspace", "--ontology-agent-vm", "guest"]
                        .into_iter()
                        .chain(args)
                )
                .is_err()
            );
        }
        let agent = Some(ontology::Agent::AppleVm(Path::new("guest")));
        for mcp in [ontology::PORT, super::super::OLLAMA_PORT] {
            assert!(
                super::super::workspace_ports(
                    false,
                    mcp,
                    None,
                    false,
                    agent,
                    super::super::storage::Backend::Versity
                )
                .is_err()
            );
        }
    }

    #[test]
    fn rejects_partial_images_and_symlinks_before_boot() {
        let dir = std::env::temp_dir().join(format!("strandcase-vm-images-{}", std::process::id()));
        fs::create_dir(&dir).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) {
                let _ = fs::remove_dir_all(&self.0);
            }
        }
        let _cleanup = Cleanup(dir.clone());
        fs::write(dir.join(IMAGE), b"kernel").unwrap();
        assert!(checked_images(&dir, false).is_err());
        symlink(dir.join(IMAGE), dir.join(INITRD)).unwrap();
        assert!(checked_images(&dir, false).is_err());
        fs::remove_file(dir.join(INITRD)).unwrap();
        fs::write(dir.join(INITRD), b"ramdisk").unwrap();
        assert_eq!(checked_images(&dir, false).unwrap(), dir);
    }
}
