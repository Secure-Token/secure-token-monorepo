//! Routes for finding, writing, reviewing and sharing memory, and the worker that keeps vectors in step.
use super::*;
use axum::{
    extract::{Path, Query},
    routing::delete,
    Json,
};
use serde::Deserialize;
use st_memory::{Collection, Record};
use st_store::memory::{DocumentFilter, NewDocument, NewVersion, Publication, Review};

type Reply = Result<Json<Value>, ApiError>;

pub(super) fn router(gateway: Gateway) -> Router {
    Router::new()
        .route("/api/projects/{project}/memory", post(index))
        .route("/api/projects/{project}/memory/search", post(search))
        .route("/api/projects/{project}/memory-scopes", get(scopes))
        .route("/api/projects/{project}/memory-jobs/repair", post(repair))
        .route("/api/projects/{project}/scoped-search", post(scoped))
        .route("/api/projects/{project}/context", post(preview))
        .route("/api/projects/{project}/work-history", get(history))
        .route(
            "/api/projects/{project}/documents",
            get(documents).post(create),
        )
        .route("/api/documents/{id}", get(document).delete(erase))
        .route("/api/documents/{id}/versions", post(correct))
        .route("/api/documents/{id}/submit", post(submit))
        .route("/api/documents/{id}/review", post(review))
        .route("/api/documents/{id}/withdraw", post(withdraw))
        .route("/api/documents/{id}/publish", post(publish))
        .route("/api/documents/{id}/reindex", post(reindex))
        .route("/api/context/{id}", get(context))
        .route(
            "/api/projects/{project}/teams/{team}",
            axum::routing::put(link).merge(delete(unlink)),
        )
        .with_state(gateway)
}

/// Runs beside the API. Leases make several copies safe, and a crash only delays the job.
pub(super) async fn worker(gateway: Gateway) {
    if let Some(memory) = &gateway.memory {
        match memory.queue_outdated().await {
            Ok(0) => {}
            Ok(count) => {
                tracing::info!(count, "queued documents for the configured embedding model")
            }
            Err(error) => tracing::warn!(%error, "could not look for unindexed documents"),
        }
    }
    let mut swept: Option<std::time::Instant> = None;
    loop {
        if swept.is_none_or(|at| at.elapsed() > Duration::from_secs(300)) {
            if let Err(error) = gateway.store.expire_memory().await {
                tracing::warn!(%error, "memory retention deferred");
            }
            swept = Some(std::time::Instant::now());
        }
        match st_memory::work_once(&gateway.store, gateway.memory.as_ref()).await {
            Ok(true) => continue,
            Ok(false) => {}
            Err(error) => tracing::warn!(%error, "memory queue unavailable"),
        }
        tokio::time::sleep(Duration::from_secs(1)).await;
    }
}

async fn index(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    Json(record): Json<Record>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let memory = state.memory.as_ref().ok_or(Error::Unavailable)?;
    Ok(Json(
        json!({"ids":memory.index(actor,project,record).await?}),
    ))
}

async fn search(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Value>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let memory = state.memory.as_ref().ok_or(Error::Unavailable)?;
    let collection: Collection = serde_json::from_value(body["collection"].clone())
        .map_err(|_| Error::Invalid("invalid collection"))?;
    let query = body["query"]
        .as_str()
        .ok_or(Error::Invalid("query is required"))?;
    let limit = body["limit"]
        .as_u64()
        .unwrap_or(5)
        .try_into()
        .map_err(|_| Error::Invalid("invalid limit"))?;
    let (matches, semantic) = memory
        .search(actor, project, collection, query, limit)
        .await?;
    Ok(Json(json!({"matches":matches,"degraded":!semantic})))
}

/// The choices this person has, by name. Teams and groups they are not in are not mentioned.
async fn scopes(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let reach = state.store.memory_reach(actor, project).await?;
    Ok(Json(json!({
        "project":{"id":reach.project_id,"name":reach.project,"commit":reach.commit_sha,"branch":reach.branch,
            "repository":reach.repository_url,"synced_at":reach.synced_at},
        "owning_team":reach.owning_team,"teams":reach.teams.0,"user_id":actor.user_id,
        "administrator":actor.role==st_core::Role::OrgAdmin})))
}

async fn repair(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        json!({"queued":state.store.repair_memory_jobs(actor, project).await?}),
    ))
}

#[derive(Deserialize)]
struct Search {
    #[serde(flatten)]
    choice: Selection,
    query: String,
}

