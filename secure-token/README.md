# Secure Token (ST) v2.0

A team platform for doing software work with AI agents safely, verifiably and with as few model tokens as
possible. A request becomes an approved, versioned requirement; the repository state is frozen in a snapshot; the
work is planned as small steps that harness-chosen agents execute under least-privilege grants and token budgets;
test evidence decides success; a person reviews every change; and the result is committed to a branch in the
project's local Git clone. Every model call is metered with provider-reported tokens, and a simulated insurance
provider can adjudicate claims about failed tasks using signed evidence.

**New here?** Start with [`docs/PRD.md`](docs/PRD.md) (what and why), [`docs/SDD.md`](docs/SDD.md) (how, with
diagrams) and [`docs/STATUS.md`](docs/STATUS.md) (what is done and what is not). The full reading order is in
[`docs/README.md`](docs/README.md).

**Honest status (2026-12-11):**
- **Built and tested:** the workflow end to end, roles and MFA, the agent harness, specialist routing across
  free models with failover, model-written documents with PDF/Markdown download, notifications, the simulated Pool
  (owner and claimant roles), and 50 concurrent users. 423 integration, 248 unit, 97 frontend and 20 browser tests
  pass, including an adversarial suite that tries to break the workflow.
- **Needs your settings:** real email (a Gmail App Password in `.env`) and a reachable model key for model-written
  documents.
- **Not yet proven:** the token-saving claim. The benchmark exists but has never had a working model key (see
  [`docs/TOKEN_BENCHMARK.md`](docs/TOKEN_BENCHMARK.md)).
- **Not built:** database-level isolation for Core tables, and the items in
  [`docs/ROADMAP_SPEC.md`](docs/ROADMAP_SPEC.md).

## Quick start (Windows PowerShell)

Prerequisites: Python 3.11+, Node.js 20+, Docker Desktop, Git; optionally Ollama with `qwen3:4b`.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
npm install
Copy-Item .env.example .env              # add model / Tavily / SMTP keys if you have them
.\.venv\Scripts\python.exe scripts\check_providers.py --ping   # which model keys work, per task type
.\scripts\start.ps1 -Seed                # PostgreSQL + migrations + demo users and data + API on :8000
```

In two more terminals:

```powershell
npm run dev                                                      # web app on http://127.0.0.1:5173
.\.venv\Scripts\python.exe -m src.st_app.worker --worker-id w1   # runs the agents
# or several workers that restart on a crash and deliver notifications:
pwsh scripts/run_workers.ps1 -Count 3
```

Sign in with an account from [`docs/USERS_INFO.md`](docs/USERS_INFO.md) (development only). The provider portal is
at `http://127.0.0.1:5173/provider`. Or run everything in containers: `docker compose up --build`.

Full guide: [`docs/GETTING_STARTED.md`](docs/GETTING_STARTED.md). Settings: [`docs/CONFIGURATION.md`](docs/CONFIGURATION.md).

## Verify

```powershell
.\scripts\check.ps1                            # ruff, mypy, pytest, tsc, eslint, vitest, build
$env:ST_RUN_E2E = "1"; .\scripts\check.ps1     # plus Playwright browser journeys
.\.venv\Scripts\python.exe scripts\capability_run.py --scenario all --model qwen3:4b   # live run; appends docs/CAPABILITY_RESULTS.md
```

## Database

PostgreSQL is the only supported database; Alembic owns the schema (head `b3e5f7a9c021`). `scripts/start.ps1`
migrates before starting the API. Revision `c7a1e5d2f903` creates the `st_pool_rls` role, so the first upgrade
must run as a role allowed to `CREATE ROLE`. To rebuild a broken local database (deletes local data):
`pwsh scripts/reset_dev_db.ps1 -Confirm`.

## Documentation

| | |
|---|---|
| [PRD](docs/PRD.md) · [SDD](docs/SDD.md) | Product requirements; design with UML, ER, sequence and state diagrams |
| [Overview](docs/OVERVIEW.md) · [Architecture](docs/ARCHITECTURE.md) · [Workflow](docs/WORKFLOW.md) | What it is and how it works |
| [Agents](docs/AGENTS.md) · [Model routing](docs/MODEL_ROUTING.md) · [Model selection](docs/MODEL_SELECTION.md) · [Data](docs/DATA.md) | Agents, which model does what, tokens, data management |
| [Evaluation](docs/EVALUATION.md) · [Testing](docs/TESTING.md) | How success is decided; test strategy and results |
| [Security](docs/SECURITY.md) · [Insurance](docs/INSURANCE.md) · [UI guide](docs/UI_GUIDE.md) | Access control, the Pool, the web app |
| [API](docs/API_REFERENCE.md) · [Configuration](docs/CONFIGURATION.md) · [Project structure](docs/PROJECT_STRUCTURE.md) | Reference |
| [Status](docs/STATUS.md) · [Decisions](docs/DECISIONS.md) · [Roadmap](docs/ROADMAP_SPEC.md) | Spec status, limitations, design decisions (ADRs), what is planned |

The original design specifications (`st-specs/`, chapters 00–16) are kept privately and are not part of this repository.
