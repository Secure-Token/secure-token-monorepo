//! Summaries a requester chooses to keep from an accepted task.
use super::documents::{insert_document, successor, Origin, Place};
use super::*;

#[derive(Clone, Debug, Deserialize)]
pub struct Outcome {
    pub scope: String,
    pub team_id: Option<Uuid>,
    pub group_id: Option<Uuid>,
    #[serde(default = "summary")]
    pub kind: String,
    pub title: Option<String>,
    pub body: String,
    /// Needed when the draft was built with private memory and others will read this text.
    #[serde(default)]
    pub consent: bool,
}

fn summary() -> String {
    "summary".into()
}

#[derive(Clone, FromRow)]
struct Source {
    project_id: Uuid,
    commit_sha: String,
    team_id: Option<Uuid>,
    group_id: Option<Uuid>,
    used_team: bool,
    used_group: bool,
    used_private: bool,
}

impl Source {
    /// A summary may go to the audience the draft was built for, or to a smaller one.
    fn origin(&self, task: Uuid, place: &Place, consent: bool) -> Result<Origin, Error> {
        let mut origin = Origin {
            task: Some(task),
            commit: Some(self.commit_sha.clone()),
            ..Origin::default()
        };
        if place.scope == "individual" {
            origin.team = (self.used_team || self.used_group)
                .then_some(self.team_id)
                .flatten();
            origin.group = self.used_group.then_some(self.group_id).flatten();
            return Ok(origin);
        }
        if (self.used_team || self.used_group) && place.team != self.team_id {
            return Err(Error::Blocked(
                "this draft used another team's memory, so its summary cannot go there",
            ));
        }
        if self.used_group && place.group != self.group_id {
            if place.group.is_some() {
                return Err(Error::Blocked(
                    "this draft used another feature group's memory, so its summary cannot go there",
                ));
            }
            origin.team = self.team_id;
            origin.group = self.group_id;
        }
        if self.used_private && !consent {
            return Err(Error::Blocked(
                "this draft used your private memory; confirm that others may read this summary",
            ));
        }
        Ok(origin)
    }
}

impl Store {
    /// Check every destination before anything is written.
    pub async fn check_outcomes(
        &self,
        actor: Principal,
        project: Uuid,
        outcomes: Vec<Outcome>,
    ) -> Result<Vec<CheckedOutcome>, Error> {
        if outcomes.len() > 6 {
            return Err(Error::Invalid("save at most six summaries at once"));
        }
        let mut checked = Vec::with_capacity(outcomes.len());
        for outcome in outcomes {
            prose(&outcome.body, 3000)?;
            let place = self
                .place(
                    actor,
                    project,
                    &outcome.scope,
                    outcome.team_id,
                    outcome.group_id,
                )
                .await?;
            checked.push(CheckedOutcome { outcome, place });
        }
        Ok(checked)
    }

    /// Runs inside the transaction that accepts the task, or after it for a later summary.
    pub async fn save_outcomes(
        tx: &mut Transaction<'_, Postgres>,
        actor: Principal,
        task: Uuid,
        outcomes: Vec<CheckedOutcome>,
    ) -> Result<Vec<Uuid>, Error> {
        let source: Source = sqlx::query_as(
            "SELECT t.project_id,t.commit_sha,t.team_id,t.group_id,t.used_team,t.used_group,t.used_private FROM agent_tasks t
             JOIN projects p ON (p.org_id,p.id,p.current_commit)=(t.org_id,t.project_id,t.commit_sha)
             WHERE t.org_id=$1 AND t.id=$2 AND t.owner_id=$3 AND t.state='accepted' FOR UPDATE OF t",
        )
        .bind(actor.org_id)
        .bind(task)
        .bind(actor.user_id)
        .fetch_optional(&mut **tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::Conflict)?;
        let mut ids = Vec::with_capacity(outcomes.len());
        for CheckedOutcome { outcome, place } in outcomes {
            let origin = source.origin(task, &place, outcome.consent)?;
            let title = outcome
                .title
                .clone()
                .unwrap_or_else(|| format!("Outcome of task {}", &task.to_string()[..8]));
            let existing: Option<(Uuid, i32)> = sqlx::query_as(
                "SELECT id,latest_version FROM memory_documents WHERE org_id=$1 AND source_task=$2 AND scope=$3
                 AND source_document IS NULL AND state='active' AND COALESCE(group_id,team_id,owner_id)=$4",
            )
            .bind(actor.org_id)
            .bind(task)
            .bind(&place.scope)
            .bind(place.group.or(place.team).unwrap_or(actor.user_id))
            .fetch_optional(&mut **tx)
            .await
            .map_err(database_error)?;
            if let Some((id, expected)) = existing {
                let version = NewVersion {
                    expected,
                    title,
                    body: outcome.body,
                    change_note: None,
                    submit: true,
                };
                successor(tx, actor, id, version).await?;
                ids.push(id);
                continue;
            }
            let new = NewDocument {
                scope: place.scope.clone(),
                team_id: place.team,
                group_id: place.group,
                kind: outcome.kind,
                title,
                body: outcome.body,
                applies: "any".into(),
                commit_sha: None,
                branch: None,
                data_class: None,
                retain_days: None,
                submit: true,
            };
            ids.push(insert_document(tx, actor, source.project_id, &place, &new, origin).await?);
        }
        Ok(ids)
    }

