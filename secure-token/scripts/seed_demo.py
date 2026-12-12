"""Seed demo users for local testing and write their credentials to docs/USERS_INFO.md.

DEVELOPMENT ONLY. Idempotent: re-running resets every demo account to the documented password, so the file is
always correct. The existing project owner (you) is kept as-is and is never given a new password.

    python scripts/seed_demo.py               # users, demo projects, tasks, feedback and insurance claims
    python scripts/seed_demo.py --users-only  # just the accounts
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from st_app import dotenv

dotenv.load()

from sqlalchemy import select

from st_app.crypto_primitives import hash_password
from st_app.database import SessionLocal
from st_app.identity import create_account
from st_app.identity_models import AuthCredential
from st_app.models import Project, UserAccount
from st_app.pool.auth import ProviderActor, bootstrap_organization, create_user
from st_app.pool.db import auth_lookup_scope, tenant_scope
from st_app.pool.models import ProviderCredential, ProviderRoleGrant, ProviderUser

# Demo addresses cannot receive mail. To get real mail, either set ST_DEMO_EMAIL_DOMAIN to a domain you receive
# mail for, or ST_DEMO_EMAIL_INBOX=you@gmail.com: every demo account becomes you+<name>@gmail.com, which Gmail
# delivers to your one inbox. (Changing either creates new demo accounts on the next seed.)
DOMAIN = os.getenv("ST_DEMO_EMAIL_DOMAIN", "").strip() or "demo.securetoken.local"
INBOX = os.getenv("ST_DEMO_EMAIL_INBOX", "").strip()


def _people(prefix: str, name: str, role: str, count: int, first_names: list[str]) -> list[tuple[str, str, str, str]]:
    """admin, admin2, admin3...: email local part, display name, role, documented password."""
    out = []
    for i in range(1, count + 1):
        local = prefix if i == 1 else f"{prefix}{i}"
        out.append((local, f"{first_names[i - 1]} {name}", role, f"Demo-{local.title().replace('-', '')}-Pass-2026"))
    return out


# 25 workspace accounts. Every demo project has exactly 1 OWNER (Demo Owner) and 3 ADMINs; the rest are reviewers,
# members and viewers, mixed across the five projects (see seed_demo_data.team_for).
CORE_USERS = [  # (email local part, display name, default role, password)
    ("owner", "Demo Owner", "OWNER", "Demo-Owner-Pass-2026"),
    *_people("admin", "Admin", "ADMIN", 5, ["Avery", "Blake", "Cameron", "Dana", "Ellis"]),
    *_people("reviewer", "Reviewer", "REVIEWER", 5, ["Robin", "Sasha", "Taylor", "Uma", "Val"]),
    *_people("member", "Member", "MEMBER", 8, ["Morgan", "Riley", "Jordan", "Kai", "Lee", "Noa", "Oakley", "Peyton"]),
    *_people("viewer", "Viewer", "VIEWER", 6, ["Vic", "Wren", "Xan", "Yael", "Zion", "Quinn"]),
]
PROVIDER_ORG = "Demo Insurance Pool"
PROVIDER_OWNER = ("pool-owner", "Pat Pool-Owner", "Demo-PoolOwner-Pass-2026")
# Two human roles in the pool: co-owners run it (policies, claims, appeals, reserves, people), claimants file claims.
PROVIDER_USERS = [  # (local part, display name, roles, password)
    *[(local, name, [role], password) for local, name, role, password in [
        *_people("co-owner", "Co-Owner", "PROVIDER_ORG_OWNER", 2, ["Alex", "Bailey"]),
        *_people("claimant", "Claimant", "CLAIMANT", 6, ["Casey", "Drew", "Emery", "Finley", "Gray", "Harper"]),
    ]],
]


def _email(local: str) -> str:
    if "@" in INBOX:
        user, _, host = INBOX.partition("@")
        return f"{user}+{local}@{host}".lower()
    return f"{local}@{DOMAIN}"


def _core_user(db, local: str, name: str, password: str) -> UserAccount:
    user = db.scalar(select(UserAccount).where(UserAccount.email == _email(local)))
    if user is None:
        return create_account(db, _email(local), name, password)
    credential = db.scalar(select(AuthCredential).where(AuthCredential.user_id == user.user_id))
    if credential is not None:  # keep the documented password true; demo accounts never require TOTP
        credential.password_hash = hash_password(password)
        credential.totp_secret_encrypted = credential.totp_pending_secret_encrypted = None
        credential.totp_enabled_at = None
    user.account_status = "ACTIVE"
    return user


def seed_core() -> tuple[list[dict], dict]:
    """Create (or reset) the 25 demo accounts. Demo users are added only to the demo projects, never to a real
    person's own projects; the first real account found joins every demo project as one of its three admins."""
    rows: list[dict] = []
    with SessionLocal() as db:
        real = db.scalar(select(UserAccount).join(Project, Project.owner_user_id == UserAccount.user_id)
                         .where(UserAccount.email.is_not(None), UserAccount.email.not_like(f"%{DOMAIN}"))
                         .order_by(Project.created_at).limit(1))
        for local, name, role, password in CORE_USERS:
            _core_user(db, local, name, password)
            rows.append({"email": _email(local), "password": password, "role": role, "name": name, "key": local})
        db.commit()
        info = {"real_owner_id": real.user_id if real else None,
                "real_owner_name": (real.display_name or "your account") if real else None}
    return rows, info


