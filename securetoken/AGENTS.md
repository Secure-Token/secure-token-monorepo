<!-- LOVABLE:BEGIN -->
> [!IMPORTANT]
> This project is connected to [Lovable](https://lovable.dev). Avoid rewriting
> published git history — force pushing, or rebasing/amending/squashing commits
> that are already pushed — as it rewrites history on Lovable's side and the
> user will likely lose their project history.
>
> Commits you push to the connected branch sync back to Lovable and show up in
> the editor, so keep the branch in a working state.
<!-- LOVABLE:END -->

## Architecture rules
- Gateway proxy lives in `src/routes/api/public/v1/*` and dynamically imports `src/lib/gateway/core.server.ts`; pure translation/parsing logic stays in `src/lib/gateway/translate.ts` so it is unit-testable.
- Only open-source / OpenAI-compatible model servers (Ollama, vLLM, etc.) are routed to; servers are rows in `model_servers`, never hardcoded.
- Model server credentials are referenced by secret name and must match `MODEL_KEY_*` so admins cannot point the gateway at platform secrets.
- Virtual keys are `sk-st-` + random hex, stored only as SHA-256 hashes.
- `audit_log` is append-only (triggers block update/delete) and hash-chained; never add FKs with cascading updates to it.
- Token usage and wallet debits are written only through the `finalize_request` SQL function; rate limits through `hit_rate`.
- New users get a workspace via the `ensure_workspace()` RPC on first console load (no triggers on auth schema).
- Team management and response memory writes go only through SECURITY DEFINER SQL functions that check `team_role_of(team, auth.uid())`; tables grant authenticated SELECT only, so the database is the permission boundary, not the UI.
- Response-memory orchestration is pure in `src/lib/memory/resolve.ts` (injected lookup/store/LLM) so reuse rules are unit-testable; `tests/db/teams.sql` holds rolled-back DB tests for RBAC and isolation.
- Invitation tokens are random, stored only as SHA-256 hashes, single-use and expire after 7 days.
- Team session memory is opt-in via x-team-id/x-project-id/x-team-memory; gateway_team_memory revalidates the key owner, team workspace and project before every operation, preserving requests without memory headers.
- Gateway session fingerprints include full messages and generation settings but exclude model and transport settings; only complete text-only non-tool responses may be reused across models.
- Team conversation and execution tables are authenticated read-only; gateway writes use a service-only permission-checking RPC, and execution writes use an authenticated permission-checking RPC.
- Team Memory capture records submitted execution results without running commands; response content stays outside the audit log, whose memory events contain identifiers and metadata only.
- The /api/public/v1/team-memory endpoint authenticates virtual keys, rechecks team scope and uses hit_rate for record reads/writes; execution writes use gateway_save_execution with the same workspace boundary.
