//! Protected work. A person states a goal and checks, their browser reads the checked files before and
//! after, and a failed comparison is refunded through the same score, limits, reserve and ledger as any claim.
use super::*;
use claims::pay_claim;
use st_core::SnapshotV1;

const MAX_CHECKS: usize = 10;

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum CheckKind {
    Exists,
    Contains,
    Changed,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Check {
    pub kind: CheckKind,
    pub path: String,
    pub text: Option<String>,
}

/// What the browser read for one check. File contents never leave the person's device.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Seen {
    pub exists: bool,
    pub hash: Option<String>,
    #[serde(default)]
    pub matches: bool,
}

#[derive(Debug, Deserialize)]
pub struct NewWork {
    pub project_id: Uuid,
    pub goal: String,
    pub folder: String,
    pub checks: Vec<Check>,
    pub before: Vec<Seen>,
}

#[derive(FromRow)]
struct Work {
    project_id: Uuid,
    contract_id: Uuid,
    goal: String,
    checks: Json<Vec<Check>>,
    before: Json<Vec<Seen>>,
    opened_at: DateTime<Utc>,
}

#[derive(FromRow)]
struct Spent {
    id: Uuid,
    amount: i64,
    status: String,
    claimable: bool,
    tool_outcome: Option<String>,
}

#[derive(FromRow)]
struct Rules {
    claim_cap: i64,
    monthly_claim_cap: i64,
    projected_payout: i64,
    auto_refund: String,
    auto_refund_daily: i64,
}

impl Check {
    fn clean(&self) -> Result<Self, Error> {
        let path = admin::text(&self.path, 300)?.replace('\\', "/");
        let path = path.trim_start_matches("./").to_owned();
        if path.starts_with('/')
            || path.contains(':')
            || path.split('/').any(|part| part.is_empty() || part == "..")
        {
            return Err(Error::Invalid(
                "write the file path from inside the project folder, such as src/hello.py",
            ));
        }
        let text = match (self.kind, self.text.as_deref()) {
            (CheckKind::Contains, Some(text)) if !text.trim().is_empty() && text.len() <= 1000 => {
                let mut clean = json!(text);
                st_core::redact(&mut clean);
                if clean != text {
                    return Err(Error::Invalid("remove sensitive information before saving"));
                }
                Some(text.to_owned())
            }
            (CheckKind::Contains, _) => {
                return Err(Error::Invalid("say which text the file must contain"))
            }
            _ => None,
        };
        Ok(Self {
            kind: self.kind,
            path,
            text,
        })
    }

    fn label(&self) -> String {
        match self.kind {
            CheckKind::Exists => format!("The file {} exists", self.path),
            CheckKind::Contains => format!(
                "The file {} contains: {}",
                self.path,
                self.text.as_deref().unwrap_or_default()
            ),
            CheckKind::Changed => format!("The file {} is changed", self.path),
        }
    }

    fn holds(&self, before: &Seen, now: &Seen) -> bool {
        now.exists
            && match self.kind {
                CheckKind::Exists => true,
                CheckKind::Contains => now.matches,
                CheckKind::Changed => !before.exists || before.hash != now.hash,
            }
    }
}

fn valid_seen(checks: &[Check], seen: &[Seen]) -> Result<(), Error> {
    let hashed = |s: &Seen| match &s.hash {
        Some(hash) => {
            s.exists && hash.len() == 64 && hash.bytes().all(|byte| byte.is_ascii_hexdigit())
        }
        None => !s.exists,
    };
    if seen.len() == checks.len() && seen.iter().all(hashed) {
        Ok(())
    } else {
        Err(Error::Invalid("read every checked file again"))
    }
}

/// Checks that hold, one for each check.
fn verdict(checks: &[Check], before: &[Seen], now: &[Seen]) -> Vec<bool> {
    checks
        .iter()
        .zip(before)
        .zip(now)
        .map(|((check, before), now)| check.holds(before, now))
        .collect()
}

fn count(held: &[bool]) -> u32 {
    held.iter().filter(|held| **held).count() as u32
}

