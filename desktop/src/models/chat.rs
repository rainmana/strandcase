// SPDX-License-Identifier: Apache-2.0
//! OpenAI-compatible chat completions and provider-advertised token limits.
use super::{Endpoint, Provider};
use crate::Result;
use reqwest::StatusCode;
use serde_json::{Value, json};

#[derive(Default)]
struct Limits {
    context: Option<u64>,
    output: Option<u64>,
}

impl Limits {
    fn from_model(model: &Value) -> Self {
        let first = |paths: &[&str]| {
            paths.iter().find_map(|p| {
                let value = model.pointer(p)?;
                value
                    .as_u64()
                    .or_else(|| value.as_str()?.parse().ok())
                    .filter(|n| *n > 0)
            })
        };
        Self {
            context: first(&[
                "/model_spec/availableContextTokens",
                "/context_length",
                "/context_window",
                "/max_context_length",
                "/max_model_len",
                "/limits/context_window",
            ]),
            output: first(&[
                "/model_spec/maxCompletionTokens",
                "/max_output_tokens",
                "/max_completion_tokens",
                "/top_provider/max_completion_tokens",
                "/limits/max_output_tokens",
            ]),
        }
    }

    fn validate_cap(&self, cap: u32) -> Result<()> {
        for (kind, limit) in [
            ("output limit", self.output),
            ("context window", self.context),
        ] {
            if let Some(maximum) = limit
                && u64::from(cap) > maximum
            {
                return Err(format!(
                    "--max-output-tokens {cap} exceeds the model's advertised {kind} of {maximum}. Choose a smaller cap."
                ).into());
            }
        }
        Ok(())
    }
}

fn valid_model(model: &str) -> Result<()> {
    if model.trim().is_empty() || model.chars().any(char::is_control) || matches!(model, "." | "..")
    {
        return Err("provide a nonempty model identifier".into());
    }
    Ok(())
}

fn advertised_limits(endpoint: &Endpoint, model: &str, catalog: bool) -> Result<Limits> {
    let detail = ["models", model];
    let path = if catalog { &detail[..1] } else { &detail[..] };
    let reply = endpoint.get(path)?;
    if matches!(
        reply.status,
        StatusCode::NOT_FOUND | StatusCode::METHOD_NOT_ALLOWED | StatusCode::NOT_IMPLEMENTED
    ) {
        return Ok(Limits::default());
    }
    let data = reply.success()?;
    let entry = if catalog {
        let list = data
            .get("data")
            .or_else(|| data.get("models"))
            .unwrap_or(&data);
        list.as_array()
            .ok_or("model list did not contain an array")?
            .iter()
            .find(|e| {
                e.get("id")
                    .or_else(|| e.get("name"))
                    .and_then(Value::as_str)
                    == Some(model)
            })
    } else {
        let entry = data.get("data").unwrap_or(&data);
        (entry.get("id").and_then(Value::as_str) == Some(model)).then_some(entry)
    };
    Ok(entry.map(Limits::from_model).unwrap_or_default())
}

fn lookup_model(endpoint: &Endpoint, model: &str, for_capped_chat: bool) -> Result<Limits> {
    // An inference-only key or endpoint may not expose either metadata route. The
    // hard cap is enforced on the POST; info reports errors from catalog reads.
    let read = |catalog| {
        let limits = advertised_limits(endpoint, model, catalog);
        if for_capped_chat {
            Ok(limits.unwrap_or_default())
        } else {
            limits
        }
    };
    let mut limits = Limits::default();
    if endpoint.provider() != Provider::Typesafe {
        limits = read(false)?;
        if limits.context.is_some() && limits.output.is_some() {
            return Ok(limits);
        }
    }
    let listed = read(true)?;
    limits.context = limits.context.or(listed.context);
    limits.output = limits.output.or(listed.output);
    Ok(limits)
}

pub(super) fn info(endpoint: &Endpoint, model: &str) -> Result<Value> {
    valid_model(model)?;
    let limits = lookup_model(endpoint, model, false)?;
    Ok(
        json!({"model": model, "context_window": limits.context, "max_output_tokens": limits.output}),
    )
}

