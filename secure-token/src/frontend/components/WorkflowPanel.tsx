import { useCallback, useEffect, useState } from "react";
import { api, ApiError } from "../api";
import { capabilities, Role } from "../rbac";

/**
 * Task governance (specs 05/06/07/08/10/12): artifacts, PRE snapshot approval, plans and hash-bound review,
 * evaluation/failures/corrections and usage by stage. Every rule shown here is enforced by the server; the UI
 * only displays state and sends the exact hash/sequence the user saw.
 */
type ViewState<T> =
  | { kind: "LOADING" }
  | { kind: "READY"; data: T }
  | { kind: "EMPTY" }
  | { kind: "FORBIDDEN" }
  | { kind: "NOT_FOUND" }
  | { kind: "ERROR"; message: string };

type Props = {
  taskId: string;
  projectId: string;
  role: Role;
  onNotify: (msg: string, isError?: boolean) => void;
};

function useLoad<T>(path: string | null, isEmpty: (data: T) => boolean) {
  const [state, setState] = useState<ViewState<T>>({ kind: "LOADING" });
  const load = useCallback(async () => {
    if (!path) return;
    setState({ kind: "LOADING" });
    try {
      const data = await api<T>(path);
      setState(isEmpty(data) ? { kind: "EMPTY" } : { kind: "READY", data });
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) setState({ kind: "FORBIDDEN" });
      else if (err instanceof ApiError && err.status === 404) setState({ kind: "NOT_FOUND" });
      else setState({ kind: "ERROR", message: err instanceof Error ? err.message : "Request failed" });
    }
    // isEmpty is a pure predicate supplied inline; reloading is keyed on the path only
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [path]);
  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timer);
  }, [load]);
  return [state, load] as const;
}

export function StateNote<T>({ state, empty }: { state: ViewState<T>; empty: string }) {
  if (state.kind === "LOADING") return <p className="muted-text">Loading…</p>;
  if (state.kind === "EMPTY") return <p className="muted-text">{empty}</p>;
  if (state.kind === "FORBIDDEN") return <p className="muted-text">You do not have access to this view.</p>;
  if (state.kind === "NOT_FOUND") return <p className="muted-text">Not found.</p>;
  if (state.kind === "ERROR") return <p className="muted-text">Error: {state.message}</p>;
  return null;
}

const isEmptyList = (rows: unknown[]) => rows.length === 0;
/** Fingerprints prove which exact version a decision applied to. Useful when investigating; noise otherwise, so
 *  only owners and admins can open them, collapsed. */
function TechDetails({ role, items }: { role: Role; items: [string, string | null | undefined][] }) {
  if (role !== "OWNER" && role !== "ADMIN") return null;
  return (
    <details className="tech-details">
      <summary>Technical details</summary>
      <dl>{items.map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="mono">{value ?? "—"}</dd></div>)}</dl>
    </details>
  );
}

function tone(status: string): string {
  if (["APPROVED", "ACCEPTED", "SUCCEEDED", "PASS", "MERGED", "READY_FOR_REVIEW"].includes(status)) return "badge ok";
  if (["STALE", "CORRUPT", "FAILED", "FAIL", "REJECTED", "BLOCKED", "CONFLICT"].includes(status)) return "badge err";
  if (["AWAITING_APPROVAL", "REVIEW_REQUIRED", "REVIEW", "INCONCLUSIVE", "DRAFT", "NOT_ASSESSED"].includes(status))
    return "badge warn";
  return "badge";
}

async function send(path: string, body: unknown, onNotify: Props["onNotify"], ok: string): Promise<boolean> {
  try {
    await api(path, { method: "POST", body: JSON.stringify(body) });
    onNotify(ok);
    return true;
  } catch (err) {
    onNotify(err instanceof Error ? err.message : "Request failed", true);
    return false;
  }
}

