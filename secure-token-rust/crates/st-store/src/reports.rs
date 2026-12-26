//! Authorized read models for the console. Every query carries its own access condition.
use super::*;

/// Rows this caller may see in organization-wide views: their own, the projects of teams they lead,
/// or everything for an administrator. `$1` is the organization, `$2` the caller, `$3` administrator.
const VISIBLE: &str = "r.org_id=$1 AND ($3 OR r.user_id=$2 OR EXISTS(SELECT 1 FROM projects vp
  JOIN team_members vt ON (vt.org_id,vt.team_id)=(vp.org_id,vp.team_id)
  WHERE vp.org_id=r.org_id AND vp.id=r.project_id AND vt.user_id=$2 AND vt.role='lead'))";

const NAME: &str = "COALESCE(u.display_name,'Unnamed '||left(u.user_id::text,8))";

#[derive(Debug, Default, Deserialize)]
pub struct UsageFilter {
    #[serde(default)]
    pub scope: Scope,
    #[serde(default)]
    pub group_by: Dimension,
    pub from: Option<chrono::NaiveDate>,
    pub to: Option<chrono::NaiveDate>,
    pub team: Option<Uuid>,
    pub project: Option<Uuid>,
    pub member: Option<Uuid>,
    pub key: Option<Uuid>,
    pub model: Option<String>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Scope {
    #[default]
    Mine,
    Permitted,
}

#[derive(Clone, Copy, Debug, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Dimension {
    #[default]
    Day,
    Team,
    Project,
    Member,
    Key,
    Model,
    Task,
    Contract,
}

impl Dimension {
    /// Key and label expressions. A null key means the request carried no such attribution.
    fn columns(self) -> (&'static str, &'static str) {
        match self {
            Self::Day => ("r.day::text", "r.day::text"),
            Self::Team => ("t.id::text", "t.name"),
            Self::Project => ("p.id::text", "p.name"),
            Self::Member => (
                "r.user_id::text",
                "COALESCE(u.display_name,'Unnamed '||left(u.user_id::text,8))",
            ),
            Self::Key => (
                "r.key_id::text",
                "COALESCE(k.label,'Key '||left(k.id::text,8))",
            ),
            Self::Model => ("r.model_alias", "r.model_alias"),
            Self::Task => ("a.id::text", "'Task '||left(a.id::text,8)"),
            Self::Contract => (
                "r.contract_id::text||' v'||r.contract_version",
                "'Contract '||left(r.contract_id::text,8)||' v'||r.contract_version",
            ),
        }
    }
}

#[derive(Debug, Default, Deserialize)]
pub struct RequestFilter {
    #[serde(default)]
    pub scope: Scope,
    pub before: Option<Uuid>,
    pub project: Option<Uuid>,
    pub member: Option<Uuid>,
    pub status: Option<String>,
    pub limit: Option<i64>,
}

#[derive(Debug, Default, Deserialize)]
pub struct MemoryFilter {
    pub before: Option<Uuid>,
    pub kind: Option<String>,
    #[serde(default)]
    pub history: bool,
    pub limit: Option<i64>,
}

fn page(limit: Option<i64>) -> i64 {
    limit.unwrap_or(50).clamp(1, 100)
}

impl Store {
    async fn rows(
        &self,
        query: sqlx::query::QueryScalar<'_, Postgres, Json<Value>, sqlx::postgres::PgArguments>,
    ) -> Result<Vec<Value>, Error> {
        let rows = query.fetch_all(&self.0).await.map_err(database_error)?;
        Ok(rows.into_iter().map(|row| row.0).collect())
    }

    pub async fn profile(&self, actor: Principal) -> Result<Value, Error> {
        let row: Json<Value> = sqlx::query_scalar(
            "SELECT jsonb_build_object('organization',jsonb_build_object('id',o.id,'name',o.name),
             'user',jsonb_build_object('id',m.user_id,'name',m.display_name,'contact',m.contact,'role',m.role),
             'key_id',$3::uuid,
             'leads',(SELECT COALESCE(jsonb_agg(team_id),'[]') FROM team_members WHERE org_id=$1 AND user_id=$2 AND role='lead'))
             FROM memberships m JOIN organizations o ON o.id=m.org_id WHERE m.org_id=$1 AND m.user_id=$2",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(actor.key_id)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        Ok(row.0)
    }

