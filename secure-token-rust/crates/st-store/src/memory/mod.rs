//! Team, feature-group and personal memory. PostgreSQL holds the text and decides who may read it.
//! Vectors, caches and prepared context are copies, and each use is checked here again.
use super::*;

mod documents;
mod jobs;
mod outcomes;
mod projections;
mod search;

pub use documents::{DocumentFilter, NewDocument, NewVersion, Publication, Review};
pub use jobs::{DocumentPoints, Job, Point};
pub use outcomes::{CheckedOutcome, Outcome};
pub use projections::{Extract, ProjectionFile, ProjectionStart, RepositoryEvent};
pub use search::{Guide, ManifestRow, Passage, RecordHit, Withheld};

pub(crate) type Tx<'a> = Transaction<'a, Postgres>;

/// Kinds that need a second look before agents rely on them in a team or a group.
pub const REVIEWED: [&str; 7] = [
    "frd",
    "prd",
    "sdd",
    "plan",
    "architecture",
    "decision",
    "milestone",
];

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct GroupReach {
    pub id: Uuid,
    pub name: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct TeamReach {
    pub id: Uuid,
    pub name: String,
    pub role: String,
    pub groups: Vec<GroupReach>,
}

/// Everything one person can read in one project right now.
#[derive(Clone, Debug, Serialize, FromRow)]
pub struct Reach {
    pub project_id: Uuid,
    pub owning_team: Uuid,
    pub project: String,
    pub repository_url: Option<String>,
    pub branch: Option<String>,
    pub commit_sha: String,
    pub epoch: i64,
    pub synced_at: Option<DateTime<Utc>>,
    pub teams: Json<Vec<TeamReach>>,
}

/// The scopes selected for one search or one run, already checked.
#[derive(Clone, Debug, Serialize)]
pub struct Access {
    pub org_id: Uuid,
    pub user_id: Uuid,
    pub project_id: Uuid,
    pub owning_team: Uuid,
    pub project: String,
    pub repository_url: Option<String>,
    pub branch: Option<String>,
    pub commit: String,
    pub epoch: i64,
    pub synced_at: Option<DateTime<Utc>>,
    pub team: Option<TeamReach>,
    pub group: Option<GroupReach>,
    pub individual: bool,
    /// Teams the caller could have chosen. More than one with none selected is worth saying.
    pub choices: usize,
    /// Changes when any relationship behind this selection changes.
    pub version: String,
}

#[derive(Clone, Copy, Debug, Default, Deserialize)]
pub struct Selection {
    pub team_id: Option<Uuid>,
    pub group_id: Option<Uuid>,
    #[serde(default)]
    pub individual: bool,
}

impl Reach {
    /// An unknown, unlinked or revoked choice is refused, never replaced by another one.
    pub fn select(self, actor: Principal, choice: Selection) -> Result<Access, Error> {
        let teams = &self.teams.0;
        let team = match (choice.team_id, choice.group_id) {
            (Some(id), _) => Some(teams.iter().find(|t| t.id == id).ok_or(Error::Forbidden)?),
            (None, Some(group)) => Some(
                teams
                    .iter()
                    .find(|t| t.groups.iter().any(|g| g.id == group))
                    .ok_or(Error::Forbidden)?,
            ),
            (None, None) => teams
                .iter()
                .find(|t| t.id == self.owning_team)
                .or_else(|| teams.first().filter(|_| teams.len() == 1)),
        };
        let group = match (team, choice.group_id) {
            (Some(team), Some(id)) => Some(
                team.groups
                    .iter()
                    .find(|g| g.id == id)
                    .ok_or(Error::Forbidden)?,
            ),
            _ => None,
        };
        let version = digest(
            json!([
                actor.org_id,
                actor.user_id,
                self.project_id,
                team.map(|t| (t.id, &t.role)),
                group.map(|g| g.id),
                choice.individual
            ])
            .to_string(),
        );
        Ok(Access {
            org_id: actor.org_id,
            user_id: actor.user_id,
            choices: teams.len(),
            team: team.cloned(),
            group: group.cloned(),
            individual: choice.individual,
            project_id: self.project_id,
            owning_team: self.owning_team,
            project: self.project,
            repository_url: self.repository_url,
            branch: self.branch,
            commit: self.commit_sha,
            epoch: self.epoch,
            synced_at: self.synced_at,
            version,
        })
    }
}

impl Access {
    pub fn selection(&self) -> Selection {
        Selection {
            team_id: self.team.as_ref().map(|t| t.id),
            group_id: self.group.as_ref().map(|g| g.id),
            individual: self.individual,
        }
    }

    /// The keys stored with each vector. A search passes only these, so other scopes never rank.
    pub fn audiences(&self) -> Vec<String> {
        let mut keys = Vec::new();
        if let Some(team) = &self.team {
            keys.push(format!("team:{}", team.id));
        }
        if let Some(group) = &self.group {
            keys.push(format!("group:{}", group.id));
        }
        if self.individual {
            keys.push(format!("individual:{}", self.user_id));
        }
        keys
    }

    pub fn project(&self) -> workspace::Project {
        workspace::Project {
            id: self.project_id,
            team_id: self.owning_team,
            current_commit: self.commit.clone(),
        }
    }
}

impl Store {
    pub async fn memory_reach(&self, actor: Principal, project: Uuid) -> Result<Reach, Error> {
        sqlx::query_as(
            "SELECT p.id AS project_id,p.team_id AS owning_team,p.name AS project,p.repository_url,p.default_branch AS branch,
              p.current_commit AS commit_sha,p.memory_epoch AS epoch,
              (SELECT promoted_at FROM project_projections j WHERE (j.org_id,j.project_id,j.commit_sha)=(p.org_id,p.id,p.current_commit)
                AND j.state='active') AS synced_at,
              (SELECT COALESCE(jsonb_agg(jsonb_build_object('id',t.id,'name',t.name,'role',m.role,'groups',
                  (SELECT COALESCE(jsonb_agg(jsonb_build_object('id',g.id,'name',g.name) ORDER BY g.name,g.id),'[]')
                   FROM feature_groups g JOIN feature_members f ON (f.org_id,f.project_id,f.group_id)=(g.org_id,g.project_id,g.id)
                   WHERE (g.org_id,g.project_id,g.team_id)=(p.org_id,p.id,t.id) AND f.user_id=$3)) ORDER BY t.name,t.id),'[]')
                FROM project_teams l JOIN teams t ON (t.org_id,t.id)=(l.org_id,l.team_id)
                JOIN team_members m ON (m.org_id,m.team_id)=(t.org_id,t.id)
                WHERE (l.org_id,l.project_id)=(p.org_id,p.id) AND l.revoked_at IS NULL AND m.user_id=$3) AS teams
             FROM projects p WHERE p.org_id=$1 AND p.id=$2 AND memory_reader($1,$2,$3,'project',NULL,NULL,NULL)
             AND NOT EXISTS (SELECT 1 FROM api_keys k WHERE k.id=$4 AND k.revoked_at IS NOT NULL)",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(actor.user_id)
        .bind(actor.key_id)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)
    }

    pub async fn access(
        &self,
        actor: Principal,
        project: Uuid,
        choice: Selection,
    ) -> Result<Access, Error> {
        self.memory_reach(actor, project)
            .await?
            .select(actor, choice)
    }

    /// Link another independent team to a project, or end its access. The owning team always stays.
    pub async fn link_team(
        &self,
        actor: Principal,
        project: Uuid,
        team: Uuid,
        linked: bool,
    ) -> Result<(), Error> {
        admin::admin_only(actor)?;
        let owner = self.project(actor, project).await?.team_id;
        if owner == team && !linked {
            return Err(Error::Blocked("the owning team cannot be unlinked"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        admin::lock_admin(&mut tx, actor).await?;
        let sql = if linked {
            "INSERT INTO project_teams (org_id,project_id,team_id) VALUES ($1,$2,$3)
             ON CONFLICT (org_id,project_id,team_id) DO UPDATE SET revoked_at=NULL"
        } else {
            "UPDATE project_teams SET revoked_at=now() WHERE org_id=$1 AND project_id=$2 AND team_id=$3 AND revoked_at IS NULL"
        };
        let changed = sqlx::query(sql)
            .bind(actor.org_id)
            .bind(project)
            .bind(team)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        if changed.rows_affected() == 0 {
            return Err(Error::NotFound);
        }
        if !linked {
            // People who were in the project only through this team leave it.
            sqlx::query(&format!(
                "DELETE FROM project_members m USING project_teams l WHERE m.org_id=$1 AND m.project_id=$2 AND l.org_id=$1
                 AND l.project_id=$2 AND l.team_id=$3 AND EXISTS (SELECT 1 FROM team_members t
                   WHERE (t.org_id,t.team_id,t.user_id)=(m.org_id,$3,m.user_id)) AND NOT {OTHER_TEAM}"
            ))
            .bind(actor.org_id)
            .bind(project)
            .bind(team)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        }
        touch(&mut tx, actor.org_id, project).await?;
        audit(&mut tx, actor.org_id, json!({"event":"project.team_set","project":project,"team":team,"linked":linked,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    /// Once a project follows its integrated branch, only that sync may write project memory.
    pub async fn project_notes_allowed(
        &self,
        actor: Principal,
        project: Uuid,
    ) -> Result<(), Error> {
        let synced: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM project_projections WHERE org_id=$1 AND project_id=$2 AND state='active')",
        )
        .bind(actor.org_id)
        .bind(project)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        if synced {
            return Err(Error::Blocked(
                "project memory comes only from the integrated branch here; save to a team or group instead",
            ));
        }
        Ok(())
    }

    pub async fn bump_memory(&self, org: Uuid, project: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        touch(&mut tx, org, project).await?;
        tx.commit().await.map_err(database_error)
    }

    /// A group's name is given only to its members.
    pub async fn place_names(
        &self,
        actor: Principal,
        project: Uuid,
        team: Option<Uuid>,
        group: Option<Uuid>,
    ) -> Result<(Option<String>, Option<String>), Error> {
        sqlx::query_as(
            "SELECT (SELECT name FROM teams WHERE org_id=$1 AND id=$3),(SELECT name FROM feature_groups WHERE org_id=$1 AND project_id=$2
             AND id=$4 AND memory_reader($1,$2,$5,'group',$3,$4,NULL))",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(team)
        .bind(group)
        .bind(actor.user_id)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn linked_teams(&self, actor: Principal, project: Uuid) -> Result<Vec<Value>, Error> {
        self.project(actor, project).await?;
        let rows: Vec<Json<Value>> = sqlx::query_scalar(
            "SELECT jsonb_build_object('id',t.id,'name',t.name,'owner',t.id=p.team_id,
             'mine',EXISTS(SELECT 1 FROM team_members m WHERE (m.org_id,m.team_id,m.user_id)=(t.org_id,t.id,$3)))
             FROM project_teams l JOIN teams t ON (t.org_id,t.id)=(l.org_id,l.team_id)
             JOIN projects p ON (p.org_id,p.id)=(l.org_id,l.project_id)
             WHERE l.org_id=$1 AND l.project_id=$2 AND l.revoked_at IS NULL ORDER BY t.id<>p.team_id,t.name,t.id",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(actor.user_id)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        Ok(rows.into_iter().map(|row| row.0).collect())
    }
}

/// `m` is a project membership and `$3` a team that is about to stop granting it.
pub(crate) const OTHER_TEAM: &str = "EXISTS (SELECT 1 FROM project_teams o JOIN team_members x
  ON (x.org_id,x.team_id)=(o.org_id,o.team_id) WHERE (o.org_id,o.project_id)=(m.org_id,m.project_id)
  AND o.revoked_at IS NULL AND o.team_id<>$3 AND x.user_id=m.user_id)";

/// Make every cached search in this project a miss.
pub(crate) async fn touch(tx: &mut Tx<'_>, org: Uuid, project: Uuid) -> Result<(), Error> {
    sqlx::query("UPDATE projects SET memory_epoch=memory_epoch+1 WHERE org_id=$1 AND id=$2")
        .bind(org)
        .bind(project)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    Ok(())
}

pub(crate) fn prose(value: &str, limit: usize) -> Result<String, Error> {
    let value = value.trim();
    if value.is_empty() {
        return Err(Error::Invalid("the text is empty"));
    }
    if value.len() > limit {
        return Err(Error::Invalid("the text is longer than allowed here"));
    }
    if value
        .chars()
        .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    {
        return Err(Error::Invalid("only plain text and Markdown are accepted"));
    }
    let mut clean = json!(value);
    st_core::redact(&mut clean);
    if clean != value {
        return Err(Error::Invalid("remove sensitive information before saving"));
    }
    Ok(value.to_owned())
}

/// Paragraph-sized pieces. Each repeats the title, so a piece can be found and understood alone.
pub fn passages(title: &str, body: &str) -> Vec<String> {
    const LIMIT: usize = 1200;
    let mut out: Vec<String> = Vec::new();
    let mut piece = String::new();
    let mut push = |piece: &mut String| {
        if !piece.trim().is_empty() {
            out.push(format!("{title}\n{}", piece.trim()));
        }
        piece.clear();
    };
    for paragraph in body.split("\n\n") {
        if !piece.is_empty() && piece.len() + paragraph.len() + 2 > LIMIT {
            push(&mut piece);
        }
        for word in paragraph.split_inclusive(char::is_whitespace) {
            if piece.len() + word.len() > LIMIT {
                push(&mut piece);
            }
            // One unbroken run longer than a piece, such as a long URL or minified text.
            for c in word.chars() {
                if piece.len() >= LIMIT {
                    push(&mut piece);
                }
                piece.push(c);
            }
        }
        piece.push_str("\n\n");
    }
    push(&mut piece);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    fn actor() -> Principal {
        Principal {
            org_id: Uuid::nil(),
            user_id: Uuid::from_u128(9),
            key_id: Uuid::nil(),
            role: Role::Developer,
        }
    }

    fn reach(teams: Vec<TeamReach>) -> Reach {
        Reach {
            project_id: Uuid::nil(),
            owning_team: Uuid::from_u128(1),
            project: "Payments".into(),
            repository_url: None,
            branch: None,
            commit_sha: "a".repeat(40),
            epoch: 0,
            synced_at: None,
            teams: Json(teams),
        }
    }

    fn team(id: u128, role: &str, groups: &[u128]) -> TeamReach {
        TeamReach {
            id: Uuid::from_u128(id),
            name: format!("T{id}"),
            role: role.into(),
            groups: groups
                .iter()
                .map(|g| GroupReach {
                    id: Uuid::from_u128(*g),
                    name: format!("G{g}"),
                })
                .collect(),
        }
    }

    #[test]
    fn a_choice_is_never_replaced_by_another_one() {
        let two = || vec![team(1, "member", &[7]), team(2, "lead", &[8])];
        let pick = |t: Option<u128>, g: Option<u128>| {
            reach(two()).select(
                actor(),
                Selection {
                    team_id: t.map(Uuid::from_u128),
                    group_id: g.map(Uuid::from_u128),
                    individual: false,
                },
            )
        };
        assert_eq!(
            pick(None, None).unwrap().team.unwrap().id,
            Uuid::from_u128(1)
        );
        assert!(pick(None, None).unwrap().group.is_none());
        assert_eq!(
            pick(None, Some(8)).unwrap().team.unwrap().id,
            Uuid::from_u128(2)
        );
        for (t, g) in [(Some(3), None), (Some(1), Some(8)), (None, Some(9))] {
            assert!(matches!(pick(t, g), Err(Error::Forbidden)));
        }
        // Two linked teams, neither the owner: nothing is guessed.
        let mut other = reach(vec![team(2, "member", &[]), team(3, "member", &[])]);
        let open = other.clone().select(actor(), Selection::default()).unwrap();
        assert!(open.team.is_none());
        assert_eq!(open.choices, 2);
        other.teams.0.pop();
        assert!(other
            .select(actor(), Selection::default())
            .unwrap()
            .team
            .is_some());
    }

    #[test]
    fn permission_version_follows_the_relationship() {
        let version = |role: &str| {
            reach(vec![team(1, role, &[])])
                .select(actor(), Selection::default())
                .unwrap()
                .version
        };
        assert_eq!(version("member"), version("member"));
        assert_ne!(version("member"), version("viewer"));
    }

    #[test]
    fn passages_keep_every_word_within_bounds() {
        let body = format!(
            "First rule.\n\n{}\n\n{}",
            "word ".repeat(700),
            "☀".repeat(900)
        );
        let parts = passages("Plan", &body);
        assert!(parts.len() > 3);
        assert!(parts
            .iter()
            .all(|p| p.starts_with("Plan\n") && p.len() < 1220));
        let joined: String = parts.iter().map(|p| &p[5..]).collect();
        assert_eq!(joined.matches('☀').count(), 900);
        assert_eq!(joined.matches("word").count(), 700);
    }

    #[test]
    fn prose_rejects_binary_and_secrets() {
        assert!(prose("# Plan\n\n- a\tb", 100).is_ok());
        assert!(prose("a\u{0}b", 100).is_err());
        assert!(prose(&"x".repeat(101), 100).is_err());
        assert!(prose(&format!("key {}", token()), 500).is_err());
    }
}
