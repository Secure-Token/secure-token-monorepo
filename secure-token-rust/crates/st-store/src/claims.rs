use super::*;

#[derive(Debug, Serialize, FromRow)]
pub struct Claim {
    pub id: Uuid,
    pub request_id: Uuid,
    pub state: String,
    pub credited: i64,
    pub decision: Option<Json<Value>>,
    pub submitted_at: DateTime<Utc>,
}

#[derive(Debug, Deserialize, Serialize)]
pub struct Evaluation {
    pub signals: quality::Signals,
    pub fault: quality::Fault,
    pub rationale: String,
}

#[derive(FromRow)]
struct Case {
    user_id: Uuid,
    request_id: Uuid,
    state: String,
}

/// Move one credit from the reserve to the claimant's wallet, or report that the reserve cannot cover it.
/// The caller holds the organization lock.
pub(crate) async fn pay_claim(
    tx: &mut Transaction<'_, Postgres>,
    org: Uuid,
    claim: Uuid,
    request: Uuid,
    claimant: Uuid,
    tokens: i64,
    projected: i64,
) -> Result<bool, Error> {
    let reserve = account(tx, org, "reserve", None).await?;
    if reserve.balance < tokens || !routing::solvent(reserve.balance - tokens, projected) {
        return Ok(false);
    }
    let wallet = account(tx, org, "wallet", Some(claimant)).await?;
    transfer(
        tx,
        org,
        &format!("claim:{claim}"),
        reserve.id,
        wallet.id,
        tokens,
    )
    .await?;
    sqlx::query("UPDATE response_cache SET invalidated_at=now() WHERE org_id=$1 AND request_id=$2")
        .bind(org)
        .bind(request)
        .execute(&mut **tx)
        .await
        .map_err(database_error)?;
    Ok(true)
}

impl Store {
    pub async fn submit_claim(
        &self,
        actor: Principal,
        request: Uuid,
        statement: &str,
    ) -> Result<Uuid, Error> {
        if statement.trim().is_empty() || statement.len() > 4000 {
            return Err(Error::Invalid(
                "a claim statement from 1 to 4000 bytes is required",
            ));
        }
        let mut statement = json!(statement);
        st_core::redact(&mut statement);
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let exists: bool = sqlx::query_scalar(
            "SELECT EXISTS(SELECT 1 FROM requests WHERE org_id=$1 AND id=$2
            AND user_id=$3 AND status='completed' AND contract_id IS NOT NULL
            AND usage_source='reported' AND finished_at >= now()-interval '24 hours')",
        )
        .bind(actor.org_id)
        .bind(request)
        .bind(actor.user_id)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        if !exists {
            return Err(Error::NotFound);
        }
        let id = Uuid::new_v4();
        let inserted: Option<Uuid> = sqlx::query_scalar(
            "INSERT INTO claims (org_id,id,request_id,user_id,statement)
            VALUES ($1,$2,$3,$4,$5) ON CONFLICT (org_id,request_id) DO NOTHING RETURNING id",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(request)
        .bind(actor.user_id)
        .bind(statement.as_str().ok_or(Error::Unavailable)?)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?;
        if inserted.is_none() {
            return sqlx::query_scalar(
                "SELECT id FROM claims WHERE org_id=$1 AND request_id=$2 AND user_id=$3",
            )
            .bind(actor.org_id)
            .bind(request)
            .bind(actor.user_id)
            .fetch_one(&mut *tx)
            .await
            .map_err(database_error);
        }
        sqlx::query("INSERT INTO claim_jobs (org_id,claim_id) VALUES ($1,$2)")
            .bind(actor.org_id)
            .bind(id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"claim.submitted","claim":id,"request":request}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(id)
    }

    pub async fn get_claim(&self, actor: Principal, id: Uuid) -> Result<Claim, Error> {
        sqlx::query_as(
            "SELECT id,request_id,state,credited,decision,submitted_at FROM claims
            WHERE org_id=$1 AND id=$2 AND (user_id=$3 OR $4)",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(actor.user_id)
        .bind(actor.role == Role::Reviewer)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)
    }

