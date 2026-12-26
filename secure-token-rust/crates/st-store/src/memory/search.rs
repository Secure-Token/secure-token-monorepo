//! Reads for retrieval and for the record of each run. Every query filters by live permission,
//! version and lifecycle before it ranks or limits.
use super::*;

/// Documents the selected scopes may use now. `$1` organization, `$2` project, `$3` reader, `$4` team,
/// `$5` group, `$6` include personal, `$7` current commit, `$8` a local model will read the text.
const ELIGIBLE: &str =
    "d.org_id=$1 AND d.project_id=$2 AND d.state='active' AND d.stale_source_at IS NULL
  AND d.current_version IS NOT NULL AND (d.retain_until IS NULL OR d.retain_until>now())
  AND (d.applies<>'commit' OR d.commit_sha=$7) AND ($8 OR d.data_class<>'local_only')
  AND (d.source_team IS NULL OR d.source_team=$4) AND (d.source_group IS NULL OR d.source_group=$5)
  AND ((d.scope='team' AND d.team_id=$4 AND (SELECT memory_reader($1,$2,$3,'team',$4,NULL,NULL)))
    OR (d.scope='group' AND d.group_id=$5 AND (SELECT memory_reader($1,$2,$3,'group',$4,$5,NULL)))
    OR ($6 AND d.scope='individual' AND d.owner_id=$3 AND (SELECT memory_reader($1,$2,$3,'individual',NULL,NULL,$3))))";

/// One piece of a document's current version, with what a reader needs to judge it.
#[derive(Clone, Debug, Serialize, FromRow)]
pub struct Passage {
    pub document: Uuid,
    pub version: i32,
    pub seq: i32,
    pub scope: String,
    pub kind: String,
    pub title: String,
    pub text: String,
    pub applies: String,
    pub commit_sha: Option<String>,
    pub branch: Option<String>,
    pub from_team: bool,
    pub from_group: bool,
}

/// A document named in the orientation, with its opening text.
#[derive(Clone, Debug, FromRow)]
pub struct Guide {
    pub document: Uuid,
    pub version: i32,
    pub scope: String,
    pub kind: String,
    pub title: String,
    pub opening: String,
    pub applies: String,
    pub branch: Option<String>,
    pub from_team: bool,
    pub from_group: bool,
}

#[derive(Clone, Debug)]
pub struct RecordHit {
    pub id: Uuid,
    pub kind: &'static str,
    pub path: Option<String>,
    pub line: Option<i64>,
    pub text: String,
}

/// Why something in a selected scope was left out. Counted only in scopes the reader is in.
#[derive(Clone, Copy, Debug, Default, FromRow, Serialize)]
pub struct Withheld {
    pub stale: i64,
    pub by_policy: i64,
}

pub struct ManifestRow {
    pub id: Uuid,
    pub task: Option<Uuid>,
    pub prompt_hash: String,
    pub state: &'static str,
    pub used_team: bool,
    pub used_group: bool,
    pub used_private: bool,
    pub scopes: Value,
    pub items: Value,
    pub stages: Value,
    pub budget: usize,
    pub used: usize,
}

macro_rules! scoped {
    ($query:expr, $access:expr, $local:expr) => {
        $query
            .bind($access.org_id)
            .bind($access.project_id)
            .bind($access.user_id)
            .bind($access.team.as_ref().map(|t| t.id))
            .bind($access.group.as_ref().map(|g| g.id))
            .bind($access.individual)
            .bind(&$access.commit)
            .bind($local)
    };
}

impl Store {
    pub async fn lexical_passages(
        &self,
        access: &Access,
        local: bool,
        query: &str,
    ) -> Result<Vec<(Uuid, i32, f32)>, Error> {
        let sql = format!(
            "WITH q AS MATERIALIZED (SELECT memory_query($9) AS q) SELECT c.document_id,c.seq,ts_rank(to_tsvector('simple',c.text),q.q) AS score FROM q,memory_documents d
             JOIN memory_chunks c ON (c.org_id,c.document_id,c.version)=(d.org_id,d.id,d.current_version)
             WHERE {ELIGIBLE} AND to_tsvector('simple',c.text) @@ q.q
             ORDER BY score DESC,c.document_id,c.seq LIMIT 40"
        );
        scoped!(sqlx::query_as(&sql), access, local)
            .bind(query)
            .fetch_all(&self.0)
            .await
            .map_err(database_error)
    }

