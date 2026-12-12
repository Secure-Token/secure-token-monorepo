# Getting started

This guide takes a new machine to a running system with demo users. Commands are for Windows PowerShell from the
repository root; the same steps work on macOS/Linux with `python3` and `./.venv/bin/python`.

## 1. Prerequisites

| Tool | Version | Why |
|---|---|---|
| Python | 3.11+ | Backend |
| Node.js | 20+ | Frontend |
| Docker Desktop | running | PostgreSQL container, and the command sandbox |
| Git | any recent | Cloning project repositories and committing agent changes |
| Ollama (optional) | any | Local model. Pull the default with `ollama pull qwen3:4b` |

## 2. Install

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm install
Copy-Item .env.example .env      # then edit .env (see below)
```

Edit `.env`. Every setting is described in [CONFIGURATION.md](CONFIGURATION.md). The minimum:

- Leave `DATABASE_URL` as is to use the Docker PostgreSQL.
- Optionally add `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `MISTRAL_AI_API_KEY` and set `ST_LLM_PROVIDER` /
  `ST_LLM_FALLBACKS` to choose the model order. Without keys, the local Ollama model is used.
- Optionally add `TAVILY_API_KEY` for web research and `SMTP_*` for real email.

`.env` format: `NAME=value`. Text after ` #` on an unquoted line is a comment. Never commit `.env`.

## 3. Start

```powershell
.\scripts\start.ps1 -Seed
```

This one script:

1. starts the PostgreSQL container and waits until it is healthy;
2. applies all database migrations (`alembic upgrade head`);
3. with `-Seed`, creates the demo users, two demo projects with sample git repositories, tasks in every state, feedback and insurance claims, and writes it all to [USERS_INFO.md](USERS_INFO.md) (`python scripts/seed_demo.py --users-only` for accounts only);
4. verifies the database and migration revision;
5. starts the API on `http://127.0.0.1:8000`.

In a second terminal start the web app, and in a third the harness worker (it runs the agents):

```powershell
npm run dev                                                       # http://127.0.0.1:5173
.\.venv\Scripts\python.exe -m src.st_app.worker --worker-id w1    # executes plan tasks
```

Optional Pool workers (only if you use insurance claims):

```powershell
.\.venv\Scripts\python.exe -m src.st_app.pool.workers outbox --loop   # delivers signed status callbacks to Core
.\.venv\Scripts\python.exe -m src.st_app.pool.workers settle --loop   # settles approved claims
```

Everything in containers instead: `docker compose up --build` starts PostgreSQL, the API, a worker and the Pool
outbox worker.

## 4. Sign in

Open `http://127.0.0.1:5173` and sign in with an account from [USERS_INFO.md](USERS_INFO.md), for example the
member or admin. The provider portal is at `http://127.0.0.1:5173/provider` with the `@demo-pool` accounts.

Creating your own first account on an empty database (registration is invitation-only):

```powershell
.\.venv\Scripts\python.exe -m src.st_app.bootstrap create-user --email you@example.com --name "You"
```

Everyone else joins by invitation from **Team & roles**.

## 5. Your first task

1. **Create or pick a project.** In **Projects**, connect a repository: a local folder path, or a public HTTPS
   GitHub/GitLab/Bitbucket URL, which is cloned into `.st_repositories/`.
2. **Open the Agent workspace** and type a request, e.g. `Fix the timeout in the login handler`.
   A question like `what's the progress?` gets a chat reply instead.
3. **Review the requirement.** Read the findings and clarifying questions, answer them, edit if needed, and
   **Approve** the R2 version.
4. **Generate documents** (PRD / Architecture / SDD) and **Accept & send to harness**.
5. **Approve the PRE snapshot** in the workflow panel (one decision: approve or reject the newest capture).
6. **Accept the artifact manifest**, then **Auto plan**. The worker picks up the steps; the progress shows live.
7. **Review** each step's diff when it reaches *Review required*, then approve. The change is merged into your
   repository and committed on branch `st/task-<id>`.
8. Check **Usage & spend** for the exact tokens used and **Approvals** / **Security** for the audit trail.

## 6. Turning on MFA

Privileged actions (inviting people, changing roles, granting agents) need two-factor sign-in. The first time, the
app shows a QR code: scan it with an authenticator app (Google Authenticator, Microsoft Authenticator, 1Password,
Authy) and enter the 6-digit code. After that you are asked for your password and code only for privileged
actions, at most every 5 minutes.

## 7. Troubleshooting

| Symptom | Cause and fix |
|---|---|
| `start.ps1` says PostgreSQL did not become healthy | Docker Desktop is not running. Start it and retry. |
| Alembic error on start | Run `.\scripts\reset_dev_db.ps1 -Confirm` to recreate the development database (destroys dev data). |
| Creating a project fails with a path error | A bad `ST_REPOSITORY_ROOT` in `.env`. Leave it empty to use `.st_repositories/`. |
| MFA setup fails with a key error | `ST_DATA_ENCRYPTION_KEY` is not a valid Fernet key. Leave it empty to auto-generate one in `.st_keys/`. |
| Plan steps never start | The worker is not running (step 3). |
| Model calls time out | The local model is slow. `ST_LOCAL_TIMEOUT_SECONDS` / `ST_AGENT_TIMEOUT_SECONDS` default to 600 s. |
| No emails arrive | SMTP is not configured; emails are written to `.st_mail/` and the link is printed in the API log. |
| Commands refused: sandbox unavailable | Docker is not running. Start it, or (unsafe, dev only) set `ST_ALLOW_UNSANDBOXED=true`. |
