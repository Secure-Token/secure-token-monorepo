//! Organization, team, project, group, key, policy and funding administration.
use super::*;

type Tx<'a> = Transaction<'a, Postgres>;

/// Trim, bound and redact a short label that other members will read.
pub(crate) fn text(value: &str, limit: usize) -> Result<String, Error> {
    let value = value.trim();
    if value.is_empty() || value.chars().count() > limit || value.chars().any(char::is_control) {
        return Err(Error::Invalid("text is empty, too long or not printable"));
    }
    let mut clean = json!(value);
    st_core::redact(&mut clean);
    if clean != value {
        return Err(Error::Invalid("remove sensitive information before saving"));
    }
    Ok(value.to_owned())
}

pub(crate) fn admin_only(actor: Principal) -> Result<(), Error> {
    if actor.role == Role::OrgAdmin {
        Ok(())
    } else {
        Err(Error::Forbidden)
    }
}

/// Every administrative change takes this lock first, so guards such as "last administrator" cannot race.
/// The caller's own rights are read again under the lock.
pub(crate) async fn lock_admin(tx: &mut Tx<'_>, actor: Principal) -> Result<(), Error> {
    admin_only(actor)?;
    sqlx::query("SELECT id FROM organizations WHERE id=$1 FOR UPDATE")
        .bind(actor.org_id)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    let current: Option<String> = sqlx::query_scalar(
        "SELECT role FROM memberships WHERE org_id=$1 AND user_id=$2 AND disabled_at IS NULL",
    )
    .bind(actor.org_id)
    .bind(actor.user_id)
    .fetch_optional(&mut **tx)
    .await
    .map_err(database_error)?;
    if current.as_deref() == Some("org_admin") {
        Ok(())
    } else {
        Err(Error::Forbidden)
    }
}

pub(crate) async fn active_member(tx: &mut Tx<'_>, org: Uuid, user: Uuid) -> Result<(), Error> {
    let found: Option<Uuid> = sqlx::query_scalar(
        "SELECT user_id FROM memberships WHERE org_id=$1 AND user_id=$2 AND disabled_at IS NULL FOR SHARE",
    )
    .bind(org)
    .bind(user)
    .fetch_optional(&mut **tx)
    .await
    .map_err(database_error)?;
    found.map(|_| ()).ok_or(Error::NotFound)
}

pub(crate) async fn grant_project(
    tx: &mut Tx<'_>,
    org: Uuid,
    team: Uuid,
    project: Uuid,
    user: Uuid,
) -> Result<(), Error> {
    sqlx::query(
        "INSERT INTO team_members (org_id,team_id,user_id) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
    )
    .bind(org)
    .bind(team)
    .bind(user)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    sqlx::query(
        "INSERT INTO project_members (org_id,project_id,user_id) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
    )
    .bind(org)
    .bind(project)
    .bind(user)
    .execute(&mut **tx)
    .await
    .map_err(database_error)?;
    Ok(())
}

/// Projects whose only active administrator is this user. Removing that user would strand them.
async fn sole_admin(
    tx: &mut Tx<'_>,
    org: Uuid,
    user: Uuid,
    team: Option<Uuid>,
    project: Option<Uuid>,
) -> Result<bool, Error> {
    sqlx::query_scalar(&format!(
        "SELECT EXISTS(SELECT 1 FROM project_members m JOIN memberships a USING (org_id,user_id)
           JOIN projects p ON (p.org_id,p.id)=(m.org_id,m.project_id)
           WHERE m.org_id=$1 AND m.user_id=$2 AND a.role='org_admin'
           AND ($3::uuid IS NULL OR (EXISTS(SELECT 1 FROM project_teams l WHERE (l.org_id,l.project_id,l.team_id)=(p.org_id,p.id,$3))
             AND NOT {})) AND ($4::uuid IS NULL OR p.id=$4)
           AND NOT EXISTS(SELECT 1 FROM project_members o JOIN memberships b USING (org_id,user_id)
             WHERE (o.org_id,o.project_id)=(m.org_id,m.project_id) AND o.user_id<>$2
             AND b.role='org_admin' AND b.disabled_at IS NULL))",
        memory::OTHER_TEAM
    ))
    .bind(org)
    .bind(user)
    .bind(team)
    .bind(project)
    .fetch_one(&mut **tx)
    .await
    .map_err(database_error)
}

