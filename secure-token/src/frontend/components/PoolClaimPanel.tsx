import { FormEvent, useCallback, useEffect, useState } from "react";
import { useLiveTick } from "../live";
import { api } from "../api";
import { capabilities } from "../rbac";
import { Project, Task } from "../types";
import { ProjectEntry, Session } from "./AuthGate";
import { statusBadgeClass } from "./poolStatus";

type Integration = {
  integration_id: string;
  provider_name: string;
  provider_org_id: string;
  client_ref: string;
  status: string;
  processing_region: string;
};
type Consent = {
  consent_id: string;
  integration_id: string;
  capacity: "PROJECT_OWNER" | "CLAIMANT";
  purpose: string;
  evidence_categories: string[];
  retention_schedule: string;
  granted_at: string;
  withdrawn_at: string | null;
};
type ProjectedClaim = {
  claim_ref: string; export_id: string; task_id: string; status: string; state_version: number; updated_at: string;
  claim_type: string | null; reason: string | null; filed_by: string; filed_at: string;
  credit_quantity: string | null; settled_credits: string | null; currency: string | null; reason_code: string | null;
};
type ClaimDetail = ProjectedClaim & {
  sent_payload: Record<string, unknown>; payload_hash: string; export_status: string;
  history: { status: string; state_version: number; outcome: string; received_at: string }[];
};

const CATEGORY_LABELS: Record<string, string> = {
  TASK_OUTCOME: "Task outcome", REQUIREMENT_HASH: "Approved requirement (fingerprint)", SNAPSHOT_HASHES: "Before/after snapshots (fingerprints)",
  AC_RESULTS: "Acceptance-criteria results", USAGE: "Model calls and token counts",
  FAILURE_ATTRIBUTION: "Failure cause and certainty", USER_FEEDBACK: "\"Not satisfied\" feedback on this task",
};

/** The payload as readable sections, with the raw JSON one click away. */
function PayloadView({ payload }: { payload: Record<string, unknown> }) {
  const p = payload as Record<string, any>;
  const ctx = p.claim_context ?? {};
  return (
    <div className="payload-view" aria-label="Claim payload">
      <table className="data-table compact">
        <tbody>
          <tr><th>Claim</th><td>{String(ctx.claim_type ?? "—")} · “{String(ctx.reason ?? "")}”{ctx.note_to_reviewer ? ` · note: ${ctx.note_to_reviewer}` : ""}</td></tr>
          <tr><th>Task</th><td>{p.task?.terminal_status} · finished {p.task?.terminal_at ? new Date(p.task.terminal_at).toLocaleString() : "—"}{p.task?.requirement_modified_after_r2 ? " · requirement changed after approval" : ""}</td></tr>
          <tr><th>Requirement</th><td>{p.requirement?.approved ? "approved" : "not approved"} · {p.requirement?.readiness ?? "—"} · fingerprint included</td></tr>
          <tr><th>Snapshots</th><td>before: {p.snapshots?.pre?.hash ? "included" : "missing"} · after: {p.snapshots?.post?.present ? "included" : "none"}</td></tr>
          <tr><th>Acceptance</th><td>{(p.acceptance ?? []).length === 0 ? "not included" : (p.acceptance as any[]).map((a) => `${a.criterion_ref}: ${a.outcome}`).join(" · ")}</td></tr>
          <tr><th>Failure</th><td>{p.failure?.category ?? "not included"} ({String(p.failure?.attribution_certainty ?? "").toLowerCase()})</td></tr>
          <tr><th>Model calls</th><td>{(p.model_calls ?? []).length === 0 ? "not included" : `${p.model_calls.length} call(s): ` + (p.model_calls as any[]).map((c) => `${c.model} ${c.token_categories?.input ?? "?"}/${c.token_categories?.output ?? "?"} tok${c.causally_linked ? " (linked)" : ""}`).join(" · ")}</td></tr>
          <tr><th>Feedback</th><td>{(ctx.user_feedback ?? []).length ? `${ctx.user_feedback.length} report(s), reasons hashed` : "none"}</td></tr>
          <tr><th>Consent</th><td>{(p.consent?.categories ?? []).join(", ")} · purpose {p.consent?.purpose}</td></tr>
        </tbody>
      </table>
      <details><summary className="muted-text">View raw JSON</summary><pre className="code-block">{JSON.stringify(payload, null, 2)}</pre></details>
    </div>
  );
}
type SigningKey = { key_id: string; alg: string; public_key: string; issuer: string };
type ExportResult = { export_id: string; status: string; delivery_error: string | null; claim_token: string; provider_org_id: string; expires_at: string };

