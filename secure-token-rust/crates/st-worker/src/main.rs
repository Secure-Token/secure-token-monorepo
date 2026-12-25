#![forbid(unsafe_code)]

use anyhow::Context;
use st_sandbox::{ExternalSandbox, Sandbox};
use st_store::Store;
use std::time::Duration;

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let telemetry = tokio::task::spawn_blocking(|| st_telemetry::init("st-worker")).await??;
    let url = std::env::var("DATABASE_URL").context("DATABASE_URL is required")?;
    let store = Store::connect(&url)
        .await
        .map_err(anyhow::Error::from_boxed)?;
    let sandbox: Option<Box<dyn Sandbox>> = match std::env::var("ST_SANDBOX_URL") {
        Ok(url) if !url.is_empty() => Some(Box::new(ExternalSandbox::new(
            url.parse()?,
            std::env::var("ST_SANDBOX_KEY").context("ST_SANDBOX_KEY is required")?,
        )?)),
        _ if std::env::var("ST_GIT_PROJECTS").is_ok_and(|s| !s.is_empty()) => {
            Some(Box::new(st_sandbox::git::GitChecks {
                projects: std::env::var("ST_GIT_PROJECTS")?
                    .split(',')
                    .map(str::to_owned)
                    .collect(),
                directory: std::env::var("ST_GIT_DIRECTORY")?,
                branch: std::env::var("ST_GIT_BRANCH")?,
            }))
        }
        _ => None,
    };
    let redis = std::env::var("REDIS_URL")
        .ok()
        .and_then(|url| redis::Client::open(url).ok());
    let mut connection = match redis {
        Some(redis) => redis.get_connection_manager().await.ok(),
        None => None,
    };
    let instance = uuid::Uuid::new_v4();
    let runner_mode = match (&sandbox, std::env::var("ST_SANDBOX_URL")) {
        (None, _) => "manual",
        (Some(_), Ok(url)) if !url.is_empty() => "external",
        (Some(_), _) => "git_metadata",
    };
    let mut heartbeat = tokio::time::interval(Duration::from_secs(15));
    let mut recovery = tokio::time::interval(Duration::from_secs(60));
    loop {
        if let Some(runner) = &sandbox {
            if let Err(error) = run_snapshot(&store, runner.as_ref()).await {
                tracing::warn!(%error,"snapshot task will retry");
            }
        }
        let delay = match store.prepare_next_claim().await {
            Ok(true) => continue,
            Ok(false) => Duration::from_millis(500),
            Err(error) => {
                tracing::warn!(%error, "claim preparation will retry");
                Duration::from_secs(3)
            }
        };
        tokio::select! {
            _ = heartbeat.tick() => {
                if let Err(error) = store.heartbeat(instance, runner_mode).await {
                    tracing::warn!(%error, "worker heartbeat was not recorded");
                }
            }
            _ = recovery.tick() => {
                if let Err(error) = store.recover_incomplete_request().await {
                    tracing::warn!(%error, "stalled request recovery will retry");
                }
            }
            _ = wait_for_notification(&mut connection, delay) => {},
            signal = tokio::signal::ctrl_c() => {
                signal?;
                break;
            }
        }
    }
    if let Some(telemetry) = telemetry {
        telemetry.shutdown()?;
    }
    Ok(())
}

async fn wait_for_notification(
    connection: &mut Option<redis::aio::ConnectionManager>,
    delay: Duration,
) {
    if let Some(connection) = connection {
        let message: redis::RedisResult<redis::Value> = redis::cmd("XREAD")
            .arg("BLOCK")
            .arg(delay.as_millis() as u64)
            .arg("COUNT")
            .arg(1)
            .arg("STREAMS")
            .arg("st:jobs")
            .arg("$")
            .query_async(connection)
            .await;
        if message.is_ok() {
            return;
        }
    }
    tokio::time::sleep(delay).await;
}

async fn run_snapshot(store: &Store, runner: &dyn Sandbox) -> anyhow::Result<()> {
    if let Some(job) = store.lease_snapshot_job().await? {
        let result = match runner.reproduce(&job.specification.0).await {
            Ok(evidence) => Some(evidence),
            Err(error) => {
                tracing::warn!(%error, "external sandbox reproduction failed");
                None
            }
        };
        store.complete_snapshot_job(&job, result).await?;
    }
    Ok(())
}
