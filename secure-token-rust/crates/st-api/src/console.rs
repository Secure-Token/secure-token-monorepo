//! Console routes: sign-in, administration, invitations, reports and operations.
use super::*;
use axum::{
    extract::Request,
    http::{header, HeaderValue, Method},
    middleware::Next,
    response::{IntoResponse, Response},
};
use st_gateway::{csrf_token, session_cookie};
use st_store::{
    admin::{Funding, MemberChange, ModelChange, PolicyChange, ProjectChange},
    invitations::NewInvitation,
    protected::{NewWork, Seen},
    reports::{MemoryFilter, RequestFilter, UsageFilter},
};

type Done = Result<StatusCode, ApiError>;

pub fn router() -> Router<Gateway> {
    Router::new()
        .route("/api/session", get(session).post(sign_in).delete(sign_out))
        .route("/api/members", get(members))
        .route("/api/members/{user}", put(update_member))
        .route("/api/teams", get(teams).post(create_team))
        .route("/api/teams/{team}", put(rename_team))
        .route(
            "/api/teams/{team}/members/{user}",
            put(set_team_member).delete(remove_team_member),
        )
        .route("/api/projects/{project}", get(project).put(update_project))
        .route("/api/projects/{project}/groups", post(create_group))
        .route("/api/projects/{project}/groups/{group}", put(rename_group))
        .route("/api/projects/{project}/contracts", get(contracts))
        .route(
            "/api/projects/{project}/memory/{record}",
            get(record).delete(retire),
        )
        .route("/api/admin/invitations", get(invitations).post(invite))
        .route("/api/admin/invitations/{id}", delete(cancel_invitation))
        .route(
            "/api/admin/invitations/{id}/reissue",
            post(reissue_invitation),
        )
        .route("/api/invitations/preview", post(preview_invitation))
        .route("/api/invitations/accept", post(accept_invitation))
        .route("/api/models", get(models))
        .route("/api/models/{server}/{alias}/probe", post(probe_model))
        .route("/api/admin/models/{server}/{alias}", put(update_model))
        .route("/api/scope", get(scope))
        .route("/api/limits", get(limits))
        .route("/api/reports/usage", get(usage_report))
        .route("/api/requests", get(requests))
        .route("/api/requests/{id}", get(request_detail))
        .route("/api/claims/{id}/detail", get(claim_detail))
        .route("/api/ledger", get(ledger))
        .route("/api/admin/treasury", get(treasury))
        .route("/api/admin/funding", post(fund))
        .route("/api/admin/policy", put(update_policy))
        .route("/api/admin/audit", get(audit))
        .route("/api/services", get(services))
        .route("/api/work", get(list_work).post(start_work))
        .route("/api/work/{id}", get(work).delete(cancel_work))
        .route("/api/work/{id}/finish", post(finish_work))
}

/// Cookies travel with every request the browser makes, so a change needs a second proof that only
/// a page on this origin can read. Bearer keys are never attached automatically and need none.
pub async fn guard(request: Request, next: Next) -> Response {
    let headers = request.headers();
    let explicit = headers.contains_key(header::AUTHORIZATION) || headers.contains_key("x-api-key");
    let safe = matches!(
        *request.method(),
        Method::GET | Method::HEAD | Method::OPTIONS
    );
    let before_sign_in = *request.method() == Method::POST
        && matches!(
            request.uri().path(),
            "/api/session" | "/api/invitations/preview" | "/api/invitations/accept"
        );
    if let (Some(cookie), false, false, false) =
        (session_cookie(headers), explicit, safe, before_sign_in)
    {
        let sent = headers.get("x-csrf-token").and_then(|v| v.to_str().ok());
        if sent != Some(csrf_token(cookie).as_str()) {
            return ApiError::from(Error::Blocked(
                "this page is out of date; reload it and try again",
            ))
            .into_response();
        }
    }
    let api = request.uri().path().starts_with("/api/");
    let mut response = next.run(request).await;
    let headers = response.headers_mut();
    headers.insert(
        header::X_CONTENT_TYPE_OPTIONS,
        HeaderValue::from_static("nosniff"),
    );
    headers.insert(header::X_FRAME_OPTIONS, HeaderValue::from_static("DENY"));
    headers.insert(
        header::REFERRER_POLICY,
        HeaderValue::from_static("no-referrer"),
    );
    if api {
        headers
            .entry(header::CACHE_CONTROL)
            .or_insert(HeaderValue::from_static("no-store"));
    }
    response
}

fn cookie(headers: &HeaderMap, value: &str, seconds: i64) -> Result<HeaderValue, Error> {
    // Tailscale Serve and other TLS proxies set this. Plain loopback has no TLS to require.
    let secure = headers
        .get("x-forwarded-proto")
        .is_some_and(|proto| proto.as_bytes().eq_ignore_ascii_case(b"https"));
    format!(
        "{}={value}; Path=/; HttpOnly; SameSite=Strict; Max-Age={seconds}{}",
        st_gateway::COOKIE,
        if secure { "; Secure" } else { "" }
    )
    .parse()
    .map_err(|_| Error::Unavailable)
}

