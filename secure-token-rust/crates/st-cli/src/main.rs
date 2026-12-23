#![forbid(unsafe_code)]

use anyhow::Context;
use clap::{Parser, Subcommand};
use serde_json::json;
use st_store::Store;
use uuid::Uuid;

#[derive(Parser)]
#[command(
    name = "secure-token",
    about = "Secure-Token client and local bootstrap"
)]
struct Options {
    #[arg(long, env = "ST_BASE_URL", default_value = "http://127.0.0.1:8080")]
    base_url: String,
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    Bootstrap {
        #[arg(long)]
        organization: String,
        #[arg(long, default_value_t = 100_000)]
        wallet: i64,
        #[arg(long, default_value_t = 100_000)]
        reserve: i64,
    },
    Chat {
        prompt: String,
        #[arg(long, default_value = "auto")]
        model: String,
        #[arg(long, requires = "project")]
        team: Option<Uuid>,
        #[arg(long, requires = "team")]
        project: Option<Uuid>,
        #[arg(long, requires = "contract_version")]
        contract: Option<Uuid>,
        #[arg(long, requires = "contract")]
        contract_version: Option<i32>,
    },
    Claim {
        request: Uuid,
        statement: String,
    },
    ClaimStatus {
        id: Uuid,
    },
    Usage,
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    let options = Options::parse();
    if let Command::Bootstrap {
        organization,
        wallet,
        reserve,
    } = options.command
    {
        let database = std::env::var("DATABASE_URL").context("DATABASE_URL is required")?;
        let store = Store::connect(&database)
            .await
            .map_err(anyhow::Error::from_boxed)?;
        let (actor, key) = store.bootstrap(&organization, wallet, reserve).await?;
        println!(
            "Organization: {}\nUser: {}\nDeveloper key (shown once): {}",
            actor.org_id, actor.user_id, key
        );
        return Ok(());
    }
    let key = std::env::var("ST_API_KEY").context("ST_API_KEY is required")?;
    let client = reqwest::Client::new();
    let base = options.base_url.trim_end_matches('/');
    let request = match options.command {
        Command::Bootstrap { .. } => return Ok(()),
        Command::Chat {
            prompt,
            model,
            team,
            project,
            contract,
            contract_version,
        } => {
            let mut request = client
                .post(format!("{base}/v1/chat/completions"))
                .json(&json!({
                    "model":model,"messages":[{"role":"user","content":prompt}]
                }));
            if let (Some(team), Some(project)) = (team, project) {
                request = request
                    .header("x-team-id", team.to_string())
                    .header("x-project-id", project.to_string());
            }
            if let (Some(contract), Some(version)) = (contract, contract_version) {
                request = request
                    .header("x-contract-id", contract.to_string())
                    .header("x-contract-version", version.to_string());
            }
            request
        }
        Command::Claim { request, statement } => client
            .post(format!("{base}/api/claims"))
            .json(&json!({"request_id":request,"statement":statement})),
        Command::ClaimStatus { id } => client.get(format!("{base}/api/claims/{id}")),
        Command::Usage => client.get(format!("{base}/api/usage")),
    };
    let response = request
        .bearer_auth(key)
        .send()
        .await
        .context("could not reach gateway")?;
    let status = response.status();
    if let Some(n) = response
        .headers()
        .get("x-estimated-input-tokens-saved")
        .and_then(|v| v.to_str().ok())
    {
        eprintln!("Estimated input tokens saved: {n}");
    }
    if let Some(id) = response
        .headers()
        .get("x-request-id")
        .and_then(|h| h.to_str().ok())
    {
        eprintln!("Request: {id}");
    }
    println!("{}", response.text().await?);
    anyhow::ensure!(status.is_success(), "gateway returned {status}");
    Ok(())
}
