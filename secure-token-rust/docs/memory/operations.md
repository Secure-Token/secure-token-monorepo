# Operating collaborative memory

What the feature does and who may read what is in [team memory](../handbook/team-memory.md). Backup and rollback commands for the pilot are in [dashboard operations](../dashboard/operations.md); this page says what memory adds to them.

## Settings

| Setting | Meaning |
| --- | --- |
| `ST_QDRANT_URL`, `ST_QDRANT_API_KEY` | Vector store. Without it memory still works, with word search only |
| `ST_EMBED_URL`, `ST_EMBED_MODEL`, `ST_EMBED_DIMENSIONS` | Embedding model. The size must match the model |
| `ST_EMBED_MODE` | `local` for Ollama's API. `remote` for an OpenAI-compatible service over https, with `ST_EMBED_KEY` |
| `ST_REQUIRE_PROJECT` | `true` refuses model requests that name no project, so none runs without memory. Default `false`, because older IDE setups may send no headers |
| `ST_GITHUB_WEBHOOK_SECRET` | Optional, at least 16 characters. Without it the webhook route does not exist |

The indexing worker runs inside `st-api`. Several copies are safe, because each job is leased.

## Provider policy

- Team and group text is `internal` by default, personal text is `local_only`. An author can choose.
- `local_only` text goes only to models and embedding services on this installation's own network: loopback, private and Tailscale addresses, names without a dot, `.local`, `.internal` and `.ts.net`. If any model an alias could fall back to is elsewhere, the text is left out and the request's record says so.
- `ST_EMBED_MODE=remote` sends internal text and repository files to that provider. Decide that before you set it.
- Redaction removes known secret shapes. It cannot recognise every secret.

## Follow `main`

Project memory comes only from the integrated branch. Set the project's repository address and default branch on the Projects page. Then, from a clone of that repository, with an administrator's key in `ST_API_KEY`:

```text
python scripts/memory_sync.py PROJECT_UUID --root . --fetch
python scripts/memory_sync.py PROJECT_UUID --root . --fetch --watch 60
```

It reads files from `origin/main` in Git, never from the working folder. Images, lock files, large files, and files that look like credentials are left out and counted. The project stays on its previous commit until every file is indexed, then switches at once. A second run that finds nothing new does nothing. An older commit never moves it back. After a force-push it stops until you add `--rewritten`.

The first sync replaces hand-indexed notes as the source of project memory. Earlier records stay readable as history.

The webhook is optional. In GitHub, add a webhook for push events to `https://<your address>/api/integrations/github`, type `application/json`, with the same secret. It only announces that `main` moved; the watching sync does the work and also catches missed deliveries. GitHub cannot reach a private Tailscale address, so on the pilot use `--watch`.

## Upgrade and rollback

Migration `0007_scoped_memory.sql` runs when the API starts. It adds tables and columns, links each project to its owning team, and copies decision notes with the same readers. It deletes nothing.

1. Keep the running images under a second name, stop `api` and `worker`, and take a backup, as in [dashboard operations](../dashboard/operations.md).
2. Start the new version and check `/health/ready`.
3. Existing team notes were readable by the whole project. They are now readable by the owning team. Add people to that team if they still need them.
4. Run the first sync.

The previous version refuses to start on the new schema. To roll back, restore the backup and start the old images. Work saved after the backup is lost.

## Back up and restore

PostgreSQL holds everything that matters. The dump contains private notes, so keep it encrypted and out of the repository. Qdrant and Redis need no backup.

A restore can bring back text that someone deleted after the backup was taken. Repeat those deletions. The audit log of the replaced database lists them as `memory.deleted`.

## Rebuild the vectors or the cache

| Case | What to do |
| --- | --- |
| Qdrant's data is lost or suspect | Stop `api`, delete the collections or start Qdrant on an empty volume, start `api`. It creates the collections and queues everything again from PostgreSQL. Word search works meanwhile |
| Another embedding model of the same size | Set `ST_EMBED_MODEL` and restart. Everything is embedded again |
| Another vector size | Set the model and `ST_EMBED_DIMENSIONS`, delete the collections `team_context`, `code_chunks`, `snapshots`, `model_registry` and `scoped_memory`, then restart |
| Redis is lost | Nothing. It holds rate counters and searches for 60 seconds |

Notes that were indexed by hand before the first sync keep word search only after a rebuild. Sync the project instead.

## How long things are kept

| Data | Kept |
| --- | --- |
| Documents and their versions | Until withdrawn or deleted, or until the author's deadline |
| Deleted text | Erased from PostgreSQL at once and from Qdrant by a job. An empty marker stays, so the deletion cannot be undone by a late job |
| Records of what a request was given | 90 days, or as long as the task. They hold identifiers, never the text |
| Webhook deliveries | 90 days |
| Backups | Until you delete them |

Deleting cannot recall text that was already sent to a model or copied by a reader.

## When something is wrong

| What you see | Do this |
| --- | --- |
| A document stays queued or failed | Services shows whether Qdrant and the embedding model answer. Fix that, then press the retry action on the document, or repair all failed jobs on the Memory page |
| "Search by meaning is unavailable" | Same check. Answers use word search and are marked `degraded` until then |
| The sync stops on a failed file | The project is still on its previous commit. Repair the job and run the sync again |
| The sync says the branch no longer contains the current commit | `main` was rewritten. Check that it was meant, then add `--rewritten` |
| 403 in the IDE after adding headers | The person is not in that team, or the team no longer works on the project |
| 400, "accepts model requests only with a project" | `ST_REQUIRE_PROJECT` is on. Copy the headers from Keys and IDE setup |
| A teammate cannot open a task draft | The draft used group or private memory. The requester can write a summary for reviewers on the task |
| Context has nothing from a team | The team has no approved documents yet. Drafts are not given to agents |

## Known limits

- Search by meaning always returns the nearest text, even when nothing answers the question. The brief tells the model to say so, but whether it does depends on the model.
- A request with memory needs at least 1024 bytes of context. Small models need a context window that leaves room for it.
- Conflicts are flagged when two scopes state different values for similar text. This is a hint, not a proof.
- Personal notes are private in the application. Someone with direct access to the database or its backups can read them.
- Text that an IDE reads from disk by itself does not pass through this system.
