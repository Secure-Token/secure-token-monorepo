#![forbid(unsafe_code)]

use axum::{
    body::{Body, Bytes},
    extract::State,
    http::{header, HeaderMap, HeaderValue, StatusCode},
    response::{IntoResponse, Response},
    routing::{get, post},
    Router,
};
use chrono::{TimeDelta, Utc};
use protocol::{
    estimate, normalize, read_usage, render, reusable_output, reusable_request, sse, Mode,
    StreamState,
};
use reqwest::{Client, Url};
use serde_json::{json, Value};
use st_core::{
    canonical_hash,
    routing::{Hysteresis, SwitchCosts},
    Error, Principal, Usage,
};
use st_store::{
    memory::Selection, workspace::Project, Candidate, Finalize, Limits, RequestContext, Store,
};
use std::{collections::BTreeMap, convert::Infallible, sync::Arc, time::Duration};
use tokio::sync::mpsc;
use uuid::Uuid;

mod compression;
mod console;
mod memory_routes;
mod outcome;
mod prepare;
pub mod protocol;
mod repository;
mod tasks;

#[derive(Clone)]
pub struct Gateway {
    pub store: Store,
    redis: redis::aio::ConnectionManager,
    client: Client,
    origins: Arc<BTreeMap<String, Option<String>>>,
    memory: Option<st_memory::Memory>,
    oauth: Option<Arc<OAuth>>,
    pub archive: Option<st_artifacts::Archive>,
}

pub struct OAuth {
    pub introspection_url: Url,
    pub issuer: String,
    pub audience: String,
    pub client_id: String,
    pub client_secret: String,
}

pub use console::{csrf_token, session_cookie, COOKIE};

pub struct ApiError(pub Error, pub Mode);

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        let (status, code) = match self.0 {
            Error::Invalid(_) => (400, "invalid_request_error"),
            Error::Unauthorized => (401, "authentication_error"),
            Error::InsufficientTokens => (402, "insufficient_tokens"),
            Error::Forbidden => (403, "permission_error"),
            Error::NotFound => (404, "not_found_error"),
            Error::Conflict | Error::Blocked(_) => (409, "conflict"),
            Error::RateLimit => (429, "rate_limit_error"),
            Error::Upstream => (502, "api_error"),
            Error::Unavailable => (503, "service_unavailable"),
        };
        let error = json!({"type":code,"message":self.0.to_string()});
        let body = if self.1 == Mode::Anthropic {
            json!({"type":"error","error":error})
        } else {
            json!({"error":error})
        };
        let mut response = (
            StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR),
            axum::Json(body),
        )
            .into_response();
        if status == 429 {
            response
                .headers_mut()
                .insert(header::RETRY_AFTER, HeaderValue::from_static("60"));
        }
        response
    }
}

impl From<Error> for ApiError {
    fn from(value: Error) -> Self {
        Self(value, Mode::Chat)
    }
}

impl Gateway {
    pub async fn new(
        store: Store,
        redis_url: &str,
        origins: BTreeMap<String, Option<String>>,
    ) -> Result<Self, Error> {
        let redis = redis::Client::open(redis_url)
            .map_err(|_| Error::Unavailable)?
            .get_connection_manager()
            .await
            .map_err(|_| Error::Unavailable)?;
        let client = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .connect_timeout(Duration::from_secs(8))
            .timeout(Duration::from_secs(90))
            .build()
            .map_err(|_| Error::Unavailable)?;
        Ok(Self {
            store,
            redis,
            client,
            origins: Arc::new(origins),
            memory: None,
            oauth: None,
            archive: None,
        })
    }

    pub fn enable_memory(mut self, memory: st_memory::Memory) -> Self {
        self.memory = Some(memory);
        self
    }

    pub fn enable_oauth(mut self, oauth: OAuth) -> Result<Self, Error> {
        if oauth.introspection_url.scheme() != "https"
            || !oauth.introspection_url.username().is_empty()
            || oauth.introspection_url.password().is_some()
            || !oauth.issuer.starts_with("https://")
        {
            return Err(Error::Invalid(
                "OAuth requires HTTPS issuer and introspection URL",
            ));
        }
        self.oauth = Some(Arc::new(oauth));
        Ok(self)
    }

    pub fn enable_archive(mut self, archive: st_artifacts::Archive) -> Self {
        self.archive = Some(archive);
        self
    }

    pub fn routes(self) -> Router {
        tokio::spawn(memory_routes::worker(self.clone()));
        let routes = Router::new()
            .route("/chat/completions", post(chat))
            .route("/completions", post(completion))
            .route("/messages", post(anthropic))
            .route("/models", get(models))
            .with_state(self.clone());
        Router::new()
            .nest("/v1", routes.clone())
            .nest("/api/public/v1", routes)
            .merge(tasks::router(self.clone()))
            .merge(repository::router(self.clone()))
            .merge(memory_routes::router(self))
    }

