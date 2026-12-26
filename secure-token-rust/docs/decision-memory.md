# Review and memory operations

Run the normal API migration sequence before using the new console. Migration 0004 adds a database acceptance deadline. For existing reviews it uses the last update plus one hour. A new generation or explicit reuse starts a new hour. Independent verification cannot extend it. An expired acceptance returns 409. Request a revision if attempts remain or create a new task. This controls promotion only. The stored artifact is retained.

## Decision notes

Load an accepted task and open Decision memory. The requester can save a separate summary for each audience. An individual note is private even from the task reviewer. A team note is visible to current members of this project under its assigned team. A group note requires explicit group membership for writing and reading. Since migration 0007 these notes are memory documents: team and group notes are given to agents working for their readers, and personal notes only when a request includes them. See [collaborative memory](handbook/team-memory.md).

All endpoints use the existing virtual key. Send JSON for POST requests.

- POST /api/projects/{id}/feature-members accepts group_id and user_id UUIDs and an active boolean. An organization admin with project access can add or remove a current project member. Use the same feature UUID for collaborators. A false changed field means no row changed. Revocation affects subsequent reads.
- POST /api/tasks/{id}/decision-notes accepts scope, artifact_hash and body (1 to 3000 UTF-8 bytes after trimming). Supply group_id only for group. Use individual, team or group. Saving replaces the previous note for that task and audience.
- GET /api/projects/{id}/decision-notes returns at most 40 notes from accepted tasks matching the current project commit. Authorization runs before the limit. This view is ordered by update time. Older revisions remain in storage.

## Local Git evidence

From secure-token-rust run `python scripts/project_memory.py --ref main` for one refresh. Add `--watch` for ten-second polling until interrupted. The generated Markdown contains commit identifiers, dates, merge indicators and component evidence from committed files. No author emails, messages or source bodies are included. It does not change server state. Verify that the ref is trusted before sharing. A remote branch must be fetched separately.

## Validation

The Windows integration harness creates disposable services. It checks review replay, expired acceptance, publication, current-commit visibility, individual updates, feature membership changes and team sharing. Run `python tests/windows_integration.py` after building the binaries. No hosted model is needed.
## Coordinated tasks and evidence

The console's three-call option runs the planner, analyst and engineer in sequence. POST /api/tasks/{id}/coordinate takes the run payload and emits server-sent progress events. Each model call consumes a separate version and the same remaining token and cost limits. Reload on disconnect before spending again. An interrupted sequence can leave a revision ready for manual continuation. Never interpret a starting event as completion.

GET /api/projects/{id}/decision-notes?q=word searches the current authorized notes. Do not enter secrets into search queries. A draft built from group or personal text is closed to reviewers outside that audience. The requester can write a summary for them instead.

With a dedicated candidate branch and ST_API_KEY set, start the observer before committing the agent's changes. Use the task's verify state. The command below queues the candidate once its commit differs from the baseline.

~~~sh
python scripts/task_bridge.py TASK_UUID --root /path/to/project --ref refs/heads/my-candidate --profile git-metadata
~~~

The worker must see both commits on its approved branch. Fetch or refresh the mirror before requesting reproduction. The API binds capture to the owner, version, artifact hash and final request. Reload the task before verifying. The reviewer must confirm the displayed candidate SHA. A failed capture permits a negative verdict but cannot pass verification. Optional --integrated-ref refs/remotes/origin/main waits for acceptance and a matching integrated tree, then moves the baseline. For a project that follows its repository, it runs the [memory sync](memory/operations.md) instead. The operator must keep the trusted ref current. Do not use a developer-controlled branch as the integration ref.

### Windows private pilot

Use deploy/pilot-snapshots.yaml as an override of docker-compose.yml. Set ST_GIT_MIRROR to a dedicated absolute path to a read-only bare mirror, ST_GIT_PROJECTS to comma-separated organization-UUID/project-UUID pairs authorized for that repository, and ST_GIT_BRANCH to a full refs/heads/ branch. Keep the existing pilot environment file. Refresh the mirror on approved pushes with git fetch and an explicit source and destination ref. No credentials should be stored in the mirror.

~~~powershell
docker compose --env-file ../.env.smoke -p secure-token-smoke --profile memory -f docker-compose.yml -f deploy/pilot-snapshots.yaml up -d --build
~~~

The git-metadata profile checks the workspace manifest marker, lockfile marker and OpenAPI structure using Git objects. It reports an unknown build result. It never executes a project's code. The protected external runner is a separate deployment for application tests.
