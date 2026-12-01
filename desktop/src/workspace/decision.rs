// SPDX-License-Identifier: Apache-2.0
//! Keep the optional decision provider's credentials and transport configuration within Foundry.
use crate::Result;
use clap::{Args, ValueEnum};
use std::ffi::OsString;
use std::path::Path;

#[derive(Clone, Copy, ValueEnum)]
enum Provider {
    Typesafe,
    Venice,
    Compatible,
}

impl Provider {
    fn name(self) -> &'static str {
        match self {
            Self::Typesafe => "typesafe",
            Self::Venice => "venice",
            Self::Compatible => "compatible",
        }
    }

    fn key_env(self) -> Option<&'static str> {
        match self {
            Self::Typesafe => Some("TYPESAFE_API_KEY"),
            Self::Venice => Some("VENICE_API_KEY"),
            Self::Compatible => None,
        }
    }
}

#[derive(Args)]
pub(super) struct Settings {
    /// Enable cited relationship reviews through the selected System One provider.
    #[arg(long, value_enum)]
    decision_provider: Option<Provider>,
    /// Pin the decision model (required for a compatible endpoint).
    #[arg(long, value_name = "MODEL", requires = "decision_provider")]
    decision_model: Option<String>,
    /// Exact decision URL. A custom destination is keyless unless --decision-key-env is set.
    #[arg(long, value_name = "URL", requires = "decision_provider")]
    decision_endpoint: Option<String>,
    /// Read the decision service bearer token from this environment variable, only for Foundry.
    #[arg(long, value_name = "NAME", requires = "decision_provider")]
    decision_key_env: Option<String>,
}

impl Settings {
    pub(super) fn environment(
        &self,
        program: &Path,
        lookup: impl Fn(&str) -> Option<OsString>,
    ) -> Result<Vec<(String, OsString)>> {
        let Some(provider) = self.decision_provider else {
            return Ok(Vec::new());
        };
        if matches!(provider, Provider::Compatible)
            && (self.decision_endpoint.is_none() || self.decision_model.is_none())
        {
            return Err(
                "a compatible decision provider requires --decision-endpoint and --decision-model"
                    .into(),
            );
        }
        let mut env = vec![
            ("STRANDCASE_JEV_PROGRAM".into(), program.into()),
            ("STRANDCASE_JEV_PROVIDER".into(), provider.name().into()),
        ];
        if let Some(model) = &self.decision_model {
            if model.trim().is_empty() || model.chars().any(char::is_control) {
                return Err("--decision-model requires a nonempty model name".into());
            }
            env.push(("STRANDCASE_JEV_MODEL".into(), model.into()));
        }
        if let Some(endpoint) = &self.decision_endpoint {
            // Use the model client's URL parser now, so Foundry previews the same
            // destination the client will dial (including IDNA and IPv4 normalization).
            let url = reqwest::Url::parse(endpoint).map_err(|_| "invalid decision endpoint URL")?;
            let host = url.host_str().ok_or("decision endpoint must have a host")?;
            let loopback = host == "localhost"
                || host
                    .trim_matches(['[', ']'])
                    .parse::<std::net::IpAddr>()
                    .is_ok_and(|address| address.is_loopback());
            if !(url.scheme() == "https" || url.scheme() == "http" && loopback)
                || !url.username().is_empty()
                || url.password().is_some()
                || url.fragment().is_some()
                || endpoint.contains('\\')
            {
                return Err("decision endpoint requires HTTPS or loopback HTTP without userinfo or a fragment".into());
            }
            env.push(("STRANDCASE_JEV_ENDPOINT".into(), url.as_str().into()));
        }
        let preset_key = provider
            .key_env()
            .filter(|_| self.decision_endpoint.is_none());
        if let Some(name) = self.decision_key_env.as_deref().or(preset_key) {
            if name.is_empty() || name.contains('=') || name.chars().any(char::is_control) {
                return Err("invalid decision credential environment variable name".into());
            }
            let key = lookup(name)
                .filter(|v| !v.is_empty())
                .ok_or("the selected decision credential environment variable is unavailable")?;
            env.push(("STRANDCASE_JEV_BEARER".into(), key));
        }

        // Foundry's other services keep their existing proxy and CA settings. Only
        // the explicit decision subprocess restores these variables under their usual names.
        for key in [
            "HTTPS_PROXY",
            "https_proxy",
            "HTTP_PROXY",
            "http_proxy",
            "ALL_PROXY",
            "all_proxy",
            "NO_PROXY",
            "no_proxy",
            "SSL_CERT_FILE",
            "SSL_CERT_DIR",
        ] {
            if let Some(value) = lookup(key) {
                env.push((format!("STRANDCASE_JEV_ENV_{key}"), value));
            }
        }
        Ok(env)
    }
}

#[cfg(test)]
mod tests {
    use super::super::Options;
    use clap::Parser;
    use std::{collections::HashMap, ffi::OsString, path::Path};

    fn env(flags: &[&str]) -> crate::Result<HashMap<String, OsString>> {
        let opts =
            Options::try_parse_from(std::iter::once("workspace").chain(flags.iter().copied()))?;
        let vars = opts
            .decision
            .environment(Path::new("/opt/strandcase"), |key| match key {
                "VENICE_API_KEY" => Some("preset-secret".into()),
                "CUSTOM_TOKEN" => Some("explicit-secret".into()),
                "https_proxy" => Some("http://proxy.example".into()),
                _ => None,
            })?;
        Ok(vars.into_iter().collect())
    }

    #[test]
    fn decision_configuration_is_opt_in_and_credentials_are_destination_scoped() {
        assert!(env(&[]).unwrap().is_empty());
        assert!(env(&["--decision-model", "x"]).is_err());
        assert!(env(&["--decision-provider", "compatible"]).is_err());
        assert!(env(&["--decision-provider", "typesafe"]).is_err());
        let preset = env(&["--decision-provider", "venice"]).unwrap();
        assert_eq!(preset["STRANDCASE_JEV_BEARER"], "preset-secret");
        assert_eq!(
            preset["STRANDCASE_JEV_ENV_https_proxy"],
            "http://proxy.example"
        );
        assert!(!preset.contains_key("https_proxy"));
        let custom = [
            "--decision-provider",
            "venice",
            "--decision-endpoint",
            "http://localhost:7890/s1",
        ];
        assert!(!env(&custom).unwrap().contains_key("STRANDCASE_JEV_BEARER"));
        let mut custom = custom.to_vec();
        assert!(
            env(&[
                "--decision-provider",
                "compatible",
                "--decision-model",
                "fixture",
                "--decision-endpoint",
                "http://outside.example/private"
            ])
            .is_err()
        );
        let canonical = env(&[
            "--decision-provider",
            "compatible",
            "--decision-model",
            "fixture",
            "--decision-endpoint",
            "http://127.1:8000/check",
        ])
        .unwrap();
        assert_eq!(
            canonical["STRANDCASE_JEV_ENDPOINT"],
            "http://127.0.0.1:8000/check"
        );
        custom.extend(["--decision-key-env", "CUSTOM_TOKEN"]);
        let variables = env(&custom).unwrap();
        assert_eq!(variables["STRANDCASE_JEV_BEARER"], "explicit-secret");
        assert!(!variables.contains_key("CUSTOM_TOKEN"));
    }
}
