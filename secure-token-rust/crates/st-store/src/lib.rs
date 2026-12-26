#![forbid(unsafe_code)]

use chrono::{DateTime, Utc};
use rand::{rngs::OsRng, RngCore};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use sqlx::{postgres::PgPoolOptions, types::Json, FromRow, PgPool, Postgres, Transaction};
use st_core::{digest, quality, routing, Error, Principal, Role, Usage};
use uuid::Uuid;

pub mod admin;
pub mod claims;
pub mod invitations;
pub mod memory;
pub mod protected;
pub mod reports;
pub mod sessions;
pub mod snapshot_jobs;
pub mod workspace;

#[derive(Clone)]
pub struct Store(pub PgPool);

#[derive(Clone, Debug, FromRow, Serialize)]
pub struct Candidate {
    pub server_id: Uuid,
    pub alias: String,
    #[serde(skip_serializing)]
    pub upstream_model: String,
    #[serde(skip_serializing)]
    pub base_url: String,
    #[serde(skip_serializing)]
    pub secret_name: Option<String>,
    pub cost_per_million: i64,
    pub quality: f64,
    pub context_tokens: Option<i32>,
}

#[derive(FromRow)]
pub struct Limits {
    pub org_rpm: i32,
    pub key_rpm: i32,
}

#[derive(FromRow)]
pub struct SessionRoute {
    pub server_id: Uuid,
    pub alias: String,
    pub switched_at: DateTime<Utc>,
}

#[derive(Clone, Copy)]
pub struct RequestContext<'a> {
    pub session: Option<&'a str>,
    pub project: Option<Uuid>,
    pub contract: Option<(Uuid, i32)>,
}

pub struct Finalize<'a> {
    pub status: &'a str,
    pub usage: Option<Usage>,
    pub source: &'a str,
    pub candidate: Option<&'a Candidate>,
    pub session: Option<&'a str>,
}

#[derive(FromRow)]
struct ActiveRequest {
    user_id: Uuid,
    reserved: i64,
    status: String,
}

#[derive(FromRow)]
pub struct Wallet {
    pub id: Uuid,
    pub balance: i64,
}

#[derive(FromRow)]
struct AuditRow {
    sequence: i64,
    predecessor: String,
    payload_bytes: String,
    hash: String,
}

#[derive(Debug, Deserialize)]
pub struct ModelRegistration {
    pub alias: String,
    pub name: String,
    pub upstream_model: String,
    pub base_url: String,
    pub secret_name: Option<String>,
    #[serde(default)]
    pub task_tags: Vec<String>,
    #[serde(default)]
    pub cost_per_million: i64,
    pub quality: f64,
    pub priority: i32,
}

pub fn database_error(error: sqlx::Error) -> Error {
    let code = error
        .as_database_error()
        .and_then(sqlx::error::DatabaseError::code);
    tracing::warn!(
        sqlstate = code.as_deref().unwrap_or("connection"),
        "database operation failed"
    );
    match code.as_deref() {
        Some("23505") => Error::Conflict,
        Some("23503" | "23514") => Error::Invalid("relational constraint"),
        _ => Error::Unavailable,
    }
}

pub(crate) fn parse_role(role: &str) -> Result<Role, Error> {
    match role {
        "developer" => Ok(Role::Developer),
        "org_admin" => Ok(Role::OrgAdmin),
        "reviewer" => Ok(Role::Reviewer),
        _ => Err(Error::Unauthorized),
    }
}

pub(crate) fn role_name(role: Role) -> &'static str {
    match role {
        Role::Developer => "developer",
        Role::OrgAdmin => "org_admin",
        Role::Reviewer => "reviewer",
    }
}

pub fn token() -> String {
    let mut random = [0_u8; 32];
    OsRng.fill_bytes(&mut random);
    format!("sk-st-{}", hex::encode(random))
}

