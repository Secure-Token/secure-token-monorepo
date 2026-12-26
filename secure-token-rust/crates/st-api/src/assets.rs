//! Console files, compiled into the binary. The console has no build step and loads nothing remote.
use super::*;
use axum::{
    http::{header, HeaderName},
    response::{IntoResponse, Response},
};

const POLICY: &str =
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; \
connect-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'";

macro_rules! files {
    ($($name:literal),+ $(,)?) => {
        &[$(($name, include_str!(concat!("../../../dashboard/app/", $name)))),+]
    };
}

const FILES: &[(&str, &str)] = files![
    "app.css",
    "main.js",
    "work.js",
    "api.js",
    "ui.js",
    "overview.js",
    "people.js",
    "projects.js",
    "keys.js",
    "models.js",
    "usage.js",
    "context.js",
    "documents.js",
    "memory.js",
    "tasks.js",
    "claims.js",
    "services.js",
    "audit.js",
];

pub fn router() -> Router<Gateway> {
    Router::new()
        .route("/", get(index))
        .route("/classic", get(classic))
        .route("/assets/{name}", get(asset))
}

fn file(kind: &'static str, body: &'static str) -> Response {
    let headers: [(HeaderName, &'static str); 3] = [
        (header::CONTENT_TYPE, kind),
        (header::CONTENT_SECURITY_POLICY, POLICY),
        // The binary carries the files, so a new release must never run against cached old ones.
        (header::CACHE_CONTROL, "no-cache"),
    ];
    (headers, body).into_response()
}

async fn index() -> Response {
    file(
        "text/html; charset=utf-8",
        include_str!("../../../dashboard/app/index.html"),
    )
}

async fn asset(Path(name): Path<String>) -> Response {
    let Some((_, body)) = FILES.iter().find(|(known, _)| *known == name) else {
        return StatusCode::NOT_FOUND.into_response();
    };
    let kind = if name.ends_with(".css") {
        "text/css; charset=utf-8"
    } else {
        "text/javascript; charset=utf-8"
    };
    file(kind, body)
}

/// The single-page console that preceded this one. It still works with a pasted key.
async fn classic() -> Html<&'static str> {
    Html(include_str!("../../../dashboard/index.html"))
}
