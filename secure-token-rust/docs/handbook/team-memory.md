# Collaborative memory

Every agent request in a project gets the memory its author may read before a model is called. [Operating it](../memory/operations.md) covers setup, sync, backup and troubleshooting. [The implementation report](../memory/report.md) has the evidence.

## Four scopes

| Scope | Holds | Who reads it | Who changes it |
| --- | --- | --- | --- |
| Project | The files of `main` at one commit | Members of the project | Nobody by hand. The sync does |
| Team | Requirements, designs, plans, decisions, notes | Members of that team, while it works on the project | Members write. A team lead approves |
| Feature group | The same, for one feature | Current members of the group | Members write. Another member approves |
| Personal | Private notes and preferences | Only the owner | The owner |

Several teams can work in one project and do not see each other's memory. Administrators get no exception: to read a team's memory they must be in the team, and joining is written to the audit log. Someone removed from a team loses its groups too.

Requirements, designs, plans, architecture, decisions and milestones reach agents only after approval. Notes, blockers, handoffs and summaries count at once. A correction makes a new version and keeps the old one readable. Copying text to a wider audience is a separate act, shows the exact text first, and needs review by someone from the source. If the original changes, copies are held back from agents until someone confirms them.

## What happens before a model is called

1. Check the person, project, team and group against current memberships.
2. Read the project overview, then team, group and personal guidance, in that order.
3. Read the request. It is searched with, and never changed.
4. Search only what this person may read, by meaning and by words, and fit the best matches in the byte budget.
5. Add a short brief: goal, requirements, blockers, conflicts, and what is missing. Each scope says whether it is `ready`, `empty` or `excluded`, and the record counts what was stale, excluded by policy or left out for space.
6. Check permissions and versions again, reserve the budget, and call the model.
7. Check permissions once more before the answer is delivered.

If PostgreSQL is unreachable, nothing runs. If Qdrant or the embedding model is unreachable, word search is used and the response header `x-memory-context` says `degraded`. `x-memory-manifest` names the record of what was used, at `GET /api/context/{id}`.

| Header | Use |
| --- | --- |
| `x-team-id`, `x-project-id` | Turn memory on for a request. The team must be one the person belongs to |
| `x-group-id` | Adds that group's memory |
| `x-memory-individual: exclude` | Leaves personal notes out. IDE requests include them by default, tasks do not |

A request without a project is answered without memory and marked `unscoped`, unless `ST_REQUIRE_PROJECT` is on.

## Where data lives

| Store | Holds |
| --- | --- |
| PostgreSQL | Everything authoritative: text, versions, memberships, jobs, records of what was used |
| Qdrant | Vectors and identifiers, never text. It can be rebuilt from PostgreSQL |
| Redis | Rate counters, wake signals, and identifiers of recent searches for 60 seconds |
| Git and GitHub | Source. Memory never resolves a code conflict |

## Drafts and saved answers

A draft belongs to the audience of everything it was built from. A reviewer outside that audience sees a summary the requester wrote for them, not the draft. Saved answers follow the same rule and are dropped when a source changes. When a task is accepted, the requester can save its outcome to chosen audiences in the same step. Retrying saves nothing twice. A project-wide statement comes only from `main`.
