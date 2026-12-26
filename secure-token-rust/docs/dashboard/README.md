# Dashboard: features, decisions and limits

Recorded on 25 December 2026 against an uploaded copy of the monorepo. Labels: **verified** means a disposable test run in this copy exercised it. **Partial**, **legacy only** and **planned** mean what they say. Nothing here was run on the pilot laptop.

- [Operations: start, update, back up, restore, roll back](operations.md)
- [Walkthroughs: teammate onboarding, reviewed publication, claims](walkthroughs.md)
- [Verification results and acceptance gates](verification.md)

## Decision

The dashboard is served by the Rust gateway from the same address as the API. It is plain JavaScript modules compiled into the `st-api` binary, with JSDoc types checked by `tsc`. There is no Node build, no second container and no CORS. The existing Dockerfiles already copy `dashboard/`. The TypeScript portal in `securetoken/` was not reused, because it depends on Supabase and would add a second identity system. The earlier console stays at `/classic`.

A person signs in with their own virtual key. The gateway exchanges it for an opaque session in an HttpOnly, SameSite=Strict cookie, valid for 12 hours or 2 idle hours. Revoking the key ends the session. Changes also need a CSRF token. `/v1` model routes accept a virtual key only, so a browser session can never act as an IDE credential.

## Features

UI paths are under `dashboard/app/`. Routes are in `crates/st-api/src/console.rs` unless they existed before. SQL is in `crates/st-store/src/`. New schema is in `migrations/0005_console.sql`. Token refunds (called protected work in the code) are in `migrations/0006_protected_work.sql`. "console" is `tests/console_flow.py`, "work" is `tests/work_flow.py`, "browser" is `tests/browser_flow.py`, "task" is `tests/task_flow.py`, "e2e" is `tests/e2e.py`, "memory" is `tests/memory_flow.py`.

| Feature | UI | Main API | Schema | Tests | State and gap |
| --- | --- | --- | --- | --- | --- |
| Sign-in, session, sign-out | `main.js`, `api.js` | `/api/session` | `browser_sessions` | console, browser | Verified. OAuth sign-in in the browser is planned |
| Teams, people, roles | `people.js` | `/api/teams`, `/api/members` | `teams`, `team_members`, `memberships` | console, browser | Verified |
| Invitations | `people.js`, `main.js` | `/api/admin/invitations`, `/api/invitations/*` | `invitations` | console, browser | Verified. Links only, no email transport |
| Projects, commit, groups, budget | `projects.js` | `/api/projects/*` | `projects`, `feature_groups` | console, browser | Verified. One current commit for each project. Follows `main` through the memory sync |
| Keys and IDE setup | `keys.js` | `/api/keys`, `/api/scope` | `api_keys` | console, browser | Verified against the gateway. Cline inside VS Code was not tested here |
| Models | `models.js` | `/api/models`, probe | `models`, `model_servers` | console, browser | Verified with a fixture. Real Ollama metadata was not tested here |
| Usage, requests, limits, wallet | `usage.js` | `/api/reports/usage`, `/api/requests`, `/api/limits`, `/api/ledger` | `requests`, `journal` | console, browser | Verified. Price history is planned |
| Funding and policy | `usage.js` | `/api/admin/funding`, `/api/admin/policy` | `journal`, `organizations` | console, browser | Verified |
| Project, team, group and personal memory | `memory.js`, `documents.js` | `/api/projects/{p}/documents`, `/api/documents/*`, `/api/projects/{p}/sync` | `memory_documents`, `project_projections` | memory, console, browser | Verified. See [collaborative memory](../handbook/team-memory.md) |
| Context of a request or run | `context.js`, `tasks.js` | `/api/projects/{p}/context`, `/api/context/{id}` | `context_manifests` | memory | Verified |
| Agent tasks | `tasks.js` | `/api/tasks/*` | `agent_tasks` | browser, task | Verified. Drafts are text. Editing files and running commands stays in the IDE |
| Token refunds, start and result | `work.js` | `/api/work/*` | `protected_work`, `claims`, `execution_evidence` | work, browser | Verified with a model fixture, and with one real failed Cline request on 26 December 2026 |
| Token refunds, claims tab, review, appeal | `claims.js` | `/api/claims/*` | `claims`, `execution_evidence` | console, browser, e2e | Verified for manual evidence. Appeals are covered by the store rules, not by a browser journey |
| Trusted test execution | `services.js` | `/api/requests/{id}/snapshot-jobs` | `snapshot_jobs` | task | Partial. `deploy/runner/runner.py` exists, but no isolated runner has been deployed or proven |
| Services and queues | `services.js` | `/api/services` | `worker_heartbeats` | console, browser | Verified |
| Audit | `audit.js` | `/api/admin/audit` | `audit_events` | console, browser | Verified. Archive export needs an object store and was not tested |
| Provider adapters, richer agent harness | none | none | none | none | Legacy only, in the Python app. Not ported |