    pub async fn actor(&self, headers: &HeaderMap) -> Result<Principal, Error> {
        if credential(headers).is_err() {
            if let Some(cookie) = session_cookie(headers) {
                return self.console_actor(cookie).await;
            }
        }
        let token = credential(headers)?;
        if token.starts_with("sk-st-") {
            return self.key_actor(headers).await;
        }
        let oauth = self.oauth.as_ref().ok_or(Error::Unauthorized)?;
        let verified: Value = self
            .client
            .post(oauth.introspection_url.clone())
            .basic_auth(&oauth.client_id, Some(&oauth.client_secret))
            .form(&[("token", token), ("token_type_hint", "access_token")])
            .timeout(Duration::from_secs(5))
            .send()
            .await
            .map_err(|_| Error::Unavailable)?
            .error_for_status()
            .map_err(|_| Error::Unauthorized)?
            .json()
            .await
            .map_err(|_| Error::Unavailable)?;
        let allowed = verified["aud"]
            .as_str()
            .is_some_and(|aud| aud == oauth.audience)
            || verified["aud"].as_array().is_some_and(|audiences| {
                audiences
                    .iter()
                    .any(|aud| aud.as_str() == Some(&oauth.audience))
            });
        if verified["active"] != true
            || verified["iss"] != oauth.issuer
            || !allowed
            || !verified["exp"]
                .as_i64()
                .is_some_and(|exp| exp > Utc::now().timestamp())
        {
            return Err(Error::Unauthorized);
        }
        let subject = verified["sub"].as_str().ok_or(Error::Unauthorized)?;
        let (actor, limits) = self
            .store
            .authenticate_oauth(&oauth.issuer, subject)
            .await?;
        self.limit(actor, limits).await?;
        Ok(actor)
    }

    async fn key_actor(&self, headers: &HeaderMap) -> Result<Principal, Error> {
        let (actor, limits) = self.store.authenticate(credential(headers)?).await?;
        self.limit(actor, limits).await?;
        Ok(actor)
    }

    async fn limit(&self, actor: Principal, limits: Limits) -> Result<(), Error> {
        let now = Utc::now().timestamp().div_euclid(60);
        let suffix = format!("{{{}}}:{now}", actor.org_id);
        let script = redis::Script::new(
            "for i=1,#KEYS do
                if tonumber(redis.call('GET',KEYS[i]) or '0') >= tonumber(ARGV[i]) then return 0 end
             end
             for i=1,#KEYS do
                if redis.call('INCR',KEYS[i]) == 1 then redis.call('EXPIRE',KEYS[i],70) end
             end
             return 1",
        );
        let mut connection = self.redis.clone();
        let allowed: i32 = script
            .key(format!("st:rpm:{suffix}:org"))
            .key(format!("st:rpm:{suffix}:user:{}", actor.user_id))
            .key(format!("st:rpm:{suffix}:key:{}", actor.key_id))
            .arg(limits.org_rpm)
            .arg(limits.org_rpm.min(60))
            .arg(limits.key_rpm)
            .invoke_async(&mut connection)
            .await
            .map_err(|_| Error::Unavailable)?;
        if allowed == 1 {
            Ok(())
        } else {
            Err(Error::RateLimit)
        }
    }

    pub async fn ready(&self) -> Result<(), Error> {
        let mut connection = self.redis.clone();
        let _: String = redis::cmd("PING")
            .query_async(&mut connection)
            .await
            .map_err(|_| Error::Unavailable)?;
        sqlx_ready(&self.store).await
    }

    pub async fn wake_worker(&self, category: &str, id: Uuid) {
        let mut connection = self.redis.clone();
        let result: redis::RedisResult<String> = redis::cmd("XADD")
            .arg("st:jobs")
            .arg("MAXLEN")
            .arg("~")
            .arg(4096)
            .arg("*")
            .arg("category")
            .arg(category)
            .arg("reference")
            .arg(id.to_string())
            .query_async(&mut connection)
            .await;
        if result.is_err() {
            tracing::warn!(%id, "stream notification failed; durable queue remains available");
        }
    }

