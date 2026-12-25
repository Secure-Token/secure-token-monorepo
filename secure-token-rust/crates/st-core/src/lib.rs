#![forbid(unsafe_code)]

use chrono::{DateTime, Utc};
use regex::Regex;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::sync::LazyLock;
use thiserror::Error;
use uuid::Uuid;

pub mod quality;
pub mod routing;

#[derive(Debug, Error)]
pub enum Error {
    #[error("invalid input: {0}")]
    Invalid(&'static str),
    #[error("invalid or revoked credential")]
    Unauthorized,
    #[error("insufficient permission")]
    Forbidden,
    #[error("record or route not found")]
    NotFound,
    #[error("wallet has insufficient tokens")]
    InsufficientTokens,
    #[error("rate or daily budget exceeded")]
    RateLimit,
    #[error("no upstream completed this request")]
    Upstream,
    #[error("invalid state or conflicting idempotency key")]
    Conflict,
    #[error("{0}")]
    Blocked(&'static str),
    #[error("service unavailable")]
    Unavailable,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    Developer,
    OrgAdmin,
    Reviewer,
}

#[derive(Clone, Copy, Debug)]
pub struct Principal {
    pub org_id: Uuid,
    pub user_id: Uuid,
    pub key_id: Uuid,
    pub role: Role,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Usage {
    pub input: i64,
    pub output: i64,
}

impl Usage {
    pub fn total(self) -> Result<i64, Error> {
        if self.input < 0 || self.output < 0 {
            return Err(Error::Invalid("negative token usage"));
        }
        self.input
            .checked_add(self.output)
            .ok_or(Error::Invalid("token count overflow"))
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SnapshotV1 {
    pub schema_version: u16,
    pub commit_sha: String,
    pub environment_hash: String,
    pub workload_hash: String,
    pub captured_at: DateTime<Utc>,
    pub build_passed: Option<bool>,
    pub tests_passed: u32,
    pub tests_total: u32,
    pub log_signatures: Vec<String>,
    pub changed_paths: Vec<String>,
    pub cpu_millis: Option<u64>,
    pub peak_memory_bytes: Option<u64>,
    pub latency_micros: Option<u64>,
    pub artifact_hash: String,
}

#[derive(Debug, PartialEq, Serialize)]
pub struct SnapshotDelta {
    pub comparable: bool,
    pub build_regression: bool,
    pub lost_test_passes: u32,
    pub new_logs: Vec<String>,
    pub latency_delta_micros: Option<i128>,
    pub memory_delta_bytes: Option<i128>,
    pub cpu_delta_millis: Option<i128>,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SandboxSpec {
    pub org_id: Uuid,
    pub project_id: Uuid,
    pub request_id: Uuid,
    pub before: String,
    pub after: String,
    pub profile: String,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct SnapshotPair {
    pub pre: SnapshotV1,
    pub post: SnapshotV1,
}

impl SnapshotV1 {
    pub fn compare(&self, post: &Self) -> SnapshotDelta {
        let comparable = self.schema_version == 1
            && post.schema_version == 1
            && self.environment_hash == post.environment_hash
            && self.workload_hash == post.workload_hash
            && self.tests_total == post.tests_total;
        let difference = |before: Option<u64>, after: Option<u64>| {
            before
                .zip(after)
                .filter(|_| comparable)
                .map(|(a, b)| i128::from(b) - i128::from(a))
        };
        SnapshotDelta {
            comparable,
            build_regression: comparable
                && self.build_passed == Some(true)
                && post.build_passed == Some(false),
            lost_test_passes: if comparable {
                self.tests_passed.saturating_sub(post.tests_passed)
            } else {
                0
            },
            new_logs: post
                .log_signatures
                .iter()
                .filter(|line| comparable && !self.log_signatures.contains(line))
                .cloned()
                .collect(),
            latency_delta_micros: difference(self.latency_micros, post.latency_micros),
            memory_delta_bytes: difference(self.peak_memory_bytes, post.peak_memory_bytes),
            cpu_delta_millis: difference(self.cpu_millis, post.cpu_millis),
        }
    }
}

pub fn digest(value: impl AsRef<[u8]>) -> String {
    hex::encode(Sha256::digest(value.as_ref()))
}

pub fn canonical_hash(value: &Value) -> String {
    // serde_json's default map uses sorted keys.
    digest(value.to_string())
}

static SECRET: LazyLock<Option<Regex>> = LazyLock::new(|| {
    Regex::new(r"(?is)-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----|\b(?:sk-st-|sk-ant-|sk-proj-|sk-|ghp_|github_pat_|xox[baprs]-)[A-Za-z0-9_-]{12,}|\bBearer\s+[A-Za-z0-9._~+/=-]{12,}|\b(?:password|api[_-]?key|secret|access[_-]?token)\s*[:=]\s*[^\s,;]{8,}").ok()
});

pub fn redact(value: &mut Value) {
    match value {
        Value::String(s) => {
            if let Some(pattern) = SECRET.as_ref() {
                *s = pattern.replace_all(s, "[REDACTED]").into_owned();
            }
        }
        Value::Array(items) => items.iter_mut().for_each(redact),
        Value::Object(fields) => fields.values_mut().for_each(redact),
        _ => {}
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn matched_snapshots_record_only_new_regressions() {
        let pre = SnapshotV1 {
            schema_version: 1,
            commit_sha: "before".into(),
            environment_hash: "environment".into(),
            workload_hash: "checks".into(),
            captured_at: Utc::now(),
            build_passed: Some(true),
            tests_passed: 2,
            tests_total: 2,
            log_signatures: vec!["known".into()],
            changed_paths: vec![],
            cpu_millis: Some(10),
            peak_memory_bytes: Some(20),
            latency_micros: Some(30),
            artifact_hash: "one".into(),
        };
        let mut post = pre.clone();
        post.tests_passed = 1;
        post.build_passed = Some(false);
        post.latency_micros = Some(45);
        post.log_signatures.push("new".into());
        let delta = pre.compare(&post);
        assert!(delta.comparable);
        assert!(delta.build_regression);
        assert_eq!(delta.lost_test_passes, 1);
        assert_eq!(delta.new_logs, ["new"]);
        assert_eq!(delta.latency_delta_micros, Some(15));
        post.workload_hash = "different".into();
        let delta = pre.compare(&post);
        assert!(!delta.comparable);
        assert_eq!(delta.latency_delta_micros, None);
    }

    #[test]
    fn usage_and_redaction_preserve_shape() {
        assert_eq!(
            Usage {
                input: 3,
                output: 6
            }
            .total()
            .expect("valid usage"),
            9
        );
        assert!(Usage {
            input: -1,
            output: 1
        }
        .total()
        .is_err());
        let mut payload = json!({"messages": ["hello", {"token": "Bearer AAAAAAAAAAAAAAAA"}]});
        redact(&mut payload);
        assert_eq!(
            payload,
            json!({"messages": ["hello", {"token": "[REDACTED]"}]})
        );
        assert_eq!(
            canonical_hash(&json!({"b": 1, "a": 2})),
            canonical_hash(&json!({"a": 2, "b": 1}))
        );
    }
}