/// The search a run would do, over the scopes selected on the page.
async fn scoped(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Search>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    if body.query.trim().is_empty() || body.query.len() > 2000 {
        return Err(Error::Invalid("search for 1-2000 bytes of text").into());
    }
    let access = state.store.access(actor, project, body.choice).await?;
    let memory = state.memory.as_ref();
    let found = st_memory::find(&state.store, memory, actor, &access, true, &body.query).await?;
    let (passages, records) =
        st_memory::open(&state.store, actor, &access, true, &found.hits).await?;
    let mut seen = std::collections::HashSet::new();
    let matches: Vec<Value> = found
        .hits
        .iter()
        .filter_map(|(hit, _)| {
            if let Some(p) = passages.get(hit) {
                return seen.insert(p.document).then(|| {
                    json!({"scope":p.scope,"document":p.document,"version":p.version,"kind":p.kind,"title":p.title,"text":p.text,
                        "applies":p.applies,"branch":p.branch})
                });
            }
            let r = records.get(hit)?;
            Some(json!({"scope":"project","record":r.id,"kind":r.kind,"title":r.path,"line":r.line,"text":r.text,"commit":access.commit}))
        })
        .take(30)
        .collect();
    Ok(Json(
        json!({"matches":matches,"search":found.semantic,"commit":access.commit}),
    ))
}

#[derive(Deserialize)]
struct Preview {
    #[serde(flatten)]
    choice: Selection,
    prompt: String,
    #[serde(default = "tasks::default_memory")]
    memory_bytes: usize,
    model: Option<String>,
}

/// Exactly what a run would be given now, without starting one.
async fn preview(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Preview>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    if body.prompt.trim().is_empty() || body.prompt.len() > 64_000 {
        return Err(Error::Invalid("send 1-64000 bytes of request text").into());
    }
    let local = state
        .runs_locally(actor, body.model.as_deref().unwrap_or("auto"))
        .await?;
    let ask = prepare::Ask {
        actor,
        project,
        choice: body.choice,
        prompt: &body.prompt,
        criteria: &[],
        task: None,
        commit: None,
        budget: body.memory_bytes,
        local,
        persist: false,
    };
    Ok(Json(state.prepare(&ask).await?.describe()))
}

impl Gateway {
    pub(super) async fn runs_locally(&self, actor: Principal, alias: &str) -> Result<bool, Error> {
        let candidates = self.store.candidates(actor.org_id, alias, "code").await?;
        Ok(!candidates.is_empty()
            && candidates
                .iter()
                .all(|c| prepare::local_origin(&c.base_url)))
    }
}

async fn context(State(state): State<Gateway>, Path(id): Path<Uuid>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.manifest(actor, id).await?))
}

#[derive(Deserialize)]
struct Before {
    before: Option<chrono::DateTime<Utc>>,
}

async fn history(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    Query(page): Query<Before>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        state
            .store
            .work_history(actor, project, page.before)
            .await?,
    ))
}

async fn documents(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    Query(filter): Query<DocumentFilter>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.documents(actor, project, filter).await?))
}

async fn create(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    Json(new): Json<NewDocument>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let id = state.store.create_document(actor, project, new).await?;
    Ok(Json(state.store.document(actor, id, None).await?))
}

#[derive(Deserialize)]
struct Version {
    version: Option<i32>,
}

async fn document(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    Query(v): Query<Version>,
    headers: HeaderMap,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.document(actor, id, v.version).await?))
}

async fn correct(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(new): Json<NewVersion>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let version = state.store.save_version(actor, id, new).await?;
    Ok(Json(state.store.document(actor, id, Some(version)).await?))
}

#[derive(Deserialize)]
struct Submit {
    version: i32,
}

async fn submit(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Submit>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    state.store.submit_version(actor, id, body.version).await?;
    Ok(Json(
        state.store.document(actor, id, Some(body.version)).await?,
    ))
}

async fn review(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Review>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let version = body.version;
    state.store.review_version(actor, id, body).await?;
    Ok(Json(state.store.document(actor, id, Some(version)).await?))
}

async fn withdraw(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.withdraw_document(actor, id).await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn erase(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.delete_document(actor, id).await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn publish(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(body): Json<Publication>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let created = state.store.publish_document(actor, id, body).await?;
    Ok(Json(state.store.document(actor, created, None).await?))
}

async fn reindex(
    State(state): State<Gateway>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.reindex_document(actor, id).await?;
    Ok(StatusCode::ACCEPTED)
}

async fn link(
    State(state): State<Gateway>,
    Path((project, team)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.link_team(actor, project, team, true).await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn unlink(
    State(state): State<Gateway>,
    Path((project, team)): Path<(Uuid, Uuid)>,
    headers: HeaderMap,
) -> Result<StatusCode, ApiError> {
    let actor = state.actor(&headers).await?;
    state.store.link_team(actor, project, team, false).await?;
    Ok(StatusCode::NO_CONTENT)
}
