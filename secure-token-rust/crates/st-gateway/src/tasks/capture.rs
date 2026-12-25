use super::*;

#[derive(Deserialize)]
pub(super) struct Candidate {
    version: i32,
    artifact_hash: String,
    after: String,
    profile: String,
}

pub(super) async fn submit(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(c): Json<Candidate>,
) -> Reply {
    let a = g.actor(&h).await?;
    let t = load(&g, a, id).await?;
    if t.owner_id != a.user_id {
        return Err(Error::Forbidden.into());
    }
    if !std::env::var("ST_SANDBOX_ENABLED").is_ok_and(|v| v == "true") {
        return Err(Error::Unavailable.into());
    }
    if c.version != t.version
        || Some(&c.artifact_hash) != t.artifact_hash.as_ref()
        || c.after == t.commit_sha
    {
        return Err(Error::Conflict.into());
    }
    let request: Uuid = serde_json::from_value(
        t.history
            .as_array()
            .and_then(|h| h.last())
            .ok_or(Error::Conflict)?["request_id"]
            .clone(),
    )
    .map_err(|_| Error::Conflict)?;
    let params = st_store::snapshot_jobs::SnapshotRequest {
        before: t.commit_sha,
        after: c.after,
        profile: c.profile,
    };
    g.store
        .enqueue_task_snapshots(a, request, params, id, c.version)
        .await?;
    g.wake_worker("snapshot", request).await;
    Ok(Json(json!({"request_id":request})))
}

pub(super) async fn status(g: &Gateway, a: Principal, t: &Task) -> Result<Option<Value>, Error> {
    let Some(request) = t
        .history
        .as_array()
        .and_then(|h| h.last())
        .and_then(|v| v["request_id"].as_str())
        .and_then(|s| Uuid::parse_str(s).ok())
    else {
        return Ok(None);
    };
    sqlx::query_scalar("SELECT jsonb_build_object('state',j.state,'before',j.specification->>'before',
        'after',j.specification->>'after','profile',j.specification->>'profile','attempts',j.attempts,
        'pre',pre.payload->'tests_passed','post',post.payload->'tests_passed','total',post.payload->'tests_total',
        'build',post.payload->'build_passed')
        FROM snapshot_jobs j LEFT JOIN execution_evidence pre ON pre.org_id=j.org_id AND pre.request_id=j.request_id AND pre.kind='pre'
        LEFT JOIN execution_evidence post ON post.org_id=j.org_id AND post.request_id=j.request_id AND post.kind='post'
        WHERE j.org_id=$1 AND j.request_id=$2 AND j.specification->>'before'=$3")
        .bind(a.org_id).bind(request).bind(&t.commit_sha).fetch_optional(&g.store.0).await.map_err(db)
}
