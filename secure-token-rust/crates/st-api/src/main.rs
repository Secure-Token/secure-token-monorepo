#![forbid(unsafe_code)]

use anyhow::Context;
use axum::{
    extract::{DefaultBodyLimit, Path, Query, State},
    http::{HeaderMap, StatusCode},
    response::Html,
    routing::{delete, get, post, put},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};
use st_core::{Error, Role};
use st_gateway::{ApiError, Gateway};
use st_store::{claims::Evaluation, workspace::DraftContract, ModelRegistration, Store};
use tower_http::trace::TraceLayer;
use uuid::Uuid;

mod assets;
mod console;

type Reply = Result<Json<Value>, ApiError>;

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let telemetry = tokio::task::spawn_blocking(|| st_telemetry::init("st-api")).await??;
    let database = std::env::var("DATABASE_URL").context("DATABASE_URL is required")?;
    let redis = std::env::var("REDIS_URL").context("REDIS_URL is required")?;
    let configured_origins = std::env::var("ST_MODEL_ORIGINS").unwrap_or_default();
    let origins = serde_json::from_str(if configured_origins.trim().is_empty() {
        "{}"
    } else {
        &configured_origins
    })
    .context("ST_MODEL_ORIGINS must map absolute origins to an approved secret name or null")?;
    let store = Store::connect(&database)
        .await
        .map_err(anyhow::Error::from_boxed)?;
    let mut gateway = Gateway::new(store.clone(), &redis, origins).await?;
    if let Ok(bucket) = std::env::var("ST_ARTIFACT_BUCKET") {
        if !bucket.is_empty() {
            gateway = gateway.enable_archive(st_artifacts::Archive::s3(&bucket)?);
        }
    }
    if let Ok(url) = std::env::var("ST_OAUTH_INTROSPECTION_URL") {
        gateway = gateway.enable_oauth(st_gateway::OAuth {
            introspection_url: url.parse()?,
            issuer: std::env::var("ST_OAUTH_ISSUER").context("ST_OAUTH_ISSUER is required")?,
            audience: std::env::var("ST_OAUTH_AUDIENCE")
                .context("ST_OAUTH_AUDIENCE is required")?,
            client_id: std::env::var("ST_OAUTH_CLIENT_ID")
                .context("ST_OAUTH_CLIENT_ID is required")?,
            client_secret: std::env::var("ST_OAUTH_CLIENT_SECRET")
                .context("ST_OAUTH_CLIENT_SECRET is required")?,
        })?;
    }
    if let Ok(url) = std::env::var("ST_QDRANT_URL") {
        if !url.is_empty() {
            let endpoint = std::env::var("ST_EMBED_URL")
                .context("ST_EMBED_URL required with Qdrant")?
                .parse()?;
            let model =
                std::env::var("ST_EMBED_MODEL").context("ST_EMBED_MODEL required with Qdrant")?;
            let dimensions = std::env::var("ST_EMBED_DIMENSIONS")
                .context("ST_EMBED_DIMENSIONS required with Qdrant")?
                .parse()?;
            let local = std::env::var("ST_EMBED_MODE").as_deref() != Ok("remote");
            let provider = st_memory::HttpEmbeddings::new(
                endpoint,
                model,
                std::env::var("ST_EMBED_KEY").ok(),
                local,
            )?;
            let memory = st_memory::Memory::new(
                store,
                &url,
                std::env::var("ST_QDRANT_API_KEY").ok(),
                std::sync::Arc::new(provider),
                dimensions,
            )?;
            memory.ensure_collections().await?;
            gateway = gateway.enable_memory(memory);
        }
    }
    let routes = Router::new()
        .merge(assets::router())
        .merge(console::router())
        .route("/openapi.json", get(openapi))
        .route("/health/live", get(|| async { StatusCode::NO_CONTENT }))
        .route("/health/ready", get(ready))
        .route("/api/keys", get(console::keys).post(issue_key))
        .route(
            "/api/keys/{id}",
            delete(revoke_key).put(console::update_key),
        )
        .route("/api/admin/members", post(add_member))
        .route("/api/admin/members/{user}/identity", put(attach_identity))
        .route("/api/admin/models", post(register_model))
        .route("/api/admin/audit/verify", get(verify_audit))
        .route("/api/admin/audit/export", post(export_audit))
        .route("/api/projects", get(console::projects).post(create_project))
        .route("/api/projects/{project}/memory", get(console::list_memory))
        .route("/api/tasks", get(console::tasks))
        .route(
            "/api/tasks/{id}/decision-notes",
            delete(console::withdraw_note),
        )
        .route(
            "/api/projects/{project}/members/{user}",
            put(add_project_member).delete(console::remove_project_member),
        )
        .route("/api/projects/{project}/commit", put(advance_project))
        .route("/api/contracts", post(draft_contract))
        .route(
            "/api/contracts/{id}/{version}/approve",
            post(approve_contract),
        )
        .route("/api/requests/{id}/accept", post(accept_response))
        .route("/api/requests/{id}/snapshot-jobs", post(enqueue_snapshots))
        .route(
            "/api/requests/{request}/artifacts/{kind}",
            put(upload_artifact),
        )
        .route("/api/sessions/{session}/resume", post(resume_thread))
        .route(
            "/api/requests/{request}/snapshots/{kind}",
            put(attach_snapshot),
        )
        .route("/api/claims", get(list_claims).post(submit_claim))
        .route("/api/claims/{id}", get(get_claim))
        .route("/api/claims/{id}/review", post(review_claim))
        .route("/api/claims/{id}/appeal", post(appeal))
        .route("/api/usage", get(usage))
        .route("/api/analytics", get(analytics))
        .with_state(gateway.clone())
        .merge(gateway.routes())
        .layer(axum::middleware::from_fn(console::guard))
        .layer(DefaultBodyLimit::max(1024 * 1024))
        .layer(TraceLayer::new_for_http().make_span_with(
            |request: &axum::http::Request<axum::body::Body>| {
                let route = request
                    .extensions()
                    .get::<axum::extract::MatchedPath>()
                    .map(axum::extract::MatchedPath::as_str)
                    .unwrap_or("unmatched");
                tracing::info_span!("http.request", method=%request.method(), route)
            },
        ));
    let address = std::env::var("ST_BIND").unwrap_or_else(|_| "127.0.0.1:8080".into());
    let listener = tokio::net::TcpListener::bind(&address).await?;
    tracing::info!(address, "Secure-Token API listening");
    axum::serve(listener, routes)
        .with_graceful_shutdown(shutdown())
        .await?;
    if let Some(telemetry) = telemetry {
        telemetry.shutdown()?;
    }
    Ok(())
}

