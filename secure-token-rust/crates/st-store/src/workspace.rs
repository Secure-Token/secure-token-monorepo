use super::*;

#[derive(Debug, Serialize, FromRow)]
pub struct Project {
    pub id: Uuid,
    pub team_id: Uuid,
    pub current_commit: String,
}

#[derive(Debug, Deserialize)]
pub struct DraftContract {
    pub project_id: Uuid,
    pub requirements: String,
    pub criteria: Vec<String>,
}

#[derive(Debug, Serialize, FromRow)]
pub struct Contract {
    pub id: Uuid,
    pub version: i32,
    pub project_id: Uuid,
    pub requirements: String,
    pub criteria: Json<Vec<String>>,
    pub body_hash: String,
    pub approved_at: Option<DateTime<Utc>>,
}

impl Store {
    pub async fn verify_request_owner(&self, actor: Principal, request: Uuid) -> Result<(), Error> {
        let found: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM requests
            WHERE org_id=$1 AND user_id=$2 AND id=$3 AND contract_id IS NOT NULL)",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(request)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        if found {
            Ok(())
        } else {
            Err(Error::NotFound)
        }
    }

    pub async fn export_audit(&self, actor: Principal, after: i64) -> Result<Value, Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        if after < 0 {
            return Err(Error::Invalid("negative audit sequence"));
        }
        let entries: Vec<Json<Value>> = sqlx::query_scalar("SELECT jsonb_build_object(
            'sequence',sequence,'predecessor',predecessor,'hash',hash,'payload',payload,'payload_bytes',payload_bytes)
            FROM audit_events WHERE org_id=$1 AND sequence>$2 ORDER BY sequence LIMIT 1000")
            .bind(actor.org_id).bind(after).fetch_all(&self.0).await.map_err(database_error)?;
        Ok(json!({"org":actor.org_id,"after":after,"entries":entries}))
    }

    pub async fn attach_identity(
        &self,
        actor: Principal,
        user: Uuid,
        issuer: &str,
        subject: &str,
    ) -> Result<(), Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        if !issuer.starts_with("https://")
            || issuer.len() > 512
            || subject.is_empty()
            || subject.len() > 512
        {
            return Err(Error::Invalid("invalid OAuth identity"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query(
            "INSERT INTO oauth_identities (org_id,user_id,issuer,subject) VALUES ($1,$2,$3,$4)",
        )
        .bind(actor.org_id)
        .bind(user)
        .bind(issuer)
        .bind(subject)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"identity.linked","user":user,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn authenticate_oauth(
        &self,
        issuer: &str,
        subject: &str,
    ) -> Result<(Principal, Limits), Error> {
        let entry: Option<(Uuid, Uuid, String, i32)> = sqlx::query_as(
            "SELECT i.org_id,i.user_id,m.role,o.rpm
            FROM oauth_identities i JOIN memberships m USING (org_id,user_id)
            JOIN organizations o ON o.id=i.org_id WHERE i.issuer=$1 AND i.subject=$2 AND m.disabled_at IS NULL",
        )
        .bind(issuer)
        .bind(subject)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        let (org_id, user_id, role, org_rpm) = entry.ok_or(Error::Unauthorized)?;
        let role = parse_role(&role)?;
        Ok((
            Principal {
                org_id,
                user_id,
                key_id: user_id,
                role,
            },
            Limits {
                org_rpm,
                key_rpm: 30,
            },
        ))
    }

    pub async fn resume_thread(&self, actor: Principal, session: &str) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        sqlx::query("SELECT id FROM organizations WHERE id=$1 FOR UPDATE")
            .bind(actor.org_id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let request: Option<Uuid> = sqlx::query_scalar(
            "DELETE FROM paused_threads
            WHERE org_id=$1 AND user_id=$2 AND session_id=$3 RETURNING request_id",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(session)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if let Some(request) = request {
            audit(
                &mut tx,
                actor.org_id,
                json!({"event":"thread.resumed","actor":actor.user_id,"request":request}),
            )
            .await?;
        }
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn bootstrap(
        &self,
        org_name: &str,
        initial_wallet: i64,
        initial_reserve: i64,
    ) -> Result<(Principal, String), Error> {
        if org_name.trim().is_empty() || initial_wallet < 0 || initial_reserve < 0 {
            return Err(Error::Invalid(
                "organization name and nonnegative balances required",
            ));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let org = Uuid::new_v4();
        let user = Uuid::new_v4();
        let key_id = Uuid::new_v4();
        let raw = token();
        sqlx::query("INSERT INTO organizations (id,name) VALUES ($1,$2)")
            .bind(org)
            .bind(org_name)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        sqlx::query("INSERT INTO memberships (org_id,user_id,role) VALUES ($1,$2,'org_admin')")
            .bind(org)
            .bind(user)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        sqlx::query("INSERT INTO api_keys (id,org_id,user_id,key_hash) VALUES ($1,$2,$3,$4)")
            .bind(key_id)
            .bind(org)
            .bind(user)
            .bind(digest(&raw))
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let funding = Uuid::new_v4();
        let reserve = Uuid::new_v4();
        let wallet = Uuid::new_v4();
        sqlx::query(
            "INSERT INTO accounts (org_id,id,owner_id,kind) VALUES
            ($1,$2,NULL,'funding'),($1,$3,NULL,'reserve'),($1,$4,$5,'wallet'),($1,$6,NULL,'usage')",
        )
        .bind(org)
        .bind(funding)
        .bind(reserve)
        .bind(wallet)
        .bind(user)
        .bind(Uuid::new_v4())
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if initial_wallet > 0 {
            transfer(
                &mut tx,
                org,
                "bootstrap:wallet",
                funding,
                wallet,
                initial_wallet,
            )
            .await?;
        }
        if initial_reserve > 0 {
            transfer(
                &mut tx,
                org,
                "bootstrap:reserve",
                funding,
                reserve,
                initial_reserve,
            )
            .await?;
        }
        sqlx::query("INSERT INTO audit_heads (org_id) VALUES ($1)")
            .bind(org)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        audit(
            &mut tx,
            org,
            json!({"event":"organization.created","actor":user}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok((
            Principal {
                org_id: org,
                user_id: user,
                key_id,
                role: Role::OrgAdmin,
            },
            raw,
        ))
    }

    pub async fn add_member(
        &self,
        actor: Principal,
        user: Uuid,
        role: Role,
        initial_wallet: i64,
    ) -> Result<(), Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        if initial_wallet < 0 {
            return Err(Error::Invalid("initial wallet must be nonnegative"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let role = role_name(role);
        sqlx::query("INSERT INTO memberships (org_id,user_id,role) VALUES ($1,$2,$3)")
            .bind(actor.org_id)
            .bind(user)
            .bind(role)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        let wallet = Uuid::new_v4();
        sqlx::query("INSERT INTO accounts (org_id,id,owner_id,kind) VALUES ($1,$2,$3,'wallet')")
            .bind(actor.org_id)
            .bind(wallet)
            .bind(user)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        if initial_wallet > 0 {
            let funding = account(&mut tx, actor.org_id, "funding", None).await?;
            transfer(
                &mut tx,
                actor.org_id,
                &format!("member:{user}:wallet"),
                funding.id,
                wallet,
                initial_wallet,
            )
            .await?;
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"member.created","actor":actor.user_id,"user":user,"role":role}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn register_model(
        &self,
        actor: Principal,
        mut model: ModelRegistration,
    ) -> Result<Uuid, Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        if model.alias.is_empty()
            || model.alias == "auto"
            || model.upstream_model.is_empty()
            || model.cost_per_million < 0
            || !(0.0..=1.0).contains(&model.quality)
        {
            return Err(Error::Invalid("invalid model registration"));
        }
        model.base_url = model.base_url.trim_end_matches('/').to_owned();
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let id = Uuid::new_v4();
        sqlx::query("INSERT INTO model_servers (org_id,id,name,base_url,secret_name) VALUES ($1,$2,$3,$4,$5)")
            .bind(actor.org_id).bind(id).bind(model.name).bind(model.base_url).bind(model.secret_name)
            .execute(&mut *tx).await.map_err(database_error)?;
        sqlx::query("INSERT INTO models (org_id,server_id,alias,upstream_model,task_tags,cost_per_million,quality,priority)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8)")
            .bind(actor.org_id).bind(id).bind(&model.alias).bind(model.upstream_model)
            .bind(model.task_tags).bind(model.cost_per_million).bind(model.quality).bind(model.priority)
            .execute(&mut *tx).await.map_err(database_error)?;
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"model.registered","server":id,"alias":model.alias}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    pub async fn project(&self, actor: Principal, project: Uuid) -> Result<Project, Error> {
        sqlx::query_as("SELECT p.id,p.team_id,p.current_commit FROM projects p JOIN project_members m
            ON (p.org_id,p.id)=(m.org_id,m.project_id) WHERE p.org_id=$1 AND p.id=$2 AND m.user_id=$3")
            .bind(actor.org_id).bind(project).bind(actor.user_id)
            .fetch_optional(&self.0).await.map_err(database_error)?.ok_or(Error::NotFound)
    }

    pub async fn create_project(
        &self,
        actor: Principal,
        team_id: Uuid,
        name: &str,
        commit: &str,
    ) -> Result<Uuid, Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        if name.trim().is_empty() || !valid_commit(commit) {
            return Err(Error::Invalid(
                "project name and 40-character commit SHA required",
            ));
        }
        let id = Uuid::new_v4();
        let mut tx = self.0.begin().await.map_err(database_error)?;
        // Existing clients choose their own team ID. Give an unknown one a name that can be edited later.
        sqlx::query(
            "INSERT INTO teams (org_id,id,name) VALUES ($1,$2,'Team '||left($2::text,8)) ON CONFLICT DO NOTHING",
        )
        .bind(actor.org_id)
        .bind(team_id)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        sqlx::query(
            "INSERT INTO team_members (org_id,team_id,user_id) VALUES ($1,$2,$3) ON CONFLICT DO NOTHING",
        )
        .bind(actor.org_id)
        .bind(team_id)
        .bind(actor.user_id)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        sqlx::query(
            "INSERT INTO projects (org_id,id,team_id,name,current_commit) VALUES ($1,$2,$3,$4,$5)",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(team_id)
        .bind(name)
        .bind(commit)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        sqlx::query("INSERT INTO project_members (org_id,project_id,user_id) VALUES ($1,$2,$3)")
            .bind(actor.org_id)
            .bind(id)
            .bind(actor.user_id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"project.created","project":id,"team":team_id,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    pub async fn add_project_member(
        &self,
        actor: Principal,
        project: Uuid,
        user: Uuid,
        team: Option<Uuid>,
    ) -> Result<(), Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        let teams = self.linked_teams(actor, project).await?;
        let owner = self.project(actor, project).await?.team_id;
        let team = team.unwrap_or(owner);
        if !teams.iter().any(|entry| entry["id"] == json!(team)) {
            return Err(Error::Invalid("this team does not work in the project"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        admin::active_member(&mut tx, actor.org_id, user).await?;
        admin::grant_project(&mut tx, actor.org_id, team, project, user).await?;
        audit(&mut tx, actor.org_id, json!({"event":"project.member_added","project":project,"user":user,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn advance_project(
        &self,
        actor: Principal,
        project: Uuid,
        expected: &str,
        commit: &str,
    ) -> Result<(), Error> {
        if actor.role != Role::OrgAdmin {
            return Err(Error::Forbidden);
        }
        self.project(actor, project).await?;
        if !valid_commit(commit) {
            return Err(Error::Invalid("invalid commit"));
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let synced: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM project_projections WHERE org_id=$1 AND project_id=$2 AND state='active')",
        )
        .bind(actor.org_id)
        .bind(project)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        if synced {
            return Err(Error::Blocked(
                "this project follows its integrated branch; run memory_sync.py instead",
            ));
        }
        let changed = sqlx::query(
            "UPDATE projects SET current_commit=$4 WHERE org_id=$1 AND id=$2 AND current_commit=$3",
        )
        .bind(actor.org_id)
        .bind(project)
        .bind(expected)
        .bind(commit)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?
        .rows_affected();
        if changed != 1 {
            return Err(Error::Conflict);
        }
        memory::touch(&mut tx, actor.org_id, project).await?;
        audit(&mut tx, actor.org_id, json!({"event":"project.commit_advanced","project":project,"from":expected,"to":commit,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }

    pub async fn draft_contract(
        &self,
        actor: Principal,
        draft: DraftContract,
    ) -> Result<Contract, Error> {
        self.project(actor, draft.project_id).await?;
        if draft.requirements.trim().is_empty()
            || draft.criteria.is_empty()
            || draft.criteria.len() > 30
            || draft
                .criteria
                .iter()
                .any(|criterion| criterion.trim().is_empty())
        {
            return Err(Error::Invalid(
                "requirements and 1–30 acceptance criteria required",
            ));
        }
        let mut body = json!({"requirements":draft.requirements,"criteria":draft.criteria});
        st_core::redact(&mut body);
        let requirements = body["requirements"].as_str().ok_or(Error::Unavailable)?;
        let criteria: Vec<String> =
            serde_json::from_value(body["criteria"].clone()).map_err(|_| Error::Unavailable)?;
        sqlx::query_as("INSERT INTO contracts (org_id,id,project_id,version,author,requirements,criteria,body_hash)
            VALUES ($1,$2,$3,1,$4,$5,$6,$7) RETURNING id,version,project_id,requirements,criteria,body_hash,approved_at")
            .bind(actor.org_id).bind(Uuid::new_v4()).bind(draft.project_id).bind(actor.user_id)
            .bind(requirements).bind(Json(criteria)).bind(st_core::canonical_hash(&body))
            .fetch_one(&self.0).await.map_err(database_error)
    }

    pub async fn approve_contract(
        &self,
        actor: Principal,
        id: Uuid,
        version: i32,
        hash: &str,
    ) -> Result<Contract, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let contract = sqlx::query_as(
            "UPDATE contracts SET approved_at=now(),approved_by=$4 WHERE org_id=$1 AND id=$2
            AND version=$3 AND author=$4 AND body_hash=$5 AND approved_at IS NULL RETURNING
            id,version,project_id,requirements,criteria,body_hash,approved_at",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(version)
        .bind(actor.user_id)
        .bind(hash)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::Conflict)?;
        audit(&mut tx, actor.org_id, json!({"event":"contract.approved","contract":id,"version":version,"hash":hash,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(contract)
    }

    pub async fn approved_contract(
        &self,
        actor: Principal,
        project: Uuid,
        id: Uuid,
        version: i32,
    ) -> Result<Contract, Error> {
        self.project(actor, project).await?;
        sqlx::query_as("SELECT id,version,project_id,requirements,criteria,body_hash,approved_at FROM contracts
            WHERE org_id=$1 AND project_id=$2 AND id=$3 AND version=$4 AND approved_at IS NOT NULL")
            .bind(actor.org_id).bind(project).bind(id).bind(version)
            .fetch_optional(&self.0).await.map_err(database_error)?.ok_or(Error::NotFound)
    }

    pub async fn cached(
        &self,
        actor: Principal,
        project: &Project,
        fingerprint: &str,
        audience: &str,
    ) -> Result<Option<Value>, Error> {
        let value: Option<Json<Value>> = sqlx::query_scalar(
            "SELECT response FROM response_cache c JOIN projects p
            ON (c.org_id,c.project_id,c.commit_sha)=(p.org_id,p.id,p.current_commit)
            WHERE c.org_id=$1 AND c.project_id=$2 AND c.commit_sha=$3 AND c.fingerprint=$4
            AND approved_at IS NOT NULL AND invalidated_at IS NULL AND c.audience=$5",
        )
        .bind(actor.org_id)
        .bind(project.id)
        .bind(&project.current_commit)
        .bind(fingerprint)
        .bind(audience)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        Ok(value.map(|value| value.0))
    }

    pub async fn cache_response(
        &self,
        actor: Principal,
        project: &Project,
        fingerprint: &str,
        id: Uuid,
        mut response: Value,
        (audience, manifest): (&str, Option<Uuid>),
    ) -> Result<(), Error> {
        st_core::redact(&mut response);
        sqlx::query("INSERT INTO response_cache (org_id,project_id,commit_sha,fingerprint,request_id,response,audience,manifest_id)
            VALUES ($1,$2,$3,$4,$5,$6,$7,$8) ON CONFLICT (org_id,project_id,commit_sha,fingerprint) DO NOTHING")
            .bind(actor.org_id).bind(project.id).bind(&project.current_commit).bind(fingerprint).bind(id).bind(Json(response)).bind(audience).bind(manifest)
            .execute(&self.0).await.map_err(database_error)?;
        Ok(())
    }

    pub async fn accept_response(&self, actor: Principal, request: Uuid) -> Result<(), Error> {
        let changed = sqlx::query("UPDATE response_cache c SET approved_at=now() FROM requests r, projects p
            WHERE c.org_id=$1 AND c.request_id=$2 AND r.org_id=c.org_id AND r.id=c.request_id AND r.user_id=$3
              AND p.org_id=c.org_id AND p.id=c.project_id AND p.current_commit=c.commit_sha
              AND c.invalidated_at IS NULL")
            .bind(actor.org_id).bind(request).bind(actor.user_id).execute(&self.0).await.map_err(database_error)?.rows_affected();
        if changed == 0 {
            Err(Error::NotFound)
        } else {
            Ok(())
        }
    }

    pub async fn usage_summary(&self, actor: Principal) -> Result<Value, Error> {
        let current: (i64, i64, i64) = sqlx::query_as(
            "SELECT count(*)::bigint,
             count(*) FILTER (WHERE status='reused')::bigint,
             COALESCE(sum(COALESCE(input_tokens,0)+COALESCE(output_tokens,0)),0)::bigint
             FROM requests WHERE org_id=$1 AND user_id=$2 AND day=(now() AT TIME ZONE 'UTC')::date",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let wallet = account(&mut tx, actor.org_id, "wallet", Some(actor.user_id)).await?;
        let reserve = if actor.role == Role::OrgAdmin {
            Some(
                account(&mut tx, actor.org_id, "reserve", None)
                    .await?
                    .balance,
            )
        } else {
            None
        };
        tx.commit().await.map_err(database_error)?;
        Ok(
            json!({"requests_today":current.0,"reused_today":current.1,"model_tokens_today":current.2,
            "wallet":wallet.balance,"reserve":reserve}),
        )
    }

    pub async fn analytics(&self, actor: Principal) -> Result<Value, Error> {
        let spend: Vec<Json<Value>> = sqlx::query_scalar(
            "SELECT jsonb_build_object('day',day,'requests',count(*),
              'reused',count(*) FILTER (WHERE status='reused'),
              'tokens',sum(COALESCE(input_tokens,0)+COALESCE(output_tokens,0)))
             FROM requests WHERE org_id=$1 AND user_id=$2
             AND day >= (now() AT TIME ZONE 'UTC')::date-13 GROUP BY day ORDER BY day",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        let quality: Vec<Json<Value>> = sqlx::query_scalar(
            "SELECT jsonb_build_object('day',date_trunc('day',resolved_at AT TIME ZONE 'UTC')::date,
              'mean_quality',avg((decision->'quality'->>'score')::numeric),'claims',count(*),'credited',sum(credited))
             FROM claims WHERE org_id=$1 AND (user_id=$2 OR $3)
               AND resolved_at >= now()-interval '14 days' AND decision ? 'quality'
             GROUP BY date_trunc('day',resolved_at AT TIME ZONE 'UTC')::date
             ORDER BY date_trunc('day',resolved_at AT TIME ZONE 'UTC')::date",
        ).bind(actor.org_id).bind(actor.user_id).bind(actor.role == Role::OrgAdmin)
            .fetch_all(&self.0).await.map_err(database_error)?;
        let reserve: Option<Json<Value>> = if actor.role == Role::OrgAdmin {
            sqlx::query_scalar(
                "SELECT jsonb_build_object('balance',a.balance,'projected_payout',o.projected_payout,
                 'solvency',a.balance::numeric/NULLIF(o.projected_payout,0),'minimum',1.5)
                 FROM accounts a JOIN organizations o ON o.id=a.org_id WHERE a.org_id=$1 AND a.kind='reserve'",
            ).bind(actor.org_id).fetch_optional(&self.0).await.map_err(database_error)?
        } else {
            None
        };
        Ok(json!({"spend":spend,"quality":quality,"reserve_health":reserve}))
    }
}

pub(super) fn valid_commit(commit: &str) -> bool {
    commit.len() == 40 && commit.bytes().all(|byte| byte.is_ascii_hexdigit())
}

impl Store {
    pub async fn put_memory(
        &self,
        actor: Principal,
        project: &Project,
        kind: &str,
        hash: &str,
        value: &Value,
    ) -> Result<Uuid, Error> {
        sqlx::query_scalar(
            "INSERT INTO memory_records (org_id,project_id,id,commit_sha,kind,content,content_hash,created_by)
          SELECT p.org_id,p.id,$5,p.current_commit,$6,$7,$8,$3 FROM projects p JOIN project_members m
            ON (p.org_id,p.id)=(m.org_id,m.project_id) WHERE p.org_id=$1 AND p.id=$2
            AND m.user_id=$3 AND p.current_commit=$4
          ON CONFLICT (org_id,project_id,commit_sha,kind,content_hash) DO UPDATE
            SET tombstoned_at=NULL RETURNING id",
        )
        .bind(actor.org_id)
        .bind(project.id)
        .bind(actor.user_id)
        .bind(&project.current_commit)
        .bind(Uuid::new_v4())
        .bind(kind)
        .bind(Json(value))
        .bind(hash)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::Conflict)
    }

    pub async fn mark_embedded(&self, org: Uuid, id: Uuid, model: &str) -> Result<(), Error> {
        sqlx::query(
            "UPDATE memory_records SET embedded_at=now(),embedding_model=$3 WHERE org_id=$1 AND id=$2",
        )
        .bind(org)
        .bind(id)
        .bind(model)
        .execute(&self.0)
        .await
        .map_err(database_error)?;
        Ok(())
    }

    pub async fn read_memory(
        &self,
        actor: Principal,
        project: &Project,
        kind: &str,
        ids: &[Uuid],
    ) -> Result<Vec<(Uuid, Value)>, Error> {
        let rows: Vec<(Uuid, Json<Value>)> = sqlx::query_as(
            "SELECT r.id,r.content FROM searchable_project_memory r
          JOIN projects p ON (r.org_id,r.project_id,r.commit_sha)=(p.org_id,p.id,p.current_commit)
          JOIN project_members m ON (p.org_id,p.id)=(m.org_id,m.project_id)
          WHERE r.org_id=$1 AND r.project_id=$2 AND m.user_id=$3 AND r.commit_sha=$4 AND r.kind=$5
            AND r.tombstoned_at IS NULL AND r.id=ANY($6)",
        )
        .bind(actor.org_id)
        .bind(project.id)
        .bind(actor.user_id)
        .bind(&project.current_commit)
        .bind(kind)
        .bind(ids)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)?;
        Ok(rows.into_iter().map(|(id, value)| (id, value.0)).collect())
    }

    pub async fn lexical_memory(
        &self,
        actor: Principal,
        project: &Project,
        kind: &str,
        query: &str,
    ) -> Result<Vec<(Uuid, f32)>, Error> {
        sqlx::query_as("WITH q AS MATERIALIZED (SELECT memory_query($6) AS q) SELECT r.id,ts_rank(to_tsvector('simple',r.content->>'text'),q.q) AS score FROM searchable_project_memory r
          JOIN projects p ON (r.org_id,r.project_id,r.commit_sha)=(p.org_id,p.id,p.current_commit)
          JOIN project_members m ON (p.org_id,p.id)=(m.org_id,m.project_id), q
          WHERE r.org_id=$1 AND r.project_id=$2 AND m.user_id=$3 AND r.commit_sha=$4 AND r.kind=$5
            AND r.tombstoned_at IS NULL AND to_tsvector('simple',r.content->>'text') @@ q.q
          ORDER BY score DESC,r.id
          LIMIT 40")
            .bind(actor.org_id).bind(project.id).bind(actor.user_id).bind(&project.current_commit).bind(kind).bind(query)
            .fetch_all(&self.0).await.map_err(database_error)
    }
}