## Gaps that matter most

| Gap | Effect | Next step |
| --- | --- | --- |
| No trusted runner | Evidence is a claimant's statement, so a reviewer must judge it | Deploy the runner on an isolated Linux host |
| Sync needs a running script | Someone starts `memory_sync.py --watch` where the repository is cloned | Run it as a service |
| No email | An administrator sends each link | Add a mail transport before showing any delivery state |
| Old binary cannot read the new schema | Rolling back needs a database restore | Follow the rollback steps in operations |
| Reported HTTP 402 on a large tool result | It did not occur in three test configurations, so the cause is not known | Use Limits and wallet on the pilot. A request holds twice its estimated prompt plus its maximum output |

## Access

| Action | Developer | Reviewer | Administrator |
| --- | --- | --- | --- |
| Use models with a personal key | Yes | Yes | Yes |
| Open a project and its project memory | If a project member | If a project member | If a project member |
| Read team memory | If in that team | If in that team | If in that team |
| Read a private note | Author only | Author only | Author only |
| Read a group note | Current group members | Current group members | Current group members |
| See usage | Own | Own | Everyone |
| Verify a task | No | Others' tasks in their projects | No |
| Review a claim | No | Others' claims | No |
| Manage people, projects, models, limits, funding | No | No | Yes, audited |

A **team lead** is a place in a team, not a role. A lead also sees usage for that team's projects. Project membership adds team membership. Team membership never adds project access. The last active administrator cannot be removed or demoted.

## Diagrams

Services, volumes and network. This follows `docker-compose.yml`.

```mermaid
flowchart LR
  L[Browser or IDE on the laptop] -->|127.0.0.1:8080| A
  T[Other tailnet devices] -->|HTTPS| S[Tailscale Serve] --> A
  subgraph Compose network
    A[api] --> P[(postgres)]
    A --> R[(redis)]
    A --> Q[(qdrant)]
    W[worker] --> P
    W --> R
  end
  A -->|port 11434| O[Ollama on the host]
  P --- V1[volume pg]
  Q --- V2[volume qdrant]
  W -.only if configured.-> X[isolated test runner]
```

Memory and who can read it.

```mermaid
flowchart TD
  D[Task draft] --> V[Another person verifies each criterion] --> K[Requester accepts]
  K --> N{Save where?}
  N -->|private note| N1[Author only]
  N -->|group note| N2[Current group members]
  N -->|team note| N3[Current team members]
  N1 --> C
  N2 --> C
  N3 --> C
  G0[main in GitHub] --> M[Files of one commit, indexed] --> C{May this person read it now?}
  C -->|yes| G[Search result and model context]
  C -->|no| Z[Not returned]
```

Evidence, claim and credit.

```mermaid
flowchart TD
  R[Request with approved contract headers] --> U[Model reports usage, wallet is debited]
  U --> E[Before and after evidence] --> F[Claim within 24 hours] --> W[Worker compares evidence]
  W --> I[Independent reviewer]
  I -->|not conclusive| I
  I -->|rejected| A[One appeal within 7 days] --> I
  I -->|payable| B{Reserve sufficient?}
  B -->|no| H[Settlement blocked, nothing credited] --> I
  B -->|yes| J[One journal transfer from reserve to wallet]
```

Credits are simulated service credits. They are not insurance, money or tokens returned by a provider.