const STRANDED: Error =
    Error::Blocked("a project would have no administrator; add another administrator to it first");

#[derive(Debug, Deserialize)]
pub struct MemberChange {
    pub display_name: Option<String>,
    pub contact: Option<String>,
    pub role: Option<Role>,
    pub active: Option<bool>,
}

#[derive(Debug, Deserialize)]
pub struct ProjectChange {
    pub name: Option<String>,
    pub repository_url: Option<String>,
    pub default_branch: Option<String>,
    pub daily_budget: Option<i64>,
    #[serde(default)]
    pub clear_daily_budget: bool,
}

#[derive(Debug, Deserialize)]
pub struct ModelChange {
    pub enabled: Option<bool>,
    pub priority: Option<i32>,
    pub quality: Option<f64>,
    pub cost_per_million: Option<i64>,
    pub task_tags: Option<Vec<String>>,
    /// The model's working context in tokens, when known.
    pub context_tokens: Option<i32>,
}

#[derive(Debug, Deserialize)]
pub struct PolicyChange {
    pub rpm: Option<i32>,
    pub daily_budget: Option<i64>,
    pub user_daily_budget: Option<i64>,
    pub claim_cap: Option<i64>,
    pub monthly_claim_cap: Option<i64>,
    pub projected_payout: Option<i64>,
    /// `off`, `verified` or `comparison`.
    pub auto_refund: Option<String>,
    pub auto_refund_daily: Option<i64>,
    pub reason: String,
}

#[derive(Debug, Deserialize)]
pub struct Funding {
    /// `wallet` needs a user. `reserve` does not.
    pub target: String,
    pub user_id: Option<Uuid>,
    /// Positive moves units from the funding account to the target. Negative returns them.
    pub amount: i64,
    pub reason: String,
    pub idempotency_key: Uuid,
}