fn quality_of(held: &[bool]) -> quality::Quality {
    let score = f64::from(count(held)) / (held.len().max(1) as f64);
    quality::Quality {
        score,
        confidence: 1.0,
        band: quality::band(score),
    }
}

/// The last thing the model did with the tools it was offered decides whether the gateway saw it fail.
fn model_seen_failing(outcomes: &[Option<String>]) -> bool {
    outcomes
        .iter()
        .flatten()
        .rfind(|outcome| *outcome != "text")
        .is_some_and(|outcome| outcome == "printed")
}

const VIEW: &str = "SELECT jsonb_build_object('id',w.id,'project_id',w.project_id,'project',p.name,'goal',w.goal,'folder',w.folder,
  'checks',w.checks,'before',w.before,'after',w.after,'result',w.result,'state',w.state,'opened_at',w.opened_at,'closed_at',w.closed_at,
  'covering',w.state='open' AND w.opened_at>now()-interval '12 hours',
  'requests',(SELECT count(*) FROM requests r WHERE (r.org_id,r.contract_id,r.user_id)=(w.org_id,w.contract_id,w.user_id)),
  'running',(SELECT count(*) FROM requests r WHERE (r.org_id,r.contract_id,r.user_id)=(w.org_id,w.contract_id,w.user_id) AND r.status='pending'),
  'charged',(SELECT COALESCE(sum(j.amount),0) FROM requests r JOIN journal j ON j.org_id=r.org_id AND j.event_key='usage:'||r.id::text
     WHERE (r.org_id,r.contract_id,r.user_id)=(w.org_id,w.contract_id,w.user_id)),
  'refunded',(SELECT COALESCE(sum(c.credited),0) FROM requests r JOIN claims c ON (c.org_id,c.request_id)=(r.org_id,r.id)
     WHERE (r.org_id,r.contract_id,r.user_id)=(w.org_id,w.contract_id,w.user_id)),
  'claims',(SELECT COALESCE(jsonb_agg(jsonb_build_object('id',c.id,'state',c.state,'credited',c.credited) ORDER BY r.created_at),'[]')
     FROM requests r JOIN claims c ON (c.org_id,c.request_id)=(r.org_id,r.id)
     WHERE (r.org_id,r.contract_id,r.user_id)=(w.org_id,w.contract_id,w.user_id)))
  FROM protected_work w JOIN projects p ON (p.org_id,p.id)=(w.org_id,w.project_id) WHERE w.org_id=$1 AND w.user_id=$2";