#[derive(Deserialize)]
struct SignIn {
    key: String,
}

async fn sign_in(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<SignIn>,
) -> Result<Response, ApiError> {
    let (token, expires) = state.sign_in(&body.key).await?;
    if let Some(old) = session_cookie(&headers) {
        state.store.close_session(old).await?;
    }
    let seconds = i64::from(st_store::sessions::LIFETIME_HOURS) * 3600;
    let mut response =
        Json(json!({"csrf":csrf_token(&token),"expires_at":expires})).into_response();
    response
        .headers_mut()
        .insert(header::SET_COOKIE, cookie(&headers, &token, seconds)?);
    Ok(response)
}

async fn sign_out(State(state): State<Gateway>, headers: HeaderMap) -> Result<Response, ApiError> {
    if let Some(token) = session_cookie(&headers) {
        state.store.close_session(token).await?;
    }
    let mut response = StatusCode::NO_CONTENT.into_response();
    response
        .headers_mut()
        .insert(header::SET_COOKIE, cookie(&headers, "", 0)?);
    Ok(response)
}

fn public_url() -> Option<String> {
    std::env::var("ST_PUBLIC_URL")
        .ok()
        .map(|url| url.trim().trim_end_matches('/').to_owned())
        .filter(|url| url.starts_with("https://"))
}

async fn session(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    let mut value = state.store.profile(actor).await?;
    value["projects"] = json!(state.store.list_projects(actor).await?);
    value["csrf"] = json!(session_cookie(&headers).map(csrf_token));
    value["deployment"] = json!({"public_url":public_url(),"memory":state.memory_enabled(),
        "oauth":state.oauth_enabled(),"archive":state.archive.is_some(),"mail":false,
        "snapshot_jobs":std::env::var("ST_SANDBOX_ENABLED").is_ok_and(|v| v=="true"),
        "version":env!("CARGO_PKG_VERSION")});
    Ok(Json(value))
}

async fn members(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_members(actor).await?)))
}

async fn update_member(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(user): Path<Uuid>,
    Json(body): Json<MemberChange>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.update_member(actor, user, body).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct Name {
    name: String,
}

async fn teams(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_teams(actor).await?)))
}

async fn create_team(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<Name>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        json!({"id":state.store.create_team(actor, &body.name).await?}),
    ))
}

async fn rename_team(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(team): Path<Uuid>,
    Json(body): Json<Name>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.rename_team(actor, team, &body.name).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct TeamRole {
    role: String,
}

async fn set_team_member(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((team, user)): Path<(Uuid, Uuid)>,
    Json(body): Json<TeamRole>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state
        .store
        .set_team_member(actor, team, user, &body.role)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn remove_team_member(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((team, user)): Path<(Uuid, Uuid)>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.remove_team_member(actor, team, user).await?;
    Ok(StatusCode::NO_CONTENT)
}

pub async fn projects(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_projects(actor).await?)))
}

async fn project(State(state): State<Gateway>, headers: HeaderMap, Path(id): Path<Uuid>) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.project_detail(actor, id).await?))
}

async fn update_project(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Json(body): Json<ProjectChange>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.update_project(actor, id, body).await?;
    Ok(StatusCode::NO_CONTENT)
}

pub async fn remove_project_member(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((id, user)): Path<(Uuid, Uuid)>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.remove_project_member(actor, id, user).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct NewGroup {
    name: String,
    team_id: Option<Uuid>,
}

async fn create_group(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Json(body): Json<NewGroup>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let group = state
        .store
        .save_group(actor, id, None, &body.name, body.team_id)
        .await?;
    Ok(Json(json!({"id":group})))
}

async fn rename_group(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((id, group)): Path<(Uuid, Uuid)>,
    Json(body): Json<Name>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state
        .store
        .save_group(actor, id, Some(group), &body.name, None)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn contracts(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_contracts(actor, id).await?)))
}

pub async fn list_memory(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Query(filter): Query<MemoryFilter>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.list_memory(actor, id, filter).await?))
}

async fn record(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((project, id)): Path<(Uuid, Uuid)>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.memory_detail(actor, project, id).await?))
}

async fn retire(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((project, id)): Path<(Uuid, Uuid)>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let kind = state.store.retire_memory(actor, project, id).await?;
    Ok(Json(
        json!({"retired":true,"vector_removed":state.forget_memory(&kind, id).await}),
    ))
}

#[derive(Deserialize)]
pub struct NoteScope {
    scope: String,
    group_id: Option<Uuid>,
}

