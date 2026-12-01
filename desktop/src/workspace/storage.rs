//! The on-disk object-store format selects its server across workspace restarts.
use super::{WorkspaceState, command, file_arg, installation::Installation};
use crate::Result;
use std::{
    io,
    path::{Path, PathBuf},
    process::Command,
};

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(super) enum Backend {
    Seaweed,
    Versity,
}

impl Backend {
    pub(super) fn format(self) -> &'static str {
        match self {
            Self::Seaweed => "strandcase-workspace-v1",
            Self::Versity => "strandcase-workspace-v2-versity-posix",
        }
    }

    pub(super) fn name(self) -> &'static str {
        match self {
            Self::Seaweed => "SeaweedFS",
            Self::Versity => "VersityGW POSIX",
        }
    }

    pub(super) fn ports(self) -> &'static [u16] {
        match self {
            Self::Seaweed => &[18333, 19333, 18888, 18080, 28333, 29333, 28888, 28080],
            Self::Versity => &[18333],
        }
    }

    pub(super) fn health(self) -> (&'static str, u16) {
        match self {
            Self::Seaweed => ("/", 403),
            Self::Versity => ("/health", 200),
        }
    }

    pub(super) fn command(self, program: &Path, state: &WorkspaceState) -> Command {
        let mut storage = command(program, state);
        match self {
            Self::Versity => {
                storage
                    .args([
                        "--port",
                        "127.0.0.1:18333",
                        "--health",
                        "/health",
                        "--cors-allow-origin",
                        "http://localhost:3000",
                        "posix",
                        "--sidecar",
                    ])
                    .arg(state.root.join("s3-metadata"))
                    .args(["--dir-perms", "0700", "--file-perms", "0600"])
                    .arg(&state.objects)
                    .env("ROOT_ACCESS_KEY_ID", "foundry")
                    .env("ROOT_SECRET_ACCESS_KEY", &state.s3_secret);
            }
            Self::Seaweed => {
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
            }
        }
        storage
    }
}

pub(super) struct Selection<'a> {
    install: &'a Installation,
    weed: Option<&'a Path>,
    versitygw: Option<&'a Path>,
}

impl<'a> Selection<'a> {
    pub(super) fn new(
        install: &'a Installation,
        weed: Option<&'a Path>,
        versitygw: Option<&'a Path>,
    ) -> Self {
        Self {
            install,
            weed,
            versitygw,
        }
    }

    pub(super) fn requested(&self) -> Option<Backend> {
        self.weed
            .map(|_| Backend::Seaweed)
            .or_else(|| self.versitygw.map(|_| Backend::Versity))
    }

    pub(super) fn new_backend(&self) -> io::Result<Backend> {
        let backend = self.requested().unwrap_or_else(|| {
            if self.install.has_package() || self.program(Backend::Versity).is_ok() {
                Backend::Versity
            } else {
                Backend::Seaweed
            }
        });
        self.program(backend).map_err(io::Error::other)?;
        Ok(backend)
    }

    pub(super) fn program(&self, backend: Backend) -> Result<PathBuf> {
        match backend {
            Backend::Versity => self.install.bundled_program("versitygw", self.versitygw),
            Backend::Seaweed => self.install.path_program("weed", self.weed).map_err(|e|
                format!("{e}; a SeaweedFS workspace needs an external SeaweedFS binary (--weed PATH). To change formats, copy objects through S3 to a separate workspace.").into()),
        }
    }
}