impl Store {
    /// The caller's own work, newest first. Nobody else can list it.
    pub async fn list_work(&self, actor: Principal) -> Result<Vec<Json<Value>>, Error> {
        sqlx::query_scalar(&format!(
            "{VIEW} ORDER BY w.state<>'open',w.opened_at DESC LIMIT 30"
        ))
        .bind(actor.org_id)
        .bind(actor.user_id)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn work(&self, actor: Principal, id: Uuid) -> Result<Json<Value>, Error> {
        sqlx::query_scalar(&format!("{VIEW} AND w.id=$3"))
            .bind(actor.org_id)
            .bind(actor.user_id)
            .bind(id)
            .fetch_optional(&self.0)
            .await
            .map_err(database_error)?
            .ok_or(Error::NotFound)
    }

    /// The project and contract that cover this person's requests right now.
    pub async fn covering_work(
        &self,
        actor: Principal,
    ) -> Result<Option<(Uuid, Uuid, i32)>, Error> {
        sqlx::query_as(
            "SELECT w.project_id,w.contract_id,w.contract_version FROM protected_work w
             JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(w.org_id,w.project_id,w.user_id)
             WHERE w.org_id=$1 AND w.user_id=$2 AND w.state='open' AND w.opened_at>now()-interval '12 hours'",
        )
        .bind(actor.org_id)
        .bind(actor.user_id)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn record_tool_outcome(
        &self,
        org: Uuid,
        request: Uuid,
        outcome: &str,
    ) -> Result<(), Error> {
        sqlx::query("UPDATE requests SET tool_outcome=$3 WHERE org_id=$1 AND id=$2")
            .bind(org)
            .bind(request)
            .bind(outcome)
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }

    pub async fn start_work(&self, actor: Principal, new: NewWork) -> Result<Json<Value>, Error> {
        self.project(actor, new.project_id).await?;
        if new.goal.trim().is_empty() || new.goal.len() > 4000 {
            return Err(Error::Invalid(
                "describe what the AI should do, in up to 4000 characters",
            ));
        }
        if new.checks.is_empty() || new.checks.len() > MAX_CHECKS {
            return Err(Error::Invalid("add from 1 to 10 checks"));
        }
        let folder = admin::text(&new.folder, 200)?;
        let checks = new
            .checks
            .iter()
            .map(Check::clean)
            .collect::<Result<Vec<_>, _>>()?;
        valid_seen(&checks, &new.before)?;
        if verdict(&checks, &new.before, &new.before)
            .iter()
            .all(|held| *held)
        {
            return Err(Error::Invalid(
                "every check already passes, so there is nothing for the AI to do; change the checks",
            ));
        }
        let criteria: Vec<String> = checks.iter().map(Check::label).collect();
        let mut body = json!({"requirements":new.goal.trim(),"criteria":criteria});
        st_core::redact(&mut body);
        let goal = body["requirements"].as_str().ok_or(Error::Unavailable)?;
        let (id, contract) = (Uuid::new_v4(), Uuid::new_v4());
        let mut tx = self.0.begin().await.map_err(database_error)?;
        // The person's own request is the approval, so the contract is written and approved together.
        sqlx::query(
            "INSERT INTO contracts (org_id,id,project_id,version,author,requirements,criteria,body_hash,approved_at,approved_by)
             VALUES ($1,$2,$3,1,$4,$5,$6,$7,now(),$4)",
        )
        .bind(actor.org_id)
        .bind(contract)
        .bind(new.project_id)
        .bind(actor.user_id)
        .bind(goal)
        .bind(Json(&body["criteria"]))
        .bind(st_core::canonical_hash(&body))
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        let inserted = sqlx::query(
            "INSERT INTO protected_work (org_id,id,project_id,user_id,contract_id,goal,folder,checks,before)
             VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9) ON CONFLICT DO NOTHING",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(new.project_id)
        .bind(actor.user_id)
        .bind(contract)
        .bind(goal)
        .bind(folder)
        .bind(Json(&checks))
        .bind(Json(&new.before))
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if inserted.rows_affected() == 0 {
            return Err(Error::Blocked(
                "you already have protected work open; check its result or stop it first",
            ));
        }
        audit(&mut tx, actor.org_id, json!({"event":"work.opened","work":id,"project":new.project_id,"contract":contract,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        self.work(actor, id).await
    }

    pub async fn cancel_work(&self, actor: Principal, id: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        let changed = sqlx::query(
            "UPDATE protected_work SET state='cancelled',closed_at=now()
             WHERE org_id=$1 AND id=$2 AND user_id=$3 AND state='open'",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(actor.user_id)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if changed.rows_affected() == 0 {
            return Err(Error::Conflict);
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"work.cancelled","work":id,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)
    }

    /// Compare, then refund or hand over to a reviewer. Everything commits together or not at all.
    pub async fn finish_work(
        &self,
        actor: Principal,
        id: Uuid,
        after: Vec<Seen>,
    ) -> Result<Json<Value>, Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        // The same first lock as a review, so limits and the reserve cannot be overspent by two decisions.
        let rules: Rules = sqlx::query_as(
            "SELECT claim_cap,monthly_claim_cap,projected_payout,auto_refund,auto_refund_daily
             FROM organizations WHERE id=$1 FOR UPDATE",
        )
        .bind(actor.org_id)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        let work: Work = sqlx::query_as(
            "SELECT w.project_id,w.contract_id,w.goal,w.checks,w.before,w.opened_at FROM protected_work w
             JOIN project_members m ON (m.org_id,m.project_id,m.user_id)=(w.org_id,w.project_id,w.user_id)
             WHERE w.org_id=$1 AND w.id=$2 AND w.user_id=$3 AND w.state='open' FOR UPDATE OF w",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(actor.user_id)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::Conflict)?;
        let (checks, before) = (&work.checks.0, &work.before.0);
        valid_seen(checks, &after)?;
        let requests: Vec<Spent> = sqlx::query_as(
            "SELECT r.id,COALESCE(j.amount,0) AS amount,r.status,r.tool_outcome,
             (r.status='completed' AND COALESCE(r.usage_source='reported',false) AND COALESCE(j.amount,0)>0
              AND r.finished_at>=now()-interval '24 hours'
              AND NOT EXISTS(SELECT 1 FROM claims c WHERE (c.org_id,c.request_id)=(r.org_id,r.id))) AS claimable
             FROM requests r LEFT JOIN journal j ON j.org_id=r.org_id AND j.event_key='usage:'||r.id::text
             WHERE r.org_id=$1 AND r.contract_id=$2 AND r.user_id=$3 ORDER BY r.created_at,r.id",
        )
        .bind(actor.org_id)
        .bind(work.contract_id)
        .bind(actor.user_id)
        .fetch_all(&mut *tx)
        .await
        .map_err(database_error)?;
        if requests.iter().any(|request| request.status == "pending") {
            return Err(Error::Blocked(
                "the AI is still working; wait for it to stop, then check again",
            ));
        }
        let held = verdict(checks, before, &after);
        let measured = quality_of(&held);
        let (passed, total) = (count(&held), held.len() as u32);
        let claimable: Vec<&Spent> = requests.iter().filter(|r| r.claimable).collect();
        let outcomes: Vec<_> = requests.iter().map(|r| r.tool_outcome.clone()).collect();
        let seen_failing = model_seen_failing(&outcomes);
        let declined = outcomes.iter().flatten().any(|o| o == "declined");
        let met = measured.band == quality::Band::Pass;
        let automatic = match rules.auto_refund.as_str() {
            _ if declined => false,
            "comparison" => true,
            "verified" => seen_failing,
            _ => false,
        };
        let mut reason = if passed == total {
            "passed"
        } else if met {
            "mostly_passed"
        } else if requests.is_empty() {
            "no_requests"
        } else if claimable.is_empty() {
            "nothing_claimable"
        } else if declined {
            "edit_declined"
        } else if automatic {
            "refunded"
        } else {
            "review"
        };
        if !met && !claimable.is_empty() {
            let commit: String =
                sqlx::query_scalar("SELECT current_commit FROM projects WHERE org_id=$1 AND id=$2")
                    .bind(actor.org_id)
                    .bind(work.project_id)
                    .fetch_one(&mut *tx)
                    .await
                    .map_err(database_error)?;
            let pre = snapshot(&work, before, &commit, work.opened_at);
            let post = snapshot(&work, &after, &commit, Utc::now());
            let missed: Vec<_> = checks
                .iter()
                .zip(&held)
                .filter(|(_, held)| !**held)
                .map(|(check, _)| check.label())
                .collect();
            let finding = if seen_failing {
                " The gateway saw the model print a tool command as text instead of running it."
            } else if declined {
                " The IDE reported that a proposed edit was declined."
            } else {
                ""
            };
            let summary = format!(
                "{passed} of {total} checks passed after the work. Not met: {}.{finding}",
                missed.join("; ")
            );
            let statement: String = format!("{}\n\n{summary}", work.goal)
                .chars()
                .take(3900)
                .collect();
            let (mut month, mut today): (i64, i64) = sqlx::query_as(
                "SELECT COALESCE(sum(credited) FILTER (WHERE resolved_at >= date_trunc('month',now() AT TIME ZONE 'UTC') AT TIME ZONE 'UTC'),0)::bigint,
                 COALESCE(sum(credited) FILTER (WHERE user_id=$2 AND resolved_at>now()-interval '24 hours' AND decision @> '{\"automatic\":true}'),0)::bigint
                 FROM claims WHERE org_id=$1",
            )
            .bind(actor.org_id)
            .bind(actor.user_id)
            .fetch_one(&mut *tx)
            .await
            .map_err(database_error)?;
            for request in claimable {
                let claim = Uuid::new_v4();
                let delta = json!(pre.compare(&post));
                for (kind, payload) in [
                    ("pre", json!(pre)),
                    ("post", json!(post)),
                    ("delta", delta.clone()),
                ] {
                    // Evidence that someone already attached by hand is kept.
                    sqlx::query(
                        "INSERT INTO execution_evidence (org_id,request_id,kind,payload,content_hash)
                         VALUES ($1,$2,$3,$4,$5) ON CONFLICT DO NOTHING",
                    )
                    .bind(actor.org_id)
                    .bind(request.id)
                    .bind(kind)
                    .bind(Json(&payload))
                    .bind(st_core::canonical_hash(&payload))
                    .execute(&mut *tx)
                    .await
                    .map_err(database_error)?;
                }
                sqlx::query(
                    "INSERT INTO claims (org_id,id,request_id,user_id,statement,state,evidence)
                     VALUES ($1,$2,$3,$4,$5,'review',$6)",
                )
                .bind(actor.org_id)
                .bind(claim)
                .bind(request.id)
                .bind(actor.user_id)
                .bind(&statement)
                .bind(Json(
                    json!({"snapshot_delta":delta,"work":id,"model_seen_failing":seen_failing}),
                ))
                .execute(&mut *tx)
                .await
                .map_err(database_error)?;
                audit(
                    &mut tx,
                    actor.org_id,
                    json!({"event":"claim.submitted","claim":claim,"request":request.id,"work":id}),
                )
                .await?;
                if !automatic {
                    continue;
                }
                let decision = quality::decision(
                    measured,
                    quality::Fault::Model,
                    request.amount,
                    rules.claim_cap,
                );
                let quality::Decision::Credit { tokens, .. } = decision else {
                    reason = "review";
                    continue;
                };
                if today.saturating_add(tokens) > rules.auto_refund_daily {
                    // Above the personal daily limit a person decides, with the evidence already attached.
                    reason = "daily_limit";
                    continue;
                }
                let paid = month.saturating_add(tokens) <= rules.monthly_claim_cap
                    && pay_claim(
                        &mut tx,
                        actor.org_id,
                        claim,
                        request.id,
                        actor.user_id,
                        tokens,
                        rules.projected_payout,
                    )
                    .await?;
                let (state, credited) = if paid {
                    month += tokens;
                    today += tokens;
                    ("settled", tokens)
                } else {
                    reason = "reserve_low";
                    ("settlement_blocked", 0)
                };
                let payload = json!({"quality":measured,"decision":decision,"fault":quality::Fault::Model,
                    "rationale":summary,"automatic":true,"scoring_version":2});
                sqlx::query(
                    "UPDATE claims SET state=$3,credited=$4,decision=$5,resolved_at=now() WHERE org_id=$1 AND id=$2",
                )
                .bind(actor.org_id)
                .bind(claim)
                .bind(state)
                .bind(credited)
                .bind(Json(payload))
                .execute(&mut *tx)
                .await
                .map_err(database_error)?;
                audit(&mut tx, actor.org_id, json!({"event":"claim.decided","claim":claim,"state":state,"credited":credited,"automatic":true})).await?;
            }
        }
        let result = json!({"held":held,"passed":passed,"total":total,"reason":reason,"model_seen_failing":seen_failing,
            "not_claimable":requests.iter().filter(|r| !r.claimable && r.amount > 0).count()});
        sqlx::query(
            "UPDATE protected_work SET state=$3,after=$4,result=$5,closed_at=now() WHERE org_id=$1 AND id=$2",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(if met { "passed" } else { "failed" })
        .bind(Json(&after))
        .bind(Json(&result))
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(&mut tx, actor.org_id, json!({"event":"work.finished","work":id,"passed":passed,"total":total,"reason":reason,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        self.work(actor, id).await
    }
}

/// The checks as snapshot v1, so a reviewer sees them exactly like any other evidence.
fn snapshot(work: &Work, now: &[Seen], commit: &str, at: DateTime<Utc>) -> SnapshotV1 {
    let checks = &work.checks.0;
    let held = verdict(checks, &work.before.0, now);
    SnapshotV1 {
        schema_version: 1,
        commit_sha: commit.to_owned(),
        environment_hash: digest(format!("protected-work:{}", work.contract_id)),
        workload_hash: st_core::canonical_hash(&json!(checks)),
        captured_at: at,
        build_passed: None,
        tests_passed: count(&held),
        tests_total: held.len() as u32,
        log_signatures: checks
            .iter()
            .zip(&held)
            .filter(|(_, held)| !**held)
            .map(|(check, _)| format!("Not met: {}", check.label()))
            .collect(),
        changed_paths: checks
            .iter()
            .zip(work.before.0.iter().zip(now))
            .filter(|(_, (before, now))| (before.exists, &before.hash) != (now.exists, &now.hash))
            .map(|(check, _)| check.path.clone())
            .collect(),
        cpu_millis: None,
        peak_memory_bytes: None,
        latency_micros: None,
        artifact_hash: st_core::canonical_hash(&json!(now)),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn check(kind: CheckKind, path: &str, text: Option<&str>) -> Check {
        Check {
            kind,
            path: path.into(),
            text: text.map(str::to_owned),
        }
    }

    fn file(byte: &str, matches: bool) -> Seen {
        Seen {
            exists: true,
            hash: Some(byte.repeat(64)),
            matches,
        }
    }

    #[test]
    fn compares_each_kind_of_check() {
        let missing = Seen::default();
        let exists = check(CheckKind::Exists, "a", None);
        assert!(!exists.holds(&missing, &missing));
        assert!(exists.holds(&missing, &file("a", false)));
        let contains = check(CheckKind::Contains, "a", Some("x"));
        assert!(!contains.holds(&missing, &file("a", false)));
        assert!(contains.holds(&missing, &file("a", true)));
        let changed = check(CheckKind::Changed, "a", None);
        assert!(!changed.holds(&file("a", false), &file("a", false)));
        assert!(changed.holds(&file("a", false), &file("b", false)));
        assert!(!changed.holds(&file("a", false), &missing));
        assert_eq!(quality_of(&[true, false]).band, quality::Band::Partial);
        assert_eq!(quality_of(&[false]).band, quality::Band::Fail);
        assert_eq!(
            quality_of(&[true, true, true, false]).band,
            quality::Band::Pass
        );
    }

    #[test]
    fn paths_stay_inside_the_folder() {
        let clean = |path: &str| check(CheckKind::Exists, path, None).clean();
        assert_eq!(clean(".\\src\\hello.py").unwrap().path, "src/hello.py");
        for bad in ["", "/etc/passwd", "C:\\x.py", "../x", "a//b", "a/../b"] {
            assert!(clean(bad).is_err(), "{bad}");
        }
        assert!(check(CheckKind::Contains, "a", None).clean().is_err());
    }

    #[test]
    fn observations_must_match_the_checks() {
        let checks = [check(CheckKind::Exists, "a", None)];
        assert!(valid_seen(&checks, &[Seen::default()]).is_ok());
        assert!(valid_seen(&checks, &[]).is_err());
        let unhashed = Seen {
            exists: true,
            ..Seen::default()
        };
        assert!(valid_seen(&checks, &[unhashed]).is_err());
    }

    #[test]
    fn only_the_last_tool_attempt_shows_a_failing_model() {
        let seen = |list: &[&str]| {
            model_seen_failing(
                &list
                    .iter()
                    .map(|o| Some((*o).to_owned()))
                    .collect::<Vec<_>>(),
            )
        };
        assert!(seen(&["called", "printed", "text"]));
        assert!(!seen(&["printed", "called"]));
        assert!(!seen(&["text"]));
        assert!(!model_seen_failing(&[None]));
    }
}