    pub fn check_origin(&self, address: &str, secret: Option<&str>) -> Result<Url, Error> {
        let url = Url::parse(address).map_err(|_| Error::Invalid("invalid upstream URL"))?;
        if !matches!(url.scheme(), "http" | "https")
            || !url.username().is_empty()
            || url.password().is_some()
            || url.query().is_some()
            || url.fragment().is_some()
            || url.path().trim_end_matches('/') != "/v1"
        {
            return Err(Error::Invalid("upstream origin must end in /v1"));
        }
        let configured = self
            .origins
            .get(&url.origin().ascii_serialization())
            .ok_or(Error::Forbidden)?;
        if configured.as_deref() != secret {
            return Err(Error::Forbidden);
        }
        Ok(url)
    }

    async fn request(
        &self,
        headers: HeaderMap,
        body: Bytes,
        mode: Mode,
        mut task: Option<&mut tasks::Dispatch>,
    ) -> Result<Response, Error> {
        let actor = match task.as_ref() {
            Some(t) => t.actor,
            // Model routes accept a virtual key only. A browser session cannot be used as an IDE key.
            None => self.key_actor(&headers).await?,
        };
        let session = text_header(&headers, "x-session-id");
        if session.is_some_and(|id| id.len() > 160) {
            return Err(Error::Invalid("session ID is too long"));
        }
        let mut body = normalize(
            serde_json::from_slice(&body).map_err(|_| Error::Invalid("invalid JSON"))?,
            mode,
        )?;
        st_core::redact(&mut body);
        let scope = match task.as_ref() {
            Some(t) => Some((self.store.project(actor, t.project).await?, t.choice)),
            None => project_scope(&self.store, actor, &headers).await?,
        };
        let (mut project, mut choice) = match scope {
            Some((project, choice)) => (Some(project), choice),
            None => (None, Selection::default()),
        };
        let mut contract_ref = contract_scope(&headers)?;
        if task.is_none() && contract_ref.is_none() {
            // Open protected work covers this person's requests, so an IDE needs no contract or project IDs.
            // Headers that name another project always win.
            if let Some((id, contract, version)) = self.store.covering_work(actor).await? {
                if project.as_ref().is_none_or(|p| p.id == id) {
                    if project.is_none() {
                        choice = memory_choice(&headers, None)?;
                    }
                    project = Some(self.store.project(actor, id).await?);
                    contract_ref = Some((contract, version));
                }
            }
        }
        if project.is_none() && std::env::var("ST_REQUIRE_PROJECT").is_ok_and(|v| v == "true") {
            return Err(Error::Blocked(
                "this server accepts model requests only with a project; send x-team-id and x-project-id",
            ));
        }
        if let Some(t) = task.as_ref() {
            if project.as_ref().map(|p| &p.current_commit) != Some(&t.commit) {
                return Err(Error::Conflict);
            }
        }
        let mut task_prompt = None;
        let mut criteria = Vec::new();
        let contract_hash = if let Some((id, version)) = contract_ref {
            let project = project
                .as_ref()
                .ok_or(Error::Invalid("covered execution requires project scope"))?;
            let contract = self
                .store
                .approved_contract(actor, project.id, id, version)
                .await?;
            if task.is_some() {
                task_prompt = Some(contract.requirements.clone());
            }
            let prompt = format!(
                "Approved requirements:\n{}\nAcceptance criteria:\n{}",
                contract.requirements,
                contract.criteria.0.join("\n")
            );
            body["messages"]
                .as_array_mut()
                .ok_or(Error::Invalid("missing messages"))?
                .insert(0, json!({"role":"system","content":prompt}));
            criteria = contract.criteria.0;
            Some(contract.body_hash)
        } else {
            None
        };
        // Judged on what the client sent, before any context is added.
        let mut watch =
            outcome::Watch::new(&body).filter(|_| task.is_none() && contract_ref.is_some());
        let tag = infer_task(&body);
        let alias = body["model"].as_str().unwrap_or("auto").to_string();
        let mut candidates = self.store.candidates(actor.org_id, &alias, tag).await?;
        let maximum = body["max_completion_tokens"]
            .as_i64()
            .or_else(|| body["max_tokens"].as_i64())
            .unwrap_or(1024);
        // No project means no memory to look up. The response says so instead of pretending.
        let prepared = if let Some(project) = &project {
            let messages = body["messages"]
                .as_array()
                .ok_or(Error::Invalid("missing messages"))?;
            let (position, prompt) = prepare::last_request(messages);
            let mut budget = task
                .as_ref()
                .map_or(prepare::DEFAULT_BYTES, |t| t.memory_bytes);
            if let Some(context) = candidates.iter().filter_map(|c| c.context_tokens).min() {
                let free = i64::from(context) - estimate(&body) - maximum;
                budget = budget.min(usize::try_from(free.max(0) * 3).unwrap_or(0));
                if budget < prepare::LEAST_BYTES {
                    return Err(Error::Blocked(
                        "this request leaves no room for project memory in the model's context",
                    ));
                }
            }
            let ask = prepare::Ask {
                actor,
                project: project.id,
                choice,
                prompt: &prompt,
                criteria: &criteria,
                task: task.as_ref().map(|t| t.id),
                commit: Some(&project.current_commit),
                budget,
                local: !candidates.is_empty()
                    && candidates
                        .iter()
                        .all(|c| prepare::local_origin(&c.base_url)),
                persist: true,
            };
            let prepared = self.prepare(&ask).await?;
            if let Some(messages) = body["messages"].as_array_mut() {
                messages.insert(
                    position,
                    json!({"role":"user","content":prepared.packet.clone()}),
                );
            }
            Some(Arc::new(prepared))
        } else {
            None
        };
        if let (Some(t), Some(p)) = (task.as_mut(), &prepared) {
            t.memory_ids = p.records.clone();
            t.memory_ids.extend(p.documents.iter().map(|(id, _)| *id));
            t.manifest = Some(p.id);
        }
        let before = estimate(&body);
        if let Some(requirements) = task_prompt {
            if let Some(last) = body["messages"].as_array_mut().and_then(|m| m.last_mut()) {
                if let Some(rest) = last["content"]
                    .as_str()
                    .and_then(|s| s.strip_prefix(&requirements))
                {
                    let shorter = format!("Complete the approved requirements above.{rest}");
                    if shorter.len() < requirements.len() + rest.len() {
                        last["content"] = json!(shorter);
                    }
                }
            }
        }
        let _ =
            tokio::time::timeout(Duration::from_millis(750), compression::apply(&mut body)).await;
        let saved = (before - estimate(&body)).max(0);
        let stream = body["stream"].as_bool().unwrap_or(false);
        let memo = text_header(&headers, "x-team-memory");
        if memo.is_some_and(|value| !matches!(value, "capture" | "reuse"))
            || (memo.is_some() && project.is_none())
        {
            return Err(Error::Invalid(
                "memory mode requires team and project scope",
            ));
        }
        let audience = prepared
            .as_ref()
            .map_or_else(|| "project".into(), |p| p.audience());
        let cache = match (memo, project.as_ref()) {
            (Some(mode), Some(project)) if reusable_request(&body) => {
                let mut context = body.clone();
                if let Some(fields) = context.as_object_mut() {
                    fields.remove("stream");
                    fields.remove("stream_options");
                }
                let key = canonical_hash(&json!({"version":2,"commit":project.current_commit,
                    "org":actor.org_id,"team":project.team_id,"project":project.id,"contract":contract_hash,
                    "audience":audience,"body":context}));
                Some((mode, project, key))
            }
            _ => None,
        };
        let context = RequestContext {
            session,
            project: project.as_ref().map(|p| p.id),
            contract: contract_ref,
        };
        if let Some(("reuse", project, fingerprint)) = &cache {
            if let Some(hit) = self
                .store
                .cached(actor, project, fingerprint, &audience)
                .await?
            {
                if let Some(p) = &prepared {
                    self.recheck(p, true).await?;
                }
                let id = self.store.reserve(actor, context, 0).await?;
                self.store
                    .finalize(
                        actor.org_id,
                        id,
                        Finalize {
                            status: "reused",
                            usage: Some(Usage::default()),
                            source: "zero",
                            candidate: None,
                            session: None,
                        },
                    )
                    .await?;
                self.dispatched(prepared.as_deref(), actor.org_id, id, "reused")
                    .await?;
                return Ok(labelled(
                    compression::report(cached_response(id, &hit, &alias, mode, stream), saved),
                    prepared.as_deref(),
                ));
            }
        }
        let input_estimate = estimate(&body);
        if !(1..=8192).contains(&maximum) || input_estimate > 60_000 {
            return Err(Error::Invalid("request exceeds configured token bounds"));
        }
        if body["max_completion_tokens"].is_null() {
            body["max_tokens"] = json!(maximum);
        }

        if candidates.is_empty() {
            return Err(Error::NotFound);
        }
        if alias == "auto" {
            self.prefer_session(actor, session, input_estimate, maximum, &mut candidates)
                .await?;
        }
        if let Some(t) = task.as_mut() {
            candidates.truncate(1);
            t.authorize(&candidates[0], &body, maximum)?;
        }
        let id = self
            .store
            .reserve(
                actor,
                context,
                input_estimate.saturating_mul(2).saturating_add(maximum),
            )
            .await?;
        if let Some(t) = task.as_mut() {
            t.request_id = Some(id);
        }
        if stream {
            body["stream_options"] = json!({"include_usage":true});
        } else if let Some(fields) = body.as_object_mut() {
            fields.remove("stream_options");
        }
        // The last look before anything leaves. Nothing has been sent, so a task keeps its attempt.
        let ready = match &prepared {
            Some(p) => self.recheck(p, true).await,
            None => Ok(()),
        };
        if ready.is_err() {
            if let Some(t) = task.as_mut() {
                t.request_id = None;
            }
        }
        let upstream = match ready {
            Ok(()) => {
                self.dispatched(prepared.as_deref(), actor.org_id, id, "sent")
                    .await?;
                self.send(actor, id, candidates, body, prepared.as_deref())
                    .await
            }
            Err(error) => Err(error),
        };
        let (candidate, response) = match upstream {
            Ok(value) => value,
            Err(error) => {
                self.store
                    .finalize(
                        actor.org_id,
                        id,
                        Finalize {
                            status: "failed",
                            usage: None,
                            source: "unknown",
                            candidate: None,
                            session: None,
                        },
                    )
                    .await?;
                return Err(error);
            }
        };
        if stream {
            let job = StreamJob {
                store: self.store.clone(),
                org: actor.org_id,
                id,
                candidate,
                response,
                mode,
                input_estimate,
                session: session.map(str::to_owned),
                watch,
                guard: prepared.clone().map(|p| (self.clone(), p)),
            };
            return Ok(labelled(
                compression::report(stream_response(job), saved),
                prepared.as_deref(),
            ));
        }
        let response: Value = match response.json::<Value>().await {
            Ok(body) if valid_reply(&body) => body,
            _ => {
                self.store
                    .finalize(
                        actor.org_id,
                        id,
                        Finalize {
                            status: "incomplete",
                            usage: None,
                            source: "unknown",
                            candidate: Some(&candidate),
                            session: None,
                        },
                    )
                    .await?;
                return Err(Error::Upstream);
            }
        };
        let (usage, source) = meter(
            &response,
            input_estimate,
            estimate(&response["choices"][0]["message"]),
        );
        if let Some(watch) = &mut watch {
            watch.see(&response["choices"][0]["message"]);
            watch.save(&self.store, actor.org_id, id).await;
        }
        if let Some(t) = task {
            t.usage = Some((usage.total()?, source));
        }
        self.store
            .finalize(
                actor.org_id,
                id,
                Finalize {
                    status: "completed",
                    usage: Some(usage),
                    source,
                    candidate: Some(&candidate),
                    session,
                },
            )
            .await?;
        // The usage above is real either way. The text is dropped when its reader lost access meanwhile.
        if let Some(p) = &prepared {
            self.recheck(p, false).await?;
        }
        if let Some((_, project, key)) = cache.filter(|_| reusable_output(&response)) {
            if self
                .store
                .cache_response(
                    actor,
                    project,
                    &key,
                    id,
                    response.clone(),
                    (&audience, prepared.as_ref().map(|p| p.id)),
                )
                .await
                .is_err()
            {
                tracing::warn!(%id, "response cache write failed");
            }
        }
        Ok(labelled(
            compression::report(
                with_id(
                    axum::Json(render(&response, mode, &candidate.alias, usage)).into_response(),
                    id,
                    false,
                ),
                saved,
            ),
            prepared.as_deref(),
        ))
    }

