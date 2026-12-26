//! Documents and their versions: create, correct, review, share, withdraw and delete.
use super::*;

const BODY_LIMIT: usize = 256 * 1024;

#[derive(Debug, Deserialize)]
pub struct NewDocument {
    pub scope: String,
    pub team_id: Option<Uuid>,
    pub group_id: Option<Uuid>,
    pub kind: String,
    pub title: String,
    pub body: String,
    #[serde(default = "any")]
    pub applies: String,
    pub commit_sha: Option<String>,
    pub branch: Option<String>,
    pub data_class: Option<String>,
    pub retain_days: Option<i32>,
    /// Ask for review at once instead of saving a draft.
    #[serde(default)]
    pub submit: bool,
}

fn any() -> String {
    "any".into()
}

#[derive(Debug, Deserialize)]
pub struct NewVersion {
    /// The latest version the author was looking at. A newer one means someone else saved first.
    pub expected: i32,
    pub title: String,
    pub body: String,
    pub change_note: Option<String>,
    #[serde(default)]
    pub submit: bool,
}

#[derive(Debug, Deserialize)]
pub struct Review {
    pub version: i32,
    pub hash: String,
    pub approve: bool,
    pub note: Option<String>,
}

#[derive(Debug, Deserialize)]
pub struct Publication {
    pub version: i32,
    pub scope: String,
    pub team_id: Option<Uuid>,
    pub group_id: Option<Uuid>,
    pub kind: String,
    pub title: String,
    /// The exact text the destination will read.
    pub body: String,
    /// The author saw the destination's readers and agreed.
    #[serde(default)]
    pub consent: bool,
}

#[derive(Debug, Default, Deserialize)]
pub struct DocumentFilter {
    pub scope: Option<String>,
    pub team_id: Option<Uuid>,
    pub group_id: Option<Uuid>,
    pub kind: Option<String>,
    pub status: Option<String>,
    #[serde(default)]
    pub q: String,
    #[serde(default)]
    pub history: bool,
    pub before: Option<Uuid>,
    pub limit: Option<i64>,
}

#[derive(FromRow)]
pub(super) struct Doc {
    pub project_id: Uuid,
    pub scope: String,
    pub team_id: Option<Uuid>,
    pub group_id: Option<Uuid>,
    pub kind: String,
    pub created_by: Uuid,
    pub state: String,
    pub current_version: Option<i32>,
    pub latest_version: i32,
    pub source_team: Option<Uuid>,
    pub source_group: Option<Uuid>,
    pub author: Uuid,
    pub version_state: String,
    pub content_hash: String,
    pub team_role: Option<String>,
}

impl Doc {
    fn contributes(&self) -> bool {
        self.scope == "individual" || self.team_role.as_deref().is_some_and(|r| r != "viewer")
    }

    fn approves(&self, actor: Principal) -> bool {
        let leads = self.team_role.as_deref() == Some("lead") || actor.role == Role::OrgAdmin;
        match self.scope.as_str() {
            "team" => leads,
            // In a small group a second member is enough. Nobody approves alone unless they lead the team.
            "group" => leads || (self.contributes() && self.author != actor.user_id),
            _ => false,
        }
    }

    fn manages(&self, actor: Principal) -> bool {
        self.created_by == actor.user_id || self.approves(actor)
    }

    fn reviewed(&self) -> bool {
        self.scope != "individual" && REVIEWED.contains(&self.kind.as_str())
    }
}

const NAME: &str = "COALESCE(u.display_name,'Unnamed '||left(u.user_id::text,8))";

