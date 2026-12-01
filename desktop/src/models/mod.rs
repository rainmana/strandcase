// SPDX-License-Identifier: Apache-2.0
//! Explicit, one-shot model requests. Each invocation owns its destination and credential.
mod chat;
mod decide;
mod json;

use crate::Result;
use clap::{Parser, Subcommand, ValueEnum};
use json::parse_json;
use reqwest::blocking::{Client, RequestBuilder};
use reqwest::header::{ACCEPT, AUTHORIZATION, CONTENT_TYPE, HeaderValue};
use reqwest::{StatusCode, Url};
use serde_json::Value;
use std::env;
use std::ffi::OsString;
use std::io::{self, Read, Write};
use std::net::{IpAddr, Ipv4Addr, SocketAddr};
use std::time::Duration;

const MAX_INPUT: usize = 8 * 1024 * 1024;
const MAX_RESPONSE: usize = 8 * 1024 * 1024;

#[derive(Clone, Copy, Debug, Eq, PartialEq, ValueEnum)]
enum Provider {
    /// TypeSafe System One, including Jev models.
    #[value(alias = "jev")]
    Typesafe,
    /// The OpenAI API.
    Openai,
    /// The Venice API.
    Venice,
    /// An explicitly supplied API, including keyless loopback servers.
    Compatible,
}

impl Provider {
    fn preset(self) -> Option<(&'static str, &'static str)> {
        match self {
            Self::Typesafe => Some(("https://api.typesafe.ai/v1", "TYPESAFE_API_KEY")),
            Self::Openai => Some(("https://api.openai.com/v1", "OPENAI_API_KEY")),
            Self::Venice => Some(("https://api.venice.ai/api/v1", "VENICE_API_KEY")),
            Self::Compatible => None,
        }
    }
}

#[derive(Parser)]
#[command(
    bin_name = "strandcase model",
    about = "Run one request against a selected model endpoint",
    after_help = "Examples:\n  strandcase model decide --provider venice < case.json\n    case.json contains state and named questions.\n  strandcase model chat --base-url http://127.0.0.1:11434/v1 --model MODEL < prompt.txt\n  strandcase model info --provider venice --model MODEL\n\nGuide: https://github.com/rainmana/strandcase/blob/main/docs/MODELS.md"
)]
struct Options {
    #[command(subcommand)]
    action: Action,
    /// Select a first-party API or the protocol used by a custom endpoint.
    #[arg(long, global = true, value_enum)]
    provider: Option<Provider>,
    /// API base URL, including its path prefix (for example http://127.0.0.1:11434/v1).
    #[arg(long, global = true, value_name = "URL", conflicts_with = "endpoint")]
    base_url: Option<String>,
    /// Exact decisions URL, including the route. Applies to decide only.
    #[arg(long, visible_alias = "api-url", global = true, value_name = "URL")]
    endpoint: Option<String>,
    /// Read a bearer token from this environment variable. Custom URLs are keyless by default.
    #[arg(long, global = true, value_name = "NAME")]
    api_key_env: Option<String>,
    /// Model identifier accepted by the chosen endpoint.
    #[arg(long, global = true, value_name = "MODEL")]
    model: Option<String>,
    /// Deadline for each HTTP request in seconds.
    #[arg(long, global = true, default_value_t = 120, value_parser = clap::value_parser!(u64).range(1..=3600))]
    timeout_seconds: u64,
}

#[derive(Subcommand)]
enum Action {
    /// Submit a System One decision document from standard input.
    Decide,
    /// Send a UTF-8 prompt from standard input and print the assistant's text.
    Chat {
        /// Upper bound on generated tokens.
        #[arg(long, value_parser = clap::value_parser!(u32).range(1..))]
        max_output_tokens: Option<u32>,
    },
    /// Read the selected model's advertised context and generation limits.
    Info,
}

struct Endpoint {
    provider: Provider,
    base: Url,
    exact: bool,
    token: Option<HeaderValue>,
    client: Client,
}

