use super::*;

#[derive(Deserialize)]
pub(super) struct Membership {
    group_id: Uuid,
    user_id: Uuid,
    active: bool,
}

pub(super) async fn membership(
    State(g): State<Gateway>,
    Path(project): Path<Uuid>,
    h: HeaderMap,
    Json(m): Json<Membership>,
) -> Reply {
    let a = g.actor(&h).await?;
    let changed = g
        .store
        .set_group_member(a, project, m.group_id, m.user_id, m.active)
        .await?;
    Ok(Json(json!({"changed":changed})))
}

#[derive(Deserialize)]
pub(super) struct Note {
    scope: String,
    group_id: Option<Uuid>,
    team_id: Option<Uuid>,
    title: Option<String>,
    #[serde(default)]
    consent: bool,
    body: String,
    artifact_hash: String,
}

pub(super) async fn save(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(n): Json<Note>,
) -> Reply {
    let a = g.actor(&h).await?;
    let t = load(&g, a, id).await?;
    if t.owner_id != a.user_id {
        return Err(Error::Forbidden.into());
    }
    if !t.readable || t.artifact_hash.as_ref() != Some(&n.artifact_hash) {
        return Err(Error::Conflict.into());
    }
    let outcome = Outcome {
        team_id: match n.scope.as_str() {
            "team" => match n.team_id.or(t.team_id) {
                Some(team) => Some(team),
                None => Some(g.store.project(a, t.project_id).await?.team_id),
            },
            _ => None,
        },
        scope: n.scope,
        group_id: n.group_id,
        kind: "summary".into(),
        title: n.title,
        body: n.body,
        consent: n.consent,
    };
    let checked = g
        .store
        .check_outcomes(a, t.project_id, vec![outcome])
        .await?;
    let mut tx = g.store.0.begin().await.map_err(db)?;
    let ids = st_store::Store::save_outcomes(&mut tx, a, id, checked).await?;
    tx.commit().await.map_err(db)?;
    Ok(Json(json!({"saved":true,"document":ids.first()})))
}

#[derive(Deserialize)]
pub(super) struct Filter {
    #[serde(default)]
    q: String,
}
pub(super) async fn read(
    axum::extract::Query(filter): axum::extract::Query<Filter>,
    State(g): State<Gateway>,
    Path(project): Path<Uuid>,
    h: HeaderMap,
) -> Reply {
    let a = g.actor(&h).await?;
    if filter.q.len() > 512 {
        return Err(Error::Invalid("query too long").into());
    }
    let rows = g.store.decision_notes(a, project, filter.q.trim()).await?;
    Ok(Json(json!({"notes":rows})))
}
