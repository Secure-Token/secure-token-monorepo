use super::*;
use axum::extract::Path;
use st_memory::{Collection, Record};

pub(super) fn router(gateway: Gateway) -> Router {
    Router::new()
        .route("/api/projects/{project}/memory", post(index))
        .route("/api/projects/{project}/memory/search", post(search))
        .with_state(gateway)
}

async fn index(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    axum::Json(record): axum::Json<Record>,
) -> Result<axum::Json<Value>, ApiError> {
    let actor = state.actor(&headers).await?;
    let memory = state.memory.as_ref().ok_or(Error::Unavailable)?;
    Ok(axum::Json(
        json!({"ids":memory.index(actor,project,record).await?}),
    ))
}

async fn search(
    State(state): State<Gateway>,
    Path(project): Path<Uuid>,
    headers: HeaderMap,
    axum::Json(body): axum::Json<Value>,
) -> Result<axum::Json<Value>, ApiError> {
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
    Ok(axum::Json(
        json!({"matches":memory.search(actor,project,collection,query,limit).await?}),
    ))
}
