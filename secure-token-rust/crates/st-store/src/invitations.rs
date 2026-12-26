//! Application invitations. The single-use link is the proof of identity, so it is delivered privately.
use super::*;
use admin::{lock_admin, text};

pub const LIFETIME_DAYS: i32 = 7;

#[derive(Debug, Deserialize)]
pub struct NewInvitation {
    pub display_name: String,
    pub contact: Option<String>,
    pub role: Role,
    pub team_id: Uuid,
    pub project_id: Option<Uuid>,
    #[serde(default)]
    pub initial_wallet: i64,
}

#[derive(FromRow)]
struct Pending {
    org_id: Uuid,
    id: Uuid,
    role: String,
    display_name: String,
    contact: Option<String>,
    team_id: Uuid,
    project_id: Option<Uuid>,
    initial_wallet: i64,
}

fn invitation_token() -> String {
    let mut random = [0_u8; 32];
    OsRng.fill_bytes(&mut random);
    format!("st-invite-{}", hex::encode(random))
}

// The inviter must still be an active administrator who can reach the project, and the
// invited team must still work in the project. Otherwise the grant is no longer valid.
const OPEN: &str = "FROM invitations i JOIN organizations o ON o.id=i.org_id
  JOIN teams t ON (t.org_id,t.id)=(i.org_id,i.team_id)
  LEFT JOIN projects p ON (p.org_id,p.id)=(i.org_id,i.project_id)
  JOIN memberships a ON (a.org_id,a.user_id)=(i.org_id,i.created_by)
  WHERE i.token_hash=$1 AND i.accepted_at IS NULL AND i.cancelled_at IS NULL AND i.expires_at>now()
  AND a.role='org_admin' AND a.disabled_at IS NULL
  AND (i.project_id IS NULL OR (EXISTS(SELECT 1 FROM project_teams l WHERE (l.org_id,l.project_id,l.team_id)
    =(i.org_id,i.project_id,i.team_id) AND l.revoked_at IS NULL) AND EXISTS(SELECT 1 FROM project_members pm
    WHERE (pm.org_id,pm.project_id,pm.user_id)=(i.org_id,i.project_id,i.created_by))))";