    async fn dispatched(
        &self,
        prepared: Option<&prepare::Prepared>,
        org: Uuid,
        request: Uuid,
        step: &str,
    ) -> Result<(), Error> {
        let Some(prepared) = prepared else {
            return Ok(());
        };
        let stage = json!([{"step":step,"at":Utc::now()}]);
        self.store
            .link_manifest(org, prepared.id, request, &stage)
            .await
    }

    async fn prefer_session(
        &self,
        actor: Principal,
        session: Option<&str>,
        input: i64,
        output: i64,
        candidates: &mut [Candidate],
    ) -> Result<(), Error> {
        let Some(session) = session else {
            return Ok(());
        };
        let Some(previous) = self.store.session_route(actor, session).await? else {
            return Ok(());
        };
        let Some(index) = candidates
            .iter()
            .position(|c| c.server_id == previous.server_id && c.alias == previous.alias)
        else {
            return Ok(());
        };
        let fresh = &candidates[0];
        let current = &candidates[index];
        let cost = |rate: i64, tokens: i64| {
            rate.saturating_mul(tokens).saturating_add(999_999) / 1_000_000
        };
        let policy = Hysteresis {
            minimum_savings: 5,
            minimum_quality: 0.75,
            minimum_dwell: TimeDelta::seconds(45),
        };
        if !policy.permits(
            SwitchCosts {
                stay: cost(current.cost_per_million, input + output),
                switch: cost(fresh.cost_per_million, input + output),
                reload: cost(fresh.cost_per_million, input),
                candidate_quality: fresh.quality,
            },
            previous.switched_at,
            Utc::now(),
        ) {
            candidates[..=index].rotate_right(1);
        }
        Ok(())
    }

