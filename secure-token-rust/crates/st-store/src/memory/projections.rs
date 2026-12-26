//! Project memory follows the integrated branch. The next commit is prepared beside the current one
//! and replaces it in a single step once every file is ready.
use super::*;

const KEPT: i64 = 10;

#[derive(Debug, Deserialize)]
pub struct ProjectionStart {
    pub commit: String,
    /// The commit the project is on now. A different one means another sync finished first.
    pub base: String,
    pub repository: String,
    pub branch: String,
    pub files_total: i32,
}

#[derive(Debug, Deserialize)]
pub struct ProjectionFile {
    pub path: String,
    pub blob: String,
    pub text: Option<String>,
    pub language: Option<String>,
    /// Why this file has no text, such as `binary` or `too large`.
    pub skip: Option<String>,
}

#[derive(Debug)]
pub struct RepositoryEvent {
    pub delivery: String,
    pub repository: String,
    pub branch: String,
    pub after: String,
}

/// One extracted piece, ready to store.
pub struct Extract {
    pub kind: &'static str,
    pub content: Value,
    /// An administrator retired this piece at an earlier commit, and it has not changed.
    pub retired: bool,
}

/// `https://GitHub.com/Acme/App.git/` and `https://github.com/acme/app` are the same place.
fn same_repository(a: &str, b: &str) -> bool {
    let plain = |v: &str| {
        v.trim()
            .trim_end_matches('/')
            .trim_end_matches(".git")
            .to_ascii_lowercase()
    };
    plain(a) == plain(b)
}

