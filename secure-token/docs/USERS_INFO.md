# Demo users

> **Development and testing only.** These accounts and passwords are public. Never run
> `scripts/seed_demo.py` against a production database, and delete these accounts before going live.

Regenerate at any time with `python scripts/seed_demo.py` (or `.\scripts\start.ps1 -Seed`). Re-running
resets each demo account to the password shown here and adds nothing twice. None of the demo accounts has
two-factor sign-in (TOTP) enabled. Credentials from `.env` (API keys, SMTP) are never written here.

## Secure Token workspace

Sign in at the main app (http://localhost:5173). Your own account (**sam**) is the **organization owner**: the OWNER of every demo project and the only account that can create projects. Everything below is visible when you sign in as yourself; its password is never changed. Each project also has three admins, who see and manage only the projects they are assigned to.

Every demo project has exactly **one owner** (sam, the organization owner) and **three admins**; the
other people are reviewers, members and viewers, and most of them belong to more than one project with different
roles. People see only the projects they belong to. Use the project switcher in the sidebar to move between them.

| Name | Email | Password | Role |
|---|---|---|---|
| Demo Owner | `owner@demo.securetoken.local` | `Demo-Owner-Pass-2026` | OWNER |
| Avery Admin | `admin@demo.securetoken.local` | `Demo-Admin-Pass-2026` | ADMIN |
| Blake Admin | `admin2@demo.securetoken.local` | `Demo-Admin2-Pass-2026` | ADMIN |
| Cameron Admin | `admin3@demo.securetoken.local` | `Demo-Admin3-Pass-2026` | ADMIN |
| Dana Admin | `admin4@demo.securetoken.local` | `Demo-Admin4-Pass-2026` | ADMIN |
| Ellis Admin | `admin5@demo.securetoken.local` | `Demo-Admin5-Pass-2026` | ADMIN |
| Robin Reviewer | `reviewer@demo.securetoken.local` | `Demo-Reviewer-Pass-2026` | REVIEWER |
| Sasha Reviewer | `reviewer2@demo.securetoken.local` | `Demo-Reviewer2-Pass-2026` | REVIEWER |
| Taylor Reviewer | `reviewer3@demo.securetoken.local` | `Demo-Reviewer3-Pass-2026` | REVIEWER |
| Uma Reviewer | `reviewer4@demo.securetoken.local` | `Demo-Reviewer4-Pass-2026` | REVIEWER |
| Val Reviewer | `reviewer5@demo.securetoken.local` | `Demo-Reviewer5-Pass-2026` | REVIEWER |
| Morgan Member | `member@demo.securetoken.local` | `Demo-Member-Pass-2026` | MEMBER |
| Riley Member | `member2@demo.securetoken.local` | `Demo-Member2-Pass-2026` | MEMBER |
| Jordan Member | `member3@demo.securetoken.local` | `Demo-Member3-Pass-2026` | MEMBER |
| Kai Member | `member4@demo.securetoken.local` | `Demo-Member4-Pass-2026` | MEMBER |
| Lee Member | `member5@demo.securetoken.local` | `Demo-Member5-Pass-2026` | MEMBER |
| Noa Member | `member6@demo.securetoken.local` | `Demo-Member6-Pass-2026` | MEMBER |
| Oakley Member | `member7@demo.securetoken.local` | `Demo-Member7-Pass-2026` | MEMBER |
| Peyton Member | `member8@demo.securetoken.local` | `Demo-Member8-Pass-2026` | MEMBER |
| Vic Viewer | `viewer@demo.securetoken.local` | `Demo-Viewer-Pass-2026` | VIEWER |
| Wren Viewer | `viewer2@demo.securetoken.local` | `Demo-Viewer2-Pass-2026` | VIEWER |
| Xan Viewer | `viewer3@demo.securetoken.local` | `Demo-Viewer3-Pass-2026` | VIEWER |
| Yael Viewer | `viewer4@demo.securetoken.local` | `Demo-Viewer4-Pass-2026` | VIEWER |
| Zion Viewer | `viewer5@demo.securetoken.local` | `Demo-Viewer5-Pass-2026` | VIEWER |
| Quinn Viewer | `viewer6@demo.securetoken.local` | `Demo-Viewer6-Pass-2026` | VIEWER |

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

Sign in at the provider portal (http://localhost:5173/provider). Organization: **Demo Insurance Pool**
(25 people, every human provider role).

| Name | Email | Password | Role |
|---|---|---|---|
| Pat Pool-Owner | `pool-owner@demo.securetoken.local` | `Demo-PoolOwner-Pass-2026` | PROVIDER_ORG_OWNER |
| Alex Co-Owner | `co-owner@demo.securetoken.local` | `Demo-CoOwner-Pass-2026` | PROVIDER_ORG_OWNER |
| Bailey Co-Owner | `co-owner2@demo.securetoken.local` | `Demo-CoOwner2-Pass-2026` | PROVIDER_ORG_OWNER |
| Casey Claimant | `claimant@demo.securetoken.local` | `Demo-Claimant-Pass-2026` | CLAIMANT |
| Drew Claimant | `claimant2@demo.securetoken.local` | `Demo-Claimant2-Pass-2026` | CLAIMANT |
| Emery Claimant | `claimant3@demo.securetoken.local` | `Demo-Claimant3-Pass-2026` | CLAIMANT |
| Finley Claimant | `claimant4@demo.securetoken.local` | `Demo-Claimant4-Pass-2026` | CLAIMANT |
| Gray Claimant | `claimant5@demo.securetoken.local` | `Demo-Claimant5-Pass-2026` | CLAIMANT |
| Harper Claimant | `claimant6@demo.securetoken.local` | `Demo-Claimant6-Pass-2026` | CLAIMANT |
