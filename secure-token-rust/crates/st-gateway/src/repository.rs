//! Project memory from the integrated branch. A signed webhook only announces that the branch moved.
//! The files come from an administrator's sync, which reads them from Git.
use super::*;
use axum::{extract::Path, Json};
use hmac::{Hmac, Mac};
use serde::Deserialize;
use st_store::memory::{ProjectionFile, ProjectionStart, RepositoryEvent};

type Reply = Result<Json<Value>, ApiError>;

const FILE_BYTES: usize = 256_000;

pub(super) fn router(gateway: Gateway) -> Router {
    Router::new()
        .route("/api/projects/{project}/sync", get(status).post(start))
        .route("/api/projects/{project}/sync/{commit}/files", post(files))
        .route(
            "/api/projects/{project}/sync/{commit}/promote",
            post(promote),
        )
        .route("/api/integrations/github", post(github))
        .with_state(gateway)
}

async fn status(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.sync_status(actor, project).await?))
}

async fn start(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<ProjectionStart>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        state.store.start_projection(actor, project, body).await?,
    ))
}

#[derive(Deserialize)]
struct Files {
    files: Vec<ProjectionFile>,
}

/// Returns the paths whose text is still needed. Unchanged and renamed files are carried forward.
async fn files(
    State(state): State<Gateway>,
    Path((project, commit)): Path<(Uuid, String)>,
    headers: HeaderMap,
    Json(body): Json<Files>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    if body.files.is_empty() || body.files.len() > 500 {
        return Err(Error::Invalid("send 1-500 files at a time").into());
    }
    let mut needed = Vec::new();
    for mut file in body.files {
        if file.path.is_empty()
            || file.path.len() > 1024
            || file.path.chars().any(char::is_control)
            || file.blob.len() != 40
            || !file.blob.bytes().all(|b| b.is_ascii_hexdigit())
        {
            return Err(Error::Invalid("each file needs a path and its Git blob ID").into());
        }
        if !st_memory::indexable(&file.path) {
            file.skip = Some("excluded path".into());
        } else if file.text.as_ref().is_some_and(|t| t.len() > FILE_BYTES) {
            file.skip = Some("too large".into());
        }
        let extracts = match (&file.skip, &file.text) {
            (None, Some(text)) => Some(st_memory::extract(
                &file.path,
                file.language.as_deref(),
                text,
            )?),
            _ => None,
        };
        if state
            .store
            .stage_file(actor, project, &commit, &file, extracts)
            .await?
        {
            needed.push(file.path);
        }
    }
    Ok(Json(json!({"needed":needed})))
}

async fn promote(
    State(state): State<Gateway>,
    Path((project, commit)): Path<(Uuid, String)>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        state
            .store
            .promote_projection(actor, project, &commit)
            .await?,
    ))
}

fn signed(secret: &str, body: &[u8], signature: &str) -> bool {
    let Some(given) = signature
        .strip_prefix("sha256=")
        .and_then(|v| hex::decode(v).ok())
    else {
        return false;
    };
    Hmac::<sha2::Sha256>::new_from_slice(secret.as_bytes())
        .map(|mut mac| {
            mac.update(body);
            mac.verify_slice(&given).is_ok()
        })
        .unwrap_or(false)
}

async fn github(
    State(state): State<Gateway>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<StatusCode, ApiError> {
    state.anonymous().await?;
    let secret = std::env::var("ST_GITHUB_WEBHOOK_SECRET")
        .ok()
        .filter(|s| s.len() >= 16)
        .ok_or(Error::NotFound)?;
    if !signed(
        &secret,
        &body,
        text_header(&headers, "x-hub-signature-256").unwrap_or_default(),
    ) {
        return Err(Error::Unauthorized.into());
    }
    if text_header(&headers, "x-github-event") != Some("push") {
        return Ok(StatusCode::NO_CONTENT);
    }
    let delivery = text_header(&headers, "x-github-delivery")
        .filter(|v| !v.is_empty() && v.len() <= 100)
        .ok_or(Error::Invalid("missing delivery ID"))?;
    let event: Value = serde_json::from_slice(&body).map_err(|_| Error::Invalid("invalid JSON"))?;
    let (Some(branch), Some(after), Some(repository)) = (
        event["ref"]
            .as_str()
            .and_then(|r| r.strip_prefix("refs/heads/")),
        event["after"].as_str(),
        event["repository"]["html_url"].as_str(),
    ) else {
        return Ok(StatusCode::NO_CONTENT);
    };
    state
        .store
        .record_event(RepositoryEvent {
            delivery: delivery.to_owned(),
            repository: repository.to_owned(),
            branch: branch.to_owned(),
            after: after.to_owned(),
        })
        .await?;
    Ok(StatusCode::ACCEPTED)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn signatures_cover_the_exact_body() {
        // The example from GitHub's documentation on validating deliveries.
        let secret = "It's a Secret to Everybody";
        let good = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17";
        assert!(signed(secret, b"Hello, World!", good));
        assert!(!signed(secret, b"Hello, World", good));
        assert!(!signed("other", b"Hello, World!", good));
        assert!(!signed(secret, b"Hello, World!", ""));
    }
}
