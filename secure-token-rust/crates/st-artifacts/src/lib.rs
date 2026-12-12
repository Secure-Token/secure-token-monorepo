#![forbid(unsafe_code)]

use bytes::Bytes;
use object_store::{aws::AmazonS3Builder, path::Path, ObjectStore, PutMode};
use serde_json::Value;
use st_core::{digest, redact, Error};
use std::sync::Arc;
use uuid::Uuid;

#[derive(Clone)]
pub struct Archive(Arc<dyn ObjectStore>);

impl Archive {
    pub fn s3(bucket: &str) -> Result<Self, Error> {
        let s3 = AmazonS3Builder::from_env()
            .with_bucket_name(bucket)
            .build()
            .map_err(|_| Error::Unavailable)?;
        Ok(Self(Arc::new(s3)))
    }

    pub async fn put(
        &self,
        tenant: Uuid,
        record: Uuid,
        kind: &str,
        mut value: Value,
    ) -> Result<String, Error> {
        if !matches!(
            kind,
            "pre" | "post" | "audit" | "response" | "diff" | "logs"
        ) {
            return Err(Error::Invalid("unsupported artifact kind"));
        }
        if kind != "audit" {
            redact(&mut value);
        }
        let body = Bytes::from(value.to_string());
        let hash = digest(&body);
        let path = Path::from(format!("{tenant}/{record}/{kind}/{hash}.json"));
        match self
            .0
            .put_opts(&path, body.into(), PutMode::Create.into())
            .await
        {
            Ok(_) | Err(object_store::Error::AlreadyExists { .. }) => Ok(hash),
            Err(_) => Err(Error::Unavailable),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use object_store::memory::InMemory;
    use serde_json::json;

    #[tokio::test]
    async fn redacts_and_uses_create_only_content_addressing() {
        let archive = Archive(Arc::new(InMemory::new()));
        let tenant = Uuid::new_v4();
        let record = Uuid::new_v4();
        let first = archive
            .put(tenant, record, "logs", json!("Bearer AAAAAAAAAAAAAAAA"))
            .await
            .expect("archive fixture");
        let repeated = archive
            .put(tenant, record, "logs", json!("Bearer BBBBBBBBBBBBBBBB"))
            .await
            .expect("idempotent content hash");
        assert_eq!(first, repeated);
        let location = Path::from(format!("{tenant}/{record}/logs/{first}.json"));
        let archived = archive
            .0
            .get(&location)
            .await
            .expect("stored object")
            .bytes()
            .await
            .expect("stored bytes");
        assert_eq!(archived.as_ref(), b"\"[REDACTED]\"");
    }
}