pub async fn withdraw_note(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(task): Path<Uuid>,
    Query(note): Query<NoteScope>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state
        .store
        .withdraw_note(actor, task, &note.scope, note.group_id)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn invitations(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_invitations(actor).await?)))
}

async fn invite(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<NewInvitation>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let (id, token, expires) = state.store.create_invitation(actor, body).await?;
    // No mail transport exists. The administrator copies the link, and nothing claims it was sent.
    Ok(Json(
        json!({"id":id,"token":token,"expires_at":expires,"email_sent":false}),
    ))
}

async fn reissue_invitation(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    let (token, expires) = state.store.reissue_invitation(actor, id).await?;
    Ok(Json(
        json!({"id":id,"token":token,"expires_at":expires,"email_sent":false}),
    ))
}

async fn cancel_invitation(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.cancel_invitation(actor, id).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct Acceptance {
    token: String,
    display_name: Option<String>,
}

async fn preview_invitation(State(state): State<Gateway>, Json(body): Json<Acceptance>) -> Reply {
    state.anonymous().await?;
    Ok(Json(state.store.preview_invitation(&body.token).await?))
}

async fn accept_invitation(State(state): State<Gateway>, Json(body): Json<Acceptance>) -> Reply {
    state.anonymous().await?;
    Ok(Json(
        state
            .store
            .accept_invitation(&body.token, body.display_name.as_deref())
            .await?,
    ))
}

#[derive(Deserialize)]
pub struct Everyone {
    #[serde(default)]
    all: bool,
    before: Option<Uuid>,
}

pub async fn keys(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(query): Query<Everyone>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_keys(actor, query.all).await?)))
}

#[derive(Deserialize)]
pub struct KeyChange {
    label: Option<String>,
    rpm: Option<i32>,
}

pub async fn update_key(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Json(body): Json<KeyChange>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state
        .store
        .update_key(actor, id, body.label.as_deref(), body.rpm)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn models(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_models(actor).await?)))
}

async fn probe_model(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((server, alias)): Path<(Uuid, String)>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.probe_model(actor, server, &alias).await?))
}

async fn update_model(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path((server, alias)): Path<(Uuid, String)>,
    Json(body): Json<ModelChange>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state
        .store
        .update_model(actor, server, &alias, body)
        .await?;
    Ok(StatusCode::NO_CONTENT)
}

async fn scope(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    Ok(Json(state.check_scope(&headers).await?))
}

#[derive(Deserialize)]
struct Reservation {
    project: Option<Uuid>,
    #[serde(default)]
    amount: i64,
}

async fn limits(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(query): Query<Reservation>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        state
            .store
            .limits(actor, query.project, query.amount)
            .await?,
    ))
}

async fn usage_report(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(filter): Query<UsageFilter>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.usage_report(actor, filter).await?))
}

async fn requests(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(filter): Query<RequestFilter>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.list_requests(actor, filter).await?))
}

async fn request_detail(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.request_detail(actor, id).await?))
}

#[derive(Deserialize)]
pub struct InProject {
    project: Option<Uuid>,
}

pub async fn tasks(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(query): Query<InProject>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(
        state.store.list_tasks(actor, query.project).await?
    )))
}

async fn claim_detail(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.claim_detail(actor, id).await?))
}

async fn ledger(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(query): Query<Everyone>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(
        state.store.ledger(actor, query.all, query.before).await?,
    ))
}

async fn treasury(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.treasury(actor).await?))
}

async fn fund(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<Funding>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.fund(actor, body).await?))
}

async fn update_policy(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<PolicyChange>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.update_policy(actor, body).await?))
}

#[derive(Deserialize)]
struct AuditPage {
    before: Option<i64>,
}

async fn audit(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Query(query): Query<AuditPage>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.store.list_audit(actor, query.before).await?))
}

async fn services(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(state.services(actor).await?))
}

async fn list_work(State(state): State<Gateway>, headers: HeaderMap) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.list_work(actor).await?)))
}

async fn work(State(state): State<Gateway>, headers: HeaderMap, Path(id): Path<Uuid>) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.work(actor, id).await?)))
}

async fn start_work(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Json(body): Json<NewWork>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(state.store.start_work(actor, body).await?)))
}

async fn cancel_work(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
) -> Done {
    let actor = state.actor(&headers).await?;
    state.store.cancel_work(actor, id).await?;
    Ok(StatusCode::NO_CONTENT)
}

#[derive(Deserialize)]
struct Finish {
    after: Vec<Seen>,
}

async fn finish_work(
    State(state): State<Gateway>,
    headers: HeaderMap,
    Path(id): Path<Uuid>,
    Json(body): Json<Finish>,
) -> Reply {
    let actor = state.actor(&headers).await?;
    Ok(Json(json!(
        state.store.finish_work(actor, id, body.after).await?
    )))
}