// ------------------------------------------------------------------ artifacts (spec 07)
type ManifestItem = {
  artifact_type: string; decision: string; reason_code: string; rationale: string; mandatory: boolean;
  required: boolean; source: string;
};
type Manifest = { manifest_id: string; status: string; manifest_hash: string; requirement_hash: string; items: ManifestItem[] };
type Artifact = {
  artifact_id: string; artifact_type: string; version_no: number; status: string; content_hash: string;
  requirement_hash: string; snapshot_hash: string | null; unresolved: string[]; source_refs: string[];
};

function ArtifactsSection({ taskId, role, onNotify }: Props) {
  const [manifests, reloadManifests] = useLoad<Manifest[]>(`/api/v1/tasks/${taskId}/artifact-manifests`, isEmptyList);
  const [artifacts, reloadArtifacts] = useLoad<Artifact[]>(`/api/v1/tasks/${taskId}/artifacts`, isEmptyList);
  const writer = !capabilities(role).readOnly;
  const live = manifests.kind === "READY" ? manifests.data.find((m) => m.status !== "SUPERSEDED") : undefined;
  const reload = async () => { await reloadManifests(); await reloadArtifacts(); };
  const base = `/api/v1/tasks/${taskId}`;

  return (
    <div className="drawer-section">
      <div className="card-header">
        <h3>Artifacts</h3>
        {live && <span className={tone(live.status)}>{live.status}</span>}
      </div>
      <StateNote state={manifests} empty="No artifact selection yet. Selection runs after the R2 requirement is approved." />
      {writer && !live && (manifests.kind === "EMPTY" || manifests.kind === "READY") && (
        <div className="btn-row">
          <button type="button" className="btn-primary"
                  onClick={async () => { if (await send(`${base}/artifact-manifests`, {}, onNotify, "Selection proposed")) await reload(); }}>
            Propose selection
          </button>
        </div>
      )}
      {live && (
        <>
          <p className="muted-text">Documents for the approved requirement.</p>
          <TechDetails role={role} items={[["Selection", live.manifest_hash], ["Requirement", live.requirement_hash]]} />
          <div className="sub-list" aria-label="Artifact selection">
            {live.items.map((item) => (
              <div key={item.artifact_type} className="sub-item">
                <div className="card-header">
                  <span>{item.artifact_type}</span>
                  <span className={item.decision === "GENERATE" ? "badge accent" : "badge"}>
                    {item.decision}{item.mandatory ? " · mandatory" : ""}
                  </span>
                </div>
                <p className="muted-text">{item.reason_code}: {item.rationale}</p>
                {writer && live.status === "DRAFT" && item.artifact_type !== "NO_ARTIFACT" && (
                  <div className="btn-row">
                    {item.decision === "SKIP" ? (
                      <button type="button" className="btn-secondary"
                              onClick={async () => { if (await send(`${base}/artifact-manifests/${live.manifest_id}/items`,
                                { artifact_type: item.artifact_type, action: "REQUEST", reason: "Requested by reviewer" },
                                onNotify, `${item.artifact_type} requested`)) await reload(); }}>
                        Request
                      </button>
                    ) : !item.mandatory && capabilities(role).waiveArtifact && (
                      <button type="button" className="btn-secondary"
                              onClick={async () => {
                                const reason = window.prompt(`Reason for skipping ${item.artifact_type}`);
                                if (reason && await send(`${base}/artifact-manifests/${live.manifest_id}/items`,
                                  { artifact_type: item.artifact_type, action: "SKIP", reason }, onNotify, "Skipped")) await reload();
                              }}>
                        Skip
                      </button>
                    )}
                  </div>
                )}
              </div>
            ))}
          </div>
          {writer && (
            <div className="btn-row">
              {live.status === "DRAFT" && (
                <button type="button" className="btn-primary"
                        onClick={async () => { if (await send(`${base}/artifact-manifests/${live.manifest_id}/accept`,
                          { hash: live.manifest_hash }, onNotify, "Selection accepted")) await reload(); }}>
                  Accept selection
                </button>
              )}
              {live.status === "ACCEPTED" && (
                <button type="button" className="btn-secondary"
                        onClick={async () => { if (await send(`${base}/artifact-manifests/${live.manifest_id}/generate`, {},
                          onNotify, "Artifacts generated")) await reload(); }}>
                  Generate selected
                </button>
              )}
            </div>
          )}
        </>
      )}
      <StateNote state={artifacts} empty="No generated artifacts." />
      {artifacts.kind === "READY" && (
        <div className="sub-list" aria-label="Generated artifacts">
          {artifacts.data.map((a) => (
            <div key={a.artifact_id} className="sub-item">
              <div className="card-header">
                <span>{a.artifact_type} v{a.version_no}</span>
                <span className={tone(a.status)}>{a.status}</span>
              </div>
              {a.source_refs.length > 0 && <p className="muted-text">Sources: {a.source_refs.join(", ")}</p>}
              <TechDetails role={role} items={[["Content", a.content_hash], ["Requirement", a.requirement_hash],
                                               ["Snapshot", a.snapshot_hash]]} />
              {a.unresolved.length > 0 && <p className="muted-text">Unresolved: {a.unresolved.join("; ")}</p>}
              {writer && (
                <div className="btn-row">
                  {a.status === "DRAFT" && (
                    <button type="button" className="btn-primary"
                            onClick={async () => { if (await send(`${base}/artifacts/${a.artifact_id}/accept`, { hash: a.content_hash },
                              onNotify, `${a.artifact_type} accepted`)) await reload(); }}>
                      Accept
                    </button>
                  )}
                  {(a.status === "STALE" || a.status === "REJECTED") && (
                    <button type="button" className="btn-secondary"
                            onClick={async () => { if (await send(`${base}/artifacts/${a.artifact_id}/regenerate`,
                              { reason: "Source changed" }, onNotify, "Regenerated")) await reload(); }}>
                      Regenerate
                    </button>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ snapshots (spec 05)
type Snapshot = {
  project_snapshot_id: string; kind: string; status: string; status_reason: string | null; root_hash: string;
  git_head: string | null; git_dirty: boolean | null; files: number; excluded: number;
  baseline_health: { status?: string; exit_code?: number };
};

function SnapshotsSection({ taskId, role, onNotify }: Props) {
  const [state, reload] = useLoad<Snapshot[]>(`/api/v1/tasks/${taskId}/snapshots`, isEmptyList);
  const approver = capabilities(role).approveSnapshot;
  const [deciding, setDeciding] = useState(false);
  // One decision at a time: only the newest pending PRE snapshot can be approved or rejected; older captures are
  // superseded by it (the server also marks them STALE when a new one is taken).
  const newestPending = state.kind === "READY"
    ? state.data.find((s) => s.kind === "PRE" && ["CAPTURED", "AWAITING_APPROVAL"].includes(s.status))?.project_snapshot_id
    : undefined;
  const decide = async (path: string, body: unknown, ok: string) => {
    if (deciding) return;
    setDeciding(true);
    try {
      await send(path, body, onNotify, ok);
      await reload();  // also after a refusal: an approval that found the files changed marks the snapshot STALE
    } finally {
      setDeciding(false);
    }
  };
  const hasStale = state.kind === "READY" && state.data.some((s) => s.kind === "PRE" && s.status === "STALE");
  const hasUsable = state.kind === "READY" && state.data.some((s) => s.kind === "PRE"
    && ["CAPTURED", "AWAITING_APPROVAL", "APPROVED"].includes(s.status));
  const recapture = () => void decide(`/api/tasks/${taskId}/snapshot`, undefined,
    "New snapshot captured: review and approve it");
  return (
    <div className="drawer-section">
      <div className="card-header">
        <h3>Snapshots</h3>
        {approver && (
          <button type="button" className="btn-secondary btn-small" disabled={deciding} onClick={recapture}
                  title="Record the project's files as they are now, so agents start from the current state">
            Capture a new snapshot
          </button>
        )}
      </div>
      {hasStale && !hasUsable && (
        <p className="usage-note" role="note">
          The files changed after the last snapshot was taken, so it is stale and cannot be approved.
          {approver ? " Capture a new snapshot, then approve it." : " Ask an owner, admin or reviewer to capture a new one."}
        </p>
      )}
      <StateNote state={state} empty="No snapshots captured for this task." />
      {state.kind === "READY" && (
        <div className="sub-list" aria-label="Snapshots">
          {state.data.map((s) => (
            <div key={s.project_snapshot_id} className="sub-item">
              <div className="card-header">
                <span>{s.kind === "PRE" ? "Before the change" : s.kind === "POST" ? "After the change" : s.kind}</span>
                <span className={tone(s.status)}>{s.status}</span>
              </div>
              <TechDetails role={role} items={[["Fingerprint", s.root_hash]]} />
              {s.files === 0 && (
                <p className="usage-note" role="note">
                  No files were captured: this project has no repository folder connected, or the folder is empty.
                  Set the folder on the Projects page (or in Settings), then capture a new snapshot.
                </p>
              )}
              <p className="muted-text">
                {s.files} files ({s.excluded} excluded) · commit {s.git_head ? s.git_head.slice(0, 10) : "unknown"}
                {s.git_dirty ? " · dirty" : ""} · baseline {s.baseline_health?.status ?? "NOT_RUN"}
                {s.status_reason ? ` · ${s.status_reason}` : ""}
              </p>
              {approver && s.project_snapshot_id === newestPending && (
                <div className="btn-row">
                  <button type="button" className="btn-primary" disabled={deciding}
                          onClick={() => void decide(`/api/v1/tasks/${taskId}/snapshots/${s.project_snapshot_id}/approve`,
                            { root_hash: s.root_hash }, "Snapshot approved")}>
                    {deciding ? "Saving..." : "Approve"}
                  </button>
                  <button type="button" className="btn-danger" disabled={deciding}
                          onClick={() => {
                            const reason = window.prompt("Reason for rejecting this snapshot");
                            if (reason) void decide(`/api/v1/tasks/${taskId}/snapshots/${s.project_snapshot_id}/reject`,
                              { reason }, "Snapshot rejected");
                          }}>
                    Reject
                  </button>
                </div>
              )}
              {s.status === "STALE" && <p className="muted-text">Stale: the files changed after this capture.</p>}
              {s.kind === "PRE" && ["CAPTURED", "AWAITING_APPROVAL"].includes(s.status) && s.project_snapshot_id !== newestPending && (
                <p className="muted-text">Superseded by a newer capture; no decision needed.</p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

// ------------------------------------------------------------------ plans + review (specs 06/08)
type PlanTask = {
  plan_task_id: string; task_key: string; title: string; state: string; role: string; attempt_no: number;
  blocker_type: string | null; failure_code: string | null;
  budget: { central: [number, number]; local: [number, number]; unknown_usage_calls: number };
};
type Plan = { plan_id: string; status: string; requirement_hash: string; snapshot_hash: string; tasks: PlanTask[] };
type UsageRow = {
  stage: string; provider: string; execution_class: string; calls: number; failed_calls: number;
  actual_tokens: number; estimated_tokens: number; missing_usage_calls: number;
};
type Change = { path: string; change: string; category: string; diff?: string; mapping: unknown };
type Packet = {
  object_hash: string; sequence: number; review_status: string; changes: Change[]; usage: UsageRow[];
  decisions: { sequence_no: number; decision: string; reason: string; actor_role: string }[];
};

export function UsageTable({ rows }: { rows: UsageRow[] }) {
  if (rows.length === 0) return <p className="muted-text">No model calls recorded.</p>;
  return (
    <div className="sub-list" aria-label="Usage by stage">
      {rows.map((r) => (
        <div key={`${r.stage}-${r.provider}-${r.execution_class}`} className="sub-item">
          <div className="card-header">
            <span>{r.stage} · {r.provider}</span>
            <span className="badge">{r.execution_class}</span>
          </div>
          <p className="muted-text">
            {r.calls} calls ({r.failed_calls} failed) · actual {r.actual_tokens.toLocaleString()} · estimated{" "}
            {r.estimated_tokens.toLocaleString()}
            {r.missing_usage_calls > 0 && ` · usage MISSING for ${r.missing_usage_calls} call(s)`}
          </p>
        </div>
      ))}
    </div>
  );
}

function ReviewPacket({ taskId, planTaskId, role, onNotify, onChanged }:
  { taskId: string; planTaskId: string; role: Role; onNotify: Props["onNotify"]; onChanged: () => Promise<void> }) {
  const [state, reload] = useLoad<Packet>(`/api/v1/tasks/${taskId}/plan-tasks/${planTaskId}/review-packet`, () => false);
  if (state.kind !== "READY") return <StateNote state={state} empty="" />;
  const packet = state.data;
  const decide = async (decision: string) => {
    const reason = window.prompt(`Reason for ${decision}`);
    if (!reason) return;
    const ok = await send(`/api/v1/tasks/${taskId}/review-decisions`, {
      object_type: "PLAN_TASK", object_id: planTaskId, object_hash: packet.object_hash, decision,
      expected_sequence: packet.sequence, reason,
    }, onNotify, `${decision} recorded`);
    if (ok) { await reload(); await onChanged(); }
  };
  return (
    <div className="sub-list" aria-label="Review packet">
      <p className="muted-text">Change set · {packet.review_status.replace(/_/g, " ").toLowerCase()}</p>
      <TechDetails role={role} items={[["Change set", packet.object_hash]]} />
      {packet.changes.map((c) => (
        <div key={c.path} className="sub-item">
          <div className="card-header">
            <span>{c.path}</span>
            <span className="badge">{c.change} · {c.category}</span>
          </div>
          <p className="muted-text">{c.mapping === "UNMAPPED" ? "UNMAPPED to task/AC" : "Mapped to task, agents, requirement and AC"}</p>
          {c.diff && <pre className="code-block">{c.diff}</pre>}
        </div>
      ))}
      <UsageTable rows={packet.usage} />
      {packet.decisions.map((d) => (
        <p key={d.sequence_no} className="muted-text">#{d.sequence_no} {d.decision} ({d.actor_role}): {d.reason}</p>
      ))}
      {!capabilities(role).readOnly && (
        <div className="btn-row">
          <button type="button" className="btn-primary" onClick={() => void decide("ACCEPT")}>Accept changes</button>
          <button type="button" className="btn-secondary" onClick={() => void decide("REQUEST_CHANGE")}>Request change</button>
          <button type="button" className="btn-secondary" onClick={() => void decide("DEFER")}>Defer</button>
          <button type="button" className="btn-danger" onClick={() => void decide("REJECT")}>Reject</button>
        </div>
      )}
    </div>
  );
}

type Merge = { sequence_no: number; status: string; files: string[]; conflicts: unknown[] | null;
  git: { branch: string; commit: string } | null };

/** What the agents changed in the project's local clone: files per merge plus the branch and commit they landed on. */
function RepoChanges({ taskId, planId }: { taskId: string; planId: string }) {
  const [state] = useLoad<{ merges: Merge[] }>(`/api/v1/tasks/${taskId}/plans/${planId}/activity`,
                                                (d) => d.merges.length === 0);
  if (state.kind !== "READY") return null;
  return (
    <div className="sub-item" aria-label="Repository changes">
      <div className="card-header"><span>Changes in your repository</span></div>
      {state.data.merges.map((m) => (
        <div key={m.sequence_no}>
          <p className="muted-text">
            <span className={tone(m.status)}>{m.status}</span>{" "}
            {m.git ? <>on branch <code>{m.git.branch}</code> · commit <code>{m.git.commit.slice(0, 10)}</code></>
                   : "written to the working tree (not committed)"}
          </p>
          {m.files.length > 0 && (
            <ul className="file-list">{m.files.map((f) => <li key={f}><code>{f}</code></li>)}</ul>
          )}
        </div>
      ))}
      <p className="muted-text">Review with <code>git log</code> / <code>git diff main</code> in the project folder; merge the branch when you are happy.</p>
    </div>
  );
}

function PlansSection({ taskId, role, onNotify }: Props) {
  const [state, reload] = useLoad<Plan[]>(`/api/v1/tasks/${taskId}/plans`, isEmptyList);
  const [open, setOpen] = useState<string | null>(null);
  const [planning, setPlanning] = useState(false);
  const autoPlan = async (useModel: boolean) => {
    setPlanning(true);
    try {
      const result = await api<{ mode: string; source: string; rejected_proposal: string[] }>(
        `/api/v1/tasks/${taskId}/plans/auto`, { method: "POST", body: JSON.stringify({ use_model: useModel }) });
      onNotify(`${result.mode} plan created from ${result.source === "MODEL_PROPOSAL" ? "the model proposal" : "the template"}`
        + (result.rejected_proposal.length ? ` (proposal rejected: ${result.rejected_proposal.join(", ")})` : ""));
      reload();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Planning failed", true);
    } finally {
      setPlanning(false);
    }
  };
  return (
    <div className="drawer-section">
      <h3>Execution plans</h3>
      {!capabilities(role).readOnly && (
        <div className="btn-row">
          <button type="button" className="btn-primary" disabled={planning} onClick={() => void autoPlan(false)}>
            {planning ? "Planning…" : "Auto plan"}
          </button>
          <button type="button" className="btn-secondary" disabled={planning} onClick={() => void autoPlan(true)}
                  title="The local model proposes modules; the DAG and budget gates still decide">
            Auto plan with model proposal
          </button>
        </div>
      )}
      <StateNote state={state} empty="No execution plan. Plans need an approved PRE snapshot and accepted artifacts." />
      {state.kind === "READY" && state.data.map((plan) => (
        <div key={plan.plan_id} className="sub-list" aria-label="Plan tasks">
          <div className="card-header">
            <span>Plan · {plan.tasks.length} steps</span>
            <span className={tone(plan.status)}>{plan.status}</span>
          </div>
          {plan.tasks.map((t) => (
            <div key={t.plan_task_id} className="sub-item">
              <div className="card-header">
                <span>{t.task_key} · {t.role}</span>
                <span className={tone(t.state)}>{t.state}</span>
              </div>
              <p className="muted-text">
                attempt {t.attempt_no} · central {t.budget.central[0].toLocaleString()}/{t.budget.central[1].toLocaleString()}
                {" "}· local {t.budget.local[0].toLocaleString()}/{t.budget.local[1].toLocaleString()}
                {t.budget.unknown_usage_calls > 0 && ` · ${t.budget.unknown_usage_calls} call(s) with unknown usage`}
                {t.blocker_type && ` · blocked: ${t.blocker_type}`}{t.failure_code && ` · ${t.failure_code}`}
              </p>
              {t.state === "REVIEW_REQUIRED" && (
                <div className="btn-row">
                  <button type="button" className="btn-secondary"
                          onClick={() => setOpen(open === t.plan_task_id ? null : t.plan_task_id)}>
                    {open === t.plan_task_id ? "Hide review" : "Review"}
                  </button>
                </div>
              )}
              {open === t.plan_task_id && (
                <ReviewPacket taskId={taskId} planTaskId={t.plan_task_id} role={role} onNotify={onNotify} onChanged={reload} />
              )}
            </div>
          ))}
          <RepoChanges taskId={taskId} planId={plan.plan_id} />
        </div>
      ))}
    </div>
  );
}

// ------------------------------------------------------------------ quality (spec 10)
type Evaluation = {
  evaluation_id: string; overall_status: string; gate_reasons: string[]; created_at: string;
  criteria: { code: string; criticality: string; status: string; evaluator: string }[];
};
type Failure = {
  failure_id: string; category: string; severity: string; status: string; stop_reason: string | null;
  hypotheses: { category: string; statement: string; status: string; confidence: number }[];
  corrections: { correction_id: string; attempt_no: number; status: string; requires_human_approval: boolean }[];
};

function QualitySection({ taskId, projectId, role, onNotify }: Props) {
  const [evaluations] = useLoad<Evaluation[]>(`/api/v1/tasks/${taskId}/evaluations`, isEmptyList);
  const [failures, reloadFailures] = useLoad<Failure[]>(`/api/v1/tasks/${taskId}/failures`, isEmptyList);
  const [usage] = useLoad<UsageRow[]>(`/api/v1/tasks/${taskId}/usage-by-stage`, () => false);
  const [kpis] = useLoad<Record<string, unknown>>(`/api/v1/projects/${projectId}/quality`, () => false);
  return (
    <>
      <div className="drawer-section">
        <h3>Evaluation</h3>
        <StateNote state={evaluations} empty="Not evaluated yet. Unknown is never shown as PASS." />
        {evaluations.kind === "READY" && evaluations.data.map((e) => (
          <div key={e.evaluation_id} className="sub-item">
            <div className="card-header">
              <span>{new Date(e.created_at).toLocaleString()}</span>
              <span className={tone(e.overall_status)}>{e.overall_status}</span>
            </div>
            {e.criteria.map((c) => (
              <p key={c.code} className="muted-text">{c.code} ({c.criticality}) · {c.status} · {c.evaluator}</p>
            ))}
            {e.gate_reasons.length > 0 && <p className="muted-text">Gates: {e.gate_reasons.join(", ")}</p>}
          </div>
        ))}
      </div>
      <div className="drawer-section">
        <h3>Failures &amp; corrections</h3>
        <StateNote state={failures} empty="No recorded failures." />
        {failures.kind === "READY" && failures.data.map((f) => (
          <div key={f.failure_id} className="sub-item">
            <div className="card-header">
              <span>{f.category} · {f.severity}</span>
              <span className={tone(f.status)}>{f.status}</span>
            </div>
            {f.stop_reason && <p className="muted-text">Stopped: {f.stop_reason}</p>}
            {f.hypotheses.map((h, i) => (
              <p key={i} className="muted-text">{h.category} ({Math.round(h.confidence * 100)}%, {h.status}): {h.statement}</p>
            ))}
            {f.corrections.map((c) => (
              <div key={c.correction_id} className="card-header">
                <span className="muted-text">Correction {c.attempt_no}/2 · {c.status}</span>
                {c.requires_human_approval && c.status === "PROPOSED" && capabilities(role).approveCorrection && (
                  <button type="button" className="btn-secondary"
                          onClick={async () => { if (await send(`/api/v1/tasks/${taskId}/corrections/${c.correction_id}/approve`, {},
                            onNotify, "Correction approved")) await reloadFailures(); }}>
                    Approve
                  </button>
                )}
              </div>
            ))}
          </div>
        ))}
      </div>
      <div className="drawer-section">
        <h3>Token usage by stage</h3>
        {usage.kind === "READY" ? <UsageTable rows={usage.data} /> : <StateNote state={usage} empty="" />}
        {kpis.kind === "READY" && (
          <pre className="code-block">{JSON.stringify(kpis.data, null, 2)}</pre>
        )}
      </div>
    </>
  );
}

export function WorkflowPanel(props: Props) {
  return (
    <>
      <ArtifactsSection {...props} />
      <SnapshotsSection {...props} />
      <PlansSection {...props} />
      {/* Evaluation is internal: owners and admins investigate it (e.g. before a claim); the server refuses others. */}
      {(props.role === "OWNER" || props.role === "ADMIN") && <QualitySection {...props} />}
    </>
  );
}