    async fn send(
        &self,
        actor: Principal,
        id: Uuid,
        candidates: Vec<Candidate>,
        mut body: Value,
        prepared: Option<&prepare::Prepared>,
    ) -> Result<(Candidate, reqwest::Response), Error> {
        for (number, candidate) in candidates.into_iter().take(4).enumerate() {
            if let Some(prepared) = prepared.filter(|_| number > 0) {
                self.recheck(prepared, true).await?;
            }
            let url = self.check_origin(&candidate.base_url, candidate.secret_name.as_deref())?;
            let key = candidate
                .secret_name
                .as_ref()
                .map(|env| std::env::var(env).map_err(|_| Error::Unavailable))
                .transpose()?;
            body["model"] = json!(candidate.upstream_model);
            let mut request = self
                .client
                .post(format!(
                    "{}/chat/completions",
                    url.as_str().trim_end_matches('/')
                ))
                .json(&body);
            if let Some(key) = key {
                request = request.bearer_auth(key);
            }
            let upstream = request.send().await;
            let outcome = match &upstream {
                Ok(response) if response.status().is_success() => "selected",
                Ok(response)
                    if response.status().is_server_error() || response.status().as_u16() == 429 =>
                {
                    "retryable"
                }
                Ok(_) => "rejected",
                Err(_) => "unreachable",
            };
            self.store
                .record_attempt(actor.org_id, id, number as i32 + 1, &candidate, outcome)
                .await?;
            if outcome == "selected" {
                return upstream
                    .map(|response| (candidate, response))
                    .map_err(|_| Error::Upstream);
            }
            if outcome == "rejected" {
                break;
            }
        }
        Err(Error::Upstream)
    }
}