    /// Of these vector results, the ones that may be used now. Obsolete points simply drop out.
    pub async fn eligible_points(
        &self,
        access: &Access,
        local: bool,
        points: &[Uuid],
    ) -> Result<Vec<(Uuid, Uuid, i32)>, Error> {
        let sql = format!(
            "SELECT c.point_id,c.document_id,min(c.seq) FROM memory_documents d
             JOIN memory_chunks c ON (c.org_id,c.document_id,c.version)=(d.org_id,d.id,d.current_version)
             WHERE {ELIGIBLE} AND c.point_id=ANY($9) GROUP BY c.point_id,c.document_id"
        );
        scoped!(sqlx::query_as(&sql), access, local)
            .bind(points)
            .fetch_all(&self.0)
            .await
            .map_err(database_error)
    }

    pub async fn read_passages(
        &self,
        access: &Access,
        local: bool,
        wanted: &[(Uuid, i32)],
    ) -> Result<Vec<Passage>, Error> {
        let sql = format!(
            "SELECT d.id AS document,c.version,c.seq,d.scope,d.kind,v.title,substr(c.text,length(v.title)+2) AS text,d.applies,
              d.commit_sha,d.branch,d.source_team IS NOT NULL AS from_team,d.source_group IS NOT NULL AS from_group
             FROM unnest($9::uuid[],$10::int[]) AS w(id,seq) JOIN memory_documents d ON d.id=w.id
             JOIN memory_versions v ON (v.org_id,v.document_id,v.version)=(d.org_id,d.id,d.current_version)
             JOIN memory_chunks c ON (c.org_id,c.document_id,c.version,c.seq)=(d.org_id,d.id,d.current_version,w.seq)
             WHERE {ELIGIBLE}"
        );
        let (ids, seqs): (Vec<Uuid>, Vec<i32>) = wanted.iter().copied().unzip();
        scoped!(sqlx::query_as(&sql), access, local)
            .bind(ids)
            .bind(seqs)
            .fetch_all(&self.0)
            .await
            .map_err(database_error)
    }

