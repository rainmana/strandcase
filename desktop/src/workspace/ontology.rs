// SPDX-License-Identifier: Apache-2.0
//! Supervise the selected ontology agent using Foundry's local gRPC contract.
use super::{Installation, OLLAMA_PORT, Services};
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

#[derive(Clone, Copy)]
pub(super) enum Agent<'a> {
    Upstream(&'a Path),
    Draft(&'a str),
    #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
    AppleVm(&'a Path),
}

impl Agent<'_> {
    pub(super) fn uses_local_model_port(self) -> bool {
        !matches!(self, Self::Upstream(_))
    }
}

// GetInfo is the sole RPC used by the launcher. These field numbers are from
// ontology_agent/v1/agent.proto; prost skips the other response fields.
#[derive(Clone, PartialEq, prost::Message)]
struct Info {
    #[prost(string, tag = "1")]
    contract_version: String,
    #[prost(string, tag = "3")]
    tools_version: String,
    #[prost(string, tag = "6")]
    build: String,
    #[prost(string, tag = "9")]
    extraction_prompt_version: String,
}

impl Info {
    fn validate(&self, agent: Agent<'_>) -> Result<()> {
        let expected = SCHEMA_VERSION.split_whitespace().next().unwrap();
        if self.contract_version != expected {
            return Err(format!(
                "ontology agent is incompatible; Foundry requires GetInfo contract {expected}"
            )
            .into());
        }
        match agent {
            _ if !matches!(agent, Agent::Draft(_))
                && (self.tools_version.is_empty() || self.extraction_prompt_version.is_empty()) =>
            {
                Err(
                    "ontology agent GetInfo did not identify its graph tools and extraction prompt"
                        .into(),
                )
            }
            Agent::Draft(_) if self.build != "strandcase-draft/1" => {
                Err("the installed helper does not support portable document drafting".into())
            }
            _ => Ok(()),
        }
    }
}

async fn available(endpoint: &Endpoint, agent: Agent<'_>) -> Result<bool> {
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
        .await?;
    response.get_ref().validate(agent)?;
    Ok(true)
}

pub(super) fn start(
    agent: Agent<'_>,
    install: &Installation,
    services: &mut Services<'_>,
) -> Result<()> {
    match agent {
        #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
        Agent::AppleVm(assets) => {
            services.vm = Some(super::apple_vm::Session::start(assets, services.state)?);
        }
        Agent::Upstream(path) => {
            let program = install.path_program("ontology-agent", Some(path))?;
            start_process(agent, &program, services)?;
        }
        Agent::Draft(_) => {
            let program = install.bundled_program("strandcase-title-agent", None)?;
            start_process(agent, &program, services)?;
        }
    }
    let addr = format!("127.0.0.1:{PORT}");
    let runtime = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()?;
    let endpoint = Endpoint::from_shared(format!("http://{addr}"))?;
    services.ready("ontology agent GetInfo", |_| {
        runtime.block_on(async {
            let probe =
                tokio::time::timeout(Duration::from_secs(3), available(&endpoint, agent)).await;
            // The host listener comes up before Linux has mounted /work and started gRPC.
            #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
            if matches!(agent, Agent::AppleVm(_)) {
                match &probe {
                    Err(_) => return Ok(false),
                    Ok(Err(err))
                        if err.downcast_ref::<tonic::Status>().is_some_and(|status| {
                            matches!(
                                status.code(),
                                tonic::Code::Unavailable | tonic::Code::Cancelled
                            )
                        }) =>
                    {
                        return Ok(false);
                    }
                    _ => {}
                }
            }
            probe.map_err(|_| "ontology agent GetInfo timed out")?
        })
    })
}

fn start_process(agent: Agent<'_>, program: &Path, services: &mut Services<'_>) -> Result<()> {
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
        .stdin(Stdio::null());
    let work = services.state.root.join("work");
    let grace = match agent {
        #[cfg(all(target_os = "macos", target_arch = "aarch64"))]
        Agent::AppleVm(_) => unreachable!("Apple VM agents use the in-process host"),
        Agent::Upstream(_) => {
            cmd.args(["serve", "--addr", &addr, "--files-root"])
                .arg(&work)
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
            120
        }
        Agent::Draft(model) => {
            cmd.arg("-files-root")
                .arg(&work)
                .arg("-port")
                .arg(PORT.to_string())
                .arg("-ollama-url")
                .arg(format!("http://127.0.0.1:{OLLAMA_PORT}"))
                .arg("-model")
                .arg(model);
            10
        }
    };
    super::set_platform_environment(&mut cmd);
    #[cfg(unix)]
    cmd.env("PATH", "/usr/bin:/bin");
    services.start(cmd, "ontology-agent", grace)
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
        let full = Agent::Upstream(Path::new("./agent"));
        let draft = Agent::Draft("archive:local");
        let ports =
            |mcp, agent| workspace_ports(false, mcp, None, false, agent, storage::Backend::Versity);
        assert!(!ports(8081, None).unwrap().contains(&PORT));
        for agent in [full, draft] {
            assert!(ports(8081, Some(agent)).unwrap().contains(&PORT));
            assert!(ports(PORT, Some(agent)).is_err());
        }
        assert!(ports(OLLAMA_PORT, Some(draft)).is_err());
    }

    #[test]
    fn draft_is_opt_in_and_requires_the_bundled_port_and_model_routes() {
        assert!(
            Options::try_parse_from(["workspace"])
                .unwrap()
                .draft_model
                .is_none()
        );
        let draft = ["workspace", "--draft-model", "archive:local"];
        assert_eq!(
            Options::try_parse_from(draft)
                .unwrap()
                .draft_model
                .as_deref(),
            Some("archive:local")
        );
        for other in [
            ["--ontology-agent", "./agent"],
            ["--ollama-model", "other"],
            ["--title-agent-port", "50052"],
        ] {
            assert!(Options::try_parse_from(draft.into_iter().chain(other)).is_err());
        }
    }

    #[test]
    fn checks_the_contract_and_capability_of_the_selected_agent() {
        let full = Agent::Upstream(Path::new("./agent"));
        let draft = Agent::Draft("archive:local");
        let mut info = Info {
            contract_version: "4.35.0".into(),
            tools_version: "tools".into(),
            extraction_prompt_version: "prompt".into(),
            build: "upstream".into(),
        };
        info.validate(full).unwrap();
        assert!(info.validate(draft).is_err());
        info.contract_version = "4.30.0".into();
        assert!(info.validate(full).is_err());
        info.contract_version = "4.35.0".into();
        info.tools_version.clear();
        info.build = "strandcase-title/1".into();
        assert!(info.validate(full).is_err());
        assert!(info.validate(draft).is_err());
        info.build = "strandcase-draft/1".into();
        info.validate(draft).unwrap();
        info.contract_version = "4.30.0".into();
        assert!(info.validate(draft).is_err());
    }
}
