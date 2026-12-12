# Configuration

All settings are environment variables. For local runs they are read from `.env` in the repository root
(`dotenv.py`; variables already set in the environment win; skipped during tests). Start from `.env.example`.

`.env` format: `NAME=value`. On an unquoted line, text after ` #` is a comment. An empty value means "not set".

## Database

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `postgresql+psycopg://secure_token:secure_token_dev_only@127.0.0.1:5432/secure_token` | PostgreSQL (the only supported database) |
| `DATABASE_POOL_SIZE`, `DATABASE_MAX_OVERFLOW` | `10`, `20` | Connections per API or worker process (30 at peak). Sized for 50 concurrent users (tested in `tests/load`); keep the sum across processes under PostgreSQL's `max_connections` (100 by default) |
| `DATABASE_POOL_TIMEOUT`, `DATABASE_CONNECT_TIMEOUT`, `DATABASE_STATEMENT_TIMEOUT_MS` | `30`, `10`, `30000` | Waits; a request that cannot get a connection in time gets `503 DATABASE_UNAVAILABLE` with `Retry-After` |
| `TEST_DATABASE_URL` | local Compose DB | Tests (isolated schemas) |

## Models and research

| Variable | Default | Purpose |
|---|---|---|
| `OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Local model server |
| `QWEN_MODEL` | `qwen3:4b` | Local model |
| `ST_LOCAL_CONTEXT_WINDOW`, `ST_LOCAL_MAX_OUTPUT_TOKENS` | model defaults | Local model limits |
| `ST_LOCAL_TIMEOUT_SECONDS` | `600` | Local model call timeout |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_API_BASE_URL`, `ANTHROPIC_MODEL` | — / — / `claude-opus-5-5` | Anthropic |
| `OPENAI_API_KEY`, `OPENAI_API_BASE_URL`, `OPENAI_MODEL` | — / — / `gpt-5` | OpenAI |
| `MISTRAL_AI_API_KEY`, `MISTRAL_AI_BASE_URL`, `MISTRAL_MODEL` | — / `https://api.mistral.ai/v1` / `mistral-medium-latest` | Mistral |
| `ST_LLM_PROVIDER` | `local` | First provider tried |
| `ST_LLM_FALLBACKS` | empty | Next providers, comma-separated |
| `ST_AGENT_MODEL` | unset | Pin agent calls to one registered model |
| `ST_AGENT_TIMEOUT_SECONDS` | `600` | Agent model call timeout |
| `TAVILY_API_KEY` | — | Web research (skipped without it) |
| `GEMINI_API_KEY`, `GEMINI_MODEL` | — / `gemini-flash-latest` | Gemini |
| `DEEPSEEK_API_KEY`, `DEEPSEEK_MODEL` | — / `deepseek-flash` | DeepSeek |
| `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `CEREBRAS_API_KEY`, `GITHUB_MODELS_TOKEN`, `HF_TOKEN` (+ `*_MODEL`) | — | Free-tier hosts; each enables that provider's roster models |
| `ST_SPECIALIST_ROUTING` | `true` | Send each task class to its best roster model first ([MODEL_SELECTION.md](MODEL_SELECTION.md)) |
| `ST_ROSTER_DISABLE` | empty | Comma-separated model ids to switch off |
| `ST_MODEL_ROSTER` | built-in | Path to a JSON roster that replaces the built-in one |
| `ST_MAX_CALL_SECONDS` | `900` | Longest one model call may keep its step's lease alive |
| `ST_SANDBOX_IMAGE` | `secure-token-sandbox:latest` | Docker image for sandboxed commands; falls back to `python:3.11-slim` if not built (`docker build -t secure-token-sandbox:latest -f sandbox/Dockerfile .`) |
| `GROQ_API_KEY`, `GROQ_MODEL` | — / `openai/gpt-oss-120b` | Groq (free tier) |
| `CEREBRAS_API_KEY`, `CEREBRAS_MODEL` | — / `gpt-oss-120b` | Cerebras (free tier) |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | — / `openrouter/free` | OpenRouter (free models) |
| `GITHUB_MODELS_TOKEN`, `GITHUB_MODELS_MODEL` | — / `openai/gpt-4.1` | GitHub Models (free tier); `GITHUB_TOKEN` is never used |
| `HF_TOKEN`, `HF_MODEL` | — / `Qwen/Qwen4-35B-A3B` | Hugging Face router |
| `VLLM_API_BASE_URL` | — | Self-hosted vLLM adapter, not in the provider chain |

## Identity, sessions and email

| Variable | Default | Purpose |
|---|---|---|
| `ST_COOKIE_SECURE` | `false` | Set `true` behind HTTPS |
| `ST_SESSION_IDLE_MINUTES` / `ST_SESSION_ABSOLUTE_HOURS` | `30` / `12` | Session lifetime |
| `ST_REQUIRE_MFA_FOR_PRIVILEGED` | `true` | TOTP required for privileged actions |
| `ST_REAUTH_WINDOW_SECONDS` | `300` | Step-up validity (can only be shortened) |
| `ST_ALLOWED_ORIGINS` | `http://localhost:5173,http://127.0.0.1:5173` | Allowed browser origins (CORS and CSRF) |
| `ST_BOOTSTRAP_PASSWORD` | prompt | Non-interactive `bootstrap create-user` |
| `ST_DATA_ENCRYPTION_KEY` | generated in `ST_KEY_DIR` | Fernet key for TOTP secrets and stored tokens (must be a valid Fernet key) |
| `ST_KEY_DIR` | `.st_keys` | Ed25519 and data keys |
| `SMTP_HOST`, `SMTP_PORT`, `SMTP_SECURITY` (`starttls`/`ssl`/`none`), `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, `SMTP_TIMEOUT_SECONDS` | unset | Outgoing email. Gmail: `smtp.gmail.com`, 587, `starttls`, your address and an **App Password**. An empty `SMTP_FROM` sends from `SMTP_USERNAME`. Missing credentials are reported once at startup and in Settings → Account. Mail to `.local`/`.test`/`example.*` addresses always goes to the outbox |
| `ST_DEMO_EMAIL_INBOX` | unset | Seed only: every demo account becomes `you+<name>@domain`, so real mail reaches your one inbox |
| `ST_DEMO_EMAIL_DOMAIN` | `demo.securetoken.local` | Seed only: domain for demo accounts |
| `ST_DEMO_PROVIDER_ORG` | first "demo" provider | Org id or name used by **Connect the demo provider** (development only) |
| `ST_APP_URL` | `http://localhost:5173` | Base for links in emails |
| `ST_MAIL_OUTBOX` | `.st_mail` | Where emails go when SMTP is not set |

