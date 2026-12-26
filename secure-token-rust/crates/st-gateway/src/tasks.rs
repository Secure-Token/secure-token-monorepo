mod capture;
mod coordinate;
mod notes;
use super::*;
use axum::{extract::Path, Json};
use serde::Deserialize;
use sqlx::FromRow;
use st_core::Role;
use st_memory::{Collection, Record};
use st_store::memory::{Outcome, Selection};
type Reply = Result<Json<Value>, ApiError>;

pub(super) fn router(g: Gateway) -> Router {
    if g.memory.is_some() {
        tokio::spawn(publisher(g.clone()));
    }
    Router::new()
        .route("/api/projects/{id}/decision-notes", get(notes::read))
        .route(
            "/api/projects/{id}/feature-members",
            post(notes::membership),
        )
        .route("/api/tasks/{id}/decision-notes", post(notes::save))
        .route("/api/tasks", post(create))
        .route("/api/tasks/{id}", get(show))
        .route("/api/tasks/{id}/capture", post(capture::submit))
        .route("/api/tasks/{id}/prepare", post(prepare_run))
        .route("/api/tasks/{id}/review-packet", post(packet))
        .route("/api/tasks/{id}/coordinate", post(coordinate::start))
        .route("/api/tasks/{id}/run", post(run))
        .route("/api/tasks/{id}/reuse", post(reuse))
        .route("/api/tasks/{id}/verify", post(verify))
        .route("/api/tasks/{id}/decide", post(decide))
        .with_state(g)
}
fn db(e: sqlx::Error) -> Error {
    tracing::warn!(error=%e,"task store");
    Error::Unavailable
}
fn changed(r: sqlx::postgres::PgQueryResult) -> Result<(), Error> {
    if r.rows_affected() == 1 {
        Ok(())
    } else {
        Err(Error::Conflict)
    }
}
#[derive(FromRow)]
struct Task {
    capture_after: Option<String>,
    review_until: Option<chrono::DateTime<chrono::Utc>>,
    owner_id: Uuid,
    project_id: Uuid,
    commit_sha: String,
    contract_id: Uuid,
    contract_version: i32,
    state: String,
    version: i32,
    spent: i64,
    cost_micro: i64,
    cost_limit_micro: Option<i64>,
    token_limit: i64,
    max_attempts: i32,
    history: Value,
    artifact: Option<String>,
    artifact_hash: Option<String>,
    feedback: Option<String>,
    evidence: Option<Value>,
    note: Option<String>,
    publish_state: String,
    memory_ids: Option<Vec<Uuid>>,
    team_id: Option<Uuid>,
    group_id: Option<Uuid>,
    used_team: bool,
    used_group: bool,
    used_private: bool,
    review_packet: Option<Value>,
    /// This caller may read everything the draft was built from.
    readable: bool,
}
impl Task {
    fn choice(&self, individual: bool) -> Selection {
        Selection {
            team_id: self.team_id,
            group_id: self.group_id,
            individual,
        }
    }
    /// The packet for the current draft. One written for an earlier draft no longer counts.
    fn packet(&self) -> Option<&Value> {
        self.review_packet.as_ref().filter(|p| {
            p["version"] == self.version && p["artifact_hash"] == json!(self.artifact_hash)
        })
    }
}
async fn load(g: &Gateway, a: Principal, id: Uuid) -> Result<Task, Error> {
    let t = sqlx::query_as::<_, Task>(
        "SELECT t.*,(NOT t.used_private OR t.owner_id=$3) AND (NOT t.used_team OR memory_reader(t.org_id,t.project_id,$3,'team',t.team_id,NULL,NULL))
         AND (NOT t.used_group OR memory_reader(t.org_id,t.project_id,$3,'group',t.team_id,t.group_id,NULL)) AS readable
         FROM agent_tasks t WHERE t.org_id=$1 AND t.id=$2",
    )
        .bind(a.org_id)
        .bind(id)
        .bind(a.user_id)
        .fetch_optional(&g.store.0)
        .await
        .map_err(db)?
        .ok_or(Error::NotFound)?;
    if t.owner_id != a.user_id && a.role != Role::Reviewer {
        return Err(Error::Forbidden);
    }
    g.store.project(a, t.project_id).await?;
    Ok(t)
}
async fn view(g: &Gateway, a: Principal, id: Uuid) -> Reply {
    let t = load(g, a, id).await?;
    let contract = g
        .store
        .approved_contract(a, t.project_id, t.contract_id, t.contract_version)
        .await?;
    let snapshot = capture::status(g, a, &t).await?;
    let mine = t.owner_id == a.user_id;
    let packet = t.packet().filter(|_| mine || !t.readable).cloned();
    let mut history = t.history.clone();
    if !t.readable {
        // Reviews and feedback quote the draft, so they follow its audience.
        for event in history.as_array_mut().into_iter().flatten() {
            for field in ["prior_feedback", "prior_evidence", "memory_ids", "manifest"] {
                event.as_object_mut().map(|e| e.remove(field));
            }
        }
    }
    let shown = |value: Value| if t.readable { value } else { Value::Null };
    let (team, group) = g
        .store
        .place_names(a, t.project_id, t.team_id, t.group_id)
        .await?;
    Ok(Json(
        json!({"readable":t.readable,"mine":mine,"review_packet":packet,"audience":{"team":t.used_team,"group":t.used_group,"personal":t.used_private,
 "team_id":t.team_id,"team_name":team,"group_id":group.as_ref().and(t.group_id),"group_name":group},"snapshot":snapshot,"id":id,"project_id":t.project_id,"commit":t.commit_sha,"state":t.state,"version":t.version,
 "token_limit":t.token_limit,"spent":t.spent,"max_attempts":t.max_attempts,"history":history,
 "cost_micro":t.cost_micro,"cost_limit_micro":t.cost_limit_micro,
 "artifact":shown(json!(t.artifact)),"artifact_hash":t.artifact_hash,"evidence":shown(json!(t.evidence)),"feedback":shown(json!(t.feedback)),
 "review_until":t.review_until,"publication":t.publish_state,"memory_ids":t.memory_ids,"note":shown(json!(t.note)),
 "requirements":contract.requirements,"criteria":contract.criteria.0}),
    ))
}
async fn show(State(g): State<Gateway>, Path(id): Path<Uuid>, h: HeaderMap) -> Reply {
    view(&g, g.actor(&h).await?, id).await
}
#[derive(Deserialize)]
struct Create {
    cost_limit_micro: Option<i64>,
    project_id: Uuid,
    contract_id: Uuid,
    contract_version: i32,
    token_limit: i64,
    max_attempts: i32,
    team_id: Option<Uuid>,
    group_id: Option<Uuid>,
}
async fn create(State(g): State<Gateway>, h: HeaderMap, Json(c): Json<Create>) -> Reply {
    let a = g.actor(&h).await?;
    let p = g.store.project(a, c.project_id).await?;
    let contract = g
        .store
        .approved_contract(a, p.id, c.contract_id, c.contract_version)
        .await?;
    if contract.criteria.0.is_empty()
        || c.cost_limit_micro.is_some_and(|v| v <= 0)
        || !(1..=12).contains(&c.max_attempts)
        || !(1..=1_000_000_000).contains(&c.token_limit)
    {
        return Err(
            Error::Invalid("require criteria, 1-12 attempts and a positive token limit").into(),
        );
    }
    // The team and group are fixed here, so every draft of this task has one possible audience.
    let choice = Selection {
        team_id: c.team_id,
        group_id: c.group_id,
        individual: false,
    };
    let access = g.store.access(a, p.id, choice).await?;
    let id = Uuid::new_v4();
    sqlx::query("INSERT INTO agent_tasks(org_id,id,owner_id,project_id,commit_sha,contract_id,contract_version,token_limit,max_attempts,cost_limit_micro,team_id,group_id)
 VALUES($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12)").bind(a.org_id).bind(id).bind(a.user_id).bind(p.id).bind(p.current_commit)
 .bind(c.contract_id).bind(c.contract_version).bind(c.token_limit).bind(c.max_attempts).bind(c.cost_limit_micro)
 .bind(access.team.map(|t| t.id)).bind(access.group.map(|g| g.id))
 .execute(&g.store.0).await.map_err(db)?;
    view(&g, a, id).await
}

#[derive(Deserialize)]
struct Reuse {
    source_id: Uuid,
}

// Artifact reuse is owner-only. Project members receive only the approved note.
async fn reuse(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(input): Json<Reuse>,
) -> Reply {
    let a = g.actor(&h).await?;
    let target = load(&g, a, id).await?;
    if target.owner_id != a.user_id || !load(&g, a, input.source_id).await?.readable {
        return Err(Error::Forbidden.into());
    }
    changed(sqlx::query(
        "UPDATE agent_tasks t SET state='verify',review_until=now()+interval '1 hour',version=1,artifact=s.artifact,artifact_hash=s.artifact_hash,
         used_team=s.used_team,used_group=s.used_group,used_private=s.used_private,
         history=jsonb_build_array(jsonb_build_object('attempt',1,'source_task',s.id,'tokens',0,
          'cost_micro',0,'usage_source','reuse','artifact_hash',s.artifact_hash)), updated_at=now()
         FROM agent_tasks s,projects p,contracts source_contract,contracts target_contract
         WHERE t.org_id=$1 AND t.id=$2 AND s.id=$3 AND t.owner_id=$4 AND t.state='ready' AND t.version=0
         AND (s.org_id,s.project_id,s.owner_id,s.commit_sha)=(t.org_id,t.project_id,t.owner_id,t.commit_sha)
         AND (NOT s.used_team OR s.team_id=t.team_id) AND (NOT s.used_group OR s.group_id=t.group_id)
         AND s.state='accepted' AND s.evidence IS NOT NULL AND s.artifact IS NOT NULL
         AND (p.org_id,p.id,p.current_commit)=(t.org_id,t.project_id,t.commit_sha)
         AND (source_contract.org_id,source_contract.id,source_contract.version)=(s.org_id,s.contract_id,s.contract_version)
         AND (target_contract.org_id,target_contract.id,target_contract.version)=(t.org_id,t.contract_id,t.contract_version)
         AND source_contract.body_hash=target_contract.body_hash
         AND source_contract.approved_at IS NOT NULL AND target_contract.approved_at IS NOT NULL")
         .bind(a.org_id).bind(id).bind(input.source_id).bind(a.user_id).execute(&g.store.0).await.map_err(db)?)?;
    view(&g, a, id).await
}

/// What a task run asks of the gateway, and what the gateway reports back.
pub(super) struct Dispatch {
    pub id: Uuid,
    pub actor: Principal,
    pub project: Uuid,
    pub choice: Selection,
    pub commit: String,
    pub memory_bytes: usize,
    remaining: i64,
    funds: Option<i64>,
    pub memory_ids: Vec<Uuid>,
    pub manifest: Option<Uuid>,
    pub request_id: Option<Uuid>,
    pub usage: Option<(i64, &'static str)>,
    price: Option<i64>,
    alias: String,
}
pub(super) fn default_memory() -> usize {
    prepare::DEFAULT_BYTES
}
impl Dispatch {
    pub fn authorize(&mut self, c: &Candidate, body: &Value, maximum: i64) -> Result<(), Error> {
        // Conservative byte allowance plus framing. Final counts come from the provider.
        let bound = body.to_string().len() as i64 + maximum + 128 + c.upstream_model.len() as i64;
        if bound > self.remaining {
            return Err(Error::InsufficientTokens);
        }
        if let Some(funds) = self.funds {
            if c.cost_per_million == 0 {
                return Err(Error::Invalid(
                    "configure a model rate before using a cost limit",
                ));
            }
            if bound.saturating_mul(c.cost_per_million) > funds {
                return Err(Error::InsufficientTokens);
            }
        }
        self.price = Some(c.cost_per_million);
        self.alias = c.alias.clone();
        Ok(())
    }
}
#[derive(Clone, Deserialize)]
struct Run {
    /// Use the requester's own notes too. Nobody else can read the draft afterwards.
    #[serde(default)]
    include_personal: bool,
    version: i32,
    model: String,
    agent: String,
    max_tokens: i64,
    #[serde(default = "default_memory")]
    memory_bytes: usize,
}
async fn run(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(r): Json<Run>,
) -> Reply {
    execute(g, id, h, r, false).await
}
async fn execute(g: Gateway, id: Uuid, h: HeaderMap, r: Run, handoff: bool) -> Reply {
    let a = g.spending_actor(&h).await?;
    let t = load(&g, a, id).await?;
    if a.user_id != t.owner_id {
        return Err(Error::Forbidden.into());
    }
    let p = g.store.project(a, t.project_id).await?;
    if p.current_commit != t.commit_sha || r.version != t.version {
        return Err(Error::Conflict.into());
    }
    if !t.readable {
        return Err(Error::Forbidden.into());
    }
    let role=match r.agent.as_str(){
 "planner"=>"Map the request to the project flow. Identify conflicting requirements, missing evidence and likely misdirection. Cross-check any supplied group decisions against current project evidence. Prepare an implementation plan and a check for each criterion.",
 "engineer"=>"Produce the requested implementation or patch. Explain how to verify each criterion. Do not claim tests you have not executed.",
 "analyst"=>"Review the preceding plan against the original request and any conflicting evidence. Preserve the plan and add corrections and limitations for the engineer.",
 _=>return Err(Error::Invalid("unknown agent").into())};
    if !(1..=8192).contains(&r.max_tokens) || r.model.trim().is_empty() {
        return Err(Error::Invalid("invalid generation limits or model").into());
    }
    if !(prepare::LEAST_BYTES..=prepare::MOST_BYTES).contains(&r.memory_bytes) {
        return Err(Error::Invalid(
            "an agent run always reads project memory first; allow it 1024 to 32768 bytes",
        )
        .into());
    }
    let mut headers = HeaderMap::new();
    for (k, v) in [
        ("x-contract-id", t.contract_id.to_string()),
        ("x-contract-version", t.contract_version.to_string()),
        ("x-session-id", id.to_string()),
    ] {
        headers.insert(k, HeaderValue::from_str(&v).map_err(|_| Error::Conflict)?);
    }
    let contract = g
        .store
        .approved_contract(a, p.id, t.contract_id, t.contract_version)
        .await?;
    let mut messages = vec![json!({"role":"system","content":role})];
    if let Some(old) = &t.artifact {
        messages.push(json!({"role":"assistant","content":old}));
    }
    let prompt = request_text(contract.requirements, t.feedback.as_deref());
    messages.push(json!({"role":"user","content":prompt}));
    let body = json!({"model":r.model,"max_tokens":r.max_tokens,"messages":messages});
    let mut d = Dispatch {
        id,
        actor: a,
        project: p.id,
        choice: t.choice(r.include_personal),
        commit: t.commit_sha.clone(),
        remaining: t.token_limit - t.spent,
        funds: t.cost_limit_micro.map(|limit| limit - t.cost_micro),
        memory_bytes: r.memory_bytes,
        memory_ids: vec![],
        manifest: None,
        request_id: None,
        usage: None,
        price: None,
        alias: r.model.clone(),
    };
    if d.remaining <= r.max_tokens {
        return Err(Error::InsufficientTokens.into());
    }
    // The conditional transition is the per-task lock. A lost upstream response may never be replayed automatically.
    changed(sqlx::query("UPDATE agent_tasks SET state='running',updated_at=now() WHERE org_id=$1 AND id=$2 AND version=$3
 AND state IN ('ready','revision') AND version<max_attempts").bind(a.org_id).bind(id).bind(t.version).execute(&g.store.0).await.map_err(db)?)?;
    let reply = g
        .request(
            headers,
            Bytes::from(body.to_string()),
            Mode::Chat,
            Some(&mut d),
        )
        .await;
    if d.request_id.is_none() {
        sqlx::query("UPDATE agent_tasks SET state=$3 WHERE org_id=$1 AND id=$2 AND state='running' AND version=$4")
 .bind(a.org_id).bind(id).bind(&t.state).bind(t.version).execute(&g.store.0).await.map_err(db)?;
        return Err(reply.err().unwrap_or(Error::Conflict).into());
    }
    let mut content = Value::Null;
    if let Ok(response) = reply {
        if let Ok(raw) = axum::body::to_bytes(response.into_body(), 4 * 1024 * 1024).await {
            if let Ok(v) = serde_json::from_slice::<Value>(&raw) {
                content = v["choices"][0]["message"]["content"].clone();
            }
        }
    }
    st_core::redact(&mut content);
    let artifact = content.as_str().filter(|s| !s.trim().is_empty());
    let hash = artifact.map(st_core::digest);
    let (tokens, source) = d.usage.unwrap_or((0, "unknown"));
    let cost = tokens.saturating_mul(d.price.unwrap_or_default());
    let state = if source != "reported"
        || tokens > d.remaining
        || artifact.is_none()
        || d.funds.is_some_and(|funds| cost > funds)
    {
        "blocked"
    } else if handoff {
        "revision"
    } else if hash == t.artifact_hash {
        "rejected"
    } else {
        "verify"
    };
    let event = json!([{"attempt":t.version+1,"agent":r.agent,"model":d.alias,"request_id":d.request_id,"tokens":tokens,
 "usage_source":source,"price_per_million":d.price,"cost_micro":cost,"memory_ids":d.memory_ids,"manifest":d.manifest,"artifact_hash":hash,
 "prior_feedback":t.feedback,"prior_evidence":t.evidence,"state":state}]);
    changed(sqlx::query("UPDATE agent_tasks SET state=$3,capture_after=NULL,review_until=now()+interval '1 hour',version=version+1,spent=$4,artifact=$5,artifact_hash=$6,cost_micro=$9,
 history=history||$7,evidence=NULL,feedback=NULL,updated_at=now() WHERE org_id=$1 AND id=$2 AND version=$8 AND state='running'")
 .bind(a.org_id).bind(id).bind(state).bind(t.spent.saturating_add(tokens)).bind(artifact).bind(hash).bind(event).bind(t.version).bind(t.cost_micro.saturating_add(cost))
 .execute(&g.store.0).await.map_err(db)?)?;
    view(&g, a, id).await
}

fn request_text(requirements: String, feedback: Option<&str>) -> String {
    match feedback {
        Some(reason) => format!("{requirements}\nAddress this feedback: {reason}"),
        None => requirements,
    }
}

#[derive(Deserialize)]
struct PrepareRun {
    #[serde(default)]
    include_personal: bool,
    model: String,
    #[serde(default = "default_memory")]
    memory_bytes: usize,
}
/// What the next run of this task would be given. The run itself prepares again.
async fn prepare_run(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(r): Json<PrepareRun>,
) -> Reply {
    let a = g.actor(&h).await?;
    let t = load(&g, a, id).await?;
    if a.user_id != t.owner_id || !t.readable {
        return Err(Error::Forbidden.into());
    }
    let contract = g
        .store
        .approved_contract(a, t.project_id, t.contract_id, t.contract_version)
        .await?;
    let prompt = request_text(contract.requirements, t.feedback.as_deref());
    let ask = prepare::Ask {
        actor: a,
        project: t.project_id,
        choice: t.choice(r.include_personal),
        prompt: &prompt,
        criteria: &contract.criteria.0,
        task: None,
        commit: Some(&t.commit_sha),
        budget: r.memory_bytes,
        local: g.runs_locally(a, &r.model).await?,
        persist: false,
    };
    Ok(Json(g.prepare(&ask).await?.describe()))
}

#[derive(Deserialize)]
struct Packet {
    version: i32,
    artifact_hash: String,
    text: String,
    #[serde(default)]
    consent: bool,
}
/// Text the requester wrote for a reviewer who may not read the draft. It is tied to this exact draft.
async fn packet(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(p): Json<Packet>,
) -> Reply {
    let a = g.actor(&h).await?;
    let t = load(&g, a, id).await?;
    if a.user_id != t.owner_id || !t.readable {
        return Err(Error::Forbidden.into());
    }
    if !p.consent {
        return Err(Error::Invalid(
            "confirm that every reviewer in the project may read this text",
        )
        .into());
    }
    let value = json!({"version":p.version,"artifact_hash":p.artifact_hash,"text":clean(&p.text,16_000)?,"prepared_at":Utc::now()});
    changed(sqlx::query("UPDATE agent_tasks SET review_packet=$3,updated_at=now() WHERE org_id=$1 AND id=$2 AND version=$4 AND artifact_hash=$5 AND state='verify'")
        .bind(a.org_id).bind(id).bind(value).bind(p.version).bind(p.artifact_hash).execute(&g.store.0).await.map_err(db)?)?;
    view(&g, a, id).await
}

#[derive(Deserialize)]
struct Verify {
    capture_after: Option<String>,
    version: i32,
    artifact_hash: String,
    checks: Vec<bool>,
    evidence: String,
}
fn clean(text: &str, limit: usize) -> Result<String, Error> {
    let s = text.trim();
    if s.is_empty() || s.len() > limit {
        return Err(Error::Invalid("the text is empty or too long"));
    }
    let mut value = json!(s);
    st_core::redact(&mut value);
    if value != s {
        return Err(Error::Invalid("remove sensitive information before saving"));
    }
    Ok(s.to_owned())
}
async fn verify(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(v): Json<Verify>,
) -> Reply {
    let a = g.actor(&h).await?;
    let t = load(&g, a, id).await?;
    if a.role != Role::Reviewer || a.user_id == t.owner_id {
        return Err(Error::Forbidden.into());
    }
    if !t.readable && t.packet().is_none() {
        return Err(Error::Blocked(
            "this draft used memory you cannot read; ask the requester for a review packet",
        )
        .into());
    }
    let c = g
        .store
        .approved_contract(a, t.project_id, t.contract_id, t.contract_version)
        .await?;
    if v.checks.is_empty() || v.checks.len() != c.criteria.0.len() {
        return Err(Error::Invalid("one verdict per criterion required").into());
    }
    let reason = clean(&v.evidence, 3000)?;
    let ok = v.checks.iter().all(|x| *x);
    if ok && t.capture_after != v.capture_after {
        return Err(Error::Conflict.into());
    }
    let next = if ok {
        "review"
    } else if t.version >= t.max_attempts {
        "rejected"
    } else {
        "revision"
    };
    let passed = v.checks.iter().filter(|x| **x).count();
    let proof = json!({"capture_after":v.capture_after,"passed":passed,"total":v.checks.len(),"reviewer":a.user_id,"checks":v.checks,"evidence":reason,"artifact_hash":v.artifact_hash,"contract_hash":c.body_hash});
    changed(sqlx::query("UPDATE agent_tasks t SET state=$3,evidence=$4,feedback=$5,updated_at=now()
 FROM projects p WHERE t.org_id=$1 AND t.id=$2 AND t.state='verify' AND t.version=$6 AND t.artifact_hash=$7
 AND ($3!='review' OR (t.capture_after IS NOT DISTINCT FROM $8 AND (t.capture_after IS NULL OR EXISTS(
 SELECT 1 FROM snapshot_jobs j WHERE j.org_id=t.org_id AND j.request_id::text=t.history->-1->>'request_id'
 AND j.state='complete' AND j.specification->>'after'=t.capture_after AND j.specification->>'before'=t.commit_sha))))
 AND (p.org_id,p.id,p.current_commit)=(t.org_id,t.project_id,t.commit_sha)")
 .bind(a.org_id).bind(id).bind(next).bind(proof).bind((!ok).then_some(reason)).bind(v.version).bind(v.artifact_hash).bind(v.capture_after)
 .execute(&g.store.0).await.map_err(db)?)?;
    view(&g, a, id).await
}
#[derive(Deserialize)]
struct Decision {
    version: i32,
    artifact_hash: String,
    decision: String,
    reason: String,
    share_note: Option<String>,
    /// Summaries to keep, each with its own destination. Saved with the acceptance or not at all.
    #[serde(default)]
    outcomes: Vec<Outcome>,
}
async fn decide(
    State(g): State<Gateway>,
    Path(id): Path<Uuid>,
    h: HeaderMap,
    Json(d): Json<Decision>,
) -> Reply {
    let a = g.actor(&h).await?;
    let t = load(&g, a, id).await?;
    if a.user_id != t.owner_id {
        return Err(Error::Forbidden.into());
    }
    if !t.readable {
        return Err(Error::Forbidden.into());
    }
    let next = match d.decision.as_str() {
        "accept" => "accepted",
        "reject" => "rejected",
        "revise" if t.version < t.max_attempts => "revision",
        _ => return Err(Error::Invalid("invalid decision or attempt limit reached").into()),
    };
    let note = d
        .share_note
        .as_deref()
        .map(|n| clean(n, 3000))
        .transpose()?;
    if (note.is_some() || !d.outcomes.is_empty()) && next != "accepted" {
        return Err(Error::Invalid("only accepted results can be shared").into());
    }
    if note.is_some() {
        if g.memory.is_none() {
            return Err(Error::Unavailable.into());
        }
        if t.used_team || t.used_group || t.used_private {
            return Err(Error::Blocked(
                "this draft used restricted memory; save its outcome to that team or group instead of the whole project",
            )
            .into());
        }
        g.store.project_notes_allowed(a, t.project_id).await?;
    }
    let outcomes = g.store.check_outcomes(a, t.project_id, d.outcomes).await?;
    let status = if note.is_some() { "pending" } else { "private" };
    // Acceptance and its summaries commit together, so a retry finds the task already decided.
    let mut tx = g.store.0.begin().await.map_err(db)?;
    changed(sqlx::query("UPDATE agent_tasks t SET state=$3,feedback=$4,note=$5,publish_state=$6,retry_at=now(),updated_at=now()
 FROM projects p WHERE t.org_id=$1 AND t.id=$2 AND t.state='review' AND ($3!='accepted' OR t.review_until>clock_timestamp()) AND t.version=$7 AND t.artifact_hash=$8
 AND t.evidence IS NOT NULL AND (p.org_id,p.id,p.current_commit)=(t.org_id,t.project_id,t.commit_sha)")
 .bind(a.org_id).bind(id).bind(next).bind(clean(&d.reason, 3000)?).bind(note).bind(status).bind(d.version).bind(d.artifact_hash)
 .execute(&mut *tx).await.map_err(db)?)?;
    if !outcomes.is_empty() {
        st_store::Store::save_outcomes(&mut tx, a, id, outcomes).await?;
    }
    tx.commit().await.map_err(db)?;
    view(&g, a, id).await
}

// The accepted task itself is the transactional outbox. Lease expiry permits crash recovery.
// The publisher uses the owner's live membership without minting or storing a user token.
async fn publisher(g: Gateway) {
    loop {
        match publish_one(&g).await {
            Ok(true) => continue,
            Err(e) => tracing::warn!(error=%e,"publication deferred"),
            _ => {}
        }
        tokio::time::sleep(Duration::from_secs(2)).await;
    }
}
#[derive(FromRow)]
struct Job {
    org_id: Uuid,
    id: Uuid,
    owner_id: Uuid,
    project_id: Uuid,
    commit_sha: String,
    note: String,
    version: i32,
    artifact_hash: String,
}
async fn publish_one(g: &Gateway) -> Result<bool, Error> {
    let lease = Uuid::new_v4();
    let Some(j) = sqlx::query_as::<_, Job>(
        "WITH job AS (
 SELECT org_id,id FROM agent_tasks WHERE publish_state IN ('pending','publishing')
 AND state='accepted' AND retry_at<=now() ORDER BY retry_at LIMIT 1 FOR UPDATE SKIP LOCKED)
 UPDATE agent_tasks t SET lease=$1,publish_state='publishing',retry_at=now()+interval '2 minutes'
 FROM job WHERE (t.org_id,t.id)=(job.org_id,job.id) RETURNING t.*",
    )
    .bind(lease)
    .fetch_optional(&g.store.0)
    .await
    .map_err(db)?
    else {
        return Ok(false);
    };
    let actor = Principal {
        org_id: j.org_id,
        user_id: j.owner_id,
        key_id: Uuid::nil(),
        role: Role::Developer,
    };
    let record = Record {
        collection: Collection::Context,
        text: j.note,
        path: Some(format!(
            "decisions/{}/v{}/{}",
            j.id, j.version, j.artifact_hash
        )),
        language: None,
    };
    let result = g
        .memory
        .as_ref()
        .ok_or(Error::Unavailable)?
        .index_at(actor, j.project_id, record, Some(&j.commit_sha))
        .await;
    let (state, ids) = match result {
        Ok(ids) => ("published", Some(ids)),
        Err(Error::Conflict | Error::Forbidden | Error::NotFound) => ("stale", None),
        Err(_) => ("pending", None),
    };
    sqlx::query("UPDATE agent_tasks SET publish_state=$4,memory_ids=$5,lease=NULL,retry_at=now()+interval '30 seconds'
 WHERE org_id=$1 AND id=$2 AND lease=$3").bind(j.org_id).bind(j.id).bind(lease).bind(state).bind(ids)
 .execute(&g.store.0).await.map_err(db)?;
    Ok(true)
}