impl Store {
    pub async fn create_invitation(
        &self,
        actor: Principal,
        new: NewInvitation,
    ) -> Result<(Uuid, String, DateTime<Utc>), Error> {
        let role = match new.role {
            Role::Developer => "developer",
            Role::Reviewer => "reviewer",
            Role::OrgAdmin => {
                return Err(Error::Invalid(
                    "invite as developer or reviewer, then promote the member",
                ))
            }
        };
        if new.initial_wallet < 0 {
            return Err(Error::Invalid("initial wallet must be nonnegative"));
        }
        let name = text(&new.display_name, 120)?;
        let contact = new
            .contact
            .as_deref()
            .filter(|v| !v.trim().is_empty())
            .map(|v| text(v, 254))
            .transpose()?;
        if let Some(project) = new.project_id {
            let teams = self.linked_teams(actor, project).await?;
            if !teams.iter().any(|team| team["id"] == json!(new.team_id)) {
                return Err(Error::Invalid("the project belongs to another team"));
            }
        }
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let id = Uuid::new_v4();
        let raw = invitation_token();
        let expires = sqlx::query_scalar(
            "INSERT INTO invitations (org_id,id,token_hash,display_name,contact,role,team_id,project_id,
             initial_wallet,created_by,expires_at) VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,
             now()+make_interval(days=>$11)) RETURNING expires_at",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(digest(&raw))
        .bind(name)
        .bind(contact)
        .bind(role)
        .bind(new.team_id)
        .bind(new.project_id)
        .bind(new.initial_wallet)
        .bind(actor.user_id)
        .bind(LIFETIME_DAYS)
        .fetch_one(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(&mut tx, actor.org_id, json!({"event":"invitation.created","invitation":id,"role":role,"team":new.team_id,"project":new.project_id,"actor":actor.user_id})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok((id, raw, expires))
    }

    /// Replace the link. The previous one stops working at the same moment.
    pub async fn reissue_invitation(
        &self,
        actor: Principal,
        id: Uuid,
    ) -> Result<(String, DateTime<Utc>), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let raw = invitation_token();
        let expires = sqlx::query_scalar(
            "UPDATE invitations SET token_hash=$3,issued=issued+1,created_by=$4,
             expires_at=now()+make_interval(days=>$5) WHERE org_id=$1 AND id=$2
             AND accepted_at IS NULL AND cancelled_at IS NULL RETURNING expires_at",
        )
        .bind(actor.org_id)
        .bind(id)
        .bind(digest(&raw))
        .bind(actor.user_id)
        .bind(LIFETIME_DAYS)
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::Conflict)?;
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"invitation.reissued","invitation":id,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)?;
        Ok((raw, expires))
    }

    pub async fn cancel_invitation(&self, actor: Principal, id: Uuid) -> Result<(), Error> {
        let mut tx = self.0.begin().await.map_err(database_error)?;
        lock_admin(&mut tx, actor).await?;
        let changed = sqlx::query(
            "UPDATE invitations SET cancelled_at=now() WHERE org_id=$1 AND id=$2
             AND accepted_at IS NULL AND cancelled_at IS NULL",
        )
        .bind(actor.org_id)
        .bind(id)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        if changed.rows_affected() == 0 {
            return Err(Error::Conflict);
        }
        audit(
            &mut tx,
            actor.org_id,
            json!({"event":"invitation.cancelled","invitation":id,"actor":actor.user_id}),
        )
        .await?;
        tx.commit().await.map_err(database_error)
    }

    pub async fn list_invitations(&self, actor: Principal) -> Result<Vec<Json<Value>>, Error> {
        admin::admin_only(actor)?;
        sqlx::query_scalar(
            "SELECT jsonb_build_object('id',i.id,'display_name',i.display_name,'contact',i.contact,'role',i.role,
             'team_id',i.team_id,'team',t.name,'project_id',i.project_id,'project',p.name,
             'initial_wallet',i.initial_wallet,'created_at',i.created_at,'expires_at',i.expires_at,'issued',i.issued,
             'accepted_at',i.accepted_at,'accepted_by',i.accepted_by,'cancelled_at',i.cancelled_at,
             'state',CASE WHEN i.accepted_at IS NOT NULL THEN 'accepted' WHEN i.cancelled_at IS NOT NULL THEN 'cancelled'
               WHEN i.expires_at<=now() THEN 'expired' ELSE 'pending' END)
             FROM invitations i JOIN teams t ON (t.org_id,t.id)=(i.org_id,i.team_id)
             LEFT JOIN projects p ON (p.org_id,p.id)=(i.org_id,i.project_id)
             WHERE i.org_id=$1 ORDER BY i.created_at DESC LIMIT 200",
        )
        .bind(actor.org_id)
        .fetch_all(&self.0)
        .await
        .map_err(database_error)
    }

    pub async fn preview_invitation(&self, raw: &str) -> Result<Value, Error> {
        let row: Option<Json<Value>> = sqlx::query_scalar(&format!(
            "SELECT jsonb_build_object('organization',o.name,'team',t.name,'project',p.name,'role',i.role,
             'display_name',i.display_name,'expires_at',i.expires_at,'initial_wallet',i.initial_wallet) {OPEN}"
        ))
        .bind(digest(raw))
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        row.map(|value| value.0).ok_or(Error::NotFound)
    }

    pub async fn accept_invitation(
        &self,
        raw: &str,
        display_name: Option<&str>,
    ) -> Result<Value, Error> {
        let name = display_name.map(|v| text(v, 120)).transpose()?;
        let mut tx = self.0.begin().await.map_err(database_error)?;
        // Match the lock order used by administration: organization first, then the invitation.
        sqlx::query(
            "SELECT o.id FROM organizations o JOIN invitations i ON i.org_id=o.id
            WHERE i.token_hash=$1 FOR UPDATE OF o",
        )
        .bind(digest(raw))
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        let invite: Pending = sqlx::query_as(&format!(
            "SELECT i.org_id,i.id,i.role,i.display_name,i.contact,i.team_id,i.project_id,i.initial_wallet
             {OPEN} FOR UPDATE OF i"
        ))
        .bind(digest(raw))
        .fetch_optional(&mut *tx)
        .await
        .map_err(database_error)?
        .ok_or(Error::NotFound)?;
        let org = invite.org_id;
        let user = Uuid::new_v4();
        let wallet = Uuid::new_v4();
        let key = Uuid::new_v4();
        let secret = token();
        sqlx::query("INSERT INTO memberships (org_id,user_id,role,display_name,contact) VALUES ($1,$2,$3,$4,$5)")
            .bind(org)
            .bind(user)
            .bind(&invite.role)
            .bind(name.as_ref().unwrap_or(&invite.display_name))
            .bind(&invite.contact)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        sqlx::query("INSERT INTO accounts (org_id,id,owner_id,kind) VALUES ($1,$2,$3,'wallet')")
            .bind(org)
            .bind(wallet)
            .bind(user)
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        if invite.initial_wallet > 0 {
            let funding = account(&mut tx, org, "funding", None).await?;
            transfer(
                &mut tx,
                org,
                &format!("member:{user}:wallet"),
                funding.id,
                wallet,
                invite.initial_wallet,
            )
            .await?;
        }
        if let Some(project) = invite.project_id {
            admin::grant_project(&mut tx, org, invite.team_id, project, user).await?;
        } else {
            sqlx::query("INSERT INTO team_members (org_id,team_id,user_id) VALUES ($1,$2,$3)")
                .bind(org)
                .bind(invite.team_id)
                .bind(user)
                .execute(&mut *tx)
                .await
                .map_err(database_error)?;
        }
        sqlx::query("INSERT INTO api_keys (id,org_id,user_id,key_hash,label) VALUES ($1,$2,$3,$4,'First key')")
            .bind(key)
            .bind(org)
            .bind(user)
            .bind(digest(&secret))
            .execute(&mut *tx)
            .await
            .map_err(database_error)?;
        sqlx::query(
            "UPDATE invitations SET accepted_at=now(),accepted_by=$3 WHERE org_id=$1 AND id=$2",
        )
        .bind(org)
        .bind(invite.id)
        .bind(user)
        .execute(&mut *tx)
        .await
        .map_err(database_error)?;
        audit(&mut tx, org, json!({"event":"invitation.accepted","invitation":invite.id,"user":user,"role":invite.role,"key_id":key})).await?;
        tx.commit().await.map_err(database_error)?;
        Ok(
            json!({"user_id":user,"key_id":key,"key":secret,"team_id":invite.team_id,"project_id":invite.project_id}),
        )
    }
}