impl Store {
    pub async fn update_member(
        &self,
        actor: Principal,
        user: Uuid,
        change: MemberChange,
    ) -> Result<(), Error> {
        // A person may set their own display name. Everything else is administration.
        let own_name = actor.user_id == user && change.role.is_none() && change.active.is_none();
        let name = change.display_name.as_deref().map(|v| text(v, 120));
        let name = name.transpose()?;
        let contact = change
            .contact
            .as_deref()
            .map(|v| text(v, 254))
            .transpose()?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        if !own_name {
            lock_admin(&mut tx, actor).await?;
        }
        let current: Option<(String, bool)> = sqlx::query_as(
            "SELECT role,disabled_at IS NULL FROM memberships WHERE org_id=$1 AND user_id=$2 FOR UPDATE",
        )
        .bind(actor.org_id)
        .bind(user)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        let (role, active) = current.ok_or(Error::NotFound)?;
        let next_role = match change.role {
            Some(next) => role_name(next),
            None => role.as_str(),
        };
        let next_active = change.active.unwrap_or(active);
        let loses_admin =
            role == "org_admin" && active && (next_role != "org_admin" || !next_active);
        if loses_admin {
            let others: bool = sqlx::query_scalar(
                "SELECT EXISTS(SELECT 1 FROM memberships WHERE org_id=$1 AND user_id<>$2
                 AND role='org_admin' AND disabled_at IS NULL)",
            )
            .bind(actor.org_id)
            .bind(user)
            .fetch_one(&mut *tx)
            .await
            .map_err(database_error)?;
            if !others {
                return Err(Error::Blocked(
                    "this is the last active administrator; promote someone else first",
                ));
            }
            if sole_admin(&mut tx, actor.org_id, user, None, None).await? {
                return Err(STRANDED);
            }
        }
        sqlx::query(
            "UPDATE memberships SET role=$3,display_name=COALESCE($4,display_name),contact=COALESCE($5,contact),
             disabled_at=CASE WHEN $6 THEN NULL ELSE COALESCE(disabled_at,now()) END
             WHERE org_id=$1 AND user_id=$2",
        )
        .bind(actor.org_id)
        .bind(user)
        .bind(next_role)
        .bind(&name)
        .bind(contact)
        .bind(next_active)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if active && !next_active {
            // Access ends now. The membership row stays so past usage keeps its owner.
            for sql in [
                "UPDATE api_keys SET revoked_at=now() WHERE org_id=$1 AND user_id=$2 AND revoked_at IS NULL",
                "DELETE FROM project_members WHERE org_id=$1 AND user_id=$2",
                "DELETE FROM team_members WHERE org_id=$1 AND user_id=$2",
            ] {
                sqlx::query(sql)
                    .bind(actor.org_id)
                    .bind(user)
                    .execute(&mut *tx)
                    .await
                    .map_err(database_error)?;
            }
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"member.updated","actor":actor.user_id,"user":user,"role_from":role,
                "role":next_role,"active_from":active,"active":next_active,"renamed":name.is_some()}),
        )
        .await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn create_team(&self, actor: Principal, name: &str) -> Result<Uuid, Error> {
        let name = text(name, 120)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let id = Uuid::new_v4();
        sqlx::query("INSERT INTO teams (org_id,id,name) VALUES ($1,$2,$3)")
            .bind(actor.org_id)
            .bind(id)
            .bind(&name)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"team.created","team":id,"name":name,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    pub async fn rename_team(&self, actor: Principal, team: Uuid, name: &str) -> Result<(), Error> {
        let name = text(name, 120)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let changed = sqlx::query("UPDATE teams SET name=$3 WHERE org_id=$1 AND id=$2")
            .bind(actor.org_id)
            .bind(team)
            .bind(&name)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        if changed.rows_affected() == 0 {
            return Err(Error::NotFound);
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"team.renamed","team":team,"name":name,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn set_team_member(
        &self,
        actor: Principal,
        team: Uuid,
        user: Uuid,
        role: &str,
    ) -> Result<(), Error> {
        if !matches!(role, "viewer" | "member" | "lead") {
            return Err(Error::Invalid("team role must be viewer, member or lead"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        active_member(&mut tx, actor.org_id, user).await?;
        sqlx::query(
            "INSERT INTO team_members (org_id,team_id,user_id,role) VALUES ($1,$2,$3,$4)
             ON CONFLICT (org_id,team_id,user_id) DO UPDATE SET role=excluded.role",
        )
        .bind(actor.org_id)
        .bind(team)
        .bind(user)
        .bind(role)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(&mut tx, actor.org_id, json!({"event":"team.member_set","team":team,"user":user,"role":role,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    /// Leaving a team also ends access to every project reached only through it.
    pub async fn remove_team_member(
        &self,
        actor: Principal,
        team: Uuid,
        user: Uuid,
    ) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        if sole_admin(&mut tx, actor.org_id, user, Some(team), None).await? {
            return Err(STRANDED);
        }
        let projects = sqlx::query(&format!(
            "DELETE FROM project_members m USING project_teams l WHERE m.org_id=$1 AND m.user_id=$2
             AND (l.org_id,l.project_id)=(m.org_id,m.project_id) AND l.team_id=$3 AND NOT {}",
            memory::OTHER_TEAM
        ))
        .bind(actor.org_id)
        .bind(user)
        .bind(team)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?
        .rows_affected();
        // Someone who stays through another team still leaves this team's feature groups.
        sqlx::query(
            "DELETE FROM feature_members f USING feature_groups g WHERE f.org_id=$1 AND f.user_id=$2
             AND (g.org_id,g.project_id,g.id)=(f.org_id,f.project_id,f.group_id) AND g.team_id=$3",
        )
        .bind(actor.org_id)
        .bind(user)
        .bind(team)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        let removed =
            sqlx::query("DELETE FROM team_members WHERE org_id=$1 AND team_id=$2 AND user_id=$3")
                .bind(actor.org_id)
                .bind(team)
                .bind(user)
                .execute(&mut *tx)
                .await
                .map_err(database_error)?
                .rows_affected();
        if removed == 0 {
            return Err(Error::NotFound);
        }
        audit(&mut tx, actor.org_id, json!({"event":"team.member_removed","team":team,"user":user,"projects_removed":projects,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn update_project(
        &self,
        actor: Principal,
        project: Uuid,
        change: ProjectChange,
    ) -> Result<(), Error> {
        admin_only(actor)?;
        self.project(actor, project).await?;
        let name = change.name.as_deref().map(|v| text(v, 120)).transpose()?;
        let url = change
            .repository_url
            .as_deref()
            .map(repository)
            .transpose()?;
        let branch = change
            .default_branch
            .as_deref()
            .map(|v| text(v, 255))
            .transpose()?;
        if change.daily_budget.is_some_and(|value| value < 0) {
            return Err(Error::Invalid("daily budget must be nonnegative"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let state: Json<Value> = sqlx::query_scalar(
            "UPDATE projects SET name=COALESCE($3,name),repository_url=COALESCE($4,repository_url),
             default_branch=COALESCE($5,default_branch),
             daily_budget=CASE WHEN $7 THEN NULL ELSE COALESCE($6,daily_budget) END
             WHERE org_id=$1 AND id=$2 RETURNING jsonb_build_object('name',name,
             'repository_url',repository_url,'default_branch',default_branch,'daily_budget',daily_budget)",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(name)
        .bind(url)
        .bind(branch)
        .bind(change.daily_budget)
        .bind(change.clear_daily_budget)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        audit(&mut tx, actor.org_id, json!({"event":"project.updated","project":project,"now":state.0,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn remove_project_member(
        &self,
        actor: Principal,
        project: Uuid,
        user: Uuid,
    ) -> Result<(), Error> {
        admin_only(actor)?;
        self.project(actor, project).await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        if sole_admin(&mut tx, actor.org_id, user, None, Some(project)).await? {
            return Err(STRANDED);
        }
        // Feature-group membership follows through the existing cascade.
        let removed = sqlx::query(
            "DELETE FROM project_members WHERE org_id=$1 AND project_id=$2 AND user_id=$3",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(user)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if removed.rows_affected() == 0 {
            return Err(Error::NotFound);
        }
        audit(&mut tx, actor.org_id, json!({"event":"project.member_removed","project":project,"user":user,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    /// Create a group when `group` is unset, otherwise rename it.
    pub async fn save_group(
        &self,
        actor: Principal,
        project: Uuid,
        group: Option<Uuid>,
        name: &str,
        team: Option<Uuid>,
    ) -> Result<Uuid, Error> {
        admin_only(actor)?;
        // A group belongs to the team it is created in. The database refuses a team outside the project.
        let team = team.unwrap_or(self.project(actor, project).await?.team_id);
        let name = text(name, 120)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let id = group.unwrap_or_else(Uuid::new_v4);
        let sql = if group.is_some() {
            "UPDATE feature_groups SET name=$4 WHERE org_id=$1 AND project_id=$2 AND id=$3 AND $5::uuid IS NOT NULL"
        } else {
            "INSERT INTO feature_groups (org_id,project_id,id,name,team_id) SELECT $1,$2,$3,$4,l.team_id FROM project_teams l
             WHERE l.org_id=$1 AND l.project_id=$2 AND l.team_id=$5 AND l.revoked_at IS NULL"
        };
        let changed = sqlx::query(sql)
            .bind(actor.org_id)
            .bind(project)
            .bind(id)
            .bind(&name)
            .bind(team)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        if changed.rows_affected() == 0 {
            return Err(Error::NotFound);
        }
        audit(&mut tx, actor.org_id, json!({"event":"group.saved","project":project,"group":id,"name":name,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    pub async fn set_group_member(
        &self,
        actor: Principal,
        project: Uuid,
        group: Uuid,
        user: Uuid,
        active: bool,
    ) -> Result<bool, Error> {
        admin_only(actor)?;
        self.project(actor, project).await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        if active {
            // Older clients choose a group ID directly. Record it so the group has an editable name.
            sqlx::query(
                "INSERT INTO feature_groups (org_id,project_id,id,name,team_id)
                 SELECT org_id,id,$3,'Group '||left($3::text,8),team_id FROM projects WHERE org_id=$1 AND id=$2 ON CONFLICT DO NOTHING",
            )
            .bind(actor.org_id)
            .bind(project)
            .bind(group)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        }
        let sql = if active {
            "INSERT INTO feature_members (org_id,project_id,group_id,user_id)
             SELECT m.org_id,m.project_id,$3,m.user_id FROM project_members m JOIN feature_groups g ON (g.org_id,g.project_id,g.id)=(m.org_id,m.project_id,$3)
             JOIN team_members t ON (t.org_id,t.team_id,t.user_id)=(g.org_id,g.team_id,m.user_id)
             WHERE m.org_id=$1 AND m.project_id=$2 AND m.user_id=$4 ON CONFLICT DO NOTHING"
        } else {
            "DELETE FROM feature_members WHERE org_id=$1 AND project_id=$2 AND group_id=$3 AND user_id=$4"
        };
        let changed = sqlx::query(sql)
            .bind(actor.org_id)
            .bind(project)
            .bind(group)
            .bind(user)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?
            .rows_affected()
            == 1;
        if changed {
            audit(&mut tx, actor.org_id, json!({"event":"group.member_set","project":project,"group":group,"user":user,"active":active,"actor":actor.user_id})).await?;
        }
        tx.commit().await.map_err(database_error)?;
        Ok(changed)
    }

    pub async fn update_key(
        &self,
        actor: Principal,
        key: Uuid,
        label: Option<&str>,
        rpm: Option<i32>,
    ) -> Result<(), Error> {
        if rpm.is_some() {
            admin_only(actor)?;
        }
        if rpm.is_some_and(|value| !(1..=100_000).contains(&value)) {
            return Err(Error::Invalid("requests per minute must be 1-100000"));
        }
        let label = label.map(|v| text(v, 80)).transpose()?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let changed = sqlx::query(
            "UPDATE api_keys SET label=COALESCE($5,label),rpm=COALESCE($6,rpm)
             WHERE org_id=$1 AND id=$2 AND (user_id=$3 OR $4) AND revoked_at IS NULL",
        )
        .bind(actor.org_id)
        .bind(key)
        .bind(actor.user_id)
        .bind(actor.role == Role::OrgAdmin)
        .bind(label)
        .bind(rpm)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if changed.rows_affected() == 0 {
            return Err(Error::NotFound);
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"key.updated","key_id":key,"rpm":rpm,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn update_model(
        &self,
        actor: Principal,
        server: Uuid,
        alias: &str,
        change: ModelChange,
    ) -> Result<(), Error> {
        if change.cost_per_million.is_some_and(|v| v < 0)
            || change.quality.is_some_and(|v| !(0.0..=1.0).contains(&v))
        {
            return Err(Error::Invalid("invalid model rate or quality"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let state: Json<Value> = sqlx::query_scalar(
            "UPDATE models SET enabled=COALESCE($4,enabled),priority=COALESCE($5,priority),
             quality=COALESCE($6,quality),cost_per_million=COALESCE($7,cost_per_million),
             task_tags=COALESCE($8,task_tags),context_tokens=COALESCE($9,context_tokens) WHERE org_id=$1 AND server_id=$2 AND alias=$3
             RETURNING jsonb_build_object('enabled',enabled,'priority',priority,'quality',quality,
             'cost_per_million',cost_per_million,'task_tags',task_tags,'context_tokens',context_tokens)",
        )
        .bind(actor.org_id)
        .bind(server)
        .bind(alias)
        .bind(change.enabled)
        .bind(change.priority)
        .bind(change.quality)
        .bind(change.cost_per_million)
        .bind(change.task_tags)
        .bind(change.context_tokens)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        audit(&mut tx, actor.org_id, json!({"event":"model.updated","server":server,"alias":alias,"now":state.0,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn update_policy(
        &self,
        actor: Principal,
        change: PolicyChange,
    ) -> Result<Value, Error> {
        let reason = text(&change.reason, 500)?;
        if change.rpm.is_some_and(|v| v <= 0)
            || [
                change.daily_budget,
                change.user_daily_budget,
                change.claim_cap,
                change.monthly_claim_cap,
                change.projected_payout,
                change.auto_refund_daily,
            ]
            .into_iter()
            .flatten()
            .any(|v| v < 0)
        {
            return Err(Error::Invalid(
                "limits must be nonnegative and the rate at least 1",
            ));
        }
        if change
            .auto_refund
            .as_deref()
            .is_some_and(|mode| !matches!(mode, "off" | "verified" | "comparison"))
        {
            return Err(Error::Invalid(
                "automatic refunds must be off, verified or comparison",
            ));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let before = policy(&mut tx, actor.org_id).await?;
        sqlx::query(
            "UPDATE organizations SET rpm=COALESCE($2,rpm),daily_budget=COALESCE($3,daily_budget),
             user_daily_budget=COALESCE($4,user_daily_budget),claim_cap=COALESCE($5,claim_cap),
             monthly_claim_cap=COALESCE($6,monthly_claim_cap),projected_payout=COALESCE($7,projected_payout),
             auto_refund=COALESCE($8,auto_refund),auto_refund_daily=COALESCE($9,auto_refund_daily)
             WHERE id=$1",
        )
        .bind(actor.org_id)
        .bind(change.rpm)
        .bind(change.daily_budget)
        .bind(change.user_daily_budget)
        .bind(change.claim_cap)
        .bind(change.monthly_claim_cap)
        .bind(change.projected_payout)
        .bind(change.auto_refund)
        .bind(change.auto_refund_daily)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        let after = policy(&mut tx, actor.org_id).await?;
        audit(&mut tx, actor.org_id, json!({"event":"policy.updated","actor":actor.user_id,"before":before,"after":after,"reason":reason})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(after)
    }

    /// Move simulated units through the journal. A balance is never written directly.
    pub async fn fund(&self, actor: Principal, request: Funding) -> Result<Value, Error> {
        let reason = text(&request.reason, 500)?;
        if request.amount == 0 || request.amount.unsigned_abs() > 1_000_000_000_000 {
            return Err(Error::Invalid("amount must be nonzero and within bounds"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let target = match (request.target.as_str(), request.user_id) {
            ("wallet", Some(user)) => {
                active_member(&mut tx, actor.org_id, user).await?;
                account(&mut tx, actor.org_id, "wallet", Some(user)).await?
            }
            ("reserve", None) => account(&mut tx, actor.org_id, "reserve", None).await?,
            _ => return Err(Error::Invalid("choose a member wallet or the reserve")),
        };
        let funding = account(&mut tx, actor.org_id, "funding", None).await?;
        let (from, to) = if request.amount > 0 {
            (funding.id, target.id)
        } else {
            (target.id, funding.id)
        };
        let amount = request.amount.abs();
        let key = format!("funding:{}", request.idempotency_key);
        let earlier: Option<(Uuid, Uuid, i64)> = sqlx::query_as(
            "SELECT debit_account,credit_account,amount FROM journal WHERE org_id=$1 AND event_key=$2",
        )
        .bind(actor.org_id)
        .bind(&key)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if let Some(earlier) = earlier {
            return if earlier == (from, to, amount) {
                Ok(json!({"event_key":key,"replayed":true,"balance":target.balance}))
            } else {
                Err(Error::Conflict)
            };
        }
        if request.amount < 0 {
            // Units already promised to running requests cannot be withdrawn.
            let pending: i64 = match request.user_id {
                Some(user) => sqlx::query_scalar(
                    "SELECT COALESCE(sum(reserved),0)::bigint FROM requests
                     WHERE org_id=$1 AND user_id=$2 AND status='pending'",
                )
                .bind(actor.org_id)
                .bind(user)
                .fetch_one(&mut *tx)
                .await
                .map_err(database_error)?,
                None => 0,
            };
            if target.balance - pending < amount {
                return Err(Error::Blocked(
                    "the balance left after pending reservations does not cover this withdrawal",
                ));
            }
        }
        transfer(&mut tx, actor.org_id, &key, from, to, amount).await?;
        audit(&mut tx, actor.org_id, json!({"event":"funds.moved","target":request.target,"user":request.user_id,"amount":request.amount,"event_key":key,"reason":reason,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(json!({"event_key":key,"replayed":false,"balance":target.balance + request.amount}))
    }

    /// Tombstone a project record. Searches read the canonical row, so it stops matching at once.
    pub async fn retire_memory(
        &self,
        actor: Principal,
        project: Uuid,
        record: Uuid,
    ) -> Result<String, Error> {
        admin_only(actor)?;
        self.project(actor, project).await?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let kind: String = sqlx::query_scalar(
            "UPDATE memory_records SET tombstoned_at=now() WHERE org_id=$1 AND project_id=$2 AND id=$3
             AND tombstoned_at IS NULL RETURNING kind",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(record)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        // A saved response may have been generated from this record, so none in the project is reused.
        let responses = sqlx::query(
            "UPDATE response_cache SET invalidated_at=now()
             WHERE org_id=$1 AND project_id=$2 AND invalidated_at IS NULL",
        )
        .bind(actor.org_id)
        .bind(project)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?
        .rows_affected();
        memory::touch(&mut tx, actor.org_id, project).await?;
        audit(&mut tx, actor.org_id, json!({"event":"memory.retired","project":project,"record":record,"responses_invalidated":responses,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(kind)
    }

    pub async fn heartbeat(&self, instance: Uuid, runner_mode: &str) -> Result<(), Error> {
        sqlx::query(
            "INSERT INTO worker_heartbeats (instance,runner_mode) VALUES ($1,$2)
             ON CONFLICT (instance) DO UPDATE SET seen_at=now(),runner_mode=excluded.runner_mode",
        )
        .bind(instance)
        .bind(runner_mode)
        .execute(&self.0)
        .await
        .map_err(database_error)?;
        sqlx::query("DELETE FROM worker_heartbeats WHERE seen_at<now()-interval '1 day'")
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }
}

pub(crate) async fn policy(tx: &mut Tx<'_>, org: Uuid) -> Result<Value, Error> {
    let row: Json<Value> = sqlx::query_scalar(
        "SELECT jsonb_build_object('rpm',rpm,'daily_budget',daily_budget,'user_daily_budget',user_daily_budget,
         'claim_cap',claim_cap,'monthly_claim_cap',monthly_claim_cap,'projected_payout',projected_payout,
         'auto_refund',auto_refund,'auto_refund_daily',auto_refund_daily)
         FROM organizations WHERE id=$1",
    )
    .bind(org)
    .fetch_one(&mut **tx)
    .await
    .map_err(database_error)?;
    Ok(row.0)
}

fn repository(value: &str) -> Result<String, Error> {
    let value = value.trim();
    let rest = value.strip_prefix("https://").unwrap_or_default();
    if rest.is_empty()
        || value.len() > 512
        || rest.contains(['@', '?', '#'])
        || rest.contains(char::is_whitespace)
    {
        return Err(Error::Invalid(
            "repository must be an https URL without credentials or a query",
        ));
    }
    Ok(value.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels_and_repositories_reject_secrets() {
        assert_eq!(text("  Payments ", 20).unwrap(), "Payments");
        assert!(text(" ", 20).is_err());
        assert!(text("a\nb", 20).is_err());
        assert!(text(&format!("key {}", token()), 200).is_err());
        assert!(repository("https://github.com/acme/app").is_ok());
        for bad in [
            "http://github.com/a",
            "https://user:pw@github.com/a",
            "https://x/a?token=1",
            "https://",
        ] {
            assert!(repository(bad).is_err(), "{bad}");
        }
    }
}