impl Store {
    pub async fn start_projection(
        &self,
        actor: Principal,
        project: Uuid,
        start: ProjectionStart,
    ) -> Result<Value, Error> {
        admin::admin_only(actor)?;
        if !workspace::valid_commit(&start.commit) || !(1..=50_000).contains(&start.files_total) {
            return Err(Error::Invalid(
                "send a 40-character commit SHA and 1-50000 files",
            ));
        }
        let reach = self.memory_reach(actor, project).await?;
        let known = reach
            .repository_url
            .as_deref()
            .ok_or(Error::Blocked("set the project's repository address first"))?;
        if !same_repository(known, &start.repository) {
            return Err(Error::Blocked(
                "this checkout comes from a different repository",
            ));
        }
        if reach.branch.as_deref().unwrap_or("main") != start.branch {
            return Err(Error::Blocked(
                "project memory follows only the project's default branch",
            ));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let current: String = sqlx::query_scalar(
            "SELECT current_commit FROM projects WHERE org_id=$1 AND id=$2 FOR UPDATE",
        )
        .bind(actor.org_id)
        .bind(project)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        let state: Option<String> = sqlx::query_scalar(
            "SELECT state FROM project_projections WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(&start.commit)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if state.as_deref() == Some("active") {
            return Ok(json!({"commit":start.commit,"state":"active"}));
        }
        if current != start.base {
            return Err(Error::Conflict);
        }
        // Only one candidate at a time. An unfinished older one can never be promoted later.
        sqlx::query(
            "UPDATE project_projections SET state='abandoned' WHERE org_id=$1 AND project_id=$2 AND state='staging' AND commit_sha<>$3",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(&start.commit)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        sqlx::query(
            "INSERT INTO project_projections (org_id,project_id,commit_sha,base_sha,repository,branch,files_total,created_by)
             VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (org_id,project_id,commit_sha) DO UPDATE
             SET state='staging',base_sha=excluded.base_sha,files_total=excluded.files_total,created_by=excluded.created_by",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(&start.commit)
        .bind(&start.base)
        .bind(&start.repository)
        .bind(&start.branch)
        .bind(start.files_total)
        .bind(actor.user_id)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        tx.commit().await.map_err(database_error)?;
        Ok(json!({"commit":start.commit,"state":"staging"}))
    }

    /// Record files of the staged commit. Returns true when the text is still needed: nothing earlier has this blob.
    pub async fn stage_file(
        &self,
        actor: Principal,
        project: Uuid,
        commit: &str,
        file: &ProjectionFile,
        extracts: Option<Vec<Extract>>,
    ) -> Result<bool, Error> {
        admin::admin_only(actor)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let open: Option<bool> = sqlx::query_scalar(
            "SELECT true FROM project_projections j JOIN project_members m ON (m.org_id,m.project_id)=(j.org_id,j.project_id)
             WHERE j.org_id=$1 AND j.project_id=$2 AND j.commit_sha=$3 AND j.state='staging' AND m.user_id=$4 FOR SHARE OF j",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(commit)
        .bind(actor.user_id)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        open.ok_or(Error::Conflict)?;
        let done: Option<(String, String)> = sqlx::query_as(
            "SELECT state,blob_sha FROM projection_files WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3 AND path=$4",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(commit)
        .bind(&file.path)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if let Some((state, blob)) = done {
            if blob != file.blob {
                return Err(Error::Conflict);
            }
            if state != "needed" {
                return Ok(false);
            }
        }
        let records = match (&file.skip, extracts) {
            (Some(_), _) => Some(Vec::new()),
            (None, Some(extracts)) => Some(extracts),
            // Same blob at any earlier commit, under this or another name: reuse its pieces.
            (None, None) => {
                let earlier: Option<Vec<Uuid>> = sqlx::query_scalar(
                    "SELECT record_ids FROM projection_files WHERE org_id=$1 AND project_id=$2 AND blob_sha=$3 AND state='ready'
                     AND commit_sha<>$4 ORDER BY path=$5 DESC LIMIT 1",
                )
                .bind(actor.org_id)
                .bind(project)
                .bind(&file.blob)
                .bind(commit)
                .bind(&file.path)
                .fetch_optional(&mut *tx)
                .await
                .map_err(database_error)?;
                match earlier {
                    None => None,
                    Some(ids) => {
                        let rows: Vec<(String, Json<Value>, bool)> = sqlx::query_as(
                            "SELECT kind,content,tombstoned_at IS NOT NULL FROM memory_records WHERE org_id=$1 AND project_id=$2 AND id=ANY($3) ORDER BY id",
                        )
                        .bind(actor.org_id)
                        .bind(project)
                        .bind(&ids)
                        .fetch_all(&mut *tx)
                        .await
                        .map_err(database_error)?;
                        (rows.len() == ids.len()).then(|| {
                            rows.into_iter()
                                .map(|(kind, mut content, retired)| {
                                    content.0["path"] = json!(file.path);
                                    Extract {
                                        kind: if kind == "code" { "code" } else { "context" },
                                        content: content.0,
                                        retired,
                                    }
                                })
                                .collect()
                        })
                    }
                }
            }
        };
        let state = match (&records, &file.skip) {
            (_, Some(_)) => "skipped",
            (None, None) => "needed",
            (Some(rows), None) if rows.is_empty() => "ready",
            _ => "queued",
        };
        let mut ids = Vec::new();
        for record in records.unwrap_or_default() {
            let id: Uuid = sqlx::query_scalar(
                "INSERT INTO memory_records (org_id,project_id,id,commit_sha,kind,content,content_hash,created_by,tombstoned_at)
                 VALUES ($1,$2,$3,$4,$5,$6,$7,$8,CASE WHEN $9 THEN now() END) ON CONFLICT (org_id,project_id,commit_sha,kind,content_hash)
                 DO UPDATE SET content=excluded.content RETURNING id",
            )
            .bind(actor.org_id)
            .bind(project)
            .bind(Uuid::new_v4())
            .bind(commit)
            .bind(record.kind)
            .bind(Json(&record.content))
            .bind(st_core::canonical_hash(&record.content))
            .bind(actor.user_id)
            .bind(record.retired)
            .fetch_one(&mut *tx)
            .await
            .map_err(database_error)?;
            ids.push(id);
        }
        sqlx::query(
            "INSERT INTO projection_files (org_id,project_id,commit_sha,path,blob_sha,state,reason,record_ids)
             VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (org_id,project_id,commit_sha,path)
             DO UPDATE SET state=excluded.state,reason=excluded.reason,record_ids=excluded.record_ids",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(commit)
        .bind(&file.path)
        .bind(&file.blob)
        .bind(state)
        .bind(&file.skip)
        .bind(&ids)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if state == "queued" {
            jobs::enqueue(
                &mut tx,
                actor.org_id,
                project,
                "file",
                &format!("{commit} {}", file.path),
            )
            .await?;
        }
        tx.commit().await.map_err(database_error)?;
        Ok(state == "needed")
    }

    /// The staged pieces of one file, with an existing vector to copy where the text did not change.
    pub async fn file_points(
        &self,
        org: Uuid,
        project: Uuid,
        commit: &str,
        path: &str,
        model: &str,
    ) -> Result<Option<(String, Uuid, Vec<Point>)>, Error> {
        let file: Option<(Vec<Uuid>, String, Uuid)> = sqlx::query_as(
            "SELECT f.record_ids,f.blob_sha,p.team_id FROM projection_files f JOIN project_projections j USING (org_id,project_id,commit_sha)
             JOIN projects p ON (p.org_id,p.id)=(f.org_id,f.project_id)
             WHERE f.org_id=$1 AND f.project_id=$2 AND f.commit_sha=$3 AND f.path=$4 AND j.state IN ('staging','active')",
        )
        .bind(org)
        .bind(project)
        .bind(commit)
        .bind(path)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        let Some((ids, blob, team)) = file else {
            return Ok(None);
        };
        let points = sqlx::query_as(
            "SELECT r.id,r.content->>'text' AS text,(SELECT o.id FROM projection_files f JOIN memory_records o
                 ON o.org_id=f.org_id AND o.project_id=f.project_id AND o.id=ANY(f.record_ids)
                 WHERE f.org_id=r.org_id AND f.project_id=r.project_id AND f.blob_sha=$4 AND f.commit_sha<>r.commit_sha
                 AND o.embedded_at IS NOT NULL AND o.embedding_model=$5 AND o.kind=r.kind AND o.content->>'text'=r.content->>'text' LIMIT 1) AS twin
             FROM memory_records r WHERE r.org_id=$1 AND r.project_id=$2 AND r.id=ANY($3)
             AND (r.embedded_at IS NULL OR r.embedding_model<>$5) ORDER BY r.id",
        )
        .bind(org)
        .bind(project)
        .bind(&ids)
        .bind(&blob)
        .bind(model)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        let kind: Option<String> = sqlx::query_scalar(
            "SELECT kind FROM memory_records WHERE org_id=$1 AND project_id=$2 AND id=ANY($3) LIMIT 1",
        )
        .bind(org)
        .bind(project)
        .bind(&ids)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        Ok(kind.map(|kind| (kind, team, points)))
    }

    /// Move the project to the staged commit, only if every file is ready and nobody moved it meanwhile.
    pub async fn promote_projection(
        &self,
        actor: Principal,
        project: Uuid,
        commit: &str,
    ) -> Result<Value, Error> {
        admin::admin_only(actor)?;
        self.project(actor, project).await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        admin::lock_admin(&mut tx, actor).await?;
        let current: String = sqlx::query_scalar(
            "SELECT current_commit FROM projects WHERE org_id=$1 AND id=$2 FOR UPDATE",
        )
        .bind(actor.org_id)
        .bind(project)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        let (state, base, branch, total): (String, String, String, i32) = sqlx::query_as(
            "SELECT state,base_sha,branch,files_total FROM project_projections WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3 FOR UPDATE",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(commit)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        if state == "active" && current == commit {
            return Ok(json!({"commit":commit,"state":"active","replayed":true}));
        }
        if state != "staging" || base != current {
            return Err(Error::Conflict);
        }
        let (listed, unfinished): (i64, i64) = sqlx::query_as(
            "SELECT count(*),count(*) FILTER (WHERE state NOT IN ('ready','skipped')) FROM projection_files
             WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(commit)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        if listed != i64::from(total) || unfinished > 0 {
            return Err(Error::Blocked(
                "some files are not indexed yet; the previous commit stays current",
            ));
        }
        for sql in [
            "UPDATE project_projections SET state='superseded' WHERE org_id=$1 AND project_id=$2 AND state='active' AND commit_sha<>$3",
            "UPDATE project_projections SET state='active',promoted_at=now() WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3",
            "UPDATE projects SET current_commit=$3 WHERE org_id=$1 AND id=$2",
            "UPDATE repository_events SET reconciled_at=now() WHERE org_id=$1 AND project_id=$2 AND reconciled_at IS NULL
             AND received_at<=COALESCE((SELECT received_at FROM repository_events WHERE org_id=$1 AND project_id=$2 AND after_sha=$3
               ORDER BY received_at DESC LIMIT 1),'-infinity')",
        ] {
            sqlx::query(sql)
                .bind(actor.org_id)
                .bind(project)
                .bind(commit)
                .execute(&mut *tx)
                .await
                .map_err(database_error)?;
        }
        if current != commit {
            jobs::enqueue(&mut tx, actor.org_id, project, "forget_commit", &current).await?;
            audit(&mut tx, actor.org_id, json!({"event":"project.commit_advanced","project":project,"from":current,"to":commit,"synced":true,
                "branch":branch,"files":total,"actor":actor.user_id})).await?;
        }
        // Old file lists go after a while. Old records stay, so history can still be read.
        sqlx::query(
            "DELETE FROM project_projections WHERE org_id=$1 AND project_id=$2 AND state IN ('superseded','abandoned') AND commit_sha NOT IN
             (SELECT commit_sha FROM project_projections WHERE org_id=$1 AND project_id=$2 ORDER BY created_at DESC LIMIT $3)",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(KEPT)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        touch(&mut tx, actor.org_id, project).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(json!({"commit":commit,"state":"active","replayed":false}))
    }

    pub async fn sync_status(&self, actor: Principal, project: Uuid) -> Result<Value, Error> {
        self.project(actor, project).await?;
        let row: Json<Value> = sqlx::query_scalar(
            "SELECT jsonb_build_object('commit',p.current_commit,'repository',p.repository_url,'branch',COALESCE(p.default_branch,'main'),
              'projections',(SELECT COALESCE(jsonb_agg(x.j ORDER BY x.at DESC),'[]') FROM (SELECT j.created_at AS at,jsonb_build_object('commit',j.commit_sha,
                'state',j.state,'files_total',j.files_total,'created_at',j.created_at,'promoted_at',j.promoted_at,
                'files',(SELECT COALESCE(jsonb_object_agg(state,n),'{}') FROM (SELECT state,count(*) AS n FROM projection_files f
                   WHERE (f.org_id,f.project_id,f.commit_sha)=(j.org_id,j.project_id,j.commit_sha) GROUP BY state) c)) AS j
                FROM project_projections j WHERE (j.org_id,j.project_id)=(p.org_id,p.id) ORDER BY j.created_at DESC LIMIT 5) x),
              'jobs',(SELECT COALESCE(jsonb_object_agg(state,n),'{}') FROM (SELECT state,count(*) AS n FROM memory_jobs k
                 WHERE (k.org_id,k.project_id)=(p.org_id,p.id) AND k.action IN ('file','forget_commit') GROUP BY state) c),
              'failed',(SELECT COALESCE(jsonb_agg(jsonb_build_object('path',substr(subject,42),'problem',problem)),'[]') FROM (SELECT subject,problem
                 FROM memory_jobs k WHERE (k.org_id,k.project_id)=(p.org_id,p.id) AND k.action='file' AND k.state='failed'
                 AND left(subject,40) IN (SELECT commit_sha FROM project_projections s WHERE (s.org_id,s.project_id)=(p.org_id,p.id) AND s.state='staging') LIMIT 20) c),
              'announced',(SELECT jsonb_build_object('commit',after_sha,'at',received_at) FROM repository_events e
                 WHERE (e.org_id,e.project_id)=(p.org_id,p.id) AND e.reconciled_at IS NULL ORDER BY received_at DESC LIMIT 1))
             FROM projects p WHERE p.org_id=$1 AND p.id=$2",
        )
        .bind(actor.org_id)
        .bind(project)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        Ok(row.0)
    }

    /// A verified delivery says that a branch moved. It never changes project memory by itself.
    pub async fn record_event(&self, event: RepositoryEvent) -> Result<u64, Error> {
        if !workspace::valid_commit(&event.after) {
            return Ok(0);
        }
        let projects: Vec<(Uuid, Uuid, String)> = sqlx::query_as(
            "SELECT org_id,id,repository_url FROM projects WHERE repository_url IS NOT NULL AND COALESCE(default_branch,'main')=$1",
        )
        .bind(&event.branch)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        let mut saved = 0;
        for (org, project, _) in projects
            .iter()
            .filter(|(_, _, url)| same_repository(url, &event.repository))
        {
            saved += sqlx::query(
                "INSERT INTO repository_events (delivery,org_id,project_id,branch,after_sha) SELECT $1,$2,$3,$4,$5
                 WHERE NOT EXISTS (SELECT 1 FROM projects WHERE org_id=$2 AND id=$3 AND current_commit=$5) ON CONFLICT DO NOTHING",
            )
            .bind(&event.delivery)
            .bind(org)
            .bind(project)
            .bind(&event.branch)
            .bind(&event.after)
            .execute(&self.0)
            .await
            .map_err(database_error)?
            .rows_affected();
        }
        Ok(saved)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn repository_addresses_compare_by_place() {
        assert!(same_repository(
            "https://GitHub.com/Acme/App.git",
            "https://github.com/acme/app/"
        ));
        assert!(!same_repository(
            "https://github.com/acme/app",
            "https://github.com/evil/app"
        ));
    }
}
