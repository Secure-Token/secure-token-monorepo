//! The durable queue behind indexing and erasure. A job is written with the change it follows,
//! claimed under a lease, and safe to run twice.
use super::*;

const ATTEMPTS: i32 = 8;

#[derive(Debug, FromRow)]
pub struct Job {
    pub id: Uuid,
    pub org_id: Uuid,
    pub project_id: Uuid,
    pub action: String,
    pub subject: String,
    pub attempts: i32,
}

/// One piece of text that needs a vector.
#[derive(Debug, FromRow)]
pub struct Point {
    pub id: Uuid,
    pub text: String,
    /// An equal piece of the same project that already has a vector from the same model.
    pub twin: Option<Uuid>,
}

#[derive(Debug, FromRow)]
pub struct DocumentPoints {
    pub audience: String,
    pub local_only: bool,
}

pub(crate) async fn enqueue(
    tx: &mut Tx<'_>,
    org: Uuid,
    project: Uuid,
    action: &str,
    subject: &str,
) -> Result<(), Error> {
    // Asking again takes the job from whoever holds it, so newer content is always processed.
    sqlx::query(
        "INSERT INTO memory_jobs (org_id,project_id,action,subject) VALUES ($1,$2,$3,$4)
         ON CONFLICT (org_id,project_id,action,subject) DO UPDATE SET state='queued',attempts=0,lease=NULL,
           problem=NULL,run_after=now(),updated_at=now()",
    )
    .bind(org)
    .bind(project)
    .bind(action)
    .bind(subject)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    Ok(())
}

