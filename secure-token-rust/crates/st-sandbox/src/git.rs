//! Fixed read-only pilot profile. Never checks out files or runs a repository command.
use super::*;
use st_core::{digest, SnapshotV1};
use std::process::Stdio;
use tokio::process::Command;

pub struct GitChecks {
    pub projects: Vec<String>,
    pub directory: String,
    pub branch: String,
}

impl GitChecks {
    async fn git(&self, args: &[&str]) -> Result<Vec<u8>, Error> {
        let mut cmd = Command::new("git");
        cmd.env_clear()
            .env("GIT_CONFIG_NOSYSTEM", "1")
            .env("GIT_NO_REPLACE_OBJECTS", "1")
            .arg("--git-dir")
            .arg(&self.directory)
            .args([
                "-c",
                "safe.directory=*",
                "-c",
                "core.hooksPath=/dev/null",
                "--no-pager",
            ])
            .args(args)
            .stdin(Stdio::null())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        let output = tokio::time::timeout(Duration::from_secs(10), cmd.output())
            .await
            .map_err(|_| Error::Unavailable)?
            .map_err(|_| Error::Unavailable)?;
        if !output.status.success() {
            return Err(Error::Invalid(
                "revision unavailable or outside approved history",
            ));
        }
        Ok(output.stdout)
    }
    async fn capture(&self, sha: &str) -> Result<SnapshotV1, Error> {
        let tree = self.git(&["rev-parse", &format!("{sha}^{{tree}}")]).await?;
        let mut failures = vec![];
        let files = [
            "secure-token-rust/Cargo.lock",
            "secure-token-rust/Cargo.toml",
            "secure-token-rust/docs/openapi.json",
        ];
        for path in files {
            let obj = format!("{sha}:{path}");
            let size = self
                .git(&["cat-file", "-s", &obj])
                .await
                .ok()
                .and_then(|s| String::from_utf8(s).ok()?.trim().parse::<usize>().ok())
                .unwrap_or(0);
            let ok = if (1..=2_000_000).contains(&size) {
                let bytes = self.git(&["cat-file", "blob", &obj]).await?;
                if path.ends_with(".json") {
                    serde_json::from_slice::<serde_json::Value>(&bytes)
                        .is_ok_and(|v| v["paths"].is_object() && v["openapi"].is_string())
                } else {
                    let marker = if path.ends_with(".lock") {
                        "[[package]]"
                    } else {
                        "[workspace]"
                    };
                    std::str::from_utf8(&bytes)
                        .is_ok_and(|s| s.lines().any(|line| line.trim() == marker))
                }
            } else {
                false
            };
            if !ok {
                failures.push(format!("invalid or missing {path}"));
            }
        }
        Ok(SnapshotV1 {
            schema_version: 1,
            commit_sha: sha.to_owned(),
            environment_hash: digest(self.git(&["--version"]).await?),
            workload_hash: digest("secure-token-git-metadata-v1"),
            captured_at: chrono::Utc::now(),
            build_passed: None,
            tests_passed: files.len() as u32 - failures.len() as u32,
            tests_total: files.len() as u32,
            log_signatures: failures,
            changed_paths: vec![],
            cpu_millis: None,
            peak_memory_bytes: None,
            latency_micros: None,
            artifact_hash: digest(tree),
        })
    }
}

#[async_trait]
impl Sandbox for GitChecks {
    async fn reproduce(&self, job: &SandboxSpec) -> Result<SnapshotPair, Error> {
        if job.profile != "git-metadata"
            || !self
                .projects
                .contains(&format!("{}/{}", job.org_id, job.project_id))
            || ![&job.before, &job.after]
                .iter()
                .all(|s| s.len() == 40 && s.bytes().all(|b| b.is_ascii_hexdigit()))
            || !self.branch.starts_with("refs/heads/")
            || job.before == job.after
        {
            return Err(Error::Forbidden);
        }
        self.git(&["merge-base", "--is-ancestor", &job.before, &job.after])
            .await?;
        self.git(&["merge-base", "--is-ancestor", &job.after, &self.branch])
            .await?;
        let mut pre = self.capture(&job.before).await?;
        let mut post = self.capture(&job.after).await?;
        for path in [
            "secure-token-rust/Cargo.lock",
            "secure-token-rust/Cargo.toml",
            "secure-token-rust/docs/openapi.json",
        ] {
            if !self
                .git(&[
                    "diff-tree",
                    "--no-ext-diff",
                    "--no-textconv",
                    "--no-renames",
                    "--name-only",
                    "-r",
                    &job.before,
                    &job.after,
                    "--",
                    path,
                ])
                .await?
                .is_empty()
            {
                post.changed_paths.push(path.to_owned());
            }
        }
        pre.changed_paths.clear();
        if !pre.compare(&post).comparable {
            return Err(Error::Conflict);
        }
        Ok(SnapshotPair { pre, post })
    }
}
