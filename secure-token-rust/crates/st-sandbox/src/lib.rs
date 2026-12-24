#![forbid(unsafe_code)]

pub mod git;
use async_trait::async_trait;
use reqwest::{Client, Url};
use st_core::{Error, SandboxSpec, SnapshotPair};
use std::time::Duration;

#[async_trait]
pub trait Sandbox: Send + Sync {
    async fn reproduce(&self, job: &SandboxSpec) -> Result<SnapshotPair, Error>;
}

pub struct ExternalSandbox {
    client: Client,
    endpoint: Url,
    secret: String,
}

impl ExternalSandbox {
    pub fn new(endpoint: Url, secret: String) -> Result<Self, Error> {
        if endpoint.scheme() != "https"
            || !endpoint.username().is_empty()
            || endpoint.password().is_some()
            || endpoint.query().is_some()
            || endpoint.fragment().is_some()
            || secret.len() < 32
        {
            return Err(Error::Invalid(
                "sandbox requires an HTTPS endpoint and a service credential",
            ));
        }
        let client = Client::builder()
            .redirect(reqwest::redirect::Policy::none())
            .timeout(Duration::from_secs(180))
            .build()
            .map_err(|_| Error::Unavailable)?;
        Ok(Self {
            client,
            endpoint,
            secret,
        })
    }
}

#[async_trait]
impl Sandbox for ExternalSandbox {
    async fn reproduce(&self, job: &SandboxSpec) -> Result<SnapshotPair, Error> {
        let mut response = self
            .client
            .post(self.endpoint.clone())
            .bearer_auth(&self.secret)
            .header("Idempotency-Key", job.request_id.to_string())
            .json(job)
            .send()
            .await
            .map_err(|_| Error::Upstream)?
            .error_for_status()
            .map_err(|_| Error::Upstream)?;
        let mut bytes = Vec::new();
        while let Some(chunk) = response.chunk().await.map_err(|_| Error::Upstream)? {
            if bytes.len().saturating_add(chunk.len()) > 1_048_576 {
                return Err(Error::Upstream);
            }
            bytes.extend_from_slice(&chunk);
        }
        let pair: SnapshotPair = serde_json::from_slice(&bytes).map_err(|_| Error::Upstream)?;
        if pair.pre.commit_sha != job.before
            || pair.post.commit_sha != job.after
            || !pair.pre.compare(&pair.post).comparable
            || pair.pre.tests_passed > pair.pre.tests_total
            || pair.post.tests_passed > pair.post.tests_total
        {
            return Err(Error::Invalid(
                "sandbox did not reproduce the pinned workload",
            ));
        }
        Ok(pair)
    }
}