impl Store {
    pub async fn recover_incomplete_request(&self) -> Result<bool, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let pending: Option<(Uuid, Uuid)> = sqlx::query_as(
            "SELECT org_id,id FROM requests WHERE status='pending'
             AND created_at < now()-interval '10 minutes' ORDER BY created_at LIMIT 1",
        )
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        let Some((org, id)) = pending else {
            return Ok(false);
        };
        sqlx::query("SELECT id FROM organizations WHERE id=$1 FOR UPDATE")
            .bind(org)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let changed = sqlx::query(
            "UPDATE requests SET status='incomplete',usage_source='unknown',finished_at=now()
            WHERE org_id=$1 AND id=$2 AND status='pending'",
        )
        .bind(org)
        .bind(id)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?
        .rows_affected();
        if changed > 0 {
            audit(
                &mut tx,
                org,
                json!({"event":"request.recovered","id":id,"usage_source":"unknown"}),
            )
            .await?;
        }
        tx.commit().await.map_err(database_error)?;
        Ok(changed > 0)
    }

    pub async fn connect(url: &str) -> anyhow_result::Result<Self> {
        let pool = PgPoolOptions::new()
            .max_connections(12)
            .connect(url)
            .await?;
        sqlx::migrate!("../../migrations").run(&pool).await?;
        Ok(Self(pool))
    }

    pub async fn authenticate(&self, raw: &str) -> Result<(Principal, Limits), Error> {
        if !raw.starts_with("sk-st-") || raw.len() != 70 {
            return Err(Error::Unauthorized);
        }
        let entry: Option<(Uuid, Uuid, Uuid, String, i32, i32)> = sqlx::query_as(
            "SELECT k.org_id, k.user_id, k.id, m.role, o.rpm, k.rpm FROM api_keys k
             JOIN memberships m USING (org_id,user_id) JOIN organizations o ON o.id=k.org_id
             WHERE k.key_hash=$1 AND k.revoked_at IS NULL AND m.disabled_at IS NULL",
        )
        .bind(digest(raw))
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        let (org_id, user_id, key_id, role, org_rpm, key_rpm) = entry.ok_or(Error::Unauthorized)?;
        let role = parse_role(&role)?;
        Ok((
            Principal {
                org_id,
                user_id,
                key_id,
                role,
            },
            Limits { org_rpm, key_rpm },
        ))
    }

    pub async fn issue_key(
        &self,
        principal: Principal,
        user_id: Uuid,
        label: Option<&str>,
    ) -> Result<(Uuid, String), Error> {
        if principal.user_id != user_id && principal.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        let label = label.map(|text| admin::text(text, 80)).transpose()?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        // Locking the membership keeps a key from being issued while access is being removed.
        let active: Option<bool> = sqlx::query_scalar(
            "SELECT disabled_at IS NULL FROM memberships WHERE org_id=$1 AND user_id=$2 FOR UPDATE",
        )
        .bind(principal.org_id)
        .bind(user_id)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if active != Some(true) {
            return Err(Error::NotFound);
        }
        let id = Uuid::new_v4();
        let secret = token();
        sqlx::query(
            "INSERT INTO api_keys (id,org_id,user_id,key_hash,label) VALUES ($1,$2,$3,$4,$5)",
        )
        .bind(id)
        .bind(principal.org_id)
        .bind(user_id)
        .bind(digest(&secret))
        .bind(label)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(
            &mut tx,
            principal.org_id,
            json!({"event":"key.created","key_id":id,"user":user_id,"actor":principal.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok((id, secret))
    }

    pub async fn revoke_key(&self, actor: Principal, key: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let count = sqlx::query(
            "UPDATE api_keys SET revoked_at=now() WHERE org_id=$1 AND id=$2
            AND (user_id=$3 OR $4) AND revoked_at IS NULL",
        )
        .bind(actor.org_id)
        .bind(key)
        .bind(actor.user_id)
        .bind(actor.role == Role::OrgAdmin)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?
        .rows_affected();
        if count == 0 {
            return Err(Error::NotFound);
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"key.revoked","key_id":key,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn candidates(
        &self,
        org: Uuid,
        alias: &str,
        tag: &str,
    ) -> Result<Vec<Candidate>, Error> {
        sqlx::query_as(
            "SELECT m.server_id,m.alias,m.upstream_model,s.base_url,s.secret_name,m.cost_per_million,m.quality,m.context_tokens
             FROM models m JOIN model_servers s ON s.org_id=m.org_id AND s.id=m.server_id
             WHERE m.org_id=$1 AND m.enabled AND s.enabled AND ($2='auto' OR m.alias=$2)
             ORDER BY ($3=ANY(m.task_tags)) DESC,(m.quality >= 0.75) DESC,
                      m.cost_per_million,m.priority,m.alias,m.server_id")
            .bind(org).bind(alias).bind(tag).fetch_all(&self.0).await.map_err(database_error)
    }

    pub async fn session_route(
        &self,
        actor: Principal,
        session: &str,
    ) -> Result<Option<SessionRoute>, Error> {
        sqlx::query_as(
            "SELECT server_id,alias,switched_at FROM route_sessions
            WHERE org_id=$1 AND user_id=$2 AND session_id=$3",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(session)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn reserve(
        &self,
        actor: Principal,
        context: RequestContext<'_>,
        amount: i64,
    ) -> Result<Uuid, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let (org_cap, user_cap): (i64, i64) = sqlx::query_as(
            "SELECT daily_budget,user_daily_budget FROM organizations WHERE id=$1 FOR UPDATE",
        )
        .bind(actor.org_id)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        if let Some(session) = context.session {
            let paused: bool = sqlx::query_scalar("SELECT EXISTS(SELECT 1 FROM paused_threads WHERE org_id=$1 AND user_id=$2 AND session_id=$3)")
                .bind(actor.org_id).bind(actor.user_id).bind(session).fetch_one(&mut *tx).await.map_err(database_error)?;
            if paused {
                return Err(Error::Conflict);
            }
        }
        let wallet = account(&mut tx, actor.org_id, "wallet", Some(actor.user_id)).await?;
        let (org_used, user_used, pending): (i64, i64, i64) = sqlx::query_as(
            "SELECT COALESCE(SUM(amount) FILTER (WHERE day=(now() AT TIME ZONE 'UTC')::date),0)::bigint,
                    COALESCE(SUM(amount) FILTER (WHERE day=(now() AT TIME ZONE 'UTC')::date AND user_id=$2),0)::bigint,
                    COALESCE(SUM(amount) FILTER (WHERE status='pending' AND user_id=$2),0)::bigint
             FROM (SELECT CASE WHEN status='pending' THEN reserved
                               ELSE COALESCE(input_tokens,0)+COALESCE(output_tokens,0) END AS amount,
                   day,user_id,status FROM requests WHERE org_id=$1 AND
                    (day=(now() AT TIME ZONE 'UTC')::date OR status='pending')) active")
            .bind(actor.org_id).bind(actor.user_id).fetch_one(&mut *tx).await.map_err(database_error)?;
        if amount > 0 && amount > wallet.balance.saturating_sub(pending) {
            return Err(Error::InsufficientTokens);
        }
        if amount > 0
            && (org_used.saturating_add(amount) > org_cap
                || user_used.saturating_add(amount) > user_cap)
        {
            return Err(Error::RateLimit);
        }
        if let (Some(project), true) = (context.project, amount > 0) {
            // The organization row lock above serializes this check with every other reservation.
            let blocked: Option<bool> = sqlx::query_scalar(
                "SELECT p.daily_budget IS NOT NULL AND $3 + COALESCE((SELECT sum(CASE WHEN r.status='pending'
                   THEN r.reserved ELSE COALESCE(r.input_tokens,0)+COALESCE(r.output_tokens,0) END)
                   FROM requests r WHERE r.org_id=p.org_id AND r.project_id=p.id
                   AND (r.day=(now() AT TIME ZONE 'UTC')::date OR r.status='pending')),0) > p.daily_budget
                 FROM projects p WHERE p.org_id=$1 AND p.id=$2",
            )
            .bind(actor.org_id)
            .bind(project)
            .bind(amount)
            .fetch_optional(&mut *tx)
            .await
            .map_err(database_error)?;
            if blocked == Some(true) {
                return Err(Error::RateLimit);
            }
        }
        let (contract_id, contract_version) = context.contract.unzip();
        if let Some((id, version)) = context.contract {
            let authorized: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT 1 FROM contracts WHERE org_id=$1 AND id=$2 AND version=$3
                 AND project_id=$4 AND approved_at IS NOT NULL)",
            )
            .bind(actor.org_id)
            .bind(id)
            .bind(version)
            .bind(context.project)
            .fetch_one(&mut *tx)
            .await
            .map_err(database_error)?;
            if !authorized {
                return Err(Error::Forbidden);
            }
        }
        let id = Uuid::new_v4();
        sqlx::query("INSERT INTO requests (org_id,id,user_id,key_id,session_id,reserved,project_id,contract_id,contract_version)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)")
            .bind(actor.org_id).bind(id).bind(actor.user_id).bind(actor.key_id).bind(context.session)
            .bind(amount).bind(context.project).bind(contract_id).bind(contract_version)
            .execute(&mut *tx).await.map_err(database_error)?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    pub async fn record_attempt(
        &self,
        org: Uuid,
        request: Uuid,
        no: i32,
        candidate: &Candidate,
        status: &str,
    ) -> Result<(), Error> {
        sqlx::query("INSERT INTO model_attempts (org_id,request_id,no,server_id,alias,status) VALUES ($1,$2,$3,$4,$5,$6)")
            .bind(org).bind(request).bind(no).bind(candidate.server_id).bind(&candidate.alias).bind(status)
            .execute(&self.0).await.map_err(database_error)?;
        Ok(())
    }

    pub async fn finalize(
        &self,
        org: Uuid,
        request: Uuid,
        result: Finalize<'_>,
    ) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query("SELECT id FROM organizations WHERE id=$1 FOR UPDATE")
            .bind(org)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let row: ActiveRequest = sqlx::query_as(
            "SELECT user_id,reserved,status FROM requests WHERE org_id=$1 AND id=$2 FOR UPDATE",
        )
        .bind(org)
        .bind(request)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        if row.status != "pending" {
            return Ok(());
        }
        let measured = result
            .usage
            .map(Usage::total)
            .transpose()?
            .unwrap_or_default();
        let debit = measured.min(row.reserved);
        if debit > 0 {
            let wallet = account(&mut tx, org, "wallet", Some(row.user_id)).await?;
            let usage_account = account(&mut tx, org, "usage", None).await?;
            transfer(
                &mut tx,
                org,
                &format!("usage:{request}"),
                wallet.id,
                usage_account.id,
                debit,
            )
            .await?;
        }
        let server = result.candidate.map(|c| c.server_id);
        let alias = result.candidate.map(|c| c.alias.as_str());
        sqlx::query(
            "UPDATE requests SET status=$3,server_id=$4,model_alias=$5,input_tokens=$6,
            output_tokens=$7,usage_source=$8,finished_at=now() WHERE org_id=$1 AND id=$2",
        )
        .bind(org)
        .bind(request)
        .bind(result.status)
        .bind(server)
        .bind(alias)
        .bind(result.usage.map(|u| u.input))
        .bind(result.usage.map(|u| u.output))
        .bind(result.source)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if let (Some(session), Some(server), Some(alias)) = (result.session, server, alias) {
            sqlx::query("INSERT INTO route_sessions (org_id,user_id,session_id,server_id,alias)
                VALUES ($1,$2,$3,$4,$5) ON CONFLICT (org_id,user_id,session_id) DO UPDATE
                SET server_id=excluded.server_id,alias=excluded.alias,switched_at=now()
                WHERE (route_sessions.server_id,route_sessions.alias)<>(excluded.server_id,excluded.alias)")
                .bind(org).bind(row.user_id).bind(session).bind(server).bind(alias)
                .execute(&mut *tx).await.map_err(database_error)?;
        }
        audit(&mut tx, org, json!({"event":"request.finalized","request":request,"status":result.status,
            "measured_tokens":result.usage.map(|_| measured),"debited":debit,"usage_source":result.source,"model":alias})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn verify_chain(&self, org: Uuid) -> Result<bool, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let (sequence, hash): (i64, String) =
            sqlx::query_as("SELECT sequence,hash FROM audit_heads WHERE org_id=$1")
                .bind(org)
                .fetch_optional(&mut *tx)
                .await
                .map_err(database_error)?
                .unwrap_or_else(|| (0, "0".repeat(64)));
        let rows: Vec<AuditRow> = sqlx::query_as(
            "SELECT sequence,predecessor,payload_bytes,hash
            FROM audit_events WHERE org_id=$1 ORDER BY sequence",
        )
        .bind(org)
        .fetch_all(&mut *tx)
        .await
        .map_err(database_error)?;
        tx.commit().await.map_err(database_error)?;
        Ok(verify_rows(&rows, sequence, &hash))
    }
}

fn audit_hash(sequence: i64, predecessor: &str, payload: &str) -> String {
    digest(format!("{sequence}:{predecessor}:{payload}"))
}

fn verify_rows(rows: &[AuditRow], head_sequence: i64, head_hash: &str) -> bool {
    let mut previous = "0".repeat(64);
    for (index, row) in rows.iter().enumerate() {
        if row.sequence != index as i64 + 1
            || row.predecessor != previous
            || audit_hash(row.sequence, &previous, &row.payload_bytes) != row.hash
        {
            return false;
        }
        previous.clone_from(&row.hash);
    }
    rows.len() as i64 == head_sequence && previous == head_hash
}

async fn audit(
    tx: &mut Transaction<'_, Postgres>,
    org: Uuid,
    mut event: Value,
) -> Result<(), Error> {
    event["at"] = json!(Utc::now());
    let payload = event.to_string();
    let (sequence, predecessor): (i64, String) =
        sqlx::query_as("SELECT sequence,hash FROM audit_heads WHERE org_id=$1 FOR UPDATE")
            .bind(org)
            .fetch_one(&mut **tx)
            .await
            .map_err(database_error)?;
    let next = sequence.checked_add(1).ok_or(Error::Unavailable)?;
    let hash = audit_hash(next, &predecessor, &payload);
    sqlx::query(
        "INSERT INTO audit_events (org_id,sequence,predecessor,payload,payload_bytes,hash)
        VALUES ($1,$2,$3,$4,$5,$6)",
    )
    .bind(org)
    .bind(next)
    .bind(predecessor)
    .bind(Json(event))
    .bind(payload)
    .bind(&hash)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    sqlx::query("UPDATE audit_heads SET sequence=$2,hash=$3 WHERE org_id=$1")
        .bind(org)
        .bind(next)
        .bind(hash)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    Ok(())
}

async fn account(
    tx: &mut Transaction<'_, Postgres>,
    org: Uuid,
    kind: &str,
    owner: Option<Uuid>,
) -> Result<Wallet, Error> {
    sqlx::query_as("SELECT id,balance FROM accounts WHERE org_id=$1 AND kind=$2 AND owner_id IS NOT DISTINCT FROM $3")
        .bind(org).bind(kind).bind(owner).fetch_optional(&mut **tx).await.map_err(database_error)?.ok_or(Error::NotFound)
}

async fn transfer(
    tx: &mut Transaction<'_, Postgres>,
    org: Uuid,
    key: &str,
    from: Uuid,
    to: Uuid,
    amount: i64,
) -> Result<(), Error> {
    sqlx::query("SELECT post_transfer($1,$2,$3,$4,$5)")
        .bind(org)
        .bind(key)
        .bind(from)
        .bind(to)
        .bind(amount)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    Ok(())
}

mod anyhow_result {
    pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_edited_or_missing_audit_rows() {
        let genesis = "0".repeat(64);
        let hash = audit_hash(1, &genesis, "{}");
        let mut rows = vec![AuditRow {
            sequence: 1,
            predecessor: genesis,
            payload_bytes: "{}".into(),
            hash: hash.clone(),
        }];
        assert!(verify_rows(&rows, 1, &hash));
        rows[0].payload_bytes.push(' ');
        assert!(!verify_rows(&rows, 1, &hash));
        assert!(!verify_rows(&[], 1, &hash));
    }
}