/// Shared facts about one document `d` for the reader `$2`. Titles come from the version `v`.
const ROW: &str = "jsonb_build_object('id',d.id,'project_id',d.project_id,'scope',d.scope,'team_id',d.team_id,'group_id',d.group_id,
  'team',(SELECT name FROM teams t WHERE (t.org_id,t.id)=(d.org_id,d.team_id)),
  'group',(SELECT name FROM feature_groups g WHERE (g.org_id,g.project_id,g.id)=(d.org_id,d.project_id,d.group_id)),
  'kind',d.kind,'title',v.title,'state',d.state,'version',v.version,'version_state',v.state,'current_version',d.current_version,
  'latest_version',d.latest_version,'stale_source_at',d.stale_source_at,'applies',d.applies,'commit',d.commit_sha,'branch',d.branch,
  'data_class',d.data_class,'retain_until',d.retain_until,'created_at',d.created_at,'updated_at',d.updated_at,
  'mine',d.created_by=$2,'author',(SELECT COALESCE(u.display_name,'Unnamed '||left(u.user_id::text,8)) FROM memberships u
    WHERE (u.org_id,u.user_id)=(d.org_id,v.author)),
  'indexing',(SELECT jsonb_build_object('state',j.state,'problem',j.problem,'attempts',j.attempts,'at',j.updated_at) FROM memory_jobs j
    WHERE (j.org_id,j.project_id,j.action,j.subject)=(d.org_id,d.project_id,'index',d.id::text)))";

