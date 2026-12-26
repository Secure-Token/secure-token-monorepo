//! Browser sessions, scope checks and bounded health probes for the console.
use super::*;
use st_core::digest;
use std::time::Instant;

pub const COOKIE: &str = "st_session";
const CONSOLE_PER_MINUTE: i64 = 300;
const ANONYMOUS_PER_MINUTE: i64 = 120;

pub fn session_cookie(headers: &HeaderMap) -> Option<&str> {
    headers
        .get_all(header::COOKIE)
        .iter()
        .filter_map(|value| value.to_str().ok())
        .flat_map(|value| value.split(';'))
        .find_map(|pair| pair.trim().strip_prefix(COOKIE)?.strip_prefix('='))
        .filter(|value| !value.is_empty())
}

/// Derived from the secret cookie, so a page that cannot read the cookie cannot produce it.
pub fn csrf_token(cookie: &str) -> String {
    digest(format!("st-csrf:{cookie}"))
}

impl Gateway {
    /// Browsing has its own allowance and does not use up the key's model-request rate.
    pub(super) async fn console_actor(&self, cookie: &str) -> Result<Principal, Error> {
        let (actor, _) = self.store.authenticate_session(cookie).await?;
        self.window(&format!("console:{}", digest(cookie)), CONSOLE_PER_MINUTE)
            .await?;
        Ok(actor)
    }

    /// Task runs spend tokens, so a browser session is held to the same rate as its key.
    pub(super) async fn spending_actor(&self, headers: &HeaderMap) -> Result<Principal, Error> {
        if credential(headers).is_err() {
            if let Some(cookie) = session_cookie(headers) {
                let (actor, limits) = self.store.authenticate_session(cookie).await?;
                self.limit(actor, limits).await?;
                return Ok(actor);
            }
        }
        self.key_actor(headers).await
    }

    /// Exchange a virtual key for a session. The key itself is not stored.
    pub async fn sign_in(&self, key: &str) -> Result<(String, chrono::DateTime<Utc>), Error> {
        self.anonymous().await?;
        let (actor, _) = self.store.authenticate(key.trim()).await?;
        self.store.open_session(actor).await
    }

    /// One shared allowance for routes that work before sign-in.
    pub async fn anonymous(&self) -> Result<(), Error> {
        self.window("anonymous", ANONYMOUS_PER_MINUTE).await
    }

    async fn window(&self, name: &str, allowance: i64) -> Result<(), Error> {
        let minute = Utc::now().timestamp().div_euclid(60);
        let key = format!("st:window:{name}:{minute}");
        let mut connection = self.redis.clone();
        let (count,): (i64,) = redis::pipe()
            .atomic()
            .cmd("INCR")
            .arg(&key)
            .cmd("EXPIRE")
            .arg(&key)
            .arg(70)
            .ignore()
            .query_async(&mut connection)
            .await
            .map_err(|_| Error::Unavailable)?;
        if count > allowance {
            Err(Error::RateLimit)
        } else {
            Ok(())
        }
    }

    pub fn memory_enabled(&self) -> bool {
        self.memory.is_some()
    }

    pub fn oauth_enabled(&self) -> bool {
        self.oauth.is_some()
    }

    pub async fn forget_memory(&self, kind: &str, id: Uuid) -> bool {
        match &self.memory {
            Some(memory) => memory.forget(kind, id).await.is_ok(),
            None => false,
        }
    }

    /// Check the paired scope headers an IDE sends. Swapped IDs are the usual mistake, so name them
    /// when the caller can already see the project.
    pub async fn check_scope(&self, headers: &HeaderMap) -> Result<Value, Error> {
        let actor = self.key_actor(headers).await?;
        let team = text_header(headers, "x-team-id").and_then(|v| v.parse::<Uuid>().ok());
        let id = text_header(headers, "x-project-id").and_then(|v| v.parse::<Uuid>().ok());
        if let (Some(team), Some(id)) = (team, id) {
            if let Ok(project) = self.store.project(actor, team).await {
                if project.team_id == id {
                    return Err(Error::Invalid("the team and project IDs are swapped"));
                }
            }
        }
        let (project, choice) = project_scope(&self.store, actor, headers)
            .await?
            .ok_or(Error::Invalid("send both x-team-id and x-project-id"))?;
        Ok(
            json!({"user_id":actor.user_id,"key_id":actor.key_id,"role":actor.role,
            "team_id":choice.team_id,"group_id":choice.group_id,"personal_memory":choice.individual,"project_id":project.id,"commit":project.current_commit,
            "memory":self.memory.is_some()}),
        )
    }

    pub async fn services(&self, actor: Principal) -> Result<Value, Error> {
        let started = Instant::now();
        let jobs = self.store.job_health(actor).await;
        let database =
            json!({"reachable":jobs.is_ok(),"latency_ms":started.elapsed().as_millis() as u64});
        let started = Instant::now();
        let mut connection = self.redis.clone();
        let ping: redis::RedisResult<String> =
            redis::cmd("PING").query_async(&mut connection).await;
        let redis =
            json!({"reachable":ping.is_ok(),"latency_ms":started.elapsed().as_millis() as u64});
        let memory = match &self.memory {
            Some(memory) => tokio::time::timeout(Duration::from_secs(20), memory.health())
                .await
                .unwrap_or_else(|_| json!({"timed_out":true})),
            None => Value::Null,
        };
        Ok(
            json!({"checked_at":Utc::now(),"database":database,"redis":redis,"memory":memory,"jobs":jobs.ok(),
            "archive":self.archive.is_some(),"oauth":self.oauth.is_some(),
            "snapshot_jobs_enabled":std::env::var("ST_SANDBOX_ENABLED").is_ok_and(|v| v=="true")}),
        )
    }

