//! The on-disk object-store format selects its server across workspace restarts.
use super::{WorkspaceState, command, file_arg, installation::Installation, response, status};
use crate::Result;
use reqwest::blocking::Client;
use serde_json::Value;
use std::collections::HashSet;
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

    pub(super) fn ready(self, client: &Client) -> bool {
        match self {
            Self::Versity => status(client, 18333, "/health") == Some(200),
            Self::Seaweed => {
                // S3 can reject an anonymous request before the master has routes for
                // the volumes mounted after a restart. Reads need those routes.
                if status(client, 18333, "/") != Some(403)
                    || status(client, 18888, "/readyz") != Some(200)
                    || status(client, 18080, "/readyz") != Some(200)
                {
                    return false;
                }
                let json = |port, path| -> Option<Value> {
                    let reply = response(client, port, path, "127.0.0.1")?;
                    if !reply.status().is_success() {
                        return None;
                    }
                    serde_json::from_reader(reply).ok()
                };
                matches!(
                    (json(18080, "/status"), json(19333, "/vol/status")),
                    (Some(mounted), Some(master)) if routes_registered(&mounted, &master)
                )
            }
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

// SeaweedFS 4.47 exposes full volume records under DataCenters -> rack -> node
// in /vol/status. Its /dir/status ID display can be truncated on large stores.
fn routes_registered(volume: &Value, master: &Value) -> bool {
    let Some(data_centers) = master
        .pointer("/Volumes/DataCenters")
        .and_then(Value::as_object)
    else {
        return false;
    };
    let local_node = data_centers
        .values()
        .filter_map(Value::as_object)
        .flat_map(|racks| racks.values())
        .find_map(|nodes| nodes.get("127.0.0.1:18080"));
    let Some(registered) = local_node.and_then(Value::as_array) else {
        return false;
    };
    let Some(ids) = registered
        .iter()
        .map(|v| v["Id"].as_u64())
        .collect::<Option<HashSet<_>>>()
    else {
        return false;
    };
    match volume.get("Volumes") {
        // A new volume server reports null until the first object is allocated.
        Some(Value::Null) => true,
        Some(Value::Array(mounted)) => mounted
            .iter()
            .all(|v| v["Id"].as_u64().is_some_and(|id| ids.contains(&id))),
        _ => false,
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

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn seaweed_waits_for_routes_to_every_mounted_volume_on_this_node() {
        let local = json!({"Volumes": [{"Id": 6}, {"Id": 9}]});
        let master = |volumes: Value| {
            json!({
                "Volumes": {"DataCenters": {"dc": {"rack": {"127.0.0.1:18080": volumes,
                    "127.0.0.1:9999": [{"Id": 6}, {"Id": 9}]}}}}
            })
        };
        assert!(!routes_registered(&local, &master(json!([]))));
        assert!(!routes_registered(
            &local,
            &master(json!([{"Id": 1}, {"Id": 6}]))
        ));
        assert!(routes_registered(
            &local,
            &master(json!([{"Id": 9}, {"Id": 6}]))
        ));
    }

    #[test]
    fn seaweed_accepts_a_registered_empty_node_and_rejects_missing_status() {
        let new = json!({"Volumes": null});
        let empty_node = json!({"Volumes":{"DataCenters":{"dc":{"rack":{"127.0.0.1:18080":[]}}}}});
        assert!(!routes_registered(
            &new,
            &json!({"Volumes":{"DataCenters":{}}})
        ));
        assert!(routes_registered(&new, &empty_node));
        assert!(!routes_registered(&json!({}), &empty_node));
        assert!(!routes_registered(&json!({"Volumes":[{}]}), &empty_node));
    }
}