## Repositories, workspaces and execution

| Variable | Default | Purpose |
|---|---|---|
| `ST_REPOSITORY_ROOT` | `.st_repositories` | Where Git URLs are cloned |
| `ST_WORKSPACE_ROOT` | `.st_workspaces` | Per-task agent workspaces |
| `ST_BLOB_ROOT` | `.st_blobs` | Content-addressed blob store |
| `ST_GIT_AUTOCOMMIT` | `true` | Commit merged agent changes on `st/task-<id>` (never pushed) |
| `ST_ALLOW_UNSANDBOXED` | `false` | Allow commands without Docker (development only, unsafe) |
| `ST_SANDBOX_IMAGE` | `python:3.11-slim` | Docker image agent commands run in |
| `ST_ALLOW_LOCAL_SERVICES` | `false` | Let owners/admins start registered local services (real processes on this machine). Refused at startup when `ST_ENV=production` |
| `ST_MAX_CALL_SECONDS` | `900` | Longest a single model call may hold its task's lease; after this the lease lapses and recovery hands the task to another worker |
| `ST_SERVICE_LOG_ROOT` | `.st_services` | Where local service output is logged |

## Pool

| Variable | Default | Purpose |
|---|---|---|
| `ST_CORE_ISSUER` | `st-core-local` | Issuer in signed exports |
| `ST_POOL_DB_ROLE` | `st_pool_rls` | Restricted RLS role for Pool transactions |
| `ST_POOL_RATE_CLAIMS` / `_APPEALS` / `_DECISIONS` / `_EXPORTS` | 10 / 5 / 30 / 30 per minute | Rate limits |

## Frontend and tests

| Variable | Default | Purpose |
|---|---|---|
| `ST_UI_PORT` | `5173` | Vite dev server port |
| `ST_API_TARGET` | `http://127.0.0.1:8000` | Where the dev server proxies `/api` |
| `ST_RUN_E2E` | unset | `1` makes `scripts/check.ps1` also run Playwright |
| `ST_SKIP_DOTENV` | unset | Do not read `.env` |