def seed_provider() -> list[dict]:
    local, name, password = PROVIDER_OWNER
    with auth_lookup_scope() as db:
        owner = db.scalar(select(ProviderUser).where(ProviderUser.email == _email(local)))
        org_id, owner_id = (owner.provider_org_id, owner.provider_user_id) if owner else (None, None)
    if org_id is None:
        org_id, owner_id = bootstrap_organization(PROVIDER_ORG, _email(local), name, password)
    rows = [{"email": _email(local), "password": password, "role": "PROVIDER_ORG_OWNER", "name": name}]
    actor = ProviderActor(provider_org_id=org_id, user_id=owner_id, kind="HUMAN", roles={"PROVIDER_ORG_OWNER"})
    for user_local, user_name, roles, user_password in PROVIDER_USERS:
        with tenant_scope(org_id) as db:
            existing = db.scalar(select(ProviderUser).where(ProviderUser.email == _email(user_local)))
            if existing is None:
                create_user(db, actor, _email(user_local), user_name, roles, user_password)
            else:
                for credential in db.scalars(select(ProviderCredential).where(
                        ProviderCredential.provider_user_id == existing.provider_user_id)):
                    credential.password_hash = hash_password(user_password)
                held = {g.role for g in db.scalars(select(ProviderRoleGrant).where(
                    ProviderRoleGrant.provider_user_id == existing.provider_user_id))}
                for role in set(roles) - held:
                    db.add(ProviderRoleGrant(provider_org_id=org_id, provider_user_id=existing.provider_user_id,
                                             role=role, granted_by=owner_id))
                db.commit()
        rows.append({"email": _email(user_local), "password": user_password, "role": ", ".join(roles),
                     "name": user_name})
    with tenant_scope(org_id) as db:  # the owner's password is reset too, so the file stays true
        for credential in db.scalars(select(ProviderCredential).where(
                ProviderCredential.provider_user_id == owner_id)):
            credential.password_hash = hash_password(password)
        db.commit()
    return rows


def write_doc(core: list[dict], info: dict, provider: list[dict], demo: dict | None = None) -> Path:
    def table(rows: list[dict], projects: dict[str, list[str]] | None = None) -> str:
        if projects is None:
            lines = ["| Name | Email | Password | Role |", "|---|---|---|---|"]
            lines += [f"| {r['name']} | `{r['email']}` | `{r['password']}` | {r['role']} |" for r in rows]
        else:
            lines = ["| Name | Email | Password | Roles in the demo projects |", "|---|---|---|---|"]
            lines += [f"| {r['name']} | `{r['email']}` | `{r['password']}` | "
                      f"{'; '.join(projects.get(r['email'], [])) or r['role']} |" for r in rows]
        return "\n".join(lines)

    you = (f"Your own account (**{info['real_owner_name']}**) is the **organization owner**: the OWNER of every "
           "demo project and the only account that can create projects. Everything below is visible when you sign "
           "in as yourself; its password is never changed. Each project also has three admins, who see and manage "
           "only the projects they are assigned to."
           if info.get("real_owner_id") else
           "No personal account existed when the seed ran; sign in with the accounts below.")
    owner_name = info.get("real_owner_name") or "Demo Owner"
    text = f"""# Demo users

> **Development and testing only.** These accounts and passwords are public. Never run
> `scripts/seed_demo.py` against a production database, and delete these accounts before going live.

Regenerate at any time with `python scripts/seed_demo.py` (or `.\\scripts\\start.ps1 -Seed`). Re-running
resets each demo account to the password shown here and adds nothing twice. None of the demo accounts has
two-factor sign-in (TOTP) enabled. Credentials from `.env` (API keys, SMTP) are never written here.

## Secure Token workspace

Sign in at the main app (http://localhost:5173). {you}

Every demo project has exactly **one owner** ({owner_name}, the organization owner) and **three admins**; the
other people are reviewers, members and viewers, and most of them belong to more than one project with different
roles. People see only the projects they belong to. Use the project switcher in the sidebar to move between them.

{table(core, (demo or {}).get("memberships"))}

What each role can do:
- **Organization owner**: the only account that creates projects; OWNER of every project; assigns each
  project's admins.
- **Owner** (of a project): everything there, including ownership transfer, team, agents, approvals, usage and
  insurance claims.
- **Admin**: manages only the projects they are assigned to: adds reviewers, members and viewers (not other
  admins), agents, approvals, usage, security and insurance claims.
- **Reviewer**: reviews and approves specs, snapshots and agent changes; answers task questions in the task's
  thread. Cannot start work, manage people or file claims.
- **Member**: starts tasks and works on their own; reviews others' work.
- **Viewer**: read-only; can follow task threads and give "Not satisfied" feedback.

## Insurance provider portal

Sign in at the provider portal (http://localhost:5173/provider). Organization: **{PROVIDER_ORG}**
(25 people, every human provider role).

{table(provider)}
{demo_section(demo)}"""
    path = ROOT / "docs" / "USERS_INFO.md"
    path.write_text(text, encoding="utf-8")
    return path