    /// Administrators see everyone. Others see the people in their own teams, without contact details.
    pub async fn list_members(&self, actor: Principal) -> Result<Vec<Value>, Error> {
        self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',u.user_id,'name',{NAME},'named',u.display_name IS NOT NULL,'role',u.role,
             'active',u.disabled_at IS NULL,'created_at',u.created_at,
             'contact',CASE WHEN $3 THEN u.contact END,
             'wallet',CASE WHEN $3 THEN (SELECT balance FROM accounts a WHERE a.org_id=u.org_id AND a.owner_id=u.user_id AND a.kind='wallet') END,
             'keys',CASE WHEN $3 THEN (SELECT count(*) FROM api_keys k WHERE (k.org_id,k.user_id)=(u.org_id,u.user_id) AND k.revoked_at IS NULL) END,
             'teams',(SELECT COALESCE(jsonb_agg(jsonb_build_object('id',t.id,'name',t.name,'role',x.role) ORDER BY t.name),'[]')
               FROM team_members x JOIN teams t ON (t.org_id,t.id)=(x.org_id,x.team_id)
               WHERE (x.org_id,x.user_id)=(u.org_id,u.user_id) AND ($3 OR EXISTS(SELECT 1 FROM team_members me
                 WHERE (me.org_id,me.team_id)=(x.org_id,x.team_id) AND me.user_id=$2))))
             FROM memberships u WHERE u.org_id=$1 AND ($3 OR u.user_id=$2 OR (u.disabled_at IS NULL AND EXISTS(
               SELECT 1 FROM team_members x JOIN team_members me ON (me.org_id,me.team_id)=(x.org_id,x.team_id)
               WHERE (x.org_id,x.user_id)=(u.org_id,u.user_id) AND me.user_id=$2)))
             ORDER BY u.disabled_at IS NOT NULL,{NAME},u.user_id LIMIT 500"
        )).bind(actor.org_id).bind(actor.user_id).bind(actor.role == Role::OrgAdmin)).await
    }

    pub async fn list_teams(&self, actor: Principal) -> Result<Vec<Value>, Error> {
        self.rows(
            sqlx::query_scalar(
                "SELECT jsonb_build_object('id',t.id,'name',t.name,'created_at',t.created_at,
             'my_role',(SELECT role FROM team_members m WHERE (m.org_id,m.team_id,m.user_id)=(t.org_id,t.id,$2)),
             'members',(SELECT count(*) FROM team_members m WHERE (m.org_id,m.team_id)=(t.org_id,t.id)),
             'projects',(SELECT count(*) FROM projects p WHERE (p.org_id,p.team_id)=(t.org_id,t.id)))
             FROM teams t WHERE t.org_id=$1 AND ($3 OR EXISTS(SELECT 1 FROM team_members m
               WHERE (m.org_id,m.team_id,m.user_id)=(t.org_id,t.id,$2))) ORDER BY t.name,t.id LIMIT 500",
            )
            .bind(actor.org_id)
            .bind(actor.user_id)
            .bind(actor.role == Role::OrgAdmin),
        )
        .await
    }

    /// `access` is the caller's explicit project membership. Administrators also see the names of
    /// other projects, but cannot open them.
    pub async fn list_projects(&self, actor: Principal) -> Result<Vec<Value>, Error> {
        self.rows(sqlx::query_scalar(
            "SELECT jsonb_build_object('id',p.id,'name',p.name,'team_id',p.team_id,'team',t.name,'access',m.user_id IS NOT NULL,
             'teams',(SELECT COALESCE(jsonb_agg(jsonb_build_object('id',o.id,'name',o.name,'mine',tm.user_id IS NOT NULL,'role',tm.role) ORDER BY o.id<>p.team_id,o.name),'[]')
               FROM project_teams l JOIN teams o ON (o.org_id,o.id)=(l.org_id,l.team_id)
               LEFT JOIN team_members tm ON (tm.org_id,tm.team_id,tm.user_id)=(o.org_id,o.id,$2)
               WHERE (l.org_id,l.project_id)=(p.org_id,p.id) AND l.revoked_at IS NULL AND ($3 OR tm.user_id IS NOT NULL)),
             'members',(SELECT count(*) FROM project_members x WHERE (x.org_id,x.project_id)=(p.org_id,p.id)),
             'current_commit',CASE WHEN m.user_id IS NOT NULL THEN p.current_commit END,
             'repository_url',CASE WHEN m.user_id IS NOT NULL THEN p.repository_url END,
             'default_branch',CASE WHEN m.user_id IS NOT NULL THEN p.default_branch END,
             'daily_budget',CASE WHEN m.user_id IS NOT NULL THEN p.daily_budget END)
             FROM projects p JOIN teams t ON (t.org_id,t.id)=(p.org_id,p.team_id)
             LEFT JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(p.org_id,p.id,$2)
             WHERE p.org_id=$1 AND ($3 OR m.user_id IS NOT NULL) ORDER BY t.name,p.name,p.id LIMIT 500",
        ).bind(actor.org_id).bind(actor.user_id).bind(actor.role == Role::OrgAdmin)).await
    }

    pub async fn project_detail(&self, actor: Principal, project: Uuid) -> Result<Value, Error> {
        self.project(actor, project).await?;
        let mut detail = self
            .list_projects(actor)
            .await?
            .into_iter()
            .find(|row| row["id"] == json!(project))
            .ok_or(Error::NotFound)?;
        detail["people"] = json!(self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',u.user_id,'name',{NAME},'role',u.role) FROM project_members m
             JOIN memberships u USING (org_id,user_id) WHERE m.org_id=$1 AND m.project_id=$2 ORDER BY {NAME},u.user_id"
        )).bind(actor.org_id).bind(project)).await?);
        // Group membership decides who can read group notes, so others see only the groups they are in.
        detail["teams"] = json!(self.linked_teams(actor, project).await?);
        detail["groups"] = json!(self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',g.id,'name',g.name,'team_id',g.team_id,'team',(SELECT name FROM teams t WHERE (t.org_id,t.id)=(g.org_id,g.team_id)),
             'mine',EXISTS(SELECT 1 FROM feature_members f WHERE (f.org_id,f.project_id,f.group_id,f.user_id)=(g.org_id,g.project_id,g.id,$3)),
             'people',(SELECT COALESCE(jsonb_agg(jsonb_build_object('id',u.user_id,'name',{NAME}) ORDER BY {NAME}),'[]')
               FROM feature_members f JOIN memberships u USING (org_id,user_id)
               WHERE (f.org_id,f.project_id,f.group_id)=(g.org_id,g.project_id,g.id)))
             FROM feature_groups g WHERE g.org_id=$1 AND g.project_id=$2 AND ($4 OR EXISTS(SELECT 1 FROM feature_members f
               WHERE (f.org_id,f.project_id,f.group_id,f.user_id)=(g.org_id,g.project_id,g.id,$3))) ORDER BY g.name,g.id"
        )).bind(actor.org_id).bind(project).bind(actor.user_id).bind(actor.role == Role::OrgAdmin)).await?);
        Ok(detail)
    }

    pub async fn list_keys(&self, actor: Principal, everyone: bool) -> Result<Vec<Value>, Error> {
        if everyone {
            admin::admin_only(actor)?;
        }
        self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',k.id,'label',k.label,'user_id',k.user_id,'user',{NAME},'rpm',k.rpm,
             'created_at',k.created_at,'revoked_at',k.revoked_at,'current',k.id=$3,
             'last_used',(SELECT max(created_at) FROM requests r WHERE r.org_id=k.org_id AND r.user_id=k.user_id AND r.key_id=k.id),
             'browser_sessions',(SELECT count(*) FROM browser_sessions s WHERE s.key_id=k.id AND s.revoked_at IS NULL
               AND s.expires_at>now() AND s.seen_at>now()-make_interval(hours=>$5)))
             FROM api_keys k JOIN memberships u USING (org_id,user_id) WHERE k.org_id=$1 AND (k.user_id=$2 OR $4)
             ORDER BY k.revoked_at IS NOT NULL,k.created_at DESC NULLS LAST,k.id LIMIT 500"
        )).bind(actor.org_id).bind(actor.user_id).bind(actor.key_id).bind(everyone).bind(sessions::IDLE_HOURS)).await
    }

    pub async fn list_models(&self, actor: Principal) -> Result<Vec<Value>, Error> {
        self.rows(sqlx::query_scalar(
            "SELECT jsonb_build_object('server_id',m.server_id,'alias',m.alias,'upstream_model',m.upstream_model,
             'server',s.name,'base_url',CASE WHEN $2 THEN s.base_url END,'uses_secret',CASE WHEN $2 THEN s.secret_name IS NOT NULL END,
             'task_tags',m.task_tags,'cost_per_million',m.cost_per_million,'quality',m.quality,'priority',m.priority,
             'context_tokens',m.context_tokens,'enabled',m.enabled AND s.enabled,
             'last_attempt',(SELECT jsonb_build_object('status',a.status,'at',a.recorded_at) FROM model_attempts a
               WHERE (a.org_id,a.server_id,a.alias)=(m.org_id,m.server_id,m.alias) ORDER BY a.recorded_at DESC LIMIT 1))
             FROM models m JOIN model_servers s ON (s.org_id,s.id)=(m.org_id,m.server_id)
             WHERE m.org_id=$1 AND ($2 OR (m.enabled AND s.enabled)) ORDER BY m.alias,m.priority,m.server_id LIMIT 200",
        ).bind(actor.org_id).bind(actor.role == Role::OrgAdmin)).await
    }

    pub async fn model_target(
        &self,
        actor: Principal,
        server: Uuid,
        alias: &str,
    ) -> Result<Candidate, Error> {
        sqlx::query_as(
            "SELECT m.server_id,m.alias,m.upstream_model,s.base_url,s.secret_name,m.cost_per_million,m.quality,m.context_tokens
             FROM models m JOIN model_servers s ON s.org_id=m.org_id AND s.id=m.server_id
             WHERE m.org_id=$1 AND m.server_id=$2 AND m.alias=$3 AND m.enabled AND s.enabled",
        )
        .bind(actor.org_id)
        .bind(server)
        .bind(alias)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)
    }

    pub async fn usage_report(
        &self,
        actor: Principal,
        filter: UsageFilter,
    ) -> Result<Value, Error> {
        let today = Utc::now().date_naive();
        let to = filter.to.unwrap_or(today);
        let from = filter.from.unwrap_or(to - chrono::Days::new(13));
        if from > to || (to - from).num_days() > 366 {
            return Err(Error::Invalid("choose a range of up to 366 days"));
        }
        let (key, label) = filter.group_by.columns();
        let joins = "FROM requests r JOIN memberships u ON (u.org_id,u.user_id)=(r.org_id,r.user_id)
             JOIN api_keys k ON k.id=r.key_id
             LEFT JOIN projects p ON (p.org_id,p.id)=(r.org_id,r.project_id)
             LEFT JOIN teams t ON (t.org_id,t.id)=(p.org_id,p.team_id)
             LEFT JOIN agent_tasks a ON a.org_id=r.org_id AND a.id::text=r.session_id AND a.owner_id=r.user_id
             LEFT JOIN journal j ON j.org_id=r.org_id AND j.event_key='usage:'||r.id::text
             LEFT JOIN LATERAL (SELECT count(*) AS n FROM model_attempts x WHERE (x.org_id,x.request_id)=(r.org_id,r.id)) att ON true";
        // Attempts are counted, never summed into tokens. Tokens are stored once, on the request.
        let totals = "'requests',count(*),'completed',count(*) FILTER (WHERE r.status='completed'),
             'reused',count(*) FILTER (WHERE r.status='reused'),'failed',count(*) FILTER (WHERE r.status='failed'),
             'incomplete',count(*) FILTER (WHERE r.status='incomplete'),'pending',count(*) FILTER (WHERE r.status='pending'),
             'attempts',COALESCE(sum(att.n),0),
             'input_tokens',COALESCE(sum(r.input_tokens),0),'output_tokens',COALESCE(sum(r.output_tokens),0),
             'reported_tokens',COALESCE(sum(r.input_tokens+r.output_tokens) FILTER (WHERE r.usage_source='reported'),0),
             'estimated_tokens',COALESCE(sum(r.input_tokens+r.output_tokens) FILTER (WHERE r.usage_source='estimated'),0),
             'unknown_usage',count(*) FILTER (WHERE r.usage_source='unknown'),
             'pending_reserved',COALESCE(sum(r.reserved) FILTER (WHERE r.status='pending'),0),
             'debited',COALESCE(sum(j.amount),0)";
        let admin = actor.role == Role::OrgAdmin;
        let condition = format!(
            "WHERE {VISIBLE} AND (r.user_id=$2 OR $4) AND r.day BETWEEN $5 AND $6
             AND ($7::uuid IS NULL OR t.id=$7) AND ($8::uuid IS NULL OR r.project_id=$8)
             AND ($9::uuid IS NULL OR r.user_id=$9) AND ($10::uuid IS NULL OR r.key_id=$10)
             AND ($11::text IS NULL OR r.model_alias=$11)"
        );
        let order = if matches!(filter.group_by, Dimension::Day) {
            "min(r.day)"
        } else {
            "COALESCE(sum(r.input_tokens+r.output_tokens),0) DESC,count(*) DESC"
        };
        let mut reports = Vec::with_capacity(2);
        // One snapshot for both queries, so the total always equals the sum of the rows.
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        for sql in [
            format!("SELECT jsonb_build_object('key',{key},'label',max({label}),{totals}) {joins} {condition}
                GROUP BY {key} ORDER BY {order} LIMIT 501"),
            format!("SELECT jsonb_build_object({totals}) {joins} {condition}"),
        ] {
            let rows: Vec<Json<Value>> = sqlx::query_scalar(&sql)
                .bind(actor.org_id)
                .bind(actor.user_id)
                .bind(admin)
                .bind(filter.scope == Scope::Permitted)
                .bind(from)
                .bind(to)
                .bind(filter.team)
                .bind(filter.project)
                .bind(filter.member)
                .bind(filter.key)
                .bind(&filter.model)
                .fetch_all(&mut *tx)
                .await
                .map_err(database_error)?;
            reports.push(rows.into_iter().map(|row| row.0).collect::<Vec<_>>());
        }
        tx.commit().await.map_err(database_error)?;
        let total = reports.pop().and_then(|mut rows| rows.pop());
        let mut rows = reports.pop().unwrap_or_default();
        let truncated = rows.len() > 500;
        rows.truncate(500);
        Ok(
            json!({"scope":filter.scope,"access":self.reach(actor,filter.scope).await?,"group_by":filter.group_by,
            "from":from,"to":to,"timezone":"UTC","generated_at":Utc::now(),"rows":rows,"total":total,"truncated":truncated}),
        )
    }

    async fn reach(&self, actor: Principal, scope: Scope) -> Result<&'static str, Error> {
        if scope == Scope::Mine {
            return Ok("own");
        }
        if actor.role == Role::OrgAdmin {
            return Ok("organization");
        }
        let lead: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM team_members WHERE org_id=$1 AND user_id=$2 AND role='lead')",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        Ok(if lead { "led_teams" } else { "own" })
    }

    pub async fn list_requests(
        &self,
        actor: Principal,
        filter: RequestFilter,
    ) -> Result<Value, Error> {
        let limit = page(filter.limit);
        let mut rows = self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',r.id,'created_at',r.created_at,'finished_at',r.finished_at,'user_id',r.user_id,
             'user',{NAME},'key_id',r.key_id,'key',k.label,'project_id',r.project_id,'project',p.name,'session_id',r.session_id,
             'covered',r.contract_id IS NOT NULL,'model',r.model_alias,'status',r.status,'input_tokens',r.input_tokens,
             'output_tokens',r.output_tokens,'usage_source',r.usage_source,'reserved',r.reserved,'debited',j.amount,
             'claim_state',(SELECT state FROM claims c WHERE (c.org_id,c.request_id)=(r.org_id,r.id)))
             FROM requests r JOIN memberships u ON (u.org_id,u.user_id)=(r.org_id,r.user_id) JOIN api_keys k ON k.id=r.key_id
             LEFT JOIN projects p ON (p.org_id,p.id)=(r.org_id,r.project_id)
             LEFT JOIN journal j ON j.org_id=r.org_id AND j.event_key='usage:'||r.id::text
             WHERE {VISIBLE} AND (r.user_id=$2 OR $4)
             AND ($5::uuid IS NULL OR (r.created_at,r.id)<(SELECT b.created_at,b.id FROM requests b WHERE b.org_id=$1 AND b.id=$5))
             AND ($6::uuid IS NULL OR r.project_id=$6) AND ($7::uuid IS NULL OR r.user_id=$7) AND ($8::text IS NULL OR r.status=$8)
             ORDER BY r.created_at DESC,r.id DESC LIMIT $9"
        )).bind(actor.org_id).bind(actor.user_id).bind(actor.role == Role::OrgAdmin).bind(filter.scope == Scope::Permitted)
            .bind(filter.before).bind(filter.project).bind(filter.member).bind(filter.status).bind(limit + 1)).await?;
        let more = rows.len() as i64 > limit;
        rows.truncate(limit as usize);
        let next = rows.last().filter(|_| more).map(|row| row["id"].clone());
        Ok(
            json!({"rows":rows,"next":next,"access":self.reach(actor,filter.scope).await?,"generated_at":Utc::now()}),
        )
    }

    pub async fn request_detail(&self, actor: Principal, id: Uuid) -> Result<Value, Error> {
        let row: Json<Value> = sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',r.id,'mine',r.user_id=$2,'created_at',r.created_at,'finished_at',r.finished_at,
             'user_id',r.user_id,'user',{NAME},'key_id',r.key_id,'key',k.label,'team_id',p.team_id,'team',t.name,
             'project_id',r.project_id,'project',p.name,'session_id',r.session_id,'contract_id',r.contract_id,
             'contract_version',r.contract_version,'model',r.model_alias,'server_id',r.server_id,'status',r.status,
             'input_tokens',r.input_tokens,'output_tokens',r.output_tokens,'usage_source',r.usage_source,'reserved',r.reserved,
             'attempts',(SELECT COALESCE(jsonb_agg(jsonb_build_object('no',a.no,'alias',a.alias,'server_id',a.server_id,
               'status',a.status,'at',a.recorded_at) ORDER BY a.no),'[]') FROM model_attempts a WHERE (a.org_id,a.request_id)=(r.org_id,r.id)),
             'task',(SELECT jsonb_build_object('id',a.id,'state',a.state,'version',a.version) FROM agent_tasks a
               WHERE a.org_id=r.org_id AND a.id::text=r.session_id AND a.owner_id=r.user_id),
             'evidence',(SELECT COALESCE(jsonb_agg(jsonb_build_object('kind',e.kind,'hash',e.content_hash,'captured_at',e.captured_at,
               'origin',CASE WHEN e.kind='delta' THEN 'computed' WHEN EXISTS(SELECT 1 FROM snapshot_jobs s
                 WHERE (s.org_id,s.request_id)=(e.org_id,e.request_id)) THEN 'worker' ELSE 'developer_submitted' END,
               'payload',CASE WHEN r.user_id=$2 THEN e.payload END) ORDER BY e.kind),'[]')
               FROM execution_evidence e WHERE (e.org_id,e.request_id)=(r.org_id,r.id)),
             'snapshot_job',(SELECT jsonb_build_object('state',s.state,'attempts',s.attempts,'enqueued_at',s.enqueued_at)
               FROM snapshot_jobs s WHERE (s.org_id,s.request_id)=(r.org_id,r.id)),
             'claim',(SELECT jsonb_build_object('id',c.id,'state',c.state,'credited',c.credited) FROM claims c
               WHERE (c.org_id,c.request_id)=(r.org_id,r.id)),
             'ledger',(SELECT COALESCE(jsonb_agg(jsonb_build_object('event_key',j.event_key,'amount',j.amount,'at',j.occurred_at)
               ORDER BY j.occurred_at),'[]') FROM journal j WHERE j.org_id=r.org_id AND (j.event_key='usage:'||r.id::text
               OR j.event_key IN (SELECT 'claim:'||c.id::text FROM claims c WHERE (c.org_id,c.request_id)=(r.org_id,r.id)))),
             'saved_response',(SELECT jsonb_build_object('commit',s.commit_sha,'approved_at',s.approved_at,'invalidated_at',s.invalidated_at)
               FROM response_cache s WHERE (s.org_id,s.request_id)=(r.org_id,r.id) LIMIT 1),
             'eligibility',jsonb_build_array(
               jsonb_build_object('check','You own this request','ok',r.user_id=$2),
               jsonb_build_object('check','It ran under an approved contract','ok',r.contract_id IS NOT NULL),
               jsonb_build_object('check','It completed with a model call','ok',r.status='completed'),
               jsonb_build_object('check','The model reported its token usage','ok',COALESCE(r.usage_source='reported',false)),
               jsonb_build_object('check','It finished within the last 24 hours','ok',COALESCE(r.finished_at>=now()-interval '24 hours',false)),
               jsonb_build_object('check','No claim has been filed for it','ok',NOT EXISTS(SELECT 1 FROM claims c
                 WHERE (c.org_id,c.request_id)=(r.org_id,r.id)))))
             FROM requests r JOIN memberships u ON (u.org_id,u.user_id)=(r.org_id,r.user_id) JOIN api_keys k ON k.id=r.key_id
             LEFT JOIN projects p ON (p.org_id,p.id)=(r.org_id,r.project_id) LEFT JOIN teams t ON (t.org_id,t.id)=(p.org_id,p.team_id)
             WHERE {VISIBLE} AND r.id=$4"
        )).bind(actor.org_id).bind(actor.user_id).bind(actor.role == Role::OrgAdmin).bind(id)
            .fetch_optional(&self.0).await.map_err(database_error)?.ok_or(Error::NotFound)?;
        Ok(row.0)
    }

    /// Every check the gateway applies before a model call, in the order it applies them.
    pub async fn limits(
        &self,
        actor: Principal,
        project: Option<Uuid>,
        amount: i64,
    ) -> Result<Value, Error> {
        if !(0..=1_000_000_000).contains(&amount) {
            return Err(Error::Invalid("invalid reservation amount"));
        }
        if let Some(project) = project {
            self.project(actor, project).await?;
        }
        let row: Json<Value> = sqlx::query_scalar(
            "WITH active AS (SELECT user_id,project_id,status,day,CASE WHEN status='pending' THEN reserved
               ELSE COALESCE(input_tokens,0)+COALESCE(output_tokens,0) END AS amount FROM requests
               WHERE org_id=$1 AND (day=(now() AT TIME ZONE 'UTC')::date OR status='pending')),
             today AS (SELECT * FROM active WHERE day=(now() AT TIME ZONE 'UTC')::date),
             n AS (SELECT (SELECT balance FROM accounts WHERE org_id=$1 AND owner_id=$2 AND kind='wallet') AS wallet,
               COALESCE((SELECT sum(amount) FROM active WHERE user_id=$2 AND status='pending'),0) AS pending,
               COALESCE((SELECT sum(amount) FROM today WHERE user_id=$2),0) AS mine,
               COALESCE((SELECT sum(amount) FROM today),0) AS everyone,
               COALESCE((SELECT sum(amount) FROM active WHERE project_id=$4),0) AS project)
             SELECT jsonb_build_object('wallet',n.wallet,'pending',n.pending,'available',n.wallet-n.pending,
              'user_rpm',LEAST(o.rpm,60),'key_rpm',(SELECT rpm FROM api_keys WHERE id=$6),
              'checks',jsonb_build_array(
               jsonb_build_object('id','wallet','status',402,'limit',n.wallet-n.pending,'used',0,'fits',$5<=n.wallet-n.pending),
               jsonb_build_object('id','user_daily','status',429,'limit',o.user_daily_budget,'used',n.mine,'fits',n.mine+$5<=o.user_daily_budget),
               jsonb_build_object('id','organization_daily','status',429,'limit',CASE WHEN $3 THEN o.daily_budget END,
                 'used',CASE WHEN $3 THEN n.everyone END,'fits',n.everyone+$5<=o.daily_budget),
               jsonb_build_object('id','project_daily','status',429,'limit',p.daily_budget,
                 'used',CASE WHEN p.id IS NOT NULL THEN n.project END,'fits',p.daily_budget IS NULL OR n.project+$5<=p.daily_budget)),
              'resets_at',(date_trunc('day',now() AT TIME ZONE 'UTC')+interval '1 day') AT TIME ZONE 'UTC')
             FROM n JOIN organizations o ON o.id=$1 LEFT JOIN projects p ON p.org_id=$1 AND p.id=$4",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(actor.role == Role::OrgAdmin)
        .bind(project)
        .bind(amount)
        .bind(actor.key_id)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        let mut value = row.0;
        value["amount"] = json!(amount);
        value["generated_at"] = json!(Utc::now());
        Ok(value)
    }

    /// The caller's wallet movements, or the whole journal for an administrator who asks for it.
    pub async fn ledger(
        &self,
        actor: Principal,
        everyone: bool,
        before: Option<Uuid>,
    ) -> Result<Value, Error> {
        if everyone {
            admin::admin_only(actor)?;
        }
        let mut rows = self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',j.id,'event_key',j.event_key,'amount',j.amount,'at',j.occurred_at,
             'from',d.kind,'from_user',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(d.org_id,d.owner_id)),
             'to',c.kind,'to_user',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(c.org_id,c.owner_id)))
             FROM journal j JOIN accounts d ON (d.org_id,d.id)=(j.org_id,j.debit_account)
             JOIN accounts c ON (c.org_id,c.id)=(j.org_id,j.credit_account)
             WHERE j.org_id=$1 AND ($3 OR d.owner_id=$2 OR c.owner_id=$2)
             AND ($4::uuid IS NULL OR (j.occurred_at,j.id)<(SELECT b.occurred_at,b.id FROM journal b WHERE b.org_id=$1 AND b.id=$4))
             ORDER BY j.occurred_at DESC,j.id DESC LIMIT 51"
        )).bind(actor.org_id).bind(actor.user_id).bind(everyone).bind(before)).await?;
        let more = rows.len() > 50;
        rows.truncate(50);
        let next = rows.last().filter(|_| more).map(|row| row["id"].clone());
        Ok(json!({"rows":rows,"next":next,"generated_at":Utc::now()}))
    }

    /// Balances recomputed from the journal beside the stored ones.
    pub async fn treasury(&self, actor: Principal) -> Result<Value, Error> {
        admin::admin_only(actor)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY")
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let policy = admin::policy(&mut tx, actor.org_id).await?;
        let row: Json<Value> = sqlx::query_scalar(
            "WITH posted AS (SELECT a.id,a.kind,a.balance,COALESCE((SELECT sum(delta) FROM ledger_entries e
               WHERE (e.org_id,e.account_id)=(a.org_id,a.id)),0) AS computed FROM accounts a WHERE a.org_id=$1)
             SELECT jsonb_build_object(
              'accounts',(SELECT jsonb_object_agg(kind,total) FROM (SELECT kind,sum(balance) AS total FROM posted GROUP BY kind) k),
              'mismatched_accounts',(SELECT count(*) FROM posted WHERE balance<>computed),
              'signed_sum',(SELECT COALESCE(sum(balance),0) FROM posted),
              'journal_entries',(SELECT count(*) FROM journal WHERE org_id=$1),
              'claims',(SELECT COALESCE(jsonb_object_agg(state,n),'{}') FROM (SELECT state,count(*) AS n FROM claims WHERE org_id=$1 GROUP BY state) c),
              'credited_this_month',(SELECT COALESCE(sum(credited),0) FROM claims WHERE org_id=$1
                AND resolved_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'))",
        )
        .bind(actor.org_id)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        tx.commit().await.map_err(database_error)?;
        let mut value = row.0;
        value["policy"] = policy;
        value["minimum_solvency"] = json!(1.5);
        value["generated_at"] = json!(Utc::now());
        Ok(value)
    }

    pub async fn list_contracts(
        &self,
        actor: Principal,
        project: Uuid,
    ) -> Result<Vec<Value>, Error> {
        self.project(actor, project).await?;
        self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',c.id,'version',c.version,'requirements',c.requirements,'criteria',c.criteria,
             'hash',c.body_hash,'author_id',c.author,'author',{NAME},'approved_at',c.approved_at,'mine',c.author=$3)
             FROM contracts c JOIN memberships u ON (u.org_id,u.user_id)=(c.org_id,c.author)
             WHERE c.org_id=$1 AND c.project_id=$2 AND (c.approved_at IS NOT NULL OR c.author=$3)
             ORDER BY c.approved_at DESC NULLS FIRST,c.id LIMIT 100"
        )).bind(actor.org_id).bind(project).bind(actor.user_id)).await
    }

    /// The same rule as opening a task: the requester, or a reviewer in the project.
    pub async fn list_tasks(
        &self,
        actor: Principal,
        project: Option<Uuid>,
    ) -> Result<Vec<Value>, Error> {
        self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',t.id,'project_id',t.project_id,'project',p.name,'owner_id',t.owner_id,'owner',{NAME},
             'mine',t.owner_id=$2,'requirements',left(c.requirements,200),'state',t.state,'version',t.version,'max_attempts',t.max_attempts,
             'spent',t.spent,'token_limit',t.token_limit,'publication',t.publish_state,'updated_at',t.updated_at,
             'current',t.commit_sha=p.current_commit)
             FROM agent_tasks t JOIN projects p ON (p.org_id,p.id)=(t.org_id,t.project_id)
             JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(t.org_id,t.project_id,$2)
             JOIN memberships u ON (u.org_id,u.user_id)=(t.org_id,t.owner_id)
             JOIN contracts c ON (c.org_id,c.id,c.version)=(t.org_id,t.contract_id,t.contract_version)
             WHERE t.org_id=$1 AND (t.owner_id=$2 OR $3) AND ($4::uuid IS NULL OR t.project_id=$4)
             ORDER BY t.updated_at DESC,t.id LIMIT 100"
        )).bind(actor.org_id).bind(actor.user_id).bind(actor.role == Role::Reviewer).bind(project)).await
    }

    pub async fn list_memory(
        &self,
        actor: Principal,
        project: Uuid,
        filter: MemoryFilter,
    ) -> Result<Value, Error> {
        let scope = self.project(actor, project).await?;
        let limit = page(filter.limit);
        let mut rows = self.rows(sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',r.id,'kind',r.kind,'path',r.content->>'path','line',r.content->'line',
             'excerpt',left(r.content->>'text',240),'commit',r.commit_sha,'created_at',r.created_at,'embedded_at',r.embedded_at,
             'retired_at',r.tombstoned_at,'author',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(r.org_id,r.created_by)),
             'current',r.commit_sha=$3)
             FROM searchable_project_memory v JOIN memory_records r ON (r.org_id,r.project_id,r.id)=(v.org_id,v.project_id,v.id)
             JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(r.org_id,r.project_id,$4)
             WHERE r.org_id=$1 AND r.project_id=$2 AND ($5 OR (r.commit_sha=$3 AND r.tombstoned_at IS NULL))
             AND ($6::text IS NULL OR r.kind=$6)
             AND ($7::uuid IS NULL OR (r.created_at,r.id)<(SELECT b.created_at,b.id FROM memory_records b
               WHERE b.org_id=$1 AND b.project_id=$2 AND b.id=$7))
             ORDER BY r.created_at DESC,r.id DESC LIMIT $8"
        )).bind(actor.org_id).bind(project).bind(&scope.current_commit).bind(actor.user_id).bind(filter.history)
            .bind(filter.kind).bind(filter.before).bind(limit + 1)).await?;
        let more = rows.len() as i64 > limit;
        rows.truncate(limit as usize);
        let next = rows.last().filter(|_| more).map(|row| row["id"].clone());
        Ok(json!({"rows":rows,"next":next,"commit":scope.current_commit,"generated_at":Utc::now()}))
    }

    /// One record with the facts that decide whether a search can return it.
    pub async fn memory_detail(
        &self,
        actor: Principal,
        project: Uuid,
        id: Uuid,
    ) -> Result<Value, Error> {
        let row: Json<Value> = sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',r.id,'kind',r.kind,'content',r.content,'hash',r.content_hash,
             'organization',o.name,'team',t.name,'project',p.name,'commit',r.commit_sha,'current_commit',p.current_commit,
             'created_at',r.created_at,'author',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(r.org_id,r.created_by)),
             'embedding_model',r.embedding_model,'embedded_at',r.embedded_at,'retired_at',r.tombstoned_at,
             'source_task',(SELECT jsonb_build_object('id',k.id,'version',k.version,'publication',k.publish_state,
               'readable',k.owner_id=$3 OR $5) FROM agent_tasks k WHERE k.org_id=r.org_id AND r.id=ANY(k.memory_ids) LIMIT 1),
             'audience','project','retrieval',jsonb_build_array(
               jsonb_build_object('check','You are a member of this project','ok',true),
               jsonb_build_object('check','It belongs to the current project commit','ok',r.commit_sha=p.current_commit),
               jsonb_build_object('check','It has not been retired','ok',r.tombstoned_at IS NULL),
               jsonb_build_object('check','Its vector was stored','ok',CASE WHEN r.embedded_at IS NOT NULL THEN true
                 WHEN r.created_by IS NULL THEN NULL ELSE false END)))
             FROM searchable_project_memory v JOIN memory_records r ON (r.org_id,r.project_id,r.id)=(v.org_id,v.project_id,v.id)
             JOIN projects p ON (p.org_id,p.id)=(r.org_id,r.project_id) JOIN teams t ON (t.org_id,t.id)=(p.org_id,p.team_id)
             JOIN organizations o ON o.id=r.org_id
             JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(r.org_id,r.project_id,$3)
             WHERE r.org_id=$1 AND r.project_id=$2 AND r.id=$4"
        )).bind(actor.org_id).bind(project).bind(actor.user_id).bind(id).bind(actor.role == Role::Reviewer)
            .fetch_optional(&self.0).await.map_err(database_error)?.ok_or(Error::NotFound)?;
        Ok(row.0)
    }

    /// The claimant and reviewers can open the full case, as with the existing claim route.
    pub async fn claim_detail(&self, actor: Principal, id: Uuid) -> Result<Value, Error> {
        self.get_claim(actor, id).await?;
        let row: Json<Value> = sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('id',c.id,'state',c.state,'mine',c.user_id=$3,'claimant',{NAME},'request_id',c.request_id,
             'statement',c.statement,'submitted_at',c.submitted_at,'resolved_at',c.resolved_at,'credited',c.credited,
             'decision',c.decision,'appeal_statement',c.appeal_statement,
             'can_review',$4 AND c.user_id<>$3 AND c.credited=0 AND c.state IN ('review','settlement_blocked','appealed'),
             'can_appeal',c.user_id=$3 AND c.state='rejected' AND c.appeal_statement IS NULL AND c.resolved_at>=now()-interval '7 days',
             'reviewer',(SELECT {NAME} FROM memberships u WHERE (u.org_id,u.user_id)=(c.org_id,c.reviewed_by)),
             'project',p.name,'model',r.model_alias,'input_tokens',r.input_tokens,'output_tokens',r.output_tokens,
             'usage_source',r.usage_source,'contract',jsonb_build_object('id',k.id,'version',k.version,'requirements',k.requirements,'criteria',k.criteria,'hash',k.body_hash),
             'eligible_debit',COALESCE((SELECT amount FROM journal j WHERE j.org_id=c.org_id AND j.event_key='usage:'||r.id::text),0),
             'evidence',(SELECT COALESCE(jsonb_agg(jsonb_build_object('kind',e.kind,'hash',e.content_hash,'captured_at',e.captured_at,'payload',e.payload,
               'origin',CASE WHEN e.kind='delta' THEN 'computed' WHEN EXISTS(SELECT 1 FROM snapshot_jobs s
                 WHERE (s.org_id,s.request_id)=(e.org_id,e.request_id)) THEN 'worker' ELSE 'developer_submitted' END) ORDER BY e.kind),'[]')
               FROM execution_evidence e WHERE (e.org_id,e.request_id)=(c.org_id,c.request_id)),
             'policy',jsonb_build_object('claim_cap',o.claim_cap,'monthly_claim_cap',o.monthly_claim_cap,
               'monthly_remaining',GREATEST(0,o.monthly_claim_cap-(SELECT COALESCE(sum(x.credited),0) FROM claims x WHERE x.org_id=c.org_id
                 AND x.resolved_at>=date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'))),
             'ledger_event',(SELECT jsonb_build_object('event_key',j.event_key,'amount',j.amount,'at',j.occurred_at) FROM journal j
               WHERE j.org_id=c.org_id AND j.event_key='claim:'||c.id::text))
             FROM claims c JOIN requests r ON (r.org_id,r.id)=(c.org_id,c.request_id) JOIN organizations o ON o.id=c.org_id
             JOIN memberships u ON (u.org_id,u.user_id)=(c.org_id,c.user_id)
             LEFT JOIN projects p ON (p.org_id,p.id)=(r.org_id,r.project_id)
             LEFT JOIN contracts k ON (k.org_id,k.id,k.version)=(r.org_id,r.contract_id,r.contract_version)
             WHERE c.org_id=$1 AND c.id=$2"
        )).bind(actor.org_id).bind(id).bind(actor.user_id).bind(actor.role == Role::Reviewer)
            .fetch_optional(&self.0).await.map_err(database_error)?.ok_or(Error::NotFound)?;
        Ok(row.0)
    }

    pub async fn list_audit(&self, actor: Principal, before: Option<i64>) -> Result<Value, Error> {
        admin::admin_only(actor)?;
        let mut rows = self
            .rows(
                sqlx::query_scalar(
                    "SELECT jsonb_build_object('sequence',sequence,'hash',hash,'payload',payload) FROM audit_events
             WHERE org_id=$1 AND ($2::bigint IS NULL OR sequence<$2) ORDER BY sequence DESC LIMIT 51",
                )
                .bind(actor.org_id)
                .bind(before),
            )
            .await?;
        let more = rows.len() > 50;
        rows.truncate(50);
        let next = rows
            .last()
            .filter(|_| more)
            .map(|row| row["sequence"].clone());
        Ok(json!({"rows":rows,"next":next,"generated_at":Utc::now()}))
    }

    /// Organization-scoped queue depth, and worker liveness as the worker itself last recorded it.
    pub async fn job_health(&self, actor: Principal) -> Result<Value, Error> {
        let row: Json<Value> = sqlx::query_scalar(
            "SELECT jsonb_build_object(
              'worker',(SELECT jsonb_build_object('seen_at',seen_at,'started_at',started_at,'runner_mode',runner_mode,
                'age_seconds',extract(epoch FROM now()-seen_at)::bigint) FROM worker_heartbeats ORDER BY seen_at DESC LIMIT 1),
              'claims_waiting',(SELECT count(*) FROM claim_jobs WHERE org_id=$1),
              'snapshots_waiting',(SELECT count(*) FROM snapshot_jobs WHERE org_id=$1 AND state='pending'),
              'snapshots_failed',(SELECT count(*) FROM snapshot_jobs WHERE org_id=$1 AND state='failed'),
              'oldest_waiting',LEAST((SELECT min(created_at) FROM claim_jobs WHERE org_id=$1),
                (SELECT min(enqueued_at) FROM snapshot_jobs WHERE org_id=$1 AND state='pending')),
              'publications_waiting',(SELECT count(*) FROM agent_tasks WHERE org_id=$1 AND publish_state IN ('pending','publishing')),
              'memory',(SELECT COALESCE(jsonb_object_agg(state,n),'{}') FROM (SELECT state,count(*) AS n FROM memory_jobs WHERE org_id=$1 GROUP BY state) m),
              'migration',(SELECT max(version) FROM _sqlx_migrations WHERE success))",
        )
        .bind(actor.org_id)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        Ok(row.0)
    }
}