    /// Ask an already registered and approved model server what it actually serves. The caller picks
    /// a registration, never a URL.
    pub async fn probe_model(
        &self,
        actor: Principal,
        server: Uuid,
        alias: &str,
    ) -> Result<Value, Error> {
        let model = self.store.model_target(actor, server, alias).await?;
        let base = self.check_origin(&model.base_url, model.secret_name.as_deref())?;
        let key = model
            .secret_name
            .as_ref()
            .and_then(|name| std::env::var(name).ok());
        let send = |request: reqwest::RequestBuilder| {
            let request = request.timeout(Duration::from_secs(6));
            match &key {
                Some(key) => request.bearer_auth(key),
                None => request,
            }
        };
        let read = |request: reqwest::RequestBuilder| async {
            let reply = send(request).send().await.ok()?;
            if !reply.status().is_success()
                || reply.content_length().is_some_and(|size| size > 4_000_000)
            {
                return None;
            }
            reply.json::<Value>().await.ok()
        };
        let root = base.origin().ascii_serialization();
        let started = Instant::now();
        let listing = read(self.client.get(format!("{root}/v1/models"))).await;
        let latency = started.elapsed().as_millis() as u64;
        // Ollama reports these. Other servers simply do not answer, and the limits stay unknown.
        let (details, running) = tokio::join!(
            read(
                self.client
                    .post(format!("{root}/api/show"))
                    .json(&json!({"model":model.upstream_model}))
            ),
            read(self.client.get(format!("{root}/api/ps"))),
        );
        Ok(describe_model(&model, listing, latency, details, running))
    }
}

fn describe_model(
    model: &Candidate,
    listing: Option<Value>,
    latency: u64,
    details: Option<Value>,
    running: Option<Value>,
) -> Value {
    let listed = listing.as_ref().and_then(|body| {
        Some(body["data"].as_array()?.iter().any(|entry| {
            entry["id"].as_str().is_some_and(|id| {
                id == model.upstream_model
                    || id.strip_suffix(":latest") == Some(&model.upstream_model)
            })
        }))
    });
    let trained = details.as_ref().and_then(|body| {
        body["model_info"]
            .as_object()?
            .iter()
            .find(|(name, _)| name.ends_with(".context_length"))?
            .1
            .as_i64()
    });
    let configured = details.as_ref().and_then(|body| {
        body["parameters"].as_str()?.lines().find_map(|line| {
            line.trim()
                .strip_prefix("num_ctx")?
                .trim()
                .parse::<i64>()
                .ok()
        })
    });
    let loaded = running.as_ref().and_then(|body| {
        body["models"].as_array()?.iter().find(|entry| {
            entry["model"] == json!(model.upstream_model)
                || entry["name"] == json!(model.upstream_model)
        })
    });
    json!({"checked_at":Utc::now(),"alias":model.alias,"upstream_model":model.upstream_model,"reachable":listing.is_some(),
        "latency_ms":latency,"listed":listed,"context":{"loaded":loaded.map(|m| m["context_length"].clone()),
        "configured":configured,"trained_maximum":trained},"warm":running.as_ref().map(|_| loaded.is_some()),
        "gateway_output_limit":8192,"gateway_input_estimate_limit":60_000})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reads_only_the_session_cookie() {
        let mut headers = HeaderMap::new();
        assert_eq!(session_cookie(&headers), None);
        headers.insert(
            header::COOKIE,
            HeaderValue::from_static("a=1; st_session_old=x; st_session=abc"),
        );
        assert_eq!(session_cookie(&headers), Some("abc"));
        headers.insert(header::COOKIE, HeaderValue::from_static("st_session="));
        assert_eq!(session_cookie(&headers), None);
        assert_ne!(csrf_token("abc"), csrf_token("abd"));
    }

    #[test]
    fn runtime_context_is_kept_apart_from_the_trained_maximum() {
        let model = Candidate {
            server_id: Uuid::nil(),
            alias: "pilot-coder".into(),
            upstream_model: "qwen2.5-coder:7b".into(),
            base_url: String::new(),
            secret_name: None,
            cost_per_million: 0,
            quality: 0.9,
            context_tokens: None,
        };
        let seen = describe_model(
            &model,
            Some(json!({"data":[{"id":"qwen2.5-coder:7b"}]})),
            3,
            Some(
                json!({"model_info":{"qwen2.context_length":32768},"parameters":"stop \"x\"\nnum_ctx                        8192"}),
            ),
            Some(json!({"models":[{"model":"qwen2.5-coder:7b","context_length":4096}]})),
        );
        assert_eq!(
            seen["context"],
            json!({"loaded":4096,"configured":8192,"trained_maximum":32768})
        );
        assert_eq!(seen["listed"], true);
        let silent = describe_model(&model, None, 3, None, None);
        assert_eq!(
            silent["context"],
            json!({"loaded":null,"configured":null,"trained_maximum":null})
        );
        assert_eq!(silent["warm"], Value::Null);
    }
}
