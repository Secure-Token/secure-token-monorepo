use super::*;
use st_core::{SandboxSpec, SnapshotPair};

#[derive(Debug, Deserialize)]
pub struct SnapshotRequest {
    pub before: String,
    pub after: String,
    pub profile: String,
}

#[derive(FromRow)]
pub struct LeasedJob {
    pub specification: Json<SandboxSpec>,
    pub attempts: i32,
}

impl Store {
    pub async fn enqueue_snapshots(
        &self,
        actor: Principal,
        request: Uuid,
        parameters: SnapshotRequest,
    ) -> Result<(), Error> {
        self.enqueue(actor, request, parameters, None).await
    }

    pub async fn enqueue_task_snapshots(
        &self,
        actor: Principal,
        request: Uuid,
        parameters: SnapshotRequest,
        task: Uuid,
        version: i32,
    ) -> Result<(), Error> {
        self.enqueue(actor, request, parameters, Some((task, version)))
            .await
    }

    async fn enqueue(
        &self,
        actor: Principal,
        request: Uuid,
        parameters: SnapshotRequest,
        task: Option<(Uuid, i32)>,
    ) -> Result<(), Error> {
        if !workspace::valid_commit(&parameters.before)
            || !workspace::valid_commit(&parameters.after)
            || parameters.profile.is_empty()
            || parameters.profile.len() > 64
            || !parameters
                .profile
                .bytes()
                .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
        {
            return Err(Error::Invalid(
                "commit SHAs and an approved sandbox profile are required",
            ));
        }
        let project: Uuid = sqlx::query_scalar("SELECT r.project_id FROM requests r
            WHERE r.org_id=$1 AND r.id=$2 AND r.user_id=$3 AND r.contract_id IS NOT NULL AND r.project_id IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM claims c WHERE c.org_id=r.org_id AND c.request_id=r.id)
            AND NOT EXISTS(SELECT 1 FROM execution_evidence e WHERE e.org_id=r.org_id AND e.request_id=r.id)")
            .bind(actor.org_id).bind(request).bind(actor.user_id)
            .fetch_optional(&self.0).await.map_err(database_error)?.ok_or(Error::NotFound)?;
        self.project(actor, project).await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        if let Some((id, version)) = task {
            let state: Option<String> = sqlx::query_scalar(
                "SELECT t.state FROM agent_tasks t JOIN projects p
                ON (p.org_id,p.id,p.current_commit)=(t.org_id,t.project_id,t.commit_sha)
                WHERE t.org_id=$1 AND t.id=$2 AND t.version=$3 AND t.owner_id=$4 AND t.project_id=$5
                AND t.commit_sha=$6 AND t.history->-1->>'request_id'=$7 FOR UPDATE OF t",
            )
            .bind(actor.org_id)
            .bind(id)
            .bind(version)
            .bind(actor.user_id)
            .bind(project)
            .bind(&parameters.before)
            .bind(request.to_string())
            .fetch_optional(&mut *tx)
            .await
            .map_err(database_error)?;
            if state.as_deref() != Some("verify") {
                return Err(Error::Conflict);
            }
            sqlx::query("UPDATE agent_tasks SET capture_after=$3 WHERE org_id=$1 AND id=$2")
                .bind(actor.org_id)
                .bind(id)
                .bind(&parameters.after)
                .execute(&mut *tx)
                .await
                .map_err(database_error)?;
        }
        let job = SandboxSpec {
            org_id: actor.org_id,
            project_id: project,
            request_id: request,
            before: parameters.before,
            after: parameters.after,
            profile: parameters.profile,
        };
        let inserted=sqlx::query(
            "INSERT INTO snapshot_jobs (org_id,request_id,specification) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
        )
        .bind(actor.org_id)
        .bind(request)
        .bind(Json(job))
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if inserted.rows_affected() != 1 {
            return Err(Error::Conflict);
        }
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn lease_snapshot_job(&self) -> Result<Option<LeasedJob>, Error> {
        sqlx::query("UPDATE snapshot_jobs SET state='failed' WHERE state='pending' AND attempts>=3 AND leased_until<=now()")
            .execute(&self.0).await.map_err(database_error)?;
        sqlx::query_as(
            "WITH next AS (SELECT org_id,request_id FROM snapshot_jobs
                WHERE state='pending' AND attempts<3 AND (leased_until IS NULL OR leased_until<=now())
                ORDER BY enqueued_at LIMIT 1 FOR UPDATE SKIP LOCKED)
             UPDATE snapshot_jobs j SET attempts=j.attempts+1,leased_until=now()+interval '240 seconds'
                FROM next WHERE (j.org_id,j.request_id)=(next.org_id,next.request_id)
             RETURNING j.specification,j.attempts",
        ).fetch_optional(&self.0).await.map_err(database_error)
    }

    pub async fn complete_snapshot_job(
        &self,
        job: &LeasedJob,
        result: Option<SnapshotPair>,
    ) -> Result<(), Error> {
        let spec = &job.specification.0;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let locked: Option<i32> = sqlx::query_scalar(
            "SELECT attempts FROM snapshot_jobs
            WHERE org_id=$1 AND request_id=$2 AND attempts=$3 AND state='pending' FOR UPDATE",
        )
        .bind(spec.org_id)
        .bind(spec.request_id)
        .bind(job.attempts)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if locked.is_none() {
            return Err(Error::Conflict);
        }
        let state = if let Some(pair) = result {
            for (kind, snapshot) in [("pre", pair.pre), ("post", pair.post)] {
                let mut value = json!(snapshot);
                st_core::redact(&mut value);
                sqlx::query(
                    "INSERT INTO execution_evidence (org_id,request_id,kind,payload,content_hash)
                    VALUES ($1,$2,$3,$4,$5) ON CONFLICT (org_id,request_id,kind) DO NOTHING",
                )
                .bind(spec.org_id)
                .bind(spec.request_id)
                .bind(kind)
                .bind(Json(&value))
                .bind(st_core::canonical_hash(&value))
                .execute(&mut *tx)
                .await
                .map_err(database_error)?;
            }
            "complete"
        } else if job.attempts >= 3 {
            "failed"
        } else {
            "pending"
        };
        sqlx::query(
            "UPDATE snapshot_jobs SET state=$3,leased_until=now()+interval '5 seconds'
                WHERE org_id=$1 AND request_id=$2",
        )
        .bind(spec.org_id)
        .bind(spec.request_id)
        .bind(state)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(&mut tx,spec.org_id,json!({"event":"snapshot.job","request":spec.request_id,"state":state,"attempt":job.attempts})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }
}