type ClaimPreview = {
  claimant: { user_id: string; display_name: string | null; email: string | null; role?: string | null };
  task_user?: { user_id: string; display_name: string | null };
  claim_types: string[];
  categories: { mandatory: string[]; optional: string[] };
  task: { task_id: string; request: string; state: string; terminal_status: string | null; kind: string | null };
  execution_id: string | null;
  failure: { category: string | null; claim_type: string | null; attribution: string | null };
  usage: { model_calls: number; input_tokens: number; output_tokens: number; calls_without_reported_usage: number };
  snapshot_hash: string | null;
  eligible: boolean;
  problems: string[];
};

type PoolClaimPanelProps = {
  session: Session;
  activeProject: Project | null;
  activeTask: Task | null;
  /** Project tasks for the claim picker; the claim is filed for the picked task, not only the open one. */
  tasks?: Task[];
  onNotify: (msg: string, isError?: boolean) => void;
};

/** Core side of the simulated Pool (child 16): connect, consent, export, then follow status. */
type PoolBalance = {
  claims: number; pending: number; rejected: number; requested_credits: string; approved_credits: string;
  settled_credits: string; currency: string | null; pool_balance: string | null; pool_currency: string | null;
  pool_balance_reported_at: string | null; provider: string | null;
};

export function PoolClaimPanel({ session, activeProject, activeTask: openTask, tasks = [], onNotify }: PoolClaimPanelProps) {
  const projectId = activeProject?.project_id ?? null;
  const projectTasks = tasks.filter((t) => t.project_id === projectId);
  const [claimTaskId, setClaimTaskId] = useState<string>(openTask?.task_id ?? "");
  const activeTask = projectTasks.find((t) => t.task_id === claimTaskId) ?? (openTask?.task_id === claimTaskId ? openTask : null);
  const activeTaskId = claimTaskId || null;
  const [loadedPreview, setLoadedPreview] = useState<ClaimPreview | null>(null);
  const preview = loadedPreview && loadedPreview.task.task_id === activeTaskId ? loadedPreview : null;
  const [reason, setReason] = useState("");
  const membership: ProjectEntry | undefined = session.projects.find((p) => p.project_id === projectId);
  const role = membership?.role ?? null;
  const isOwner = capabilities(role).fileClaim;
  const [integrations, setIntegrations] = useState<Integration[]>([]);
  const [selectedIntegration, setSelectedIntegration] = useState("");
  const [consents, setConsents] = useState<Consent[]>([]);
  const [claims, setClaims] = useState<ProjectedClaim[]>([]);
  const [balance, setBalance] = useState<PoolBalance | null>(null);
  const [signingKey, setSigningKey] = useState<SigningKey | null>(null);
  const [lastExport, setLastExport] = useState<ExportResult | null>(null);
  const [busy, setBusy] = useState(false);
  const canFile = isOwner;
  // Connecting a provider is the project owner's decision (the server requires OWNER).
  const isProjectOwner = role === "OWNER";
  const [copied, setCopied] = useState(false);
  const [claimType, setClaimType] = useState("");
  const [categories, setCategories] = useState<string[]>(["AC_RESULTS", "USAGE", "FAILURE_ATTRIBUTION", "USER_FEEDBACK"]);
  const [modelCalls, setModelCalls] = useState<"ALL" | "LINKED">("ALL");
  const [note, setNote] = useState("");
  const [draft, setDraft] = useState<Record<string, unknown> | null>(null);
  const [detail, setDetail] = useState<ClaimDetail | null>(null);
  const taskLabel = (taskId: string) => {
    const t = tasks.find((x) => x.task_id === taskId);
    return t ? `${t.raw_request.slice(0, 40)}${t.raw_request.length > 40 ? "…" : ""}` : taskId.slice(0, 8);
  };
  const claimBody = () => JSON.stringify({ integration_id: selectedIntegration, reason: reason.trim() || null,
                                           claim_type: claimType || preview?.failure.claim_type || null,
                                           categories, model_calls: modelCalls, note: note.trim() || null });


  const tick = useLiveTick();
  const load = useCallback(async () => {
    if (!projectId) return;
    try {
      const [list, projected] = await Promise.all([
        api<Integration[]>(`/api/v1/projects/${projectId}/pool-integrations`),
        api<ProjectedClaim[]>(`/api/v1/projects/${projectId}/pool-claims`),
      ]);
      setIntegrations(list);
      setClaims(projected);
      setBalance(await api<PoolBalance>(`/api/v1/projects/${projectId}/pool-balance`).catch(() => null));
      setSelectedIntegration((current) => current || list.find((i) => i.status === "ACTIVE")?.integration_id || "");
      if (activeTaskId) {
        setConsents(await api<Consent[]>(`/api/v1/projects/${projectId}/tasks/${activeTaskId}/pool-consents`));
      } else {
        setConsents([]);
      }
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to load Pool status", true);
    }
  }, [projectId, activeTaskId, onNotify]);

  useEffect(() => {
    if (!projectId || !activeTaskId) return;
    let cancelled = false;
    api<ClaimPreview>(`/api/v1/projects/${projectId}/tasks/${activeTaskId}/pool-claim-preview`)
      .then((p) => { if (!cancelled) setLoadedPreview(p); })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [projectId, activeTaskId]);

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    void tick;  // claim status and settled amounts change on the provider side: reload on every live tick
    return () => window.clearTimeout(timer);
  }, [load, tick]);

  const showSigningKey = async () => {
    try {
      setSigningKey(await api<SigningKey>("/api/v1/pool/core-signing-key"));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to read the Core signing key", true);
    }
  };

  const connectDemo = async () => {
    if (!projectId) return;
    setBusy(true);
    try {
      const created = await api<Integration>(`/api/v1/projects/${projectId}/pool-integrations/demo`, { method: "POST" });
      setSelectedIntegration(created.integration_id);
      onNotify("Connected to the demo provider. You can file claims now.");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Connecting the demo provider failed", true);
    } finally {
      setBusy(false);
    }
  };

  const connect = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    if (!projectId) return;
    const form = new FormData(event.currentTarget);
    setBusy(true);
    try {
      const created = await api<Integration>(`/api/v1/projects/${projectId}/pool-integrations`, {
        method: "POST",
        body: JSON.stringify({
          provider_org_id: form.get("provider_org_id"),
          provider_integration_id: form.get("provider_integration_id"),
          provider_name: form.get("provider_name"),
          provider_base_url: form.get("provider_base_url"),
          client_ref: form.get("client_ref"),
          callback_key_id: form.get("callback_key_id"),
          callback_public_key: form.get("callback_public_key"),
          service_token: form.get("service_token"),
          simulation_acknowledged: form.get("ack") === "on",
        }),
      });
      event.currentTarget.reset();
      onNotify(`Provider connection ${created.status === "ACTIVE" ? "active" : "pending provider confirmation"}`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Provider connection failed", true);
    } finally {
      setBusy(false);
    }
  };

  const withdraw = async (consentId: string) => {
    if (!projectId) return;
    try {
      const result = await api<{ revoked_exports: string[] }>(
        `/api/v1/projects/${projectId}/pool-consents/${consentId}/withdraw`, { method: "POST" });
      onNotify(`Consent withdrawn; ${result.revoked_exports.length} export(s) revoked`);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Withdrawal failed", true);
    }
  };

  const exportEvidence = async () => {
    if (!projectId || !activeTask || !selectedIntegration) return;
    setBusy(true);
    try {
      const result = await api<ExportResult>(`/api/v1/projects/${projectId}/tasks/${activeTask.task_id}/pool-exports`, {
        method: "POST",
        body: claimBody(),
      });
      setLastExport(result);
      setDraft(null);
      onNotify(result.status === "DELIVERED" ? "Signed evidence export delivered" : `Export signed; delivery: ${result.delivery_error}`,
               result.status !== "DELIVERED");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Export failed", true);
    } finally {
      setBusy(false);
    }
  };

  const showDraft = async () => {
    if (!projectId || !activeTask) return;
    try {
      setDraft(await api<Record<string, unknown>>(
        `/api/v1/projects/${projectId}/tasks/${activeTask.task_id}/pool-claim-draft`, { method: "POST", body: claimBody() }));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to build the preview", true);
    }
  };

  // Keep an open claim's status, amounts and history current while the provider works on it.
  const openRef = detail?.claim_ref;
  useEffect(() => {
    if (!projectId || !openRef || tick === 0) return;
    let cancelled = false;
    api<ClaimDetail>(`/api/v1/projects/${projectId}/pool-claims/${openRef}`)
      .then((d) => { if (!cancelled) setDetail(d); })
      .catch(() => undefined);
    return () => { cancelled = true; };
  }, [projectId, openRef, tick]);

  const openClaim = async (claimRef: string) => {
    if (!projectId) return;
    try {
      setDetail(await api<ClaimDetail>(`/api/v1/projects/${projectId}/pool-claims/${claimRef}`));
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to open the claim", true);
    }
  };

  if (!projectId) {
    return (
      <div className="drawer-section">
        <h3>Select a project</h3>
        <p className="muted-text">Choose a workspace project to manage simulated Pool claims.</p>
      </div>
    );
  }

  const activeConsents = consents.filter((c) => !c.withdrawn_at && c.integration_id === selectedIntegration);

  return (
    <>
      <div className="drawer-section">
        <div className="card-header">
          <h3>Simulated Insurance Pool</h3>
          <span className="badge warn">SIMULATION ONLY</span>
        </div>
        <p className="muted-text">
          Claims are adjudicated by an external simulated provider. Credits are simulated and non-transferable:
          no real money, insurance, payment or legal process is involved, and Pool decisions never change task outcomes.
        </p>
      </div>

      {balance && (
        <div className="stat-grid" aria-label="Pool balance">
          <div className="stat-card"><div className="stat-label">Pool balance{balance.provider ? ` at ${balance.provider}` : ""}</div>
            <div className="stat-value">{balance.pool_balance !== null ? `${Number(balance.pool_balance).toFixed(2)} ${balance.pool_currency ?? ""}` : "Not reported yet"}</div>
            {balance.pool_balance_reported_at && <div className="muted-text">as of {new Date(balance.pool_balance_reported_at).toLocaleString()}</div>}</div>
          <div className="stat-card"><div className="stat-label">Settled to you</div>
            <div className="stat-value">{Number(balance.settled_credits).toFixed(2)} {balance.currency ?? ""}</div></div>
          <div className="stat-card"><div className="stat-label">Approved</div>
            <div className="stat-value">{Number(balance.approved_credits).toFixed(2)}</div></div>
          <div className="stat-card"><div className="stat-label">Claims open / total</div>
            <div className="stat-value">{balance.pending} / {balance.claims}</div></div>
        </div>
      )}

      <div className="drawer-section">
        <div className="card-header">
          <h3>Provider connections</h3>
          <span className="badge">{role ?? "NO ACCESS"}</span>
        </div>
        {integrations.length === 0 ? (
          <p className="muted-text">No provider is connected to this project.</p>
        ) : (
          <div className="sub-list">
            {integrations.map((integration) => (
              <label key={integration.integration_id} className="sub-item checkbox-row">
                <input type="radio" name="integration" checked={selectedIntegration === integration.integration_id}
                       onChange={() => setSelectedIntegration(integration.integration_id)}
                       disabled={integration.status !== "ACTIVE"} />
                <span>{integration.provider_name} · {integration.client_ref} · {integration.processing_region}</span>
                <span className={statusBadgeClass(integration.status)}>{integration.status}</span>
              </label>
            ))}
          </div>
        )}
        {isOwner && !isProjectOwner && integrations.length === 0 && (
          <p className="muted-text">Only the project owner can connect a provider. Ask them to open Insurance and connect one.</p>
        )}
        {isProjectOwner && integrations.every((i) => i.status !== "ACTIVE") && (
          <div className="btn-row">
            <button type="button" className="btn-primary" disabled={busy} onClick={() => void connectDemo()}>
              Connect the demo provider
            </button>
            <span className="field-hint">One click, development only: wires this project to the simulated provider
              running in this server and funds its pool. Use the form below for any other provider.</span>
          </div>
        )}
        {isProjectOwner && (
          <details>
            <summary className="muted-text">Connect a provider by hand</summary>
            <div className="btn-row">
              <button type="button" className="btn-secondary" onClick={() => void showSigningKey()}>
                Show Core export key for the provider
              </button>
            </div>
            {signingKey && (
              <pre className="code-block">{`issuer: ${signingKey.issuer}\nkey_id: ${signingKey.key_id}\nalg: ${signingKey.alg}\npublic_key: ${signingKey.public_key}`}</pre>
            )}
            <form className="inline-form" onSubmit={connect}>
              <p className="field-hint">Steps: 1) click "Show Core export key" above; 2) in the provider portal, as the
                pool owner, open Integrations → Create integration and paste that key; 3) copy the values it returns
                into these fields.</p>
              <div className="field-row">
                <label className="field-label">Provider name
                  <input className="field" name="provider_name" placeholder="Provider name" required />
                  <span className="field-hint">Any label you will recognise, e.g. Demo Insurance Pool</span></label>
                <label className="field-label">Provider base URL
                  <input className="field" name="provider_base_url" placeholder="Provider base URL" required />
                  <span className="field-hint">The provider portal's API address, e.g. http://127.0.0.1:8000</span></label>
              </div>
              <div className="field-row">
                <label className="field-label">Provider org id
                  <input className="field" name="provider_org_id" placeholder="Provider org id" required />
                  <span className="field-hint">Provider portal → Integrations → the new row (provider_org_id)</span></label>
                <label className="field-label">Provider integration id
                  <input className="field" name="provider_integration_id" placeholder="Provider integration id" required />
                  <span className="field-hint">Provider portal → Integrations → the new row (integration_id)</span></label>
              </div>
              <div className="field-row">
                <label className="field-label">Client reference
                  <input className="field" name="client_ref" placeholder="Client reference" required />
                  <span className="field-hint">The client reference you typed when creating the integration</span></label>
                <label className="field-label">Callback key id
                  <input className="field" name="callback_key_id" placeholder="Callback key id" required />
                  <span className="field-hint">Shown once after Create integration (callback_key_id)</span></label>
              </div>
              <label className="field-label">Callback public key (base64)
                  <input className="field" name="callback_public_key" placeholder="Callback public key (base64)" required />
                  <span className="field-hint">Shown once after Create integration (callback_public_key)</span></label>
              <label className="field-label">Integration service token
                  <input className="field" name="service_token" placeholder="Integration service token" required type="password" autoComplete="off" />
                  <span className="field-hint">Provider portal → People: the integration service identity's token, shown once when created</span></label>
              <label className="checkbox-row">
                <input name="ack" type="checkbox" required />
                <span>I understand this is an internal simulation with simulated credits only</span>
              </label>
              <button type="submit" className="btn-primary" disabled={busy}>Connect provider</button>
            </form>
          </details>
        )}
      </div>

      <div className="drawer-section">
        <h3>File a claim</h3>
        <label className="field-label" htmlFor="claim-task">Task</label>
        <select id="claim-task" className="field" value={claimTaskId} onChange={(e) => setClaimTaskId(e.target.value)}>
          <option value="">Choose the task this claim is for…</option>
          {projectTasks.map((t) => (
            <option key={t.task_id} value={t.task_id}>
              {t.raw_request.slice(0, 70)}{t.raw_request.length > 70 ? "…" : ""} · {t.state}
            </option>
          ))}
        </select>
        {preview && (
          <div className="claim-summary" aria-label="Captured claim details">
            <dl className="detail-list">
              <dt>Filed by</dt><dd>{preview.claimant.display_name ?? "—"} ({preview.claimant.role ?? role}) <span className="mono">{preview.claimant.user_id}</span></dd>
              <dt>Task run by</dt><dd>{preview.task_user?.display_name ?? "—"}</dd>
              <dt>Task ID</dt><dd className="mono">{preview.task.task_id}</dd>
              <dt>Outcome</dt><dd>{preview.task.terminal_status ?? preview.task.state}</dd>
              <dt>Failure</dt><dd>{preview.failure.category ?? "No failure cause recorded"}{preview.failure.attribution ? ` (${preview.failure.attribution.toLowerCase()})` : ""}</dd>
              <dt>Token evidence</dt><dd>{preview.usage.input_tokens.toLocaleString()} in / {preview.usage.output_tokens.toLocaleString()} out over {preview.usage.model_calls} calls</dd>
            </dl>
            {preview.problems.map((problem) => <p key={problem} className="error-text" role="alert">{problem}</p>)}
          </div>
        )}
        {!activeTask ? (
          <p className="muted-text">Pick a finished task above. Its details are captured automatically.</p>
        ) : !canFile ? (
          <p className="muted-text">Only project owners and admins file claims. You can follow the status of claims about your tasks below.</p>
        ) : !selectedIntegration ? (
          <p className="muted-text">An active provider connection is required: {isProjectOwner
            ? "use \"Connect the demo provider\" above."
            : "ask the project owner to connect one (Insurance → Provider connections)."}</p>
        ) : (
          <>
            <div className="claim-options">
              <label className="field-label" htmlFor="claim-reason">Reason (required)</label>
              <textarea id="claim-reason" className="field" rows={3} maxLength={1000} value={reason}
                        placeholder="What went wrong, in your words" onChange={(e) => setReason(e.target.value)} />
              <div className="field-row">
                <label className="field-label">Claim type
                  <select className="field" value={claimType || preview?.failure.claim_type || "TASK_FAILURE"}
                          onChange={(e) => setClaimType(e.target.value)}>
                    {(preview?.claim_types ?? ["TASK_FAILURE"]).map((t) => <option key={t} value={t}>{t.replace(/_/g, " ").toLowerCase()}</option>)}
                  </select>
                </label>
                <label className="field-label">Model calls to attach
                  <select className="field" value={modelCalls} onChange={(e) => setModelCalls(e.target.value as "ALL" | "LINKED")}>
                    <option value="ALL">All calls in the run</option>
                    <option value="LINKED">Only calls linked to the failure</option>
                  </select>
                </label>
              </div>
              <fieldset className="claim-categories">
                <legend className="field-label">Evidence to include</legend>
                {(preview?.categories.mandatory ?? []).map((c) => (
                  <label key={c} className="checkbox-row"><input type="checkbox" checked disabled /> <span>{CATEGORY_LABELS[c] ?? c} (always sent)</span></label>
                ))}
                {(preview?.categories.optional ?? []).map((c) => (
                  <label key={c} className="checkbox-row">
                    <input type="checkbox" checked={categories.includes(c)}
                           onChange={(e) => setCategories((cur) => e.target.checked ? [...cur, c] : cur.filter((x) => x !== c))} />
                    <span>{CATEGORY_LABELS[c] ?? c}</span>
                  </label>
                ))}
              </fieldset>
              <label className="field-label" htmlFor="claim-note">Note to the reviewer (optional)</label>
              <textarea id="claim-note" className="field" rows={2} maxLength={1000} value={note} onChange={(e) => setNote(e.target.value)} />
            </div>
            <div className="btn-row">
              <button type="button" className="btn-secondary" disabled={busy} onClick={() => void showDraft()}>
                Preview what will be sent
              </button>
              <button type="button" className="btn-primary" disabled={busy || !reason.trim() || !preview?.eligible}
                      onClick={() => void exportEvidence()}>
                {busy ? "Signing..." : "Sign & send claim"}
              </button>
            </div>
            <p className="muted-text">
              Sent: hashes, statuses, acceptance results, token counts and your reason. Never sent: source code, prompts or secrets.
              Filing records your consent for this project; you can withdraw it below.
            </p>
            {draft && <PayloadView payload={draft} />}
            {activeConsents.length > 0 && (
              <div className="sub-list">
                {activeConsents.map((consent) => (
                  <div key={consent.consent_id} className="sub-item">
                    <div className="card-header">
                      <span>Consent · {consent.capacity.toLowerCase().replace("_", " ")} · {new Date(consent.granted_at).toLocaleString()}</span>
                      <button type="button" className="btn-danger" onClick={() => void withdraw(consent.consent_id)}>Withdraw</button>
                    </div>
                    <p className="muted-text">{consent.evidence_categories.join(", ")} · retention {consent.retention_schedule}</p>
                  </div>
                ))}
              </div>
            )}
            {lastExport && (
              <div className="sub-item">
                <div className="card-header">
                  <span>Evidence package ready</span>
                  <span className={statusBadgeClass(lastExport.status)}>{lastExport.status}</span>
                </div>
                <p className="muted-text">
                  One-time claim token, shown once. Use it in the provider portal to file the claim before {new Date(lastExport.expires_at).toLocaleString()}.
                </p>
                <pre className="code-block">{lastExport.claim_token}</pre>
                <div className="btn-row">
                  <button type="button" className="btn-secondary btn-sm" onClick={() => {
                    void navigator.clipboard?.writeText(lastExport.claim_token).then(() => setCopied(true));
                  }}>{copied ? "Copied" : "Copy claim token"}</button>
                  <a className="btn-secondary btn-sm" href="/provider" target="_blank" rel="noreferrer">Open the provider portal</a>
                </div>
                <p className="field-hint">Next: sign in to the provider portal as a claimant, open File a claim and paste
                  this token. The claim's status comes back here automatically.</p>
              </div>
            )}
          </>
        )}
      </div>

      <div className="drawer-section">
        <div className="card-header">
          <h3>Claims</h3>
          <button type="button" className="btn-secondary" onClick={() => void load()}>Refresh</button>
        </div>
        {claims.length === 0 ? (
          <p className="muted-text">No claims yet.</p>
        ) : (
          <div className="data-table-wrap">
            <table className="data-table" aria-label="Claims">
              <thead><tr><th>Claim</th><th>Task</th><th>Type</th><th>Status</th><th>Approved</th><th>Settled</th><th>Updated</th></tr></thead>
              <tbody>
                {claims.map((claim) => (
                  <tr key={claim.claim_ref} className="clickable" tabIndex={0}
                      onClick={() => void openClaim(claim.claim_ref)}
                      onKeyDown={(e) => { if (e.key === "Enter") void openClaim(claim.claim_ref); }}>
                    <td className="mono">{claim.claim_ref.slice(0, 8)}</td>
                    <td>{taskLabel(claim.task_id)}</td>
                    <td>{(claim.claim_type ?? "—").replace(/_/g, " ").toLowerCase()}</td>
                    <td><span className={statusBadgeClass(claim.status)}>{claim.status}</span></td>
                    <td>{claim.credit_quantity ?? "—"}</td>
                    <td>{claim.settled_credits ? `${claim.settled_credits} ${claim.currency ?? "credits"}` : "—"}</td>
                    <td>{new Date(claim.updated_at).toLocaleString()}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {detail && (
          <div className="claim-detail" aria-label="Claim detail">
            <div className="card-header">
              <h3>Claim {detail.claim_ref.slice(0, 8)}</h3>
              <button type="button" className="btn-secondary" onClick={() => setDetail(null)}>Close</button>
            </div>
            <dl className="detail-list">
              <dt>Status</dt><dd><span className={statusBadgeClass(detail.status)}>{detail.status}</span>{detail.reason_code ? ` · ${detail.reason_code}` : ""}</dd>
              <dt>Task</dt><dd>{taskLabel(detail.task_id)} <span className="mono">{detail.task_id}</span></dd>
              <dt>Type</dt><dd>{detail.claim_type ?? "—"}</dd>
              <dt>Reason</dt><dd>{detail.reason ?? "—"}</dd>
              <dt>Filed</dt><dd>{new Date(detail.filed_at).toLocaleString()}</dd>
              <dt>Approved credits</dt><dd>{detail.credit_quantity ?? "Not decided yet"}</dd>
              <dt>Settled</dt><dd>{detail.settled_credits ? `${detail.settled_credits} ${detail.currency ?? "credits"}` : "Not settled"}</dd>
              <dt>Package fingerprint</dt><dd className="mono">{detail.payload_hash.slice(0, 24)}…</dd>
            </dl>
            <h4>Status history</h4>
            <ol className="claim-history">
              {detail.history.map((h, i) => (
                <li key={i}><span className={statusBadgeClass(h.status)}>{h.status}</span> {new Date(h.received_at).toLocaleString()}
                  {h.outcome !== "APPLIED" ? <span className="muted-text"> ({h.outcome.toLowerCase().replace("_", " ")})</span> : null}</li>
              ))}
            </ol>
            <h4>What was sent</h4>
            <PayloadView payload={detail.sent_payload} />
          </div>
        )}
      </div>
    </>
  );
}