async fn sqlx_ready(store: &Store) -> Result<(), Error> {
    store.0.acquire().await.map_err(st_store::database_error)?;
    Ok(())
}

fn credential(headers: &HeaderMap) -> Result<&str, Error> {
    text_header(headers, "x-api-key")
        .or_else(|| {
            text_header(headers, "authorization").and_then(|value| value.strip_prefix("Bearer "))
        })
        .ok_or(Error::Unauthorized)
}

fn text_header<'a>(headers: &'a HeaderMap, key: &str) -> Option<&'a str> {
    headers.get(key).and_then(|h| h.to_str().ok())
}

async fn project_scope(
    store: &Store,
    actor: Principal,
    headers: &HeaderMap,
) -> Result<Option<(Project, Selection)>, Error> {
    let team = text_header(headers, "x-team-id");
    let project = text_header(headers, "x-project-id");
    match (team, project) {
        (None, None) => Ok(None),
        (Some(team), Some(project)) => {
            let team = team
                .parse::<Uuid>()
                .map_err(|_| Error::Invalid("invalid team ID"))?;
            let project = store
                .project(
                    actor,
                    project
                        .parse()
                        .map_err(|_| Error::Invalid("invalid project ID"))?,
                )
                .await?;
            // Refuses a team outside the project, a team the caller is not in, and a group outside the team.
            let choice = memory_choice(headers, Some(team))?;
            store.access(actor, project.id, choice).await?;
            Ok(Some((project, choice)))
        }
        _ => Err(Error::Invalid("provide both team and project IDs")),
    }
}

/// Personal memory is included by default here, because the answer goes only to the person who asked.
fn memory_choice(headers: &HeaderMap, team: Option<Uuid>) -> Result<Selection, Error> {
    let group = text_header(headers, "x-group-id")
        .map(str::parse)
        .transpose()
        .map_err(|_| Error::Invalid("invalid feature group ID"))?;
    let individual = match text_header(headers, "x-memory-individual") {
        None | Some("include") => true,
        Some("exclude") => false,
        Some(_) => {
            return Err(Error::Invalid(
                "x-memory-individual must be include or exclude",
            ))
        }
    };
    Ok(Selection {
        team_id: team,
        group_id: group,
        individual,
    })
}

/// Say what context the request had, so a client never has to guess.
fn labelled(mut response: Response, prepared: Option<&prepare::Prepared>) -> Response {
    let state = prepared.map_or("unscoped", |p| p.state);
    let headers = response.headers_mut();
    headers.insert("x-memory-context", HeaderValue::from_static(state));
    if let Some(value) = prepared.and_then(|p| HeaderValue::from_str(&p.id.to_string()).ok()) {
        headers.insert("x-memory-manifest", value);
    }
    response
}

