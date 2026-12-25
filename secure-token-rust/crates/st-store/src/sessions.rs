//! Browser sessions. A person signs in with their own key and then holds an opaque cookie.
use super::*;

pub const LIFETIME_HOURS: i32 = 12;
pub const IDLE_HOURS: i32 = 2;

impl Store {
    pub async fn open_session(&self, actor: Principal) -> Result<(String, DateTime<Utc>), Error> {
        let mut random = [0_u8; 32];
        OsRng.fill_bytes(&mut random);
        let raw = hex::encode(random);
        sqlx::query("DELETE FROM browser_sessions WHERE expires_at<now()-interval '7 days'")
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        let expires = sqlx::query_scalar(
            "INSERT INTO browser_sessions (token_hash,key_id,expires_at)
             VALUES ($1,$2,now()+make_interval(hours=>$3)) RETURNING expires_at",
        )
        .bind(digest(&raw))
        .bind(actor.key_id)
        .bind(LIFETIME_HOURS)
        .fetch_one(&self.0)
        .await
        .map_err(database_error)?;
        Ok((raw, expires))
    }

    pub async fn authenticate_session(&self, raw: &str) -> Result<(Principal, Limits), Error> {
        if raw.len() != 64 {
            return Err(Error::Unauthorized);
        }
        let hash = digest(raw);
        let entry: Option<(Uuid, Uuid, Uuid, String, i32, i32, bool)> = sqlx::query_as(
            "SELECT k.org_id,k.user_id,k.id,m.role,o.rpm,k.rpm,s.seen_at<now()-interval '1 minute'
             FROM browser_sessions s JOIN api_keys k ON k.id=s.key_id
             JOIN memberships m USING (org_id,user_id) JOIN organizations o ON o.id=k.org_id
             WHERE s.token_hash=$1 AND s.revoked_at IS NULL AND s.expires_at>now()
             AND s.seen_at>now()-make_interval(hours=>$2)
             AND k.revoked_at IS NULL AND m.disabled_at IS NULL",
        )
        .bind(&hash)
        .bind(IDLE_HOURS)
        .fetch_optional(&self.0)
        .await
        .map_err(database_error)?;
        let (org_id, user_id, key_id, role, org_rpm, key_rpm, stale) =
            entry.ok_or(Error::Unauthorized)?;
        if stale {
            sqlx::query("UPDATE browser_sessions SET seen_at=now() WHERE token_hash=$1")
                .bind(&hash)
                .execute(&self.0)
                .await
                .map_err(database_error)?;
        }
        Ok((
            Principal {
                org_id,
                user_id,
                key_id,
                role: parse_role(&role)?,
            },
            Limits { org_rpm, key_rpm },
        ))
    }

    pub async fn close_session(&self, raw: &str) -> Result<(), Error> {
        sqlx::query("UPDATE browser_sessions SET revoked_at=now() WHERE token_hash=$1 AND revoked_at IS NULL")
            .bind(digest(raw))
            .execute(&self.0)
            .await
            .map_err(database_error)?;
        Ok(())
    }
}