struct Reply {
    status: StatusCode,
    body: Value,
}

impl Reply {
    fn success(self) -> Result<Value> {
        if self.status.is_success() {
            Ok(self.body)
        } else {
            Err(format!("model endpoint returned HTTP {}", self.status).into())
        }
    }
}

impl Endpoint {
    fn new(opts: &Options) -> Result<Self> {
        if opts.endpoint.is_some() && !matches!(opts.action, Action::Decide) {
            return Err("--endpoint applies to decide; use --base-url for chat and info".into());
        }
        let custom = opts.endpoint.as_deref().or(opts.base_url.as_deref());
        let provider = opts.provider.unwrap_or(Provider::Compatible);
        match (&opts.action, provider) {
            (Action::Decide, Provider::Openai) => {
                return Err(
                    "select TypeSafe, Venice, or a compatible System One endpoint for decisions"
                        .into(),
                );
            }
            (Action::Chat { .. }, Provider::Typesafe) => {
                return Err(
                    "TypeSafe Jev serves decisions; select an OpenAI-compatible provider for chat"
                        .into(),
                );
            }
            _ => {}
        }
        let preset = provider.preset();
        let base = custom
            .or_else(|| preset.map(|(url, _)| url))
            .ok_or("select --provider or supply an endpoint using --base-url or --endpoint")?;
        let base = Url::parse(base).map_err(|_| "invalid model endpoint URL")?;
        let host = base
            .host_str()
            .ok_or("model endpoint must include a host")?;
        if !base.username().is_empty() || base.password().is_some() || base.fragment().is_some() {
            return Err("model endpoint URL must omit credentials and fragments".into());
        }
        let loopback = host == "localhost"
            || host
                .trim_start_matches('[')
                .trim_end_matches(']')
                .parse::<IpAddr>()
                .is_ok_and(|ip| ip.is_loopback());
        if !(base.scheme() == "https" || (base.scheme() == "http" && loopback)) {
            return Err("model endpoint requires HTTPS or a loopback HTTP address".into());
        }
        let default_key = if custom.is_none() {
            preset.map(|(_, key)| key)
        } else {
            None
        };
        let token = opts
            .api_key_env
            .as_deref()
            .or(default_key)
            .map(|name| -> Result<HeaderValue> {
                if name.is_empty() || name.contains('=') || name.chars().any(char::is_control) {
                    return Err("invalid credential environment variable name".into());
                }
                let value = env::var(name)
                    .map_err(|_| "selected credential environment variable is unavailable")?;
                if value.is_empty() || value.chars().any(char::is_whitespace) {
                    return Err(
                        "selected credential environment variable contains an invalid bearer token"
                            .into(),
                    );
                }
                let mut header = HeaderValue::from_str(&format!("Bearer {value}")).map_err(
                    |_| "selected credential environment variable contains an invalid bearer token",
                )?;
                header.set_sensitive(true);
                Ok(header)
            })
            .transpose()?;
        let mut builder = Client::builder()
            .timeout(Duration::from_secs(opts.timeout_seconds))
            .connect_timeout(Duration::from_secs(15))
            .redirect(reqwest::redirect::Policy::none())
            .retry(reqwest::retry::never());
        if loopback {
            builder = builder.no_proxy();
            if host == "localhost" {
                builder = builder.resolve_to_addrs(
                    "localhost",
                    &[
                        SocketAddr::from((Ipv4Addr::LOCALHOST, 0)),
                        SocketAddr::from((std::net::Ipv6Addr::LOCALHOST, 0)),
                    ],
                );
            }
        }
        let client = builder
            .build()
            .map_err(|_| "could not initialize the model HTTP client or platform trust store")?;
        Ok(Self {
            provider,
            base,
            exact: opts.endpoint.is_some(),
            token,
            client,
        })
    }

    fn provider(&self) -> Provider {
        self.provider
    }

