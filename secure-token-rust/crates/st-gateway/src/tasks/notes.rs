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
    if a.role != Role::OrgAdmin {
        return Err(Error::Forbidden.into());
    }
    g.store.project(a, project).await?;
    let sql = if m.active {
        "INSERT INTO feature_members SELECT org_id,project_id,$3,user_id FROM project_members
         WHERE org_id=$1 AND project_id=$2 AND user_id=$4 ON CONFLICT DO NOTHING"
    } else {
        "DELETE FROM feature_members WHERE org_id=$1 AND project_id=$2 AND group_id=$3 AND user_id=$4"
    };
    let count = sqlx::query(sql)
        .bind(a.org_id)
        .bind(project)
        .bind(m.group_id)
        .bind(m.user_id)
        .execute(&g.store.0)
        .await
        .map_err(db)?
        .rows_affected();
    Ok(Json(json!({"changed":count==1})))
}

#[derive(Deserialize)]
pub(super) struct Note {
    scope: String,
    group_id: Option<Uuid>,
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
    let p = g.store.project(a, t.project_id).await?;
    let audience = match (n.scope.as_str(), n.group_id) {
        ("individual", None) => a.user_id,
        ("team", None) => p.team_id,
        ("group", Some(group)) => group,
        _ => return Err(Error::Invalid("choose individual, team or group with group_id").into()),
    };
    changed(sqlx::query("INSERT INTO decision_notes(org_id,project_id,task_id,scope,audience,body)
        SELECT t.org_id,t.project_id,t.id,$4,$5,$6 FROM agent_tasks t
        JOIN projects p ON (p.org_id,p.id,p.current_commit)=(t.org_id,t.project_id,t.commit_sha)
        JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(t.org_id,t.project_id,t.owner_id)
        WHERE t.org_id=$1 AND t.id=$2 AND t.owner_id=$3 AND t.state='accepted' AND t.artifact_hash=$7
        AND ($4!='group' OR EXISTS(SELECT 1 FROM feature_members f WHERE
        (f.org_id,f.project_id,f.group_id,f.user_id)=(t.org_id,t.project_id,$5,$3)))
        ON CONFLICT(org_id,task_id,scope,audience) DO UPDATE SET body=excluded.body,created_at=now()")
        .bind(a.org_id).bind(id).bind(a.user_id).bind(n.scope).bind(audience).bind(clean(&n.body)?).bind(n.artifact_hash)
        .execute(&g.store.0).await.map_err(db)?)?;
    Ok(Json(json!({"saved":true})))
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
    g.store.project(a, project).await?;
    if filter.q.len() > 512 {
        return Err(Error::Invalid("query too long").into());
    }
    let rows = find(&g, a, project, filter.q.trim(), false, None).await?;
    Ok(Json(json!({"notes":rows})))
}
pub(super) async fn find(
    g: &Gateway,
    a: Principal,
    project: Uuid,
    query: &str,
    team_only: bool,
    commit: Option<&str>,
) -> Result<Vec<Value>, Error> {
    let rows=sqlx::query_scalar::<_,Value>("SELECT jsonb_build_object('scope',n.scope,'task',n.task_id,
        'group_id',CASE WHEN n.scope='group' THEN n.audience END,'body',n.body,'commit',p.current_commit,'updated',n.created_at)
        FROM decision_notes n JOIN projects p ON (p.org_id,p.id)=(n.org_id,n.project_id)
        JOIN agent_tasks t ON (t.org_id,t.project_id,t.id,t.commit_sha)=(n.org_id,n.project_id,n.task_id,p.current_commit)
        JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(n.org_id,n.project_id,$3)
        WHERE n.org_id=$1 AND n.project_id=$2 AND t.state='accepted'
        AND ($6::text IS NULL OR p.current_commit=$6)
        AND (NOT $5 OR n.scope='team')
        AND ($5 OR $4='' OR strpos(lower(n.body),lower($4))>0 OR to_tsvector('simple',n.body) @@ plainto_tsquery('simple',$4))
        AND (
        (n.scope='individual' AND n.audience=$3) OR (n.scope='team' AND n.audience=p.team_id)
        OR (n.scope='group' AND EXISTS(SELECT 1 FROM feature_members f WHERE
        (f.org_id,f.project_id,f.group_id,f.user_id)=(n.org_id,n.project_id,n.audience,$3))))
        ORDER BY ts_rank(to_tsvector('simple',n.body),plainto_tsquery('simple',$4)) DESC,n.created_at DESC,n.task_id,n.scope,n.audience LIMIT 40")
        .bind(a.org_id).bind(project).bind(a.user_id).bind(query).bind(team_only).bind(commit).fetch_all(&g.store.0).await.map_err(db)?;
    Ok(rows)
}