const MAX_TOKENS: &str = "max_tokens";
const MAX_COMPLETION: &str = "max_completion_tokens";

// Only a parameter-name rejection permits a second inference request. Spending or
// context-limit errors can mention the same field and must never cause a replay.
fn rejected_cap(status: StatusCode, body: &Value, parameter: &str) -> bool {
    if !matches!(
        status,
        StatusCode::BAD_REQUEST | StatusCode::UNPROCESSABLE_ENTITY
    ) || body.get("choices").is_some()
        || body.get("usage").is_some()
    {
        return false;
    }
    if let Some(details) = body["detail"].as_array() {
        return details.len() == 1
            && details[0]["type"] == "extra_forbidden"
            && details[0]["loc"] == json!(["body", parameter]);
    }
    let error = &body["error"];
    if let Some(field) = error["param"].as_str()
        && field != parameter
    {
        return false;
    }
    if let Some(code) = error["code"].as_str() {
        match code {
            "unsupported_parameter" | "unknown_parameter" | "unrecognized_parameter"
                if error["param"] == parameter =>
            {
                return true;
            }
            "unsupported_parameter"
            | "unknown_parameter"
            | "unrecognized_parameter"
            | "invalid_request_error" => (),
            _ => return false,
        }
    }
    let message = error["message"]
        .as_str()
        .or_else(|| error.as_str())
        .or_else(|| body["detail"].as_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let words: Vec<_> = message
        .split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
        .filter(|word| !word.is_empty())
        .collect();
    let patterns: &[&[&str]] = &[
        &["unsupported", "parameter", parameter],
        &["unknown", "parameter", parameter],
        &["unrecognized", "parameter", parameter],
        &[parameter, "is", "not", "supported"],
        &[parameter, "is", "unsupported"],
        &["does", "not", "support", parameter],
        &["unrecognized", "request", "argument", "supplied", parameter],
    ];
    patterns
        .iter()
        .any(|pattern| words.windows(pattern.len()).any(|w| w == *pattern))
}

fn completion(body: &Value) -> Result<String> {
    let choices = body["choices"]
        .as_array()
        .ok_or("chat response is missing its choices")?;
    let [choice] = choices.as_slice() else {
        return Err("chat response must contain one assistant choice".into());
    };
    match choice["finish_reason"].as_str() {
        Some("stop") => (),
        Some("length") => {
            return Err("model stopped at its token limit before completing the response".into());
        }
        Some("content_filter") => return Err("provider filtered the completion".into()),
        _ => return Err("provider did not return a finished text completion".into()),
    }
    let message = &choice["message"];
    match &message["refusal"] {
        Value::Null => (),
        Value::String(text) if text.is_empty() => (),
        Value::String(_) => return Err("model refused the request".into()),
        _ => return Err("assistant refusal field must be a string or null".into()),
    }
    if message["role"] != "assistant"
        || !message["function_call"].is_null()
        || (!message["tool_calls"].is_null()
            && message["tool_calls"]
                .as_array()
                .is_none_or(|v| !v.is_empty()))
    {
        return Err("expected an assistant text message".into());
    }
    let content = &message["content"];
    let text = if let Some(s) = content.as_str() {
        s.to_owned()
    } else {
        let parts = content
            .as_array()
            .ok_or("assistant message is missing its text")?;
        let mut text = String::new();
        for part in parts {
            if part["type"] != "text" {
                return Err("assistant returned a non-text or refused content part".into());
            }
            text.push_str(
                part["text"]
                    .as_str()
                    .ok_or("assistant content part is missing its text")?,
            );
        }
        text
    };
    if text.trim().is_empty() {
        return Err("assistant returned empty text".into());
    }
    Ok(text)
}

pub(super) fn chat(
    endpoint: &Endpoint,
    model: &str,
    prompt: &str,
    max_output_tokens: Option<u32>,
) -> Result<String> {
    valid_model(model)?;
    if prompt.trim().is_empty() {
        return Err("provide a nonempty prompt".into());
    }
    if endpoint.provider() == Provider::Typesafe {
        return Err("TypeSafe supports decisions. Use the decision command for Jev.".into());
    }
    let mut body = json!({"model": model, "messages": [{"role": "user", "content": prompt}]});
    let (first, alternate) = if endpoint.provider() == Provider::Openai {
        (MAX_COMPLETION, MAX_TOKENS)
    } else {
        (MAX_TOKENS, MAX_COMPLETION)
    };
    if let Some(cap) = max_output_tokens {
        if cap == 0 {
            return Err("--max-output-tokens must be positive".into());
        }
        lookup_model(endpoint, model, true)?.validate_cap(cap)?;
        body[first] = json!(cap);
    }
    let path = ["chat", "completions"];
    let mut reply = endpoint.post(&path, &body)?;
    if let Some(cap) = max_output_tokens
        && rejected_cap(reply.status, &reply.body, first)
    {
        body.as_object_mut()
            .expect("chat request is an object")
            .remove(first);
        body[alternate] = json!(cap);
        reply = endpoint.post(&path, &body)?;
        if rejected_cap(reply.status, &reply.body, alternate) {
            return Err("provider rejected both output-limit parameters; the explicit cap cannot be enforced".into());
        }
    }
    completion(&reply.success()?)
}

#[cfg(test)]
mod tests {
    use super::*;

    use super::super::Options;
    use clap::Parser;
    use std::io::{BufRead, BufReader, Read, Write};
    use std::net::TcpListener;
    use std::thread;
    use std::time::{Duration, Instant};

    // The listener records every HTTP request, including any spare retry. A nonblocking
    // accept loop lets a scenario finish even when the client sends fewer requests.
    fn scenario<T>(
        provider: &str,
        responses: Vec<(u16, Value)>,
        run: impl FnOnce(&Endpoint) -> T,
    ) -> (T, Vec<(String, Value)>) {
        let listener = TcpListener::bind("127.0.0.1:0").unwrap();
        listener.set_nonblocking(true).unwrap();
        let base = format!("http://{}/v1", listener.local_addr().unwrap());
        let opts =
            Options::try_parse_from(["model", "info", "--provider", provider, "--base-url", &base])
                .unwrap();
        let endpoint = Endpoint::new(&opts).unwrap();
        let (done, ended) = std::sync::mpsc::channel::<()>();
        let server = thread::spawn(move || {
            let mut seen = Vec::new();
            let mut responses = responses.into_iter();
            let deadline = Instant::now() + Duration::from_secs(10);
            while Instant::now() < deadline {
                let (mut conn, _) = match listener.accept() {
                    Ok(pair) => pair,
                    Err(e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                        if ended.try_recv().is_ok() {
                            break;
                        }
                        thread::sleep(Duration::from_millis(2));
                        continue;
                    }
                    Err(e) => panic!("{}", e),
                };
                // Darwin inherits the listener's nonblocking mode on accepted sockets.
                conn.set_nonblocking(false).unwrap();
                conn.set_read_timeout(Some(Duration::from_secs(10)))
                    .unwrap();
                let mut input = BufReader::new(&conn);
                let mut request = String::new();
                input.read_line(&mut request).unwrap();
                let mut length = 0;
                loop {
                    let mut line = String::new();
                    input.read_line(&mut line).unwrap();
                    if line.trim().is_empty() {
                        break;
                    }
                    if let Some(value) = line.to_ascii_lowercase().strip_prefix("content-length:") {
                        length = value.trim().parse().unwrap();
                    }
                }
                let mut bytes = vec![0; length];
                input.read_exact(&mut bytes).unwrap();
                let body = if bytes.is_empty() {
                    Value::Null
                } else {
                    serde_json::from_slice(&bytes).unwrap()
                };
                seen.push((request.trim_end().to_owned(), body));
                let (status, value) = responses.next().expect("unexpected extra HTTP request");
                let encoded = serde_json::to_vec(&value).unwrap();
                write!(conn, "HTTP/1.1 {status} Result\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n", encoded.len()).unwrap();
                conn.write_all(&encoded).unwrap();
            }
            assert!(
                responses.next().is_none(),
                "expected additional provider calls"
            );
            seen
        });
        let outcome = run(&endpoint);
        done.send(()).unwrap();
        (outcome, server.join().unwrap())
    }

    fn reply_text() -> Value {
        json!({"choices":[{"finish_reason":"stop", "message":{"role":"assistant","content":"Mosaic"}}]})
    }

    #[test]
    fn chat_latest_does_not_probe_or_send_token_parameters_by_default() {
        let (result, seen) = scenario("compatible", vec![(200, reply_text())], |endpoint| {
            chat(endpoint, "chat-latest", "Title this.", None)
        });
        assert_eq!(result.unwrap(), "Mosaic");
        assert_eq!(
            seen,
            [(
                String::from("POST /v1/chat/completions HTTP/1.1"),
                json!({"model":"chat-latest","messages":[{"role":"user","content":"Title this."}]})
            )]
        );
    }

    #[test]
    fn reads_venice_listing_after_single_model_lookup_with_a_slash() {
        let list = json!({"data":[{"id":"org/model","model_spec":{"availableContextTokens":256000,"maxCompletionTokens":16384}}]});
        let (result, seen) = scenario(
            "venice",
            vec![(404, Value::Null), (200, list)],
            |endpoint| info(endpoint, "org/model"),
        );
        assert_eq!(
            result.unwrap(),
            json!({"model":"org/model","context_window":256000,"max_output_tokens":16384})
        );
        assert_eq!(seen[0].0, "GET /v1/models/org%2Fmodel HTTP/1.1");
        assert_eq!(seen[1].0, "GET /v1/models HTTP/1.1");
        let listing = json!({"models":[{"name":"jev-latest","description":"System One"}]});
        let (result, seen) = scenario("typesafe", vec![(200, listing)], |endpoint| {
            info(endpoint, "unlisted")
        });
        assert_eq!(
            result.unwrap(),
            json!({"model":"unlisted","context_window":null,"max_output_tokens":null})
        );
        assert_eq!(seen.len(), 1);
    }

    #[test]
    fn explicit_caps_survive_a_parameter_retry_in_either_direction() {
        for (provider, first, alternate) in [
            ("compatible", MAX_TOKENS, MAX_COMPLETION),
            ("openai", MAX_COMPLETION, MAX_TOKENS),
        ] {
            let limits =
                json!({"id":"flexible-model","context_length":4096,"max_output_tokens":256});
            let error = json!({"error":{"code":"unsupported_parameter","param":first}});
            let (result, seen) = scenario(
                provider,
                vec![(200, limits), (400, error), (200, reply_text())],
                |endpoint| chat(endpoint, "flexible-model", "Hello", Some(19)),
            );
            assert_eq!(result.unwrap(), "Mosaic");
            assert_eq!(seen[1].1[first], 19);
            assert!(seen[1].1.get(alternate).is_none());
            assert_eq!(seen[2].1[alternate], 19);
            assert!(seen[2].1.get(first).is_none());
            assert_eq!(seen[2].1["messages"], seen[1].1["messages"]);
        }
    }

    #[test]
    fn provider_cannot_turn_an_explicit_cap_into_an_unbounded_call() {
        let limits = json!({"id":"x", "context_window":256, "max_output_tokens":64});
        let first = json!({"error":{"code":"unsupported_parameter","param":MAX_TOKENS}});
        let second = json!({"error":{"code":"unsupported_parameter","param":MAX_COMPLETION}});
        let (result, seen) = scenario(
            "compatible",
            vec![(200, limits), (400, first), (422, second)],
            |endpoint| chat(endpoint, "x", "Hello", Some(21)),
        );
        assert!(result.unwrap_err().to_string().contains("explicit cap"));
        assert_eq!(seen[1].1[MAX_TOKENS], 21);
        assert_eq!(seen[2].1[MAX_COMPLETION], 21);
    }

    #[test]
    fn a_chat_only_key_sends_the_requested_cap_while_info_reports_denial() {
        for status in [401, 403, 404, 405] {
            let (result, seen) = scenario(
                "compatible",
                vec![
                    (status, Value::Null),
                    (status, Value::Null),
                    (200, reply_text()),
                ],
                |endpoint| chat(endpoint, "hidden-model", "Hello", Some(14)),
            );
            assert_eq!(result.unwrap(), "Mosaic");
            assert_eq!(seen[2].1[MAX_TOKENS], 14);
        }
        let (result, _) = scenario("compatible", vec![(403, Value::Null)], |endpoint| {
            info(endpoint, "hidden-model")
        });
        assert!(result.is_err());
    }

    #[test]
    fn unavailable_metadata_never_removes_or_blocks_the_wire_cap() {
        let (result, seen) = scenario(
            "compatible",
            vec![
                (503, Value::Null),
                (200, json!({"unexpected":true})),
                (200, reply_text()),
            ],
            |endpoint| chat(endpoint, "x", "Hello", Some(60)),
        );
        assert_eq!(result.unwrap(), "Mosaic");
        assert_eq!(seen.len(), 3);
        assert_eq!(seen[2].0, "POST /v1/chat/completions HTTP/1.1");
        assert_eq!(seen[2].1[MAX_TOKENS], 60);

        let listed = json!({"data":[{"id":"x","max_output_tokens":25}]});
        let (result, seen) = scenario(
            "compatible",
            vec![(500, Value::Null), (200, listed)],
            |endpoint| chat(endpoint, "x", "Hello", Some(60)),
        );
        assert!(result.unwrap_err().to_string().contains("25"));
        assert_eq!(seen.len(), 2);
    }

    #[test]
    fn capped_chat_retains_direct_limits_when_the_supplementary_catalog_is_unusable() {
        let direct = json!({"id":"x", "max_output_tokens":256});
        for catalog in [(200, json!({})), (500, Value::Null)] {
            let (result, seen) = scenario(
                "compatible",
                vec![(200, direct.clone()), catalog.clone(), (200, reply_text())],
                |endpoint| chat(endpoint, "x", "Hello", Some(60)),
            );
            assert_eq!(result.unwrap(), "Mosaic");
            assert_eq!(seen[2].1[MAX_TOKENS], 60);

            let (result, seen) = scenario(
                "compatible",
                vec![(200, direct.clone()), catalog],
                |endpoint| chat(endpoint, "x", "Hello", Some(257)),
            );
            assert!(result.unwrap_err().to_string().contains("256"));
            assert_eq!(seen.len(), 2);
        }
        for catalog in [(200, json!({})), (403, Value::Null)] {
            let (result, _) = scenario(
                "compatible",
                vec![(200, direct.clone()), catalog],
                |endpoint| info(endpoint, "x"),
            );
            assert!(result.is_err());
        }
    }

    #[test]
    fn rejects_an_advertised_limit_before_posting_and_propagates_nonshape_errors() {
        let model = json!({"id":"x","context_window":512,"max_output_tokens":64});
        let (result, _) = scenario("compatible", vec![(200, model.clone())], |endpoint| {
            chat(endpoint, "x", "Hello", Some(65))
        });
        assert!(result.unwrap_err().to_string().contains("64"));
        let error = json!({"error":{"code":"unsupported_parameter","param":MAX_TOKENS}});
        for status in [401, 403, 404, 429, 500] {
            let (result, seen) = scenario(
                "compatible",
                vec![(200, model.clone()), (status, error.clone())],
                |endpoint| chat(endpoint, "x", "Hello", Some(64)),
            );
            assert!(result.is_err());
            assert_eq!(seen.len(), 2);
        }
    }
    #[test]
    fn metadata_does_not_turn_a_context_length_into_an_output_limit() {
        let venice = Limits::from_model(&json!({
            "context_length": 256000,
            "model_spec": {"availableContextTokens":256000, "maxCompletionTokens":16384}
        }));
        assert_eq!((venice.context, venice.output), (Some(256000), Some(16384)));
        assert!(venice.validate_cap(16384).is_ok());
        assert!(venice.validate_cap(16385).is_err());
        let context_only = Limits::from_model(&json!({"context_length": 4096, "max_tokens": 123}));
        assert_eq!(
            (context_only.context, context_only.output),
            (Some(4096), None)
        );
        assert!(context_only.validate_cap(4097).is_err());
        let openrouter = Limits::from_model(&json!({"top_provider":{"max_completion_tokens":128}}));
        assert_eq!((openrouter.context, openrouter.output), (None, Some(128)));
        let unknown = Limits::from_model(
            &json!({"model_spec":{"privacy":"public"},"limits":{"max_output_tokens":-100}}),
        );
        assert_eq!((unknown.context, unknown.output), (None, None));
    }

    #[test]
    fn adapts_only_explicit_parameter_name_rejections_before_a_completion() {
        let error = json!({"error":{"param":"max_tokens","code":"unsupported_parameter",
            "message":"Use max_completion_tokens instead."}});
        assert!(rejected_cap(StatusCode::BAD_REQUEST, &error, MAX_TOKENS));
        assert!(!rejected_cap(
            StatusCode::BAD_REQUEST,
            &error,
            MAX_COMPLETION
        ));
        assert!(!rejected_cap(
            StatusCode::TOO_MANY_REQUESTS,
            &error,
            MAX_TOKENS
        ));
        assert!(!rejected_cap(
            StatusCode::INTERNAL_SERVER_ERROR,
            &error,
            MAX_TOKENS
        ));
        let mut completed = error.clone();
        completed["usage"] = json!({"completion_tokens":5});
        assert!(!rejected_cap(
            StatusCode::BAD_REQUEST,
            &completed,
            MAX_TOKENS
        ));
        let reverse =
            json!({"detail":[{"type":"extra_forbidden","loc":["body","max_completion_tokens"]}]});
        assert!(rejected_cap(
            StatusCode::UNPROCESSABLE_ENTITY,
            &reverse,
            MAX_COMPLETION
        ));
        let message = json!({"error":{"message":"Unsupported parameter: 'max_tokens' is not supported with this model. Use 'max_completion_tokens' instead."}});
        assert!(rejected_cap(StatusCode::BAD_REQUEST, &message, MAX_TOKENS));
        let range = json!({"error":{"param":"max_tokens","code":"context_length_exceeded",
            "message":"max_tokens is too large"}});
        assert!(!rejected_cap(StatusCode::BAD_REQUEST, &range, MAX_TOKENS));
        let other =
            json!({"error":{"message":"Unsupported parameter: temperature. max_tokens is 20."}});
        assert!(!rejected_cap(StatusCode::BAD_REQUEST, &other, MAX_TOKENS));
    }

    #[test]
    fn reads_only_a_finished_nonrefused_text_completion_with_optional_usage() {
        let mut data = json!({"choices":[{"finish_reason":"stop","message":{"role":"assistant",
            "content":[{"type":"text","text":"one"},{"type":"text","text":" two"}]}}]});
        assert_eq!(completion(&data).unwrap(), "one two");
        data["usage"] = json!({"prompt_tokens":2,"completion_tokens":2});
        data["choices"][0]["message"]["content"] = json!("hello");
        assert_eq!(completion(&data).unwrap(), "hello");
        for reason in ["length", "content_filter", "tool_calls", "unknown"] {
            data["choices"][0]["finish_reason"] = json!(reason);
            assert!(completion(&data).is_err());
        }
        data["choices"][0]["finish_reason"] = json!("stop");
        data["choices"][0]["message"]["refusal"] = json!("");
        assert_eq!(completion(&data).unwrap(), "hello");
        data["choices"][0]["message"]["refusal"] = json!(false);
        assert!(completion(&data).is_err());
        data["choices"][0]["message"]["refusal"] = json!("refused");
        assert!(completion(&data).is_err());
        data["choices"][0]["message"]["refusal"] = Value::Null;
        data["choices"][0]["message"]["role"] = json!("user");
        assert!(completion(&data).is_err());
    }
}
