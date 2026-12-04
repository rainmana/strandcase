// SPDX-License-Identifier: Apache-2.0
//! Supervise an owner-supplied ontology agent using Foundry's local gRPC contract.
use super::Services;
use crate::Result;
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::DirBuilderExt;
use std::path::Path;
use std::process::{Command, Stdio};
use std::time::Duration;
use tonic::transport::Endpoint;

pub(super) const PORT: u16 = 50051;
const SCHEMA_VERSION: &str =
    include_str!("../../../upstream/foundry/backend/pb/proto/ontology_agent/v1/schema/VERSION");

// GetInfo is the sole RPC used by the launcher. These field numbers are from
// ontology_agent/v1/agent.proto; prost skips the other response fields.
#[derive(Clone, PartialEq, prost::Message)]
struct Info {
    #[prost(string, tag = "1")]
    contract_version: String,
    #[prost(string, tag = "3")]
    tools_version: String,
    #[prost(string, tag = "9")]
    extraction_prompt_version: String,
}

impl Info {
    fn validate(&self) -> Result<()> {
        let expected = SCHEMA_VERSION.split_whitespace().next().unwrap();
        if self.contract_version != expected {
            return Err(format!(
                "ontology agent is incompatible; Foundry requires GetInfo contract {expected}"
            )
            .into());
        }
        if self.tools_version.is_empty() || self.extraction_prompt_version.is_empty() {
            return Err(
                "ontology agent GetInfo did not identify its graph tools and extraction prompt"
                    .into(),
            );
        }
        Ok(())
    }
}

async fn available(endpoint: &Endpoint) -> Result<bool> {
    let Ok(channel) = endpoint.connect().await else {
        return Ok(false);
    };
    let mut grpc = tonic::client::Grpc::new(channel).max_decoding_message_size(16 * 1024);
    grpc.ready().await?;
    let path =
        tonic::codegen::http::uri::PathAndQuery::from_static("/ontology_agent.v1.Agent/GetInfo");
    let response: tonic::Response<Info> = grpc
        .unary(
            tonic::Request::new(()),
            path,
            tonic_prost::ProstCodec::default(),
        )
        .await
        .map_err(|_| "ontology agent failed the Foundry GetInfo RPC")?;
    response.get_ref().validate()?;
    Ok(true)
}

pub(super) fn start(program: &Path, services: &mut Services<'_>) -> Result<()> {
    let private = services.state.runtime.join("ontology-agent");
    #[cfg(unix)]
    fs::DirBuilder::new().mode(0o700).create(&private)?;
    #[cfg(windows)]
    fs::create_dir(&private)?;
    let addr = format!("127.0.0.1:{PORT}");
    let mut cmd = Command::new(program);
    cmd.env_clear()
        .current_dir(&private)
        .env("HOME", &private)
        .env("TMPDIR", &private)
        .stdin(Stdio::null())
        .args(["serve", "--addr", &addr, "--files-root"])
        .arg(services.state.root.join("work"))
        .args([
            "--allow-private-model-hosts",
            "--max-concurrent-turns",
            "2",
            "--max-concurrent-reads",
            "8",
            "--max-concurrent-asks",
            "4",
            "--max-concurrent-titles",
            "4",
            "--max-concurrent-probes",
            "1",
            "--drain-secs",
            "100",
        ]);
    super::set_platform_environment(&mut cmd);
    #[cfg(unix)]
    cmd.env("PATH", "/usr/bin:/bin");
    services.start(cmd, "ontology-agent", 120)?;
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let endpoint = Endpoint::from_shared(format!("http://{addr}"))?;
    services.ready("ontology agent", |_| {
        runtime.block_on(async {
            tokio::time::timeout(Duration::from_secs(3), available(&endpoint))
                .await
                .map_err(|_| "ontology agent GetInfo timed out")?
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::workspace::{Options, storage, workspace_ports};
    use clap::Parser;

    #[test]
    fn explicit_full_agent_owns_its_port_and_preserves_the_external_default() {
        let defaults = Options::try_parse_from(["workspace"]).unwrap();
        assert!(defaults.ontology_agent.is_none());
        let flags = Options::try_parse_from(["workspace", "--ontology-agent", "./agent"]).unwrap();
        assert_eq!(flags.ontology_agent.as_deref(), Some(Path::new("./agent")));
        let ports = |mcp, enabled| {
            workspace_ports(false, mcp, None, false, enabled, storage::Backend::Versity)
        };
        assert!(!ports(8081, false).unwrap().contains(&PORT));
        assert!(ports(8081, true).unwrap().contains(&PORT));
        assert!(ports(PORT, true).is_err());
    }

    #[test]
    fn rejects_old_contract_and_title_only_services() {
        let mut info = Info {
            contract_version: "4.35.0".into(),
            tools_version: "tools".into(),
            extraction_prompt_version: "prompt".into(),
        };
        info.validate().unwrap();
        info.contract_version = "4.30.0".into();
        assert!(info.validate().is_err());
        info.contract_version = "4.35.0".into();
        info.tools_version.clear();
        assert!(info.validate().is_err());
    }
}
