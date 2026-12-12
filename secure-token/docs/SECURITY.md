# Security

## Accounts and sign-in

- **Invitation only.** Accounts are created by accepting a project invitation (`/api/v1/auth/register`). The very
  first account is created with `python -m src.st_app.bootstrap create-user`.
- **Passwords** are hashed with Argon2; login is timing-equalised and failures are recorded as security events.
- **Password reset**: `POST /api/v1/auth/password-reset/request` emails a link with a stateless HMAC token
  (valid 30 minutes, bound to the current password hash, so it works once). Reset revokes all sessions.
- **Sessions**: HTTP-only cookie (`Secure` when `ST_COOKIE_SECURE=true`), idle timeout 30 min, absolute 12 h; the
  token is stored hashed. Every state-changing request needs the CSRF header.

## MFA (TOTP)

TOTP is the 6-digit code from an authenticator app. Enrolment (`/auth/totp/enroll` → `/auth/totp/confirm`) shows
a QR code; the secret is Fernet-encrypted at rest (`ST_DATA_ENCRYPTION_KEY`, or a key generated in `.st_keys/`).
A confirmation email is sent after enrolment is saved, so a mail problem can never undo it. If TOTP is already on,
replacing it requires a fresh re-authentication. If the encryption key cannot be read, the API answers
`503 ENCRYPTION_KEY_UNAVAILABLE` instead of failing with a server error.

**Step-up**: privileged actions — inviting, changing or removing members, transferring ownership, creating or
revoking agent grants — require TOTP enrolled (`ST_REQUIRE_MFA_FOR_PRIVILEGED=true`) and a re-authentication
(password + code) within the last 5 minutes (`ST_REAUTH_WINDOW_SECONDS`, can only be shortened). The UI opens the
prompt automatically and retries the action.

## Email

`mailer.py` sends invitations, password resets and MFA notices through any SMTP server (`SMTP_HOST`, `SMTP_PORT`,
`SMTP_SECURITY` = starttls | ssl | none, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, links built from
`ST_APP_URL`). Without SMTP, messages are written to `.st_mail/` and the link is logged (development only).
Sending never raises: a failure is returned as `FAILED` with the reason, and the action itself still succeeds, so
an SMTP problem cannot turn an invitation or MFA setup into a server error.

## Roles and permissions (Core)

Each person has one role **per project**. The same person can be an owner in one project and a viewer in another;
the sidebar's project switcher shows your role in each.

| Action | OWNER | ADMIN | REVIEWER | MEMBER | VIEWER |
|---|---|---|---|---|---|
| Create a new project (you become its owner) | ✓ | ✓ | ✓ | ✓ | ✓ |
| View the project, tasks, usage, task threads | ✓ | ✓ | ✓ | ✓ | ✓ |
| Mark any agent output "Not satisfied" with a reason | ✓ | ✓ | ✓ | ✓ | ✓ |
| Chat, create tasks, attach and @-tag files; work on own tasks | ✓ | ✓ | — | ✓ | — |
| `@agent`, `/tool` on a task you may work on | ✓ | ✓ | — | ✓ | — |
| Answer a task's questions in its thread; approve or reject specs | ✓ | ✓ | ✓ | own tasks | — |
| Work on anyone's tasks | ✓ | ✓ | — | — | — |
| Accept artifacts, review agent diffs | ✓ | ✓ | ✓ | ✓ | — |
| Approve snapshots | ✓ | ✓ | ✓ | — | — |
| Waive artifacts, approve corrections, connect repositories | ✓ | ✓ | — | — | — |
| See internal evaluations, failure diagnoses and quality KPIs | ✓ | ✓ | — | — | — |
| Add people, change roles, remove members | ✓ | ✓ (not the owner or other admins) | — | — | — |
| Manage agents, custom agent instructions and grants | ✓ | ✓ | — | — | — |
| Register, start and stop local services | ✓ | ✓ | — | — | — |
| See security events; resolve feedback | ✓ | ✓ | — | — | — |
| **File insurance claims**; see the pool balance | ✓ | ✓ | — | — | — |
| Transfer ownership | ✓ | — | — | — | — |

User ids in request bodies are never trusted: the middleware rejects any that differ from the signed-in user
(`ACTOR_MISMATCH`). Two people changing the same thing at once get a 409 "changed elsewhere; reload", never a 500.

The server is the authority: `authz.CAPABILITIES` defines what each role may do, and `GET /api/v1/me` sends it for
each project. The UI (`src/frontend/rbac.ts`) only hides what you cannot use. Every denial is a security event.
Waivers are refused for MANDATORY/CRITICAL criteria and for auth, secrets, snapshot integrity, tenant isolation and
security classes.

**Adding people.** Owners and admins type an email address. If the person already has an account, they are added
at once (no email round trip). Otherwise an invitation is sent and valid for 48 hours. The page shows whether the
email was sent, saved to the outbox, or failed, and gives a copyable link plus a **Resend** button. An invited
person who already has an account just signs in, and the invitation link adds them.

## Agents

- Least-privilege, task-scoped, time-boxed grants (see [AGENTS.md](AGENTS.md)); revoked grants are never renewed.
- Only registered tools; every call re-checks grant, path (no traversal, no symlinks, never `.git`), lock, fence and
  budget; before/after file hashes are recorded.
- Commands run in **Docker** with `--network=none`, CPU/memory limits and a read-only workspace mount. Without
  Docker, commands are refused unless `ST_ALLOW_UNSANDBOXED=true` (development only: reduced environment but no
  filesystem isolation).
- Command allowlist: Python, pytest, Ruff, Git, npm and Node executables.

## Secrets

- API keys and SMTP credentials only in `.env` / environment; never stored in the database or logs.
- Secret-bearing files are flagged in snapshots (hash only), never indexed, chunked or sent to a model.
- Tool output shown to agents is redacted; prompts are stored as hashes only.
- Central models never receive TASK_RESTRICTED or SENSITIVE data.

## Repositories

Only public HTTPS GitHub, GitLab or Bitbucket URLs without credentials, ports, queries or fragments are cloned,
into a managed folder; a different remote cannot reuse an existing checkout path. Agents commit locally and
**never push**.

## Pool (insurance provider)

Separate sign-in and roles, PostgreSQL RLS forced on every provider table (fails closed with no tenant),
Ed25519-signed exports and callbacks, nonce and replay protection, per-minute rate limits. See
[INSURANCE.md](INSURANCE.md).

## Audit

`audit_event` (who did what to which object), `security_event` (logins, denials, step-ups, grants),
`tool_operation_audit` / `tool_mutation` (agent actions), `review_decision`, `task_event`. Owners and admins see
security events under **Governance → Security**.

## Not yet covered

Login rate limiting is per process (in memory); row-level security is applied to Pool tables but not yet to Core
tables; Docker isolation must be verified on each deployment host. See [STATUS.md](STATUS.md).
