//! Strandcase's loopback HTTP boundary. Native clients omit Origin. A browser
//! calling the database directly must use the local server's origin.

use std::net::SocketAddr;
use std::sync::Arc;

use axum::extract::{Request, State};
use axum::http::{header, StatusCode};
use axum::middleware::{from_fn_with_state, Next};
use axum::response::Response;
use axum::Router;

pub(super) fn protect(app: Router, address: SocketAddr) -> Router {
    let mut authorities = vec![address.to_string(), format!("localhost:{}", address.port())];
    if address.port() == 80 {
        authorities.push(match address {
            SocketAddr::V4(v4) => v4.ip().to_string(),
            SocketAddr::V6(v6) => format!("[{}]", v6.ip()),
        });
        authorities.push(String::from("localhost"));
    }
    app.layer(from_fn_with_state(
        Arc::<[String]>::from(authorities),
        check,
    ))
}

async fn check(
    State(allowed): State<Arc<[String]>>,
    request: Request,
    next: Next,
) -> Result<Response, StatusCode> {
    validate(&allowed, &request)?;
    Ok(next.run(request).await)
}

fn validate(allowed: &[String], request: &Request) -> Result<(), StatusCode> {
    let is_local = |value: &str| {
        allowed
            .iter()
            .any(|local| local.eq_ignore_ascii_case(value))
    };
    // HTTP/1 carries Host in a header. HTTP/2 uses the URI authority.
    let mut authorities = request
        .headers()
        .get_all(header::HOST)
        .iter()
        .map(|value| value.to_str().unwrap_or_default())
        .chain(request.uri().authority().map(|value| value.as_str()))
        .peekable();
    if authorities.peek().is_none() || !authorities.all(is_local) {
        return Err(StatusCode::FORBIDDEN);
    }
    for origin in request.headers().get_all(header::ORIGIN) {
        let host = origin
            .to_str()
            .ok()
            .and_then(|value| value.strip_prefix("http://"));
        if !host.is_some_and(is_local) {
            return Err(StatusCode::FORBIDDEN);
        }
    }
    Ok(())
}