    /// The feed older clients read: summaries of tasks at the current commit.
    pub async fn decision_notes(
        &self,
        actor: Principal,
        project: Uuid,
        query: &str,
    ) -> Result<Vec<Value>, Error> {
        self.project(actor, project).await?;
        let rows: Vec<Json<Value>> = sqlx::query_scalar(
            "SELECT jsonb_build_object('scope',d.scope,'task',d.source_task,'group_id',d.group_id,'body',v.body,'commit',p.current_commit,
              'updated',v.created_at,'document',d.id)
             FROM memory_documents d JOIN memory_versions v ON (v.org_id,v.document_id,v.version)=(d.org_id,d.id,d.current_version)
             JOIN projects p ON (p.org_id,p.id,p.current_commit)=(d.org_id,d.project_id,d.commit_sha)
             WHERE d.org_id=$1 AND d.project_id=$2 AND d.source_task IS NOT NULL AND d.state='active' AND memory_document_reader(d,$3)
             AND ($4='' OR strpos(lower(v.body),lower($4))>0 OR to_tsvector('simple',v.body) @@ plainto_tsquery('simple',$4))
             ORDER BY ts_rank(to_tsvector('simple',v.body),plainto_tsquery('simple',$4)) DESC,v.created_at DESC,d.id LIMIT 40",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(actor.user_id)
        .bind(query)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        Ok(rows.into_iter().map(|row| row.0).collect())
    }

    /// The older withdrawal route names the task and audience instead of the document.
    pub async fn withdraw_note(
        &self,
        actor: Principal,
        task: Uuid,
        scope: &str,
        group: Option<Uuid>,
    ) -> Result<(), Error> {
        let id: Uuid = sqlx::query_scalar(
            "SELECT id FROM memory_documents WHERE org_id=$1 AND source_task=$2 AND scope=$3 AND created_by=$4
             AND state='active' AND source_document IS NULL AND ($3<>'group' OR group_id=$5) LIMIT 1",
        )
        .bind(actor.org_id)
        .bind(task)
        .bind(scope)
        .bind(actor.user_id)
        .bind(group)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        self.withdraw_document(actor, id).await
    }
}

pub struct CheckedOutcome {
    outcome: Outcome,
    place: Place,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn summaries_follow_what_the_draft_was_built_from() {
        let source = Source {
            project_id: Uuid::nil(),
            commit_sha: "a".repeat(40),
            team_id: Some(Uuid::from_u128(1)),
            group_id: Some(Uuid::from_u128(2)),
            used_team: true,
            used_group: true,
            used_private: true,
        };
        let place = |scope: &str, team: Option<u128>, group: Option<u128>| Place {
            scope: scope.into(),
            team: team.map(Uuid::from_u128),
            group: group.map(Uuid::from_u128),
        };
        let own = source
            .origin(Uuid::nil(), &place("individual", None, None), false)
            .unwrap();
        assert_eq!((own.team, own.group), (source.team_id, source.group_id));
        let team = place("team", Some(1), None);
        assert!(source.origin(Uuid::nil(), &team, false).is_err());
        assert_eq!(
            source.origin(Uuid::nil(), &team, true).unwrap().group,
            source.group_id
        );
        for wrong in [
            place("team", Some(3), None),
            place("group", Some(1), Some(4)),
        ] {
            assert!(source.origin(Uuid::nil(), &wrong, true).is_err());
        }
        let same = place("group", Some(1), Some(2));
        assert!(source
            .origin(Uuid::nil(), &same, true)
            .unwrap()
            .group
            .is_none());
    }
}