    /// What each selected scope currently holds, most binding kinds first.
    pub async fn guides(&self, access: &Access, local: bool) -> Result<Vec<Guide>, Error> {
        let sql = format!(
            "SELECT document,version,scope,kind,title,opening,applies,branch,from_team,from_group FROM (
               SELECT d.id AS document,v.version,d.scope,d.kind,v.title,left(v.body,600) AS opening,d.applies,d.branch,d.updated_at,
                 d.source_team IS NOT NULL AS from_team,d.source_group IS NOT NULL AS from_group,
                 row_number() OVER (PARTITION BY d.scope ORDER BY {RANK},d.updated_at DESC,d.id) AS n,{RANK} AS rank
               FROM memory_documents d JOIN memory_versions v ON (v.org_id,v.document_id,v.version)=(d.org_id,d.id,d.current_version)
               WHERE {ELIGIBLE}) x WHERE n<=8 ORDER BY scope,n",
            RANK = "array_position(ARRAY['blocker','frd','prd','sdd','architecture','plan','decision','preference','handoff','milestone','summary','note'],d.kind)"
        );
        scoped!(sqlx::query_as(&sql), access, local)
            .fetch_all(&self.0)
            .await
            .map_err(database_error)
    }

    pub async fn withheld(&self, access: &Access, local: bool) -> Result<Withheld, Error> {
        sqlx::query_as(
            "SELECT count(*) FILTER (WHERE d.stale_source_at IS NOT NULL OR (d.applies='commit' AND d.commit_sha<>$7)) AS stale,
              count(*) FILTER (WHERE NOT $8 AND d.data_class='local_only') AS by_policy
             FROM memory_documents d WHERE d.org_id=$1 AND d.project_id=$2 AND d.state='active' AND d.current_version IS NOT NULL
             AND ((d.scope='team' AND d.team_id=$4) OR (d.scope='group' AND d.group_id=$5) OR ($6 AND d.scope='individual' AND d.owner_id=$3))
             AND memory_document_reader(d,$3)",
        )
        .bind(access.org_id)
        .bind(access.project_id)
        .bind(access.user_id)
        .bind(access.team.as_ref().map(|t| t.id))
        .bind(access.group.as_ref().map(|g| g.id))
        .bind(access.individual)
        .bind(&access.commit)
        .bind(local)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)
    }

    /// The generated overview of the current commit, and how many records that commit has.
    pub async fn overview(&self, access: &Access) -> Result<(Option<(Uuid, String)>, i64), Error> {
        let page: Option<(Uuid, String)> = sqlx::query_as(
            "SELECT id,left(content->>'text',900) FROM memory_records WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3
             AND kind='context' AND content->>'path'='PROJECT_MEMORY.md' AND tombstoned_at IS NULL ORDER BY (content->>'line')::int,id LIMIT 1",
        )
        .bind(access.org_id)
        .bind(access.project_id)
        .bind(&access.commit)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        let records: i64 = sqlx::query_scalar(
            "SELECT count(*) FROM memory_records WHERE org_id=$1 AND project_id=$2 AND commit_sha=$3 AND tombstoned_at IS NULL AND kind IN ('code','context')",
        )
        .bind(access.org_id)
        .bind(access.project_id)
        .bind(&access.commit)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        Ok((page, records))
    }

    /// Whether prepared context may still be used. `strict` also requires that nothing changed.
    pub async fn context_holds(
        &self,
        actor: Principal,
        access: &Access,
        documents: &[(Uuid, i32)],
        records: &[Uuid],
        strict: bool,
    ) -> Result<(), Error> {
        let now = match self.memory_reach(actor, access.project_id).await {
            Ok(reach) => reach.select(actor, access.selection())?,
            Err(Error::NotFound) => return Err(Error::Forbidden),
            Err(error) => return Err(error),
        };
        if now.version != access.version {
            return Err(Error::Forbidden);
        }
        let (ids, versions): (Vec<Uuid>, Vec<i32>) = documents.iter().copied().unzip();
        let (gone, changed): (bool, bool) = sqlx::query_as(
            "SELECT COALESCE(bool_or(d.id IS NULL OR d.state<>'active' OR NOT memory_document_reader(d,$3)),false),
              COALESCE(bool_or(d.current_version IS DISTINCT FROM w.version OR d.stale_source_at IS NOT NULL),false)
             FROM unnest($4::uuid[],$5::int[]) AS w(id,version) LEFT JOIN memory_documents d ON d.org_id=$1 AND d.project_id=$2 AND d.id=w.id",
        )
        .bind(actor.org_id)
        .bind(access.project_id)
        .bind(actor.user_id)
        .bind(ids)
        .bind(versions)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        let retired: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM memory_records WHERE org_id=$1 AND project_id=$2 AND id=ANY($3) AND tombstoned_at IS NOT NULL)",
        )
        .bind(actor.org_id)
        .bind(access.project_id)
        .bind(records)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        if gone || retired {
            return Err(Error::Forbidden);
        }
        if strict && (changed || now.commit != access.commit) {
            return Err(Error::Conflict);
        }
        Ok(())
    }

    /// Save what a run is about to receive, before anything is sent. The task learns its audience here too.
    pub async fn save_manifest(
        &self,
        actor: Principal,
        access: &Access,
        row: &ManifestRow,
    ) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query(
            "INSERT INTO context_manifests (org_id,id,project_id,user_id,key_id,team_id,group_id,task_id,commit_sha,permission_version,
              prompt_hash,state,used_team,used_group,used_private,scopes,items,stages,budget_bytes,used_bytes)
             VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14,$15,$16,$17,$18,$19,$20)",
        )
        .bind(actor.org_id)
        .bind(row.id)
        .bind(access.project_id)
        .bind(actor.user_id)
        .bind(actor.key_id)
        .bind(access.team.as_ref().map(|t| t.id))
        .bind(access.group.as_ref().map(|g| g.id))
        .bind(row.task)
        .bind(&access.commit)
        .bind(&access.version)
        .bind(&row.prompt_hash)
        .bind(row.state)
        .bind(row.used_team)
        .bind(row.used_group)
        .bind(row.used_private)
        .bind(&row.scopes)
        .bind(&row.items)
        .bind(&row.stages)
        .bind(row.budget as i32)
        .bind(row.used as i32)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if let Some(task) = row.task {
            sqlx::query(
                "UPDATE agent_tasks SET used_team=used_team OR $3,used_group=used_group OR $4,used_private=used_private OR $5
                 WHERE org_id=$1 AND id=$2",
            )
            .bind(actor.org_id)
            .bind(task)
            .bind(row.used_team)
            .bind(row.used_group)
            .bind(row.used_private)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        }
        tx.commit().await.map_err(database_error)
    }

    pub async fn link_manifest(
        &self,
        org: Uuid,
        manifest: Uuid,
        request: Uuid,
        stages: &Value,
    ) -> Result<(), Error> {
        sqlx::query("UPDATE context_manifests SET request_id=$3,stages=stages||$4 WHERE org_id=$1 AND id=$2")
            .bind(org)
            .bind(manifest)
            .bind(request)
            .bind(stages)
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }

    /// Only the person who ran it. Names are looked up now, so anything they lost access to stays unnamed.
    pub async fn manifest(&self, actor: Principal, id: Uuid) -> Result<Value, Error> {
        let row: Json<Value> = sqlx::query_scalar(
            "SELECT jsonb_build_object('id',c.id,'project_id',c.project_id,'project',p.name,'task',c.task_id,'request',c.request_id,
              'commit',c.commit_sha,'current',c.commit_sha=p.current_commit,'state',c.state,'scopes',c.scopes,'stages',c.stages,
              'budget_bytes',c.budget_bytes,'used_bytes',c.used_bytes,'permission_version',left(c.permission_version,12),'created_at',c.created_at,
              'used',jsonb_build_object('team',c.used_team,'group',c.used_group,'personal',c.used_private),
              'items',(SELECT COALESCE(jsonb_agg(i.item||jsonb_build_object('title',COALESCE(v.title,r.content->>'path'),
                  'kind',COALESCE(d.kind,r.kind),'available',v.document_id IS NOT NULL OR r.id IS NOT NULL,
                  'changed',d.id IS NOT NULL AND (d.state<>'active' OR d.current_version IS DISTINCT FROM (i.item->>'version')::int)) ORDER BY i.n),'[]')
                FROM jsonb_array_elements(c.items) WITH ORDINALITY AS i(item,n)
                LEFT JOIN memory_documents d ON d.org_id=c.org_id AND d.id=(i.item->>'document')::uuid AND memory_document_reader(d,$2)
                LEFT JOIN memory_versions v ON (v.org_id,v.document_id,v.version)=(d.org_id,d.id,(i.item->>'version')::int)
                LEFT JOIN memory_records r ON r.org_id=c.org_id AND r.project_id=c.project_id AND r.id=(i.item->>'record')::uuid
                  AND r.tombstoned_at IS NULL))
             FROM context_manifests c JOIN projects p ON (p.org_id,p.id)=(c.org_id,c.project_id)
             WHERE c.org_id=$1 AND c.id=$3 AND c.user_id=$2 AND memory_reader($1,c.project_id,$2,'project',NULL,NULL,NULL)",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(id)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        Ok(row.0)
    }

    /// The caller's own activity, from what the service recorded. A draft is a proposal, not something that ran.
    pub async fn work_history(
        &self,
        actor: Principal,
        project: Uuid,
        before: Option<DateTime<Utc>>,
    ) -> Result<Value, Error> {
        self.project(actor, project).await?;
        let rows: Vec<Json<Value>> = sqlx::query_scalar(
            "SELECT e FROM (
               SELECT t.updated_at AS at,jsonb_build_object('type','task','at',t.updated_at,'id',t.id,'text',left(c.requirements,200),
                 'status',CASE t.state WHEN 'accepted' THEN 'accepted' WHEN 'rejected' THEN 'rejected' WHEN 'review' THEN 'verified'
                   WHEN 'verify' THEN 'proposed' WHEN 'revision' THEN 'changes_requested' ELSE t.state END,
                 'attempts',t.version,'commit',t.commit_sha,'current',t.commit_sha=p.current_commit,
                 'executed',EXISTS(SELECT 1 FROM snapshot_jobs s WHERE s.org_id=t.org_id AND s.state='complete'
                   AND s.request_id::text=t.history->-1->>'request_id'),
                 'manifest',t.history->-1->>'manifest') AS e
               FROM agent_tasks t JOIN contracts c ON (c.org_id,c.id,c.version)=(t.org_id,t.contract_id,t.contract_version)
               JOIN projects p ON (p.org_id,p.id)=(t.org_id,t.project_id) WHERE t.org_id=$1 AND t.owner_id=$2 AND t.project_id=$3
               UNION ALL
               SELECT r.created_at,jsonb_build_object('type','request','at',r.created_at,'id',r.id,'text',r.model_alias,'status',r.status,
                 'manifest',(SELECT m.id FROM context_manifests m WHERE m.org_id=r.org_id AND m.user_id=$2 AND m.request_id=r.id LIMIT 1))
               FROM requests r WHERE r.org_id=$1 AND r.user_id=$2 AND r.project_id=$3
                 AND NOT EXISTS(SELECT 1 FROM agent_tasks t WHERE t.org_id=r.org_id AND t.id::text=r.session_id)
               UNION ALL
               SELECT v.created_at,jsonb_build_object('type','document','at',v.created_at,'id',d.id,'text',v.title,'status',v.state,
                 'scope',d.scope,'kind',d.kind,'version',v.version)
               FROM memory_versions v JOIN memory_documents d ON (d.org_id,d.id)=(v.org_id,v.document_id)
               WHERE v.org_id=$1 AND v.author=$2 AND d.project_id=$3 AND memory_document_reader(d,$2)
             ) x WHERE $4::timestamptz IS NULL OR at<$4 ORDER BY at DESC LIMIT 41",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(project)
        .bind(before)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        let mut rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
        let more = rows.len() > 40;
        rows.truncate(40);
        let next = rows.last().filter(|_| more).map(|row| row["at"].clone());
        Ok(json!({"rows":rows,"next":next,"generated_at":Utc::now()}))
    }
}