fn contract_scope(headers: &HeaderMap) -> Result<Option<(Uuid, i32)>, Error> {
    match (
        text_header(headers, "x-contract-id"),
        text_header(headers, "x-contract-version"),
    ) {
        (None, None) => Ok(None),
        (Some(id), Some(version)) => Ok(Some((
            id.parse()
                .map_err(|_| Error::Invalid("invalid contract ID"))?,
            version
                .parse()
                .map_err(|_| Error::Invalid("invalid contract version"))?,
        ))),
        _ => Err(Error::Invalid("provide both contract ID and version")),
    }
}

fn infer_task(body: &Value) -> &'static str {
    let text = body["messages"]
        .as_array()
        .and_then(|messages| messages.last())
        .and_then(|message| message["content"].as_str())
        .unwrap_or_default()
        .to_ascii_lowercase();
    if text.contains("test") {
        "test"
    } else if text.contains("refactor") {
        "refactor"
    } else if text.contains("explain") {
        "explain"
    } else {
        "code"
    }
}

fn valid_reply(body: &Value) -> bool {
    body["choices"][0]["message"].is_object()
}

fn meter(body: &Value, input: i64, output: i64) -> (Usage, &'static str) {
    read_usage(body).map_or((Usage { input, output }, "estimated"), |usage| {
        (usage, "reported")
    })
}

fn with_id(mut response: Response, id: Uuid, cache: bool) -> Response {
    if let Ok(value) = HeaderValue::from_str(&id.to_string()) {
        response.headers_mut().insert("x-request-id", value);
    }
    if cache {
        response
            .headers_mut()
            .insert("x-team-memory", HeaderValue::from_static("hit"));
    }
    response
}

fn cached_response(id: Uuid, hit: &Value, alias: &str, mode: Mode, stream: bool) -> Response {
    let mut body = hit.clone();
    body["id"] = json!(format!("chatcmpl-st-{id}"));
    let model = if alias == "auto" {
        body["model"].as_str().unwrap_or("auto")
    } else {
        alias
    };
    if !stream {
        return with_id(
            axum::Json(render(&body, mode, model, Usage::default())).into_response(),
            id,
            true,
        );
    }
    let mut state = StreamState::new(format!("msg-st-{id}"));
    let content = state.chunk(json!({"id":body["id"],"object":"chat.completion.chunk","created":body["created"],
        "choices":[{"index":0,"delta":{"role":"assistant","content":body["choices"][0]["message"]["content"]},"finish_reason":null}]}),mode,model);
    let finish = state.chunk(
        json!({"id":body["id"],"object":"chat.completion.chunk","created":body["created"],
        "choices":[{"index":0,"delta":{},"finish_reason":"stop"}]}),
        mode,
        model,
    );
    let meter = if mode == Mode::Anthropic {
        String::new()
    } else {
        state.chunk(
            json!({"id":body["id"],"object":"chat.completion.chunk","created":body["created"],
            "choices":[],"usage":{"prompt_tokens":0,"completion_tokens":0,"total_tokens":0}}),
            mode,
            model,
        )
    };
    with_id(
        (
            [(header::CONTENT_TYPE, "text/event-stream")],
            format!(
                "{content}{finish}{meter}{}",
                state.done(mode, Usage::default())
            ),
        )
            .into_response(),
        id,
        true,
    )
}

struct StreamJob {
    store: Store,
    org: Uuid,
    id: Uuid,
    candidate: Candidate,
    response: reqwest::Response,
    mode: Mode,
    input_estimate: i64,
    session: Option<String>,
    watch: Option<outcome::Watch>,
    guard: Option<(Gateway, Arc<prepare::Prepared>)>,
}

fn stream_response(job: StreamJob) -> Response {
    let id = job.id;
    let (tx, mut rx) = mpsc::channel::<String>(16);
    tokio::spawn(job.run(tx));
    let stream = async_stream::stream! {
        while let Some(chunk) = rx.recv().await {
            yield Ok::<_, Infallible>(chunk);
        }
    };
    with_id(
        (
            [
                (header::CONTENT_TYPE, "text/event-stream"),
                (header::CACHE_CONTROL, "no-cache"),
            ],
            Body::from_stream(stream),
        )
            .into_response(),
        id,
        false,
    )
}