impl Store {
    /// Lock one document the caller can read right now. Anything else is reported as missing.
    pub(super) async fn lock_document(
        tx: &mut Tx<'_>,
        actor: Principal,
        id: Uuid,
    ) -> Result<Doc, Error> {
        sqlx::query_as(
            "SELECT d.project_id,d.scope,d.team_id,d.group_id,d.kind,d.created_by,d.state,d.current_version,d.latest_version,
              d.source_team,d.source_group,v.author,v.state AS version_state,v.content_hash,
              (SELECT role FROM team_members t WHERE (t.org_id,t.team_id,t.user_id)=(d.org_id,d.team_id,$2)) AS team_role
             FROM memory_documents d JOIN memory_versions v ON (v.org_id,v.document_id,v.version)=(d.org_id,d.id,d.latest_version)
             WHERE d.org_id=$1 AND d.id=$3 AND memory_document_reader(d,$2) FOR UPDATE OF d",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(id)
        .fetch_optional(&mut **tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)
    }

    pub async fn create_document(
        &self,
        actor: Principal,
        project: Uuid,
        new: NewDocument,
    ) -> Result<Uuid, Error> {
        let place = self
            .place(actor, project, &new.scope, new.team_id, new.group_id)
            .await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let id = insert_document(&mut tx, actor, project, &place, &new, Origin::default()).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    /// Check a destination against live membership and the right to write there.
    pub(super) async fn place(
        &self,
        actor: Principal,
        project: Uuid,
        scope: &str,
        team: Option<Uuid>,
        group: Option<Uuid>,
    ) -> Result<Place, Error> {
        let choice = match (scope, team, group) {
            ("individual", None, None) => Selection::default(),
            ("team", Some(_), None) | ("group", _, Some(_)) => Selection {
                team_id: team,
                group_id: group,
                individual: false,
            },
            _ => {
                return Err(Error::Invalid(
                    "choose individual, a team, or a feature group",
                ))
            }
        };
        let access = self.access(actor, project, choice).await?;
        if scope == "individual" {
            return Ok(Place {
                scope: scope.into(),
                ..Place::default()
            });
        }
        let team = access.team.ok_or(Error::Forbidden)?;
        if team.role == "viewer" {
            return Err(Error::Forbidden);
        }
        Ok(Place {
            scope: scope.into(),
            team: Some(team.id),
            group: access.group.map(|g| g.id),
        })
    }

    /// Save a successor. Earlier versions stay readable as history.
    pub async fn save_version(
        &self,
        actor: Principal,
        id: Uuid,
        new: NewVersion,
    ) -> Result<i32, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let version = successor(&mut tx, actor, id, new).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(version)
    }

    pub async fn submit_version(
        &self,
        actor: Principal,
        id: Uuid,
        version: i32,
    ) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        if !doc.contributes() {
            return Err(Error::Forbidden);
        }
        if doc.state != "active" || doc.latest_version != version || doc.version_state != "draft" {
            return Err(Error::Conflict);
        }
        set_state(&mut tx, actor.org_id, id, version, "review").await?;
        audit(&mut tx, actor.org_id, json!({"event":"memory.submitted","document":id,"version":version,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    /// The decision names the exact text by hash, so a late edit can never be approved by accident.
    pub async fn review_version(
        &self,
        actor: Principal,
        id: Uuid,
        review: Review,
    ) -> Result<(), Error> {
        let note = review
            .note
            .as_deref()
            .filter(|v| !v.trim().is_empty())
            .map(|v| admin::text(v, 1000))
            .transpose()?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        if !doc.approves(actor) {
            return Err(Error::Forbidden);
        }
        if doc.state != "active"
            || doc.latest_version != review.version
            || doc.version_state != "review"
            || doc.content_hash != review.hash
        {
            return Err(Error::Conflict);
        }
        let state = if review.approve {
            "approved"
        } else {
            "rejected"
        };
        sqlx::query(
            "UPDATE memory_versions SET state=$4,reviewed_by=$5,reviewed_at=now(),review_note=$6
             WHERE org_id=$1 AND document_id=$2 AND version=$3",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(review.version)
        .bind(state)
        .bind(actor.user_id)
        .bind(note)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if review.approve {
            if let Some(previous) = doc.current_version {
                set_state(&mut tx, actor.org_id, id, previous, "superseded").await?;
            }
            // Approval by someone who can read the source is what releases it to this audience.
            sqlx::query(
                "UPDATE memory_documents SET source_team=NULL,source_group=NULL,stale_source_at=NULL,updated_at=now()
                 WHERE org_id=$1 AND id=$2",
            )
            .bind(actor.org_id)
            .bind(id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
            make_current(&mut tx, actor.org_id, doc.project_id, id, review.version).await?;
        }
        audit(&mut tx, actor.org_id, json!({"event":"memory.reviewed","document":id,"version":review.version,"approved":review.approve,
            "released_from_group":review.approve && doc.source_group.is_some(),"self_review":doc.author==actor.user_id,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    /// Stop use without losing the record. People who could read it still find it in history.
    pub async fn withdraw_document(&self, actor: Principal, id: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        if !(doc.manages(actor) || (doc.author == actor.user_id && doc.contributes())) {
            return Err(Error::Forbidden);
        }
        if doc.state != "active" {
            return Err(Error::Conflict);
        }
        sqlx::query("UPDATE memory_documents SET state='withdrawn',updated_at=now() WHERE org_id=$1 AND id=$2")
            .bind(actor.org_id)
            .bind(id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        invalidate(&mut tx, actor.org_id, doc.project_id, id, false).await?;
        jobs::enqueue(
            &mut tx,
            actor.org_id,
            doc.project_id,
            "forget",
            &id.to_string(),
        )
        .await?;
        if doc.scope != "individual" {
            audit(
                &mut tx,
                actor.org_id,
                json!({"event":"memory.withdrawn","document":id,"actor":actor.user_id}),
            )
            .await?;
        }
        tx.commit().await.map_err(database_error)
    }

    /// Erase the text of every version and of saved answers built from it. Only the identifiers remain.
    pub async fn delete_document(&self, actor: Principal, id: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        if !doc.manages(actor) {
            return Err(Error::Forbidden);
        }
        erase(&mut tx, actor.org_id, doc.project_id, id).await?;
        if doc.scope != "individual" {
            audit(
                &mut tx,
                actor.org_id,
                json!({"event":"memory.deleted","document":id,"actor":actor.user_id}),
            )
            .await?;
        }
        tx.commit().await.map_err(database_error)
    }

    /// Copy chosen text to a wider audience as a new document. The source keeps its own readers.
    pub async fn publish_document(
        &self,
        actor: Principal,
        id: Uuid,
        publication: Publication,
    ) -> Result<Uuid, Error> {
        if !publication.consent {
            return Err(Error::Invalid(
                "confirm who will read this text before sharing it",
            ));
        }
        let project = {
            let mut tx = self.0.begin().await.map_err(database_error)?;
            Self::lock_document(&mut tx, actor, id).await?.project_id
        };
        let place = self
            .place(
                actor,
                project,
                &publication.scope,
                publication.team_id,
                publication.group_id,
            )
            .await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        if doc.state != "active" || doc.latest_version != publication.version {
            return Err(Error::Conflict);
        }
        let origin = widen(&doc, &place)?;
        let new = NewDocument {
            scope: publication.scope,
            team_id: place.team,
            group_id: place.group,
            kind: publication.kind,
            title: publication.title,
            body: publication.body,
            applies: "any".into(),
            commit_sha: None,
            branch: None,
            data_class: None,
            retain_days: None,
            submit: true,
        };
        let origin = Origin {
            document: Some((id, publication.version)),
            ..origin
        };
        let created = insert_document(&mut tx, actor, project, &place, &new, origin).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(created)
    }

    pub async fn documents(
        &self,
        actor: Principal,
        project: Uuid,
        filter: DocumentFilter,
    ) -> Result<Value, Error> {
        self.project(actor, project).await?;
        if filter.q.len() > 512 {
            return Err(Error::Invalid("query too long"));
        }
        let limit = filter.limit.unwrap_or(30).clamp(1, 100);
        // Readers see the current version. While there is none they see the draft or review text.
        let rows: Vec<Json<Value>> = sqlx::query_scalar(&format!(
            "SELECT {ROW} FROM memory_documents d JOIN memory_versions v ON (v.org_id,v.document_id)=(d.org_id,d.id)
               AND v.version=CASE WHEN $9::text IN ('draft','review','rejected') THEN d.latest_version ELSE COALESCE(d.current_version,d.latest_version) END
             WHERE d.org_id=$1 AND d.project_id=$3 AND ($4::text IS NULL OR d.scope=$4) AND ($5::uuid IS NULL OR d.team_id=$5)
             AND ($6::uuid IS NULL OR d.group_id=$6) AND ($7::text IS NULL OR d.kind=$7)
             AND ($8 OR d.state='active')
             AND ($9::text IS NULL OR CASE $9 WHEN 'withdrawn' THEN d.state='withdrawn' WHEN 'stale' THEN d.stale_source_at IS NOT NULL
               WHEN 'index_failed' THEN EXISTS(SELECT 1 FROM memory_jobs j WHERE (j.org_id,j.project_id,j.action,j.subject)
                 =(d.org_id,d.project_id,'index',d.id::text) AND j.state='failed') ELSE v.state=$9 END)
             AND ($10='' OR strpos(lower(v.title),lower($10))>0 OR EXISTS(SELECT 1 FROM memory_chunks c WHERE (c.org_id,c.document_id,c.version)
               =(d.org_id,d.id,v.version) AND to_tsvector('simple',c.text) @@ plainto_tsquery('simple',$10)))
             AND ($11::uuid IS NULL OR (d.updated_at,d.id)<(SELECT b.updated_at,b.id FROM memory_documents b WHERE b.org_id=$1 AND b.id=$11))
             AND memory_document_reader(d,$2) ORDER BY d.updated_at DESC,d.id DESC LIMIT $12"
        ))
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(project)
        .bind(filter.scope)
        .bind(filter.team_id)
        .bind(filter.group_id)
        .bind(filter.kind)
        .bind(filter.history || filter.status.as_deref() == Some("withdrawn"))
        .bind(filter.status)
        .bind(filter.q.trim())
        .bind(filter.before)
        .bind(limit + 1)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        let mut rows: Vec<Value> = rows.into_iter().map(|row| row.0).collect();
        let more = rows.len() as i64 > limit;
        rows.truncate(limit as usize);
        let next = rows.last().filter(|_| more).map(|row| row["id"].clone());
        Ok(json!({"rows":rows,"next":next,"generated_at":Utc::now()}))
    }

    pub async fn document(
        &self,
        actor: Principal,
        id: Uuid,
        version: Option<i32>,
    ) -> Result<Value, Error> {
        let row: Json<Value> = sqlx::query_scalar(&format!(
            "SELECT {ROW}||jsonb_build_object('body',v.body,'hash',v.content_hash,'change_note',v.change_note,'version_at',v.created_at,
              'project',p.name,'current_commit',p.current_commit,'reviewed_at',v.reviewed_at,'review_note',v.review_note,
              'reviewed_by',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(d.org_id,v.reviewed_by)),
              'latest_hash',(SELECT content_hash FROM memory_versions x WHERE (x.org_id,x.document_id,x.version)=(d.org_id,d.id,d.latest_version)),
              'latest_state',(SELECT state FROM memory_versions x WHERE (x.org_id,x.document_id,x.version)=(d.org_id,d.id,d.latest_version)),
              'source_task',d.source_task,'source_document',(SELECT CASE WHEN memory_document_reader(s,$2)
                THEN jsonb_build_object('id',s.id,'version',d.source_version) ELSE jsonb_build_object('version',d.source_version) END
                FROM memory_documents s WHERE (s.org_id,s.id)=(d.org_id,d.source_document)),
              'built_from_group',d.source_group IS NOT NULL,
              'versions',(SELECT jsonb_agg(jsonb_build_object('version',x.version,'title',x.title,'state',x.state,'at',x.created_at,
                 'author',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(x.org_id,x.author)),'change_note',x.change_note,
                 'review_note',x.review_note) ORDER BY x.version DESC) FROM memory_versions x WHERE (x.org_id,x.document_id)=(d.org_id,d.id)))
             FROM memory_documents d JOIN memory_versions v ON (v.org_id,v.document_id)=(d.org_id,d.id)
               AND v.version=COALESCE($4,d.current_version,d.latest_version)
             JOIN projects p ON (p.org_id,p.id)=(d.org_id,d.project_id)
             WHERE d.org_id=$1 AND d.id=$3 AND memory_document_reader(d,$2)"
        ))
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(id)
        .bind(version)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        tx.commit().await.map_err(database_error)?;
        let mut value = row.0;
        let active = doc.state == "active";
        value["can"] = json!({
            "edit":active && doc.contributes(),
            "submit":active && doc.contributes() && doc.version_state=="draft",
            "review":active && doc.approves(actor) && doc.version_state=="review",
            "withdraw":active && (doc.manages(actor) || (doc.author==actor.user_id && doc.contributes())),
            "delete":doc.manages(actor),
            "share":active && doc.scope!="team",
            "self_review":doc.author==actor.user_id});
        Ok(value)
    }

    pub async fn reindex_document(&self, actor: Principal, id: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let doc = Self::lock_document(&mut tx, actor, id).await?;
        if !doc.contributes() {
            return Err(Error::Forbidden);
        }
        if doc.state != "active" || doc.current_version.is_none() {
            return Err(Error::Conflict);
        }
        jobs::enqueue(
            &mut tx,
            actor.org_id,
            doc.project_id,
            "index",
            &id.to_string(),
        )
        .await?;
        tx.commit().await.map_err(database_error)
    }
}

#[derive(Clone, Debug, Default)]
pub(super) struct Place {
    pub scope: String,
    pub team: Option<Uuid>,
    pub group: Option<Uuid>,
}

/// Where the text came from, and whose permission a reader still needs because of it.
#[derive(Clone, Debug, Default)]
pub(super) struct Origin {
    pub task: Option<Uuid>,
    pub commit: Option<String>,
    pub document: Option<(Uuid, i32)>,
    pub team: Option<Uuid>,
    pub group: Option<Uuid>,
}

/// Text may move from a person to their group or team, and from a group to its own team.
fn widen(doc: &Doc, place: &Place) -> Result<Origin, Error> {
    let team = doc.team_id.or(doc.source_team);
    let group = doc.group_id.or(doc.source_group);
    if doc.scope == "team" || place.scope == "individual" {
        return Err(Error::Invalid(
            "share from your own memory or from a feature group",
        ));
    }
    if group.is_some() && place.group.is_some() && group != place.group {
        return Err(Error::Blocked(
            "this text came from another feature group and cannot be shared here",
        ));
    }
    if team.is_some() && team != place.team {
        return Err(Error::Blocked(
            "this text came from another team and cannot be shared here",
        ));
    }
    if group.is_some() && group == place.group {
        return Ok(Origin::default());
    }
    Ok(Origin {
        team: group.and(team),
        group,
        ..Origin::default()
    })
}

pub(super) async fn insert_document(
    tx: &mut Tx<'_>,
    actor: Principal,
    project: Uuid,
    place: &Place,
    new: &NewDocument,
    origin: Origin,
) -> Result<Uuid, Error> {
    let title = admin::text(&new.title, 200)?;
    let body = prose(&new.body, BODY_LIMIT)?;
    let branch = new
        .branch
        .as_deref()
        .map(|v| admin::text(v, 255))
        .transpose()?;
    if new
        .commit_sha
        .as_deref()
        .is_some_and(|c| !workspace::valid_commit(c))
        || (new.applies == "commit" && new.commit_sha.is_none())
        || (new.applies == "branch" && branch.is_none())
    {
        return Err(Error::Invalid(
            "a commit needs its 40-character SHA and a branch needs its name",
        ));
    }
    if new.retain_days.is_some_and(|d| !(1..=3650).contains(&d)) {
        return Err(Error::Invalid("keep a document for 1-3650 days"));
    }
    let individual = place.scope == "individual";
    // Personal text stays on local models unless its owner says otherwise.
    let class =
        new.data_class
            .as_deref()
            .unwrap_or(if individual { "local_only" } else { "internal" });
    let id = Uuid::new_v4();
    sqlx::query(
        "INSERT INTO memory_documents (org_id,project_id,id,scope,team_id,group_id,owner_id,kind,created_by,applies,commit_sha,branch,
          data_class,retain_until,source_task,source_document,source_version,source_team,source_group)
         VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,now()+make_interval(days=>$14),$15,$16,$17,$18,$19)",
    )
    .bind(actor.org_id)
    .bind(project)
    .bind(id)
    .bind(&place.scope)
    .bind(place.team)
    .bind(place.group)
    .bind(individual.then_some(actor.user_id))
    .bind(&new.kind)
    .bind(actor.user_id)
    .bind(&new.applies)
    .bind(new.commit_sha.as_ref().or(origin.commit.as_ref()))
    .bind(branch)
    .bind(class)
    .bind(new.retain_days)
    .bind(origin.task)
    .bind(origin.document.map(|d| d.0))
    .bind(origin.document.map(|d| d.1))
    .bind(origin.team)
    .bind(origin.group)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    let needs_review = !individual
        && (REVIEWED.contains(&new.kind.as_str())
            || (origin.group.is_some() && place.scope == "team"));
    let state = match (needs_review, new.submit) {
        (true, true) => "review",
        (true, false) => "draft",
        _ => "recorded",
    };
    insert_version(tx, actor, id, 1, &title, &body, state, None).await?;
    if state == "recorded" {
        make_current(tx, actor.org_id, project, id, 1).await?;
    }
    if !individual {
        audit(
            tx,
            actor.org_id,
            json!({"event":"memory.created","document":id,"project":project,"scope":place.scope,"team":place.team,
            "group":place.group,"kind":new.kind,"state":state,"shared_copy":origin.document.is_some(),"actor":actor.user_id}),
        )
        .await?;
    }
    Ok(id)
}

pub(super) async fn successor(
    tx: &mut Tx<'_>,
    actor: Principal,
    id: Uuid,
    new: NewVersion,
) -> Result<i32, Error> {
    let title = admin::text(&new.title, 200)?;
    let body = prose(&new.body, BODY_LIMIT)?;
    let note = new
        .change_note
        .as_deref()
        .filter(|v| !v.trim().is_empty())
        .map(|v| admin::text(v, 500))
        .transpose()?;
    let doc = Store::lock_document(tx, actor, id).await?;
    if !doc.contributes() {
        return Err(Error::Forbidden);
    }
    if doc.state != "active" || doc.latest_version != new.expected {
        return Err(Error::Conflict);
    }
    let version = doc.latest_version + 1;
    let state = match (
        doc.reviewed() || doc.source_group.is_some() && doc.scope == "team",
        new.submit,
    ) {
        (true, true) => "review",
        (true, false) => "draft",
        _ => "recorded",
    };
    // An unapproved predecessor will never be current. An approved one stays current until this one is approved.
    sqlx::query(
        "UPDATE memory_versions SET state='superseded' WHERE org_id=$1 AND document_id=$2
         AND (state IN ('draft','review') OR ($3 AND state='recorded'))",
    )
    .bind(actor.org_id)
    .bind(id)
    .bind(state == "recorded")
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    insert_version(tx, actor, id, version, &title, &body, state, note).await?;
    sqlx::query(
        "UPDATE memory_documents SET latest_version=$3,updated_at=now(),stale_source_at=CASE WHEN $4 THEN NULL ELSE stale_source_at END
         WHERE org_id=$1 AND id=$2",
    )
    .bind(actor.org_id)
    .bind(id)
    .bind(version)
    .bind(state == "recorded")
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    if state == "recorded" {
        make_current(tx, actor.org_id, doc.project_id, id, version).await?;
    }
    if doc.scope != "individual" {
        audit(tx, actor.org_id, json!({"event":"memory.version_saved","document":id,"version":version,"state":state,"actor":actor.user_id})).await?;
    }
    Ok(version)
}

#[allow(clippy::too_many_arguments)]
async fn insert_version(
    tx: &mut Tx<'_>,
    actor: Principal,
    id: Uuid,
    version: i32,
    title: &str,
    body: &str,
    state: &str,
    note: Option<String>,
) -> Result<(), Error> {
    let hash = digest(json!([title, body]).to_string());
    sqlx::query(
        "INSERT INTO memory_versions (org_id,document_id,version,title,body,content_hash,author,state,change_note)
         VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9)",
    )
    .bind(actor.org_id)
    .bind(id)
    .bind(version)
    .bind(title)
    .bind(body)
    .bind(hash)
    .bind(actor.user_id)
    .bind(state)
    .bind(note)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    write_chunks(tx, actor.org_id, id, version, title, body).await
}

/// Unchanged pieces keep their point, so correcting one paragraph embeds one paragraph.
pub(super) async fn write_chunks(
    tx: &mut Tx<'_>,
    org: Uuid,
    id: Uuid,
    version: i32,
    title: &str,
    body: &str,
) -> Result<(), Error> {
    for (seq, text) in passages(title, body).into_iter().enumerate() {
        let point: Uuid = sqlx::query_scalar(
            "INSERT INTO memory_points (org_id,id,document_id,content_hash) VALUES ($1,$2,$3,$4)
             ON CONFLICT (org_id,document_id,content_hash) DO UPDATE SET content_hash=excluded.content_hash RETURNING id",
        )
        .bind(org)
        .bind(Uuid::new_v4())
        .bind(id)
        .bind(digest(&text))
        .fetch_one(&mut **tx)
        .await
        .map_err(database_error)?;
        sqlx::query(
            "INSERT INTO memory_chunks (org_id,document_id,version,seq,point_id,text) VALUES ($1,$2,$3,$4,$5,$6)",
        )
        .bind(org)
        .bind(id)
        .bind(version)
        .bind(seq as i32)
        .bind(point)
        .bind(text)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    }
    Ok(())
}

async fn set_state(
    tx: &mut Tx<'_>,
    org: Uuid,
    id: Uuid,
    version: i32,
    state: &str,
) -> Result<(), Error> {
    sqlx::query(
        "UPDATE memory_versions SET state=$4 WHERE org_id=$1 AND document_id=$2 AND version=$3",
    )
    .bind(org)
    .bind(id)
    .bind(version)
    .bind(state)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    Ok(())
}

async fn make_current(
    tx: &mut Tx<'_>,
    org: Uuid,
    project: Uuid,
    id: Uuid,
    version: i32,
) -> Result<(), Error> {
    sqlx::query("UPDATE memory_documents SET current_version=$3 WHERE org_id=$1 AND id=$2")
        .bind(org)
        .bind(id)
        .bind(version)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    invalidate(tx, org, project, id, false).await?;
    jobs::enqueue(tx, org, project, "index", &id.to_string()).await
}

/// Everything made from this document stops being used: saved answers, cached searches and shared copies.
pub(super) async fn invalidate(
    tx: &mut Tx<'_>,
    org: Uuid,
    project: Uuid,
    id: Uuid,
    erase: bool,
) -> Result<(), Error> {
    sqlx::query(
        "UPDATE response_cache SET invalidated_at=COALESCE(invalidated_at,now()),response=CASE WHEN $4 THEN '{}'::jsonb ELSE response END
         WHERE org_id=$1 AND project_id=$2 AND manifest_id IN (SELECT id FROM context_manifests
           WHERE org_id=$1 AND project_id=$2 AND items @> jsonb_build_array(jsonb_build_object('document',$3::text)))",
    )
    .bind(org)
    .bind(project)
    .bind(id)
    .bind(erase)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    sqlx::query(
        "WITH RECURSIVE derived AS (SELECT id FROM memory_documents WHERE org_id=$1 AND source_document=$2
           UNION SELECT d.id FROM memory_documents d JOIN derived x ON d.source_document=x.id WHERE d.org_id=$1)
         UPDATE memory_documents SET stale_source_at=now() WHERE org_id=$1 AND id IN (SELECT id FROM derived)
         AND state='active' AND stale_source_at IS NULL",
    )
    .bind(org)
    .bind(id)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    touch(tx, org, project).await
}

pub(super) async fn erase(
    tx: &mut Tx<'_>,
    org: Uuid,
    project: Uuid,
    id: Uuid,
) -> Result<(), Error> {
    invalidate(tx, org, project, id, true).await?;
    for sql in [
        "UPDATE memory_documents SET state='deleted',current_version=NULL,updated_at=now() WHERE org_id=$1 AND id=$2",
        "UPDATE memory_versions SET title='',body='',content_hash='',change_note=NULL,review_note=NULL,erased_at=now() WHERE org_id=$1 AND document_id=$2",
        "DELETE FROM memory_chunks WHERE org_id=$1 AND document_id=$2",
        "DELETE FROM memory_points WHERE org_id=$1 AND document_id=$2",
        "DELETE FROM memory_jobs WHERE org_id=$1 AND action='index' AND subject=$2::text",
    ] {
        sqlx::query(sql)
            .bind(org)
            .bind(id)
            .execute(&mut **tx)
            .await
            .map_err(database_error)?;
    }
    jobs::enqueue(tx, org, project, "forget", &id.to_string()).await
}

#[cfg(test)]
mod tests {
    use super::*;

    fn doc(scope: &str, role: Option<&str>, author: u128) -> Doc {
        Doc {
            project_id: Uuid::nil(),
            scope: scope.into(),
            team_id: (scope != "individual").then(|| Uuid::from_u128(1)),
            group_id: (scope == "group").then(|| Uuid::from_u128(2)),
            kind: "plan".into(),
            created_by: Uuid::from_u128(author),
            state: "active".into(),
            current_version: None,
            latest_version: 1,
            source_team: None,
            source_group: None,
            author: Uuid::from_u128(author),
            version_state: "review".into(),
            content_hash: String::new(),
            team_role: role.map(str::to_owned),
        }
    }

    fn who(id: u128, role: Role) -> Principal {
        Principal {
            org_id: Uuid::nil(),
            user_id: Uuid::from_u128(id),
            key_id: Uuid::nil(),
            role,
        }
    }

    #[test]
    fn approval_needs_a_lead_or_a_second_group_member() {
        let me = who(5, Role::Developer);
        assert!(!doc("team", Some("member"), 5).approves(me));
        assert!(doc("team", Some("lead"), 5).approves(me));
        assert!(!doc("group", Some("member"), 5).approves(me));
        assert!(doc("group", Some("member"), 6).approves(me));
        assert!(!doc("group", Some("viewer"), 6).approves(me));
        assert!(!doc("team", Some("viewer"), 6).contributes());
        assert!(!doc("individual", None, 6).approves(who(5, Role::OrgAdmin)));
    }

    #[test]
    fn shared_text_keeps_the_audience_it_came_from() {
        let place = |scope: &str, team: u128, group: Option<u128>| Place {
            scope: scope.into(),
            team: Some(Uuid::from_u128(team)),
            group: group.map(Uuid::from_u128),
        };
        let from_group = widen(&doc("group", Some("member"), 5), &place("team", 1, None)).unwrap();
        assert_eq!(from_group.group, Some(Uuid::from_u128(2)));
        assert!(widen(
            &doc("group", Some("member"), 5),
            &place("group", 1, Some(3))
        )
        .is_err());
        assert!(widen(&doc("group", Some("member"), 5), &place("team", 9, None)).is_err());
        assert!(widen(&doc("team", Some("lead"), 5), &place("group", 1, Some(2))).is_err());
        assert!(widen(&doc("individual", None, 5), &place("team", 9, None))
            .unwrap()
            .group
            .is_none());
        // A private summary of group work still belongs to the group.
        let mut private = doc("individual", None, 5);
        private.source_team = Some(Uuid::from_u128(1));
        private.source_group = Some(Uuid::from_u128(2));
        assert!(widen(&private, &place("team", 1, None))
            .unwrap()
            .group
            .is_some());
        assert!(widen(&private, &place("team", 9, None)).is_err());
    }
}