    fn url(&self, segments: &[&str]) -> Result<Url> {
        let mut url = self.base.clone();
        if !segments.is_empty() {
            let mut path = url
                .path_segments_mut()
                .map_err(|_| "model endpoint cannot have an API path")?;
            path.pop_if_empty();
            for &component in segments {
                if component.is_empty() || component == "." || component == ".." {
                    return Err("invalid empty or relative API path segment".into());
                }
                path.push(component);
            }
        }
        Ok(url)
    }

    fn get(&self, segments: &[&str]) -> Result<Reply> {
        self.send(self.client.get(self.url(segments)?))
    }

    fn post(&self, segments: &[&str], body: &Value) -> Result<Reply> {
        self.post_json(self.url(segments)?, body, false)
    }

    fn decision(&self, body: &Value, images: bool) -> Result<Reply> {
        let url = if self.exact {
            self.base.clone()
        } else {
            let route = match self.provider {
                Provider::Typesafe | Provider::Compatible => "systemone",
                Provider::Venice => "decisions",
                Provider::Openai => {
                    return Err("the OpenAI preset does not serve System One".into());
                }
            };
            self.url(&[route])?
        };
        self.post_json(
            url,
            body,
            images && matches!(self.provider, Provider::Typesafe | Provider::Compatible),
        )
    }

    fn post_json(&self, url: Url, body: &Value, image_opt_in: bool) -> Result<Reply> {
        let bytes = serde_json::to_vec(body)?;
        if bytes.len() > 2 * MAX_INPUT {
            return Err("encoded model request exceeds 16 MiB".into());
        }
        let mut request = self
            .client
            .post(url)
            .header(CONTENT_TYPE, "application/json")
            .body(bytes);
        if image_opt_in {
            request = request.header("TypeSafe-Danger-Zone-Images", "true");
        }
        self.send(request)
    }

    fn send(&self, mut request: RequestBuilder) -> Result<Reply> {
        if let Some(token) = &self.token {
            request = request.header(AUTHORIZATION, token.clone());
        }
        // HTTP errors can include the full URL, provider text, or echoed input.
        let response = request
            .header(ACCEPT, "application/json")
            .send()
            .map_err(|e| {
                if e.is_timeout() {
                    "model endpoint request timed out"
                } else {
                    "could not reach the model endpoint; check the URL, network and TLS trust"
                }
            })?;
        let status = response.status();
        if status.is_redirection() {
            return Err(format!("model endpoint returned HTTP {status}; redirect refused").into());
        }
        let mut bytes = Vec::new();
        response
            .take(MAX_RESPONSE as u64 + 1)
            .read_to_end(&mut bytes)
            .map_err(|_| "could not read the model endpoint response")?;
        if bytes.len() > MAX_RESPONSE {
            return Err("model endpoint response exceeds 8 MiB".into());
        }
        let body = match parse_json(&bytes) {
            Ok(body) => body,
            Err(_) if !status.is_success() => Value::Null,
            Err(err) => return Err(err),
        };
        Ok(Reply { status, body })
    }
}