async fn shutdown() {
    if tokio::signal::ctrl_c().await.is_err() {
        tracing::warn!("shutdown signal listener failed");
    }
}

async fn openapi() -> ([(axum::http::HeaderName, &'static str); 1], &'static str) {
    (
        [(axum::http::header::CONTENT_TYPE, "application/json")],
        include_str!("../../../docs/openapi.json"),
    )
}

async fn ready(State(state): State<Gateway>) -> Result<StatusCode, ApiError> {
    state.ready().await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct KeyRequest {
    user_id: Option<Uuid>,
    label: Option<String>,
}

async fn issue_key(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<KeyRequest>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let (id, key) = state
        .store
        .issue_key(
            actor,
            body.user_id.unwrap_or(actor.user_id),
            body.label.as_deref(),
        )
        .await?;
    Ok(Json(json!({"id":id,"key":key})))
}

async fn revoke_key(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.revoke_key(actor, id).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct MemberRequest {
    id: Uuid,
    role: Role,
    #[serde(default)]
    initial_wallet: i64,
}

async fn add_member(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<MemberRequest>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state
        .store
        .add_member(actor, body.id, body.role, body.initial_wallet)
        .await?;
    Ok(StatusCode::CREATED)
}

async fn register_model(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<ModelRegistration>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    state.check_origin(&body.base_url, body.secret_name.as_deref())?;
    let id = state.store.register_model(actor, body).await?;
    Ok(Json(json!({"id":id})))
}

async fn verify_audit(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    if actor.role != Role::OrgAdmin {
        return Err(Error::Forbidden.into());
    }
    Ok(Json(
        json!({"verified":state.store.verify_chain(actor.org_id).await?}),
    ))
}

#[derive(Deserialize)]
struct ProjectRequest {
    team_id: Uuid,
    name: String,
    commit: String,
}

async fn create_project(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<ProjectRequest>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let id = state
        .store
        .create_project(actor, body.team_id, &body.name, &body.commit)
        .await?;
    Ok(Json(json!({"id":id,"team_id":body.team_id})))
}

/// The team this person works in the project with. The owning team when left out.
#[derive(Deserialize)]
struct Through {
    team: Option<Uuid>,
}

async fn add_project_member(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((project, user)): Path<(Uuid, Uuid)>,
    Query(through): Query<Through>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state
        .store
        .add_project_member(actor, project, user, through.team)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct CommitRequest {
    expected: String,
    commit: String,
}

async fn advance_project(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(project): Path<Uuid>,
    Json(body): Json<CommitRequest>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state
        .store
        .advance_project(actor, project, &body.expected, &body.commit)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn draft_contract(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<DraftContract>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.draft_contract(actor, body).await?)))
}

#[derive(Deserialize)]
struct ApproveRequest {
    hash: String,
}

async fn approve_contract(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((id, version)): Path<(Uuid, i32)>,
    Json(body): Json<ApproveRequest>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(
        state
            .store
            .approve_contract(actor, id, version, &body.hash)
            .await?
    )))
}

async fn accept_response(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.accept_response(actor, id).await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn attach_snapshot(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((request, kind)): Path<(Uuid, String)>,
    Json(body): Json<Value>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state
        .store
        .attach_evidence(actor, request, &kind, body)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct ClaimRequest {
    request_id: Uuid,
    statement: String,
}

async fn submit_claim(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<ClaimRequest>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let id = state
        .store
        .submit_claim(actor, body.request_id, &body.statement)
        .await?;
    state.wake_worker("claim", id).await;
    Ok(Json(json!({"id":id})))
}

async fn get_claim(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.get_claim(actor, id).await?)))
}