impl Store {
    /// Take the next due job for two minutes. A crashed worker's lease simply runs out.
    pub async fn claim_memory_job(&self, lease: Uuid) -> Result<Option<Job>, Error> {
        sqlx::query("UPDATE memory_jobs SET state='failed',problem=COALESCE(problem,'stopped before it finished'),updated_at=now()
              WHERE state='indexing' AND run_after<=now() AND attempts>=$1")
            .bind(ATTEMPTS)
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        sqlx::query_as(
            "WITH next AS (SELECT id FROM memory_jobs WHERE state IN ('queued','indexing') AND run_after<=now()
               ORDER BY action LIKE 'forget%' DESC,run_after LIMIT 1 FOR UPDATE SKIP LOCKED)
             UPDATE memory_jobs j SET state='indexing',lease=$1,attempts=attempts+1,run_after=now()+interval '2 minutes',updated_at=now()
             FROM next WHERE j.id=next.id RETURNING j.id,j.org_id,j.project_id,j.action,j.subject,j.attempts",
        )
        .bind(lease)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)
    }

    /// Long jobs keep their lease while they make progress.
    pub async fn extend_memory_job(&self, job: &Job, lease: Uuid) -> Result<bool, Error> {
        let held = sqlx::query(
            "UPDATE memory_jobs SET run_after=now()+interval '2 minutes' WHERE id=$1 AND lease=$2",
        )
        .bind(job.id)
        .bind(lease)
        .execute(&self.0)
        .await
        .map_err(database_error)?;
        Ok(held.rows_affected() == 1)
    }

    pub async fn finish_memory_job(
        &self,
        job: &Job,
        lease: Uuid,
        outcome: Result<Option<&str>, &str>,
    ) -> Result<(), Error> {
        let (state, note) = match outcome {
            Ok(note) => ("ready", note),
            Err(problem) if job.attempts >= ATTEMPTS => ("failed", Some(problem)),
            Err(problem) => ("queued", Some(problem)),
        };
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let held = sqlx::query(
            "UPDATE memory_jobs SET state=$3,problem=$4,lease=NULL,updated_at=now(),
             run_after=now()+LEAST(interval '10 minutes',interval '2 seconds'*power(2,attempts)) WHERE id=$1 AND lease=$2",
        )
        .bind(job.id)
        .bind(lease)
        .bind(state)
        .bind(note)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if held.rows_affected() == 1 && job.action == "file" && state == "ready" {
            if let Some((commit, path)) = job.subject.split_once(' ') {
                sqlx::query("UPDATE projection_files SET state='ready' WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3 AND path=$4")
                    .bind(job.org_id)
                    .bind(job.project_id)
                    .bind(commit)
                    .bind(path)
                    .execute(&mut *tx)
                    .await
                    .map_err(database_error)?;
            }
        }
        if held.rows_affected() == 1 && state == "ready" {
            touch(&mut tx, job.org_id, job.project_id).await?;
        }
        tx.commit().await.map_err(database_error)
    }

    /// Null when the document may no longer be indexed.
    pub async fn document_points(
        &self,
        org: Uuid,
        id: Uuid,
    ) -> Result<Option<DocumentPoints>, Error> {
        sqlx::query_as(
            "SELECT scope||':'||COALESCE(group_id,team_id,owner_id)::text AS audience,data_class='local_only' AS local_only
             FROM memory_documents WHERE org_id=$1 AND id=$2 AND state='active' AND current_version IS NOT NULL",
        )
        .bind(org)
        .bind(id)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn missing_points(
        &self,
        org: Uuid,
        id: Uuid,
        model: &str,
        dimensions: i32,
    ) -> Result<Vec<Point>, Error> {
        sqlx::query_as(
            "SELECT DISTINCT ON (p.id) p.id,c.text,NULL::uuid AS twin FROM memory_documents d
             JOIN memory_chunks c ON (c.org_id,c.document_id,c.version)=(d.org_id,d.id,d.current_version)
             JOIN memory_points p ON (p.org_id,p.id)=(c.org_id,c.point_id)
             WHERE d.org_id=$1 AND d.id=$2 AND d.state='active' AND (p.embedded_at IS NULL OR p.embedding_model<>$3 OR p.dimensions<>$4)
             ORDER BY p.id",
        )
        .bind(org)
        .bind(id)
        .bind(model)
        .bind(dimensions)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn mark_point(
        &self,
        org: Uuid,
        id: Uuid,
        model: &str,
        dimensions: i32,
    ) -> Result<(), Error> {
        sqlx::query("UPDATE memory_points SET embedded_at=now(),embedding_model=$3,dimensions=$4 WHERE org_id=$1 AND id=$2")
            .bind(org)
            .bind(id)
            .bind(model)
            .bind(dimensions)
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }

    /// Points that only earlier versions use. Their vectors are dropped and can be rebuilt.
    pub async fn superseded_points(&self, org: Uuid, id: Uuid) -> Result<Vec<Uuid>, Error> {
        sqlx::query_scalar(
            "SELECT p.id FROM memory_points p JOIN memory_documents d ON (d.org_id,d.id)=(p.org_id,p.document_id)
             WHERE p.org_id=$1 AND p.document_id=$2 AND p.embedded_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM memory_chunks c
               WHERE (c.org_id,c.point_id)=(p.org_id,p.id) AND c.version=d.current_version)",
        )
        .bind(org)
        .bind(id)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn clear_points(&self, org: Uuid, ids: &[Uuid]) -> Result<(), Error> {
        sqlx::query("UPDATE memory_points SET embedded_at=NULL WHERE org_id=$1 AND id=ANY($2)")
            .bind(org)
            .bind(ids)
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }

    /// The vector store lost this collection, or never had it: nothing in it counts as embedded.
    pub async fn forget_vectors(&self, kind: Option<&str>) -> Result<(), Error> {
        let clear = match kind {
            Some(_) => "UPDATE memory_records SET embedded_at=NULL WHERE kind=$1 AND embedded_at IS NOT NULL",
            None => "UPDATE memory_points SET embedded_at=NULL WHERE $1::text IS NULL AND embedded_at IS NOT NULL",
        };
        sqlx::query(clear)
            .bind(kind)
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }

    /// Run at start: queue whatever the configured embedding model has not indexed yet.
    /// Local-only text is left to word search unless the embedding model is local too.
    pub async fn queue_outdated(
        &self,
        model: &str,
        dimensions: i32,
        local: bool,
    ) -> Result<u64, Error> {
        let queued = sqlx::query(
            "INSERT INTO memory_jobs (org_id,project_id,action,subject)
             SELECT DISTINCT d.org_id,d.project_id,'index',d.id::text FROM memory_documents d
             JOIN memory_chunks c ON (c.org_id,c.document_id,c.version)=(d.org_id,d.id,d.current_version)
             JOIN memory_points p ON (p.org_id,p.id)=(c.org_id,c.point_id) WHERE d.state='active' AND (d.data_class='internal' OR $3)
             AND (p.embedded_at IS NULL OR p.embedding_model<>$1 OR p.dimensions<>$2)
             UNION
             SELECT f.org_id,f.project_id,'file',f.commit_sha||' '||f.path FROM projection_files f
             JOIN project_projections j USING (org_id,project_id,commit_sha) WHERE j.state='active' AND EXISTS (
               SELECT 1 FROM memory_records r WHERE r.org_id=f.org_id AND r.project_id=f.project_id AND r.id=ANY(f.record_ids)
               AND (r.embedded_at IS NULL OR r.embedding_model<>$1))
             ON CONFLICT (org_id,project_id,action,subject) DO UPDATE SET state='queued',attempts=0,lease=NULL,problem=NULL,run_after=now()
             WHERE memory_jobs.state='ready'",
        )
        .bind(model)
        .bind(dimensions)
        .bind(local)
        .execute(&self.0)
        .await
        .map_err(database_error)?;
        Ok(queued.rows_affected())
    }

    pub async fn repair_memory_jobs(&self, actor: Principal, project: Uuid) -> Result<u64, Error> {
        admin::admin_only(actor)?;
        self.project(actor, project).await?;
        let changed = sqlx::query(
            "UPDATE memory_jobs SET state='queued',attempts=0,problem=NULL,run_after=now(),updated_at=now()
             WHERE org_id=$1 AND project_id=$2 AND state='failed'",
        )
        .bind(actor.org_id)
        .bind(project)
        .execute(&self.0)
        .await
        .map_err(database_error)?;
        Ok(changed.rows_affected())
    }

    /// Erase what has passed its deadline, and old run records that no task refers to.
    pub async fn expire_memory(&self) -> Result<u64, Error> {
        let due: Vec<(Uuid, Uuid, Uuid)> = sqlx::query_as(
            "SELECT org_id,project_id,id FROM memory_documents WHERE retain_until<=now() AND state<>'deleted' LIMIT 100",
        )
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        for (org, project, id) in &due {
            let mut tx = self.0.begin().await.map_err(database_error)?;
            documents::erase(&mut tx, *org, *project, *id).await?;
            tx.commit().await.map_err(database_error)?;
        }
        for sql in [
            "DELETE FROM context_manifests WHERE task_id IS NULL AND created_at<now()-interval '90 days'",
            "DELETE FROM memory_jobs WHERE state='ready' AND action<>'index' AND updated_at<now()-interval '7 days'",
            "DELETE FROM repository_events WHERE received_at<now()-interval '90 days'",
        ] {
            sqlx::query(sql)
                .execute(&self.0)
                .await
                .map_err(database_error)?;
        }
        Ok(due.len() as u64)
    }
}