def demo_section(demo: dict | None) -> str:
    if not demo or not demo.get("projects"):
        return ""
    projects = "\n".join(f"| {p['name']} | {p['admins']} | `{p['repo']}` |" for p in demo["projects"])
    claims = "\n".join(f"| {c['project']} | {c['task']} | {c['status']} | {c['credits'] or '-'} | "
                       f"{c['settled'] or '-'} |" for c in demo.get("claims", [])) or "| | No claims yet | | | |"
    return f"""
## Demo data

Five demo projects, each with a small git repository you can open in an editor. Owner of all five: {demo.get('owner_name', 'the organization owner')}.

| Project | Admins | Local repository |
|---|---|---|
{projects}

Each project has the same set of tasks, so every screen and KPI has data:

| Task | State | Use it to try |
|---|---|---|
| A question | Answered in chat | Chat replies, "Not satisfied" feedback |
| A fix in review | Spec waiting, one open question | Answering a question in the task's thread, approving a spec |
| A change ready to run | Approved | Snapshot approval, planning, the live agent feed |
| A finished change | Done, passed | Agent activity (tool calls, the commit), exact token counts |
| A failed build | Failed after 3 attempts (same model twice, then another) | Internal evaluation (owners/admins), filing a claim |
| A failed fix | Failed (model timeout) | Filing a claim |
| A failed change | Failed (suspected cause) | Manual review on the provider side |

Each project also has stored workspace conversations with task cards, "Not satisfied" feedback reports and a
custom agent that follows written instructions (Agents page).

### Insurance claims

Filed through the real flow: signed export, the claimant files, an owner decides, the ledger settles, and the
signed status callbacks (including each client's pool balance) come back to Secure Token.

| Project | Task | Status | Approved credits | Settled |
|---|---|---|---|---|
{claims}

**Try it:**
- As **Demo Owner**, **Avery Admin** or yourself, open a demo project > Insurance: the pool balance, settled and
  approved credits, every claim and what was sent.
- As **Morgan Member**, start several requests in a row in the workspace: each becomes a task card with its own
  progress bar; open a card to continue in that task's thread.
- As **Robin Reviewer**, open Review queue, then a task thread, answer its question and approve.
- In the provider portal there are two roles. **Pat Pool-Owner** (or co-owner **Alex Co-Owner**) runs the pool:
  policies, the claim queue, appeals, reserves, integrations and people. **Casey Claimant** files claims, follows
  them, appeals, and sees the pool dashboard and the ledger rows of their own claims.
"""


def main() -> None:
    core, info = seed_core()
    provider = seed_provider()
    demo = None
    if "--users-only" not in sys.argv:
        from seed_demo_data import seed

        demo = seed({r["key"]: r["email"] for r in core}, {r["key"]: r["password"] for r in core},
                    {"owner": _email(PROVIDER_OWNER[0]), "admin": _email("co-owner"),
                     "author": _email("co-owner"), "approver": _email(PROVIDER_OWNER[0]),
                     "claimant": _email("claimant")}, info.get("real_owner_id"))
    path = write_doc(core, info, provider, demo)
    print(f"Seeded {len(core)} workspace and {len(provider)} provider demo users; credentials in {path}")
    if demo:
        print(f"Demo data: {len(demo['projects'])} projects, {len(demo['claims'])} insurance claims")


if __name__ == "__main__":
    main()