async fn list_claims(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_claims(actor).await?)))
}

async fn review_claim(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Json(body): Json<Evaluation>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(
        state.store.review_claim(actor, id, body).await?
    )))
}

#[derive(Deserialize)]
struct AppealRequest {
    statement: String,
}

async fn appeal(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Json(body): Json<AppealRequest>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.appeal(actor, id, &body.statement).await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn usage(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.usage_summary(actor).await?))
}

async fn analytics(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.analytics(actor).await?))
}

async fn upload_artifact(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((request, kind)): Path<(Uuid, String)>,
    Json(body): Json<Value>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    if !matches!(kind.as_str(), "pre" | "post" | "response" | "diff" | "logs") {
        return Err(Error::Invalid("unsupported request artifact kind").into());
    }
    state.store.verify_request_owner(actor, request).await?;
    let archive = state.archive.as_ref().ok_or(Error::Unavailable)?;
    let hash = archive.put(actor.org_id, request, &kind, body).await?;
    Ok(Json(json!({"request":request,"kind":kind,"hash":hash})))
}

#[derive(Deserialize)]
struct ExportRequest {
    #[serde(default)]
    after: i64,
}

async fn export_audit(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<ExportRequest>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let document = state.store.export_audit(actor, body.after).await?;
    let archive = state.archive.as_ref().ok_or(Error::Unavailable)?;
    let hash = archive
        .put(actor.org_id, actor.org_id, "audit", document)
        .await?;
    Ok(Json(json!({"hash":hash,"after":body.after})))
}

async fn enqueue_snapshots(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(request): Path<Uuid>,
    Json(parameters): Json<st_store::snapshot_jobs::SnapshotRequest>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    if !std::env::var("ST_SANDBOX_ENABLED").is_ok_and(|value| value == "true") {
        return Err(Error::Unavailable.into());
    }
    state
        .store
        .enqueue_snapshots(actor, request, parameters)
        .await?;
    state.wake_worker("snapshot", request).await;
    Ok(StatusCode::ACCEPTED)
}

#[derive(Deserialize)]
struct OAuthIdentity {
    issuer: String,
    subject: String,
}

async fn attach_identity(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(user): Path<Uuid>,
    Json(identity): Json<OAuthIdentity>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state
        .store
        .attach_identity(actor, user, &identity.issuer, &identity.subject)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn resume_thread(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(session): Path<String>,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.resume_thread(actor, &session).await?;
    Ok(StatusCode::NO_CONTENT)
}