    pub async fn list_claims(&self, actor: Principal) -> Result<Vec<Claim>, Error> {
        sqlx::query_as(
            "SELECT id,request_id,state,credited,decision,submitted_at FROM claims
            WHERE org_id=$1 AND (user_id=$2 OR $3) ORDER BY submitted_at DESC LIMIT 100",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .bind(actor.role == Role::Reviewer)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn attach_evidence(
        &self,
        actor: Principal,
        request: Uuid,
        kind: &str,
        mut payload: Value,
    ) -> Result<(), Error> {
        if !matches!(kind, "pre" | "post") {
            return Err(Error::Invalid("evidence kind must be pre or post"));
        }
        let snapshot: st_core::SnapshotV1 = serde_json::from_value(payload.clone())
            .map_err(|_| Error::Invalid("snapshot v1 required"))?;
        if snapshot.schema_version != 1 || snapshot.tests_passed > snapshot.tests_total {
            return Err(Error::Invalid("invalid snapshot version or test counts"));
        }
        st_core::redact(&mut payload);
        let count = sqlx::query(
            "INSERT INTO execution_evidence (org_id,request_id,kind,payload,content_hash)
            SELECT r.org_id,r.id,$4,$5,$6 FROM requests r WHERE r.org_id=$1 AND r.id=$2 AND r.user_id=$3
            AND r.contract_id IS NOT NULL
            AND NOT EXISTS(SELECT 1 FROM snapshot_jobs s WHERE s.org_id=r.org_id AND s.request_id=r.id)
            AND NOT EXISTS(SELECT 1 FROM claims c WHERE c.org_id=r.org_id AND c.request_id=r.id AND c.state NOT IN ('submitted','review'))
            ON CONFLICT (org_id,request_id,kind) DO NOTHING",
        )
        .bind(actor.org_id)
        .bind(request)
        .bind(actor.user_id)
        .bind(kind)
        .bind(Json(&payload))
        .bind(st_core::canonical_hash(&payload))
        .execute(&self.0)
        .await
        .map_err(database_error)?
        .rows_affected();
        if count == 1 {
            Ok(())
        } else {
            Err(Error::Conflict)
        }
    }

    pub async fn prepare_next_claim(&self) -> Result<bool, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let job: Option<(Uuid, Uuid, Uuid)> = sqlx::query_as(
            "SELECT j.org_id,j.claim_id,c.request_id FROM claim_jobs j JOIN claims c
             ON (j.org_id,j.claim_id)=(c.org_id,c.id)
             WHERE NOT EXISTS(SELECT 1 FROM snapshot_jobs s WHERE s.org_id=c.org_id AND s.request_id=c.request_id AND s.state='pending')
             ORDER BY j.created_at LIMIT 1 FOR UPDATE OF j SKIP LOCKED",
        )
        .fetch_optional(&mut *tx).await.map_err(database_error)?;
        let Some((org, claim, request)) = job else {
            return Ok(false);
        };
        let snapshots: Vec<(String, Json<st_core::SnapshotV1>)> = sqlx::query_as(
            "SELECT kind,payload FROM execution_evidence WHERE org_id=$1 AND request_id=$2 AND kind IN ('pre','post')",
        )
        .bind(org).bind(request).fetch_all(&mut *tx).await.map_err(database_error)?;
        let get = |kind| {
            snapshots
                .iter()
                .find(|(key, _)| key == kind)
                .map(|(_, value)| &value.0)
        };
        let evidence = get("pre")
            .zip(get("post"))
            .map(|(pre, post)| pre.compare(post));
        if let Some(delta) = &evidence {
            let payload = json!(delta);
            sqlx::query("INSERT INTO execution_evidence (org_id,request_id,kind,payload,content_hash) VALUES
                ($1,$2,'delta',$3,$4) ON CONFLICT DO NOTHING")
                .bind(org).bind(request).bind(Json(&payload)).bind(st_core::canonical_hash(&payload))
                .execute(&mut *tx).await.map_err(database_error)?;
        }
        sqlx::query("UPDATE claims SET state='review',evidence=$3 WHERE org_id=$1 AND id=$2 AND state='submitted'")
            .bind(org).bind(claim).bind(Json(json!({"snapshot_delta":evidence,"requires_verified_signals":true})))
            .execute(&mut *tx).await.map_err(database_error)?;
        sqlx::query("DELETE FROM claim_jobs WHERE org_id=$1 AND claim_id=$2")
            .bind(org)
            .bind(claim)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        audit(
            &mut tx,
            org,
            json!({"event":"claim.awaiting_review","claim":claim}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(true)
    }

    pub async fn review_claim(
        &self,
        actor: Principal,
        id: Uuid,
        mut evaluation: Evaluation,
    ) -> Result<Claim, Error> {
        if actor.role != Role::Reviewer {
            return Err(Error::Forbidden);
        }
        if evaluation.rationale.trim().is_empty() || evaluation.rationale.len() > 4000 {
            return Err(Error::Invalid("review rationale required"));
        }
        quality::score(evaluation.signals)?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let (claim_cap, monthly_cap, projected): (i64, i64, i64) = sqlx::query_as(
            "SELECT claim_cap,monthly_claim_cap,projected_payout FROM organizations WHERE id=$1 FOR UPDATE",
        )
        .bind(actor.org_id).fetch_one(&mut *tx).await.map_err(database_error)?;
        let case: Case = sqlx::query_as(
            "SELECT user_id,request_id,state FROM claims WHERE org_id=$1 AND id=$2 FOR UPDATE",
        )
        .bind(actor.org_id)
        .bind(id)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        if case.user_id == actor.user_id {
            return Err(Error::Forbidden);
        }
        if !matches!(
            case.state.as_str(),
            "review" | "settlement_blocked" | "appealed"
        ) {
            return Err(Error::Conflict);
        }
        let already_credited: i64 =
            sqlx::query_scalar("SELECT credited FROM claims WHERE org_id=$1 AND id=$2")
                .bind(actor.org_id)
                .bind(id)
                .fetch_one(&mut *tx)
                .await
                .map_err(database_error)?;
        if already_credited > 0 {
            return Err(Error::Conflict);
        }
        let records: Vec<(String, Json<st_core::SnapshotV1>)> = sqlx::query_as(
            "SELECT kind,payload FROM execution_evidence WHERE org_id=$1 AND request_id=$2
             AND kind IN ('pre','post')",
        )
        .bind(actor.org_id)
        .bind(case.request_id)
        .fetch_all(&mut *tx)
        .await
        .map_err(database_error)?;
        let snapshot = |kind| {
            records
                .iter()
                .find(|(key, _)| key == kind)
                .map(|(_, data)| &data.0)
        };
        match snapshot("pre").zip(snapshot("post")) {
            Some((before, after)) if before.compare(after).comparable => {
                if after.tests_total > 0 {
                    evaluation.signals.tests =
                        f64::from(after.tests_passed) / f64::from(after.tests_total);
                }
                evaluation.signals.build_failed |= after.build_passed == Some(false);
            }
            _ if matches!(
                evaluation.fault,
                quality::Fault::Model | quality::Fault::Platform
            ) =>
            {
                // A potentially payable finding requires reproducible baseline evidence.
                evaluation.signals.confidence = evaluation.signals.confidence.min(0.59);
            }
            _ => {}
        }
        let measured = quality::score(evaluation.signals)?;
        let original: i64 = sqlx::query_scalar("SELECT COALESCE(j.amount,0) FROM requests r LEFT JOIN journal j
            ON j.org_id=r.org_id AND j.event_key='usage:'||r.id::text WHERE r.org_id=$1 AND r.id=$2")
            .bind(actor.org_id).bind(case.request_id).fetch_one(&mut *tx).await.map_err(database_error)?;
        let month_spend: i64 = sqlx::query_scalar("SELECT COALESCE(SUM(credited),0)::bigint FROM claims
            WHERE org_id=$1 AND resolved_at >= date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'")
            .bind(actor.org_id).fetch_one(&mut *tx).await.map_err(database_error)?;
        let cap = claim_cap.min(monthly_cap.saturating_sub(month_spend));
        let decision = quality::decision(measured, evaluation.fault, original, cap);
        let mut credited = 0;
        let state = match decision {
            quality::Decision::Review => "review",
            quality::Decision::Reject => "rejected",
            quality::Decision::Credit { tokens, .. } => {
                if pay_claim(
                    &mut tx,
                    actor.org_id,
                    id,
                    case.request_id,
                    case.user_id,
                    tokens,
                    projected,
                )
                .await?
                {
                    credited = tokens;
                    "settled"
                } else {
                    "settlement_blocked"
                }
            }
        };
        if !matches!(decision, quality::Decision::Review)
            && matches!(
                evaluation.fault,
                quality::Fault::Model | quality::Fault::Prompt
            )
            && measured.band != quality::Band::Pass
        {
            sqlx::query(
                "INSERT INTO paused_threads (org_id,user_id,session_id,request_id)
                SELECT org_id,user_id,session_id,id FROM requests WHERE org_id=$1 AND id=$2
                    AND session_id IS NOT NULL
                ON CONFLICT (org_id,user_id,session_id) DO UPDATE
                    SET request_id=excluded.request_id,paused_at=now()",
            )
            .bind(actor.org_id)
            .bind(case.request_id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
            sqlx::query(
                "UPDATE response_cache SET invalidated_at=now() WHERE org_id=$1 AND request_id=$2",
            )
            .bind(actor.org_id)
            .bind(case.request_id)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        }
        let mut payload = json!({"quality":measured,"decision":decision,"fault":evaluation.fault,
            "signals":evaluation.signals,"rationale":evaluation.rationale,"scoring_version":1});
        st_core::redact(&mut payload);
        let claim = sqlx::query_as(
            "UPDATE claims SET state=$3,credited=$4,decision=$5,reviewed_by=$6,resolved_at=now()
            WHERE org_id=$1 AND id=$2 RETURNING id,request_id,state,credited,decision,submitted_at",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(state)
        .bind(credited)
        .bind(Json(payload))
        .bind(actor.user_id)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(&mut tx, actor.org_id, json!({"event":"claim.decided","claim":id,"state":state,"credited":credited,"reviewer":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(claim)
    }

    pub async fn appeal(&self, actor: Principal, id: Uuid, statement: &str) -> Result<(), Error> {
        if statement.trim().is_empty() || statement.len() > 4000 {
            return Err(Error::Invalid("appeal reason required"));
        }
        let mut statement = json!(statement);
        st_core::redact(&mut statement);
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let changed = sqlx::query(
            "UPDATE claims SET state='appealed',appeal_statement=$4 WHERE org_id=$1
            AND id=$2 AND user_id=$3 AND state='rejected' AND appeal_statement IS NULL
            AND resolved_at >= now()-interval '7 days'",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(actor.user_id)
        .bind(statement.as_str())
        .execute(&mut *tx)
        .await
        .map_err(database_error)?
        .rows_affected();
        if changed == 0 {
            return Err(Error::Conflict);
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"claim.appealed","claim":id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok(())
    }
}