pub(crate) fn run(args: impl Iterator<Item = OsString>) -> Result<()> {
    let opts = Options::parse_from(std::iter::once(OsString::from("strandcase model")).chain(args));
    let endpoint = Endpoint::new(&opts)?;
    let model = opts.model.as_deref();
    if model.is_some_and(|name| name.trim().is_empty()) {
        return Err("--model requires a nonempty model identifier".into());
    }
    let required_model = || model.ok_or("select a model using --model");
    let input = || -> Result<Vec<u8>> {
        let mut bytes = Vec::new();
        io::stdin()
            .lock()
            .take(MAX_INPUT as u64 + 1)
            .read_to_end(&mut bytes)?;
        if bytes.len() > MAX_INPUT {
            return Err("model input exceeds 8 MiB".into());
        }
        Ok(bytes)
    };
    let output = match opts.action {
        Action::Decide => {
            serde_json::to_string_pretty(&decide::decide(&endpoint, model, &input()?)?)?
        }
        Action::Info => serde_json::to_string_pretty(&chat::info(&endpoint, required_model()?)?)?,
        Action::Chat { max_output_tokens } => {
            let model = required_model()?;
            let input = input()?;
            let prompt =
                std::str::from_utf8(&input).map_err(|_| "chat prompt must be UTF-8 text")?;
            if prompt.trim().is_empty() {
                return Err("provide a nonempty chat prompt on standard input".into());
            }
            chat::chat(&endpoint, model, prompt, max_output_tokens)?
        }
    };
    writeln!(io::stdout().lock(), "{output}")?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::{BufRead, BufReader};
    use std::net::TcpListener;
    use std::thread;

    fn options(args: &[&str]) -> Options {
        Options::try_parse_from(std::iter::once("model").chain(args.iter().copied())).unwrap()
    }

    #[test]
    fn custom_origins_have_no_implicit_vendor_credentials() {
        let endpoint = Endpoint::new(&options(&[
            "chat",
            "--provider",
            "openai",
            "--base-url",
            "https://custom.example/api/v1/?api-version=1",
        ]))
        .unwrap();
        assert!(endpoint.token.is_none());
        assert_eq!(
            endpoint.url(&["models", "owner/model"]).unwrap().as_str(),
            "https://custom.example/api/v1/models/owner%2Fmodel?api-version=1"
        );
        assert!(endpoint.url(&[".."]).is_err());
        assert!(Endpoint::new(&options(&["chat"])).is_err());
        assert!(Endpoint::new(&options(&["decide", "--provider", "openai"])).is_err());
        assert!(Endpoint::new(&options(&["chat", "--provider", "typesafe"])).is_err());
    }

    #[test]
    fn only_loopback_http_and_credential_free_urls_are_allowed() {
        for url in [
            "http://remote.example/v1",
            "file:///etc/hosts",
            "ftp://127.0.0.1/a",
            "https://u:p@remote.example/v1",
            "https://remote.example/v1#private",
        ] {
            assert!(Endpoint::new(&options(&["info", "--base-url", url])).is_err());
        }
        for url in [
            "http://127.0.0.2/v1",
            "http://[::1]:11434/v1",
            "http://localhost:9090",
        ] {
            assert!(Endpoint::new(&options(&["info", "--base-url", url])).is_ok());
        }
    }

    #[test]
    fn exact_decision_endpoint_receives_one_post_and_redirects_are_refused() {
        let source = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        let target = TcpListener::bind(("127.0.0.1", 0)).unwrap();
        target.set_nonblocking(true).unwrap();
        let target_addr = target.local_addr().unwrap();
        let url = format!(
            "http://{}/private/api?version=1",
            source.local_addr().unwrap()
        );
        let service = thread::spawn(move || {
            let (mut socket, _) = source.accept().unwrap();
            let mut headers = BufReader::new(&socket)
                .lines()
                .map_while(std::result::Result::ok)
                .take_while(|line| !line.is_empty());
            assert_eq!(
                headers.next().unwrap(),
                "POST /private/api?version=1 HTTP/1.1"
            );
            let rest = headers.collect::<Vec<_>>().join("\n").to_ascii_lowercase();
            assert!(rest.contains("authorization: bearer unit-test-value"));
            assert!(rest.contains("typesafe-danger-zone-images: true"));
            write!(socket, "HTTP/1.1 307 Temporary Redirect\r\nLocation: http://{target_addr}/private\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").unwrap();
        });
        let mut endpoint = Endpoint::new(&options(&["decide", "--endpoint", &url])).unwrap();
        endpoint.token = Some(HeaderValue::from_static("Bearer unit-test-value"));
        let error = endpoint
            .decision(&serde_json::json!({}), true)
            .err()
            .unwrap()
            .to_string();
        assert!(
            error.contains("307")
                && !error.contains("/private")
                && !error.contains("unit-test-value")
        );
        service.join().unwrap();
        assert_eq!(
            target.accept().unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }
}