impl StreamJob {
    async fn run(self, tx: mpsc::Sender<String>) {
        let Self {
            store,
            org,
            id,
            candidate,
            mut response,
            mode,
            input_estimate,
            session,
            mut watch,
            guard,
        } = self;
        let mut checked = std::time::Instant::now();
        let mut allowed = true;
        let mut state = StreamState::new(format!("msg-st-{id}"));
        let mut buffer = Vec::new();
        let mut reported = None;
        let mut output_bytes = 0_i64;
        let mut done = false;
        let mut terminal_choice = false;
        'read: while let Ok(Some(chunk)) = response.chunk().await {
            buffer.extend_from_slice(&chunk);
            while let Some(next) = buffer.iter().position(|&byte| byte == b'\n') {
                let line: Vec<_> = buffer.drain(..=next).collect();
                let Ok(line) = std::str::from_utf8(&line) else {
                    continue;
                };
                let Some(payload) = line.trim().strip_prefix("data:").map(str::trim) else {
                    continue;
                };
                if payload == "[DONE]" {
                    done = true;
                    break 'read;
                }
                let Ok(frame) = serde_json::from_str::<Value>(payload) else {
                    continue;
                };
                reported = read_usage(&frame).or(reported);
                terminal_choice |= !frame["choices"][0]["finish_reason"].is_null();
                let text_delta = &frame["choices"][0]["delta"];
                if !text_delta.is_null() {
                    if let Some(watch) = &mut watch {
                        watch.see(text_delta);
                    }
                    output_bytes += text_delta.to_string().len() as i64;
                }
                // Access is read again every second. Text that has not been delivered yet is dropped.
                if let Some((gateway, prepared)) = guard
                    .as_ref()
                    .filter(|_| checked.elapsed() >= Duration::from_secs(1))
                {
                    if gateway.recheck(prepared, false).await.is_err() {
                        allowed = false;
                        break 'read;
                    }
                    checked = std::time::Instant::now();
                }
                let chunk = state.chunk(frame, mode, &candidate.alias);
                if !chunk.is_empty() {
                    let _ = tx.send(chunk).await;
                }
            }
            if buffer.len() > 2_000_000 {
                break;
            }
        }
        let complete = allowed && (done || (reported.is_some() && terminal_choice));
        let (usage, source) = match (reported, complete) {
            (Some(usage), _) => (Some(usage), "reported"),
            (None, true) => (
                Some(Usage {
                    input: input_estimate,
                    output: (output_bytes + 3) / 4,
                }),
                "estimated",
            ),
            (None, false) => (None, "unknown"),
        };
        if let Some(watch) = watch.as_ref().filter(|_| complete) {
            watch.save(&store, org, id).await;
        }
        let status = if complete { "completed" } else { "incomplete" };
        let result = store
            .finalize(
                org,
                id,
                Finalize {
                    status,
                    usage,
                    source,
                    candidate: Some(&candidate),
                    session: session.as_deref().filter(|_| complete),
                },
            )
            .await;
        if complete && result.is_ok() {
            let _ = tx.send(state.done(mode, usage.unwrap_or_default())).await;
        } else {
            tracing::warn!(%id, "stream incomplete or finalization failed");
            let event = if mode == Mode::Anthropic {
                Some("error")
            } else {
                None
            };
            let message = if allowed {
                "stream incomplete"
            } else {
                "access to the memory behind this answer changed"
            };
            let _ = tx
                .send(sse(
                    event,
                    &json!({"type":"error","error":{"type":"api_error","message":message}})
                        .to_string(),
                ))
                .await;
        }
    }
}

async fn chat(
    State(gateway): State<Gateway>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Response, ApiError> {
    gateway
        .request(headers, body, Mode::Chat, None)
        .await
        .map_err(Into::into)
}

async fn completion(
    State(gateway): State<Gateway>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Response, ApiError> {
    gateway
        .request(headers, body, Mode::Completion, None)
        .await
        .map_err(|error| ApiError(error, Mode::Completion))
}

async fn anthropic(
    State(gateway): State<Gateway>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Response, ApiError> {
    gateway
        .request(headers, body, Mode::Anthropic, None)
        .await
        .map_err(|error| ApiError(error, Mode::Anthropic))
}

async fn models(
    State(gateway): State<Gateway>,
    headers: HeaderMap,
) -> Result<axum::Json<Value>, ApiError> {
    let actor = gateway.key_actor(&headers).await?;
    let entries = gateway
        .store
        .candidates(actor.org_id, "auto", "code")
        .await?;
    let aliases: std::collections::BTreeSet<_> = entries
        .iter()
        .map(|candidate| candidate.alias.as_str())
        .collect();
    Ok(axum::Json(
        json!({"object":"list","data":aliases.into_iter().map(|alias| json!({
        "id":alias,"object":"model","owned_by":"secure-token"
    })).collect::<Vec<_>>()}),
    ))
}
