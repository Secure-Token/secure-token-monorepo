import { FormEvent, useCallback, useEffect, useState } from "react";
import { ApiError, providerApi } from "../api";
import { InsuranceShieldIcon, RefreshIcon } from "../components/Icons";
import { statusBadgeClass } from "../components/poolStatus";
import { useLiveTick } from "../live";

type Me = { provider_org_id: string; provider_user_id: string; kind: string; roles: string[] };
type ClaimSummary = {
  claim_id: string; status: string; state_version: number; reason_code: string | null; deadline_at: string;
  submitted_at: string; export_id: string; credit_quantity: number | null; decision_notified_at: string | null;
  claimant_id?: string; category?: string; requires_two_person?: boolean; reserve_debit?: string | null;
  currency?: string | null; assigned_reviewers?: string[];
  settled_credits?: number; paid_debit?: string; settlement_currency?: string | null;
  claim_context?: { claim_type: string | null; reason: string | null; note_to_reviewer: string | null; evidence_categories: string[] | null };
  appeal: { appeal_id: string; status: string; state_version: number; deadline_at: string; assigned_reviewers: string[] } | null;
};
type ClaimDetail = ClaimSummary & {
  gates?: Record<string, string>;
  manual_triggers?: string[];
  score?: Record<string, string | null>;
  transitions?: { from: string | null; to: string; state_version: number; reason: string | null; actor_type: string; at: string }[];
  decisions?: { decision_id: string; kind: string; outcome: string; decided_by: string; decider_type: string; rationale: string; excluded_call_refs: string[] }[];
  calculation_lines?: { call_ref: string; category: string; tokens: number; eligible: boolean; exclusion_reason: string | null; cost: string }[];
  ledger?: { entry_type: string; account: string; reserve_delta: string; credit_delta: number; currency: string; created_at: string }[];
  notes?: { kind: "note" | "flag" | "escalation"; text: string; by: string; at: string }[];
};
type PolicyView = { policy_version_id: string; version_no: number; state: string; state_version: number; policy_hash: string | null; author_id: string; approver_id: string | null };
type LedgerEntry = { entry_id: string; account: string; entry_type: string; claim_id: string | null; reserve_delta: string; credit_delta: number; currency: string; created_at: string };
type AuditEntry = { event_id: string; action: string; entity_type: string; entity_id: string | null; result_code: string; actor_type: string; occurred_at: string };
type Tab = "claims" | "file" | "policies" | "ledger" | "audit" | "reserves" | "people" | "integrations";
type Reserve = { reserve_id: string; client_ref: string; currency: string; monthly_limit: string; balance: string;
                 cycle_start: string; cycle_end: string; funded: string; paid_out: string };
type ProviderPerson = { provider_user_id: string; email: string; display_name: string; user_kind: string; status: string;
                        roles: string[] };
type ProviderIntegrationRow = { integration_id: string; client_ref: string; status: string; processing_region: string;
                                callback_url?: string | null; created_at?: string };
/** Two human roles. The owner runs the pool; the claimant files claims. (Service identities are machines.) */
const GRANTABLE = ["PROVIDER_ORG_OWNER", "CLAIMANT"];
const OWNER_DUTIES = ["PROVIDER_ORG_OWNER", "POOL_ADMIN", "POLICY_AUTHOR", "POLICY_APPROVER", "CLAIM_REVIEWER",
                      "SENIOR_REVIEWER", "POOL_AUDITOR"];
type ProviderWorkspaceDef = { name: string; tagline: string; nav: { tab: Tab; label: string }[] };

/** One workspace per provider role; a person holding both switches between them. */
const PROVIDER_WORKSPACES: Record<string, ProviderWorkspaceDef> = {
  PROVIDER_ORG_OWNER: { name: "Pool owner", tagline: "Run the pool: claims and appeals, policies, reserves, integrations and people.",
                        nav: [{ tab: "claims", label: "Claims & appeals" }, { tab: "reserves", label: "Pool dashboard" },
                              { tab: "policies", label: "Policies" }, { tab: "ledger", label: "Ledger" },
                              { tab: "integrations", label: "Integrations" }, { tab: "people", label: "People & roles" },
                              { tab: "audit", label: "Audit log" }] },
  CLAIMANT: { name: "Claimant", tagline: "File claims from Secure Token exports, follow them and appeal decisions.",
              nav: [{ tab: "claims", label: "My claims" }, { tab: "file", label: "File a claim" },
                    { tab: "reserves", label: "Pool dashboard" }, { tab: "ledger", label: "My ledger" }] },
};

type RoleGuide = { duties: string[]; actions: string[]; limits: string[] };

/** What each provider role is responsible for, what it can do here, and what it may never do. Mirrors the
 *  server rules in pool/service.py (the server enforces every one). */
const ROLE_GUIDE: Record<string, RoleGuide> = {
  PROVIDER_ORG_OWNER: {
    duties: ["Run the pool: write, approve and activate policies; decide claims and appeals; keep reserves funded.",
             "Connect Secure Token projects (integrations) and manage the people in the organisation."],
    actions: ["Create, submit, approve and activate policy versions", "Take the next claim and decide it (approve / partial / reject)",
              "Ask a claimant for more information", "Decide appeals", "Add funds to a client's pool",
              "Create and confirm integrations", "Add people as owner or claimant", "Read the ledger and the audit log"],
    limits: ["You never decide a claim you filed yourself.", "Active policies are immutable: write a new version.",
             "Settlement is posted by the ledger service, never by hand.", "Every decision is recorded in the audit log."],
  },
  CLAIMANT: {
    duties: ["File a claim from the one-time claim token a Secure Token project owner or admin gives you.",
             "Answer the owner's information requests before the deadline.", "Appeal a decision you disagree with."],
    actions: ["File a claim", "Respond to an information request", "Open an appeal (within the appeal window)",
              "Withdraw your own claim", "See the pool dashboard", "See the ledger entries of your own claims"],
    limits: ["You see only your own claims and ledger rows.", "A claim token works once and expires after 48 hours.",
             "You cannot decide, settle or change any claim or policy."],
  },
};

function RoleGuidePanel({ role }: { role: string }) {
  const guide = ROLE_GUIDE[role];
  if (!guide) return null;
  return (
    <details className="drawer-section role-guide" open>
      <summary><strong>Your responsibilities as {role.replace(/_/g, " ").toLowerCase()}</strong></summary>
      <div className="role-guide-grid">
        <div><h4>You are responsible for</h4><ul>{guide.duties.map((d) => <li key={d}>{d}</li>)}</ul></div>
        <div><h4>You can</h4><ul>{guide.actions.map((d) => <li key={d}>{d}</li>)}</ul></div>
        <div><h4>You cannot</h4><ul>{guide.limits.map((d) => <li key={d}>{d}</li>)}</ul></div>
      </div>
    </details>
  );
}

/** External provider portal (child 16 §D). Every rule is enforced server-side; the UI only reflects it. */
export function ProviderPortal() {
  const [me, setMe] = useState<Me | null>(null);
  const [checked, setChecked] = useState(false);
  const [banner, setBanner] = useState<{ text: string; isError: boolean } | null>(null);
  const notify = useCallback((text: string, isError = false) => setBanner({ text, isError }), []);
  const fail = useCallback((err: unknown, fallback: string) => {
    notify(err instanceof ApiError && err.code ? `${err.code}: ${err.message}` : err instanceof Error ? err.message : fallback, true);
  }, [notify]);

  useEffect(() => {
    providerApi<Me>("/me").then(setMe).catch(() => setMe(null)).finally(() => setChecked(true));
  }, []);

  if (!checked) return null;
  if (!me) return <ProviderSignIn onSignedIn={setMe} />;
  return <ProviderWorkspace me={me} banner={banner} setBanner={setBanner} notify={notify} fail={fail}
                            onSignOut={async () => { await providerApi("/auth/logout", { method: "POST" }).catch(() => null); setMe(null); }} />;
}

function ProviderSignIn({ onSignedIn }: { onSignedIn: (me: Me) => void }) {
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    try {
      await providerApi("/auth/login", { method: "POST", body: JSON.stringify({ email: form.get("email"), password: form.get("password") }) });
      onSignedIn(await providerApi<Me>("/me"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "Sign-in failed");
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="gemini-shell">
      <div className="gemini-main">
        <main className="copilot-scroll">
          <div className="copilot-container">
            <section className="welcome-hero" aria-label="Provider sign in">
              <h1 className="welcome-title">Provider Portal</h1>
              <p className="welcome-subtitle">Simulated insurance provider · synthetic data only</p>
              <div className="assistant-row">
                <div className="assistant-avatar"><InsuranceShieldIcon /></div>
                <div className="assistant-card">
                  {error && <div className="status-banner error" role="alert"><span>{error}</span></div>}
                  <form className="inline-form" onSubmit={submit}>
                    <input className="field" name="email" type="email" placeholder="Provider email" autoComplete="username" required />
                    <input className="field" name="password" type="password" placeholder="Password" autoComplete="current-password" required />
                    <button type="submit" className="btn-primary" disabled={busy}>{busy ? "Signing in..." : "Sign in"}</button>
                  </form>
                  <p className="muted-text">Provider accounts are separate from Secure Token accounts. Demo tenants are created with
                    {" "}<code className="md-inline-code">python -m src.st_app.bootstrap seed-pool-demo</code>.</p>
                </div>
              </div>
            </section>
          </div>
        </main>
      </div>
    </div>
  );
}

type WorkspaceProps = {
  me: Me;
  banner: { text: string; isError: boolean } | null;
  setBanner: (b: { text: string; isError: boolean } | null) => void;
  notify: (text: string, isError?: boolean) => void;
  fail: (err: unknown, fallback: string) => void;
  onSignOut: () => Promise<void>;
};

function ProviderWorkspace({ me, banner, setBanner, notify, fail, onSignOut }: WorkspaceProps) {
  const workspaceRoles = me.roles.filter((r) => r in PROVIDER_WORKSPACES);
  const [activeRole, setActiveRole] = useState<string>(workspaceRoles[0] ?? "");
  const workspace = PROVIDER_WORKSPACES[activeRole];
  const [requestedTab, setRequestedTab] = useState<Tab | null>(null);
  const tab: Tab | undefined = workspace?.nav.some((n) => n.tab === requestedTab) ? requestedTab! : workspace?.nav[0]?.tab;
  const [reloadKey, setReloadKey] = useState(0);
  // Actions follow the workspace you are working in, not every role you hold. The server still enforces each rule.
  // The owner workspace carries every pool duty (the server grants the owner all of them).
  const held = activeRole === "PROVIDER_ORG_OWNER" ? OWNER_DUTIES : [activeRole];
  const has = (...roles: string[]) => roles.some((r) => held.includes(r));

  return (
    <div className="gemini-shell">
      <aside className="gemini-sidebar" aria-label="Provider navigation">
        <div className="console-identity">
          <div className="console-kind">Provider portal</div>
          <div className="console-name">{workspace?.name ?? "No workspace"}</div>
        </div>
        <nav aria-label="Pages">
          <div className="nav-group">
            {workspace?.nav.map((n) => (
              <button key={n.tab} type="button" className={`nav-item${tab === n.tab ? " active" : ""}`}
                      aria-current={tab === n.tab ? "page" : undefined} onClick={() => setRequestedTab(n.tab)}>
                {n.label}
              </button>
            ))}
          </div>
        </nav>
      </aside>
      <div className="gemini-main">
        <header className="gemini-topbar">
          <div className="topbar-brand">
            <InsuranceShieldIcon />
            <span className="brand-title">Provider Portal</span>
            <span className="brand-pill">org {me.provider_org_id.slice(0, 8)}…</span>
            <span className="badge warn">SIMULATION</span>
          </div>
          <div className="topbar-actions">
            {workspaceRoles.length > 1 ? (
              <label className="role-switch">
                <span className="muted-text">Working as</span>
                <select className="field" aria-label="Working as role" value={activeRole}
                        onChange={(e) => { setActiveRole(e.target.value); setRequestedTab(null); }}>
                  {workspaceRoles.map((r) => <option key={r} value={r}>{r.replace(/_/g, " ")}</option>)}
                </select>
              </label>
            ) : <span className="badge accent">{activeRole || "NO ROLE"}</span>}
            <button type="button" className="icon-btn" title="Refresh" aria-label="Refresh" onClick={() => setReloadKey((k) => k + 1)}>
              <RefreshIcon />
            </button>
            <button type="button" className="btn-secondary" onClick={() => void onSignOut()}>Sign out</button>
          </div>
        </header>
        {banner && (
          <div className={`status-banner ${banner.isError ? "error" : "info"}`} role="alert">
            <span>{banner.text}</span>
            <button type="button" className="collapse-toggle" onClick={() => setBanner(null)}>Dismiss</button>
          </div>
        )}
        <main className="copilot-scroll">
          <div className="copilot-container">
            {!workspace ? (
              <div className="drawer-section"><p className="muted-text">Your account has no provider role yet. Ask an organization owner for one.</p></div>
            ) : (
              <>
                <header className="page-header">
                  <div>
                    <div className="eyebrow">{workspace.name}</div>
                    <h1>{workspace.nav.find((n) => n.tab === tab)?.label}</h1>
                    <p>{workspace.tagline}</p>
                  </div>
                </header>
                <RoleGuidePanel role={activeRole} />
                {(tab === "claims" || tab === "file") && (
                  <ClaimsView key={`c${reloadKey}${activeRole}${tab}`} me={me} has={has} notify={notify} fail={fail}
                              mode={tab === "file" ? "file" : "list"} />
                )}
                {tab === "policies" && <PoliciesView key={`p${reloadKey}${activeRole}`} has={has} notify={notify} fail={fail} />}
                {tab === "ledger" && <LedgerView key={`l${reloadKey}`} fail={fail} />}
                {tab === "reserves" && <ReservesView key={`r${reloadKey}`} has={has} notify={notify} fail={fail} />}
                {tab === "people" && <PeopleView key={`u${reloadKey}`} has={has} notify={notify} fail={fail} />}
                {tab === "integrations" && <IntegrationsView key={`i${reloadKey}`} has={has} notify={notify} fail={fail} />}
                {tab === "audit" && <AuditView key={`a${reloadKey}`} fail={fail} />}
              </>
            )}
          </div>
        </main>
      </div>
    </div>
  );
}

type ViewProps = { notify: (t: string, e?: boolean) => void; fail: (err: unknown, fallback: string) => void; has: (...r: string[]) => boolean };

function ClaimsView({ me, has, notify, fail, mode }: ViewProps & { me: Me; mode: "list" | "file" }) {
  const [claims, setClaims] = useState<ClaimSummary[]>([]);
  const [detail, setDetail] = useState<ClaimDetail | null>(null);
  const tick = useLiveTick();
  const [queue, setQueue] = useState<{ waiting: number; escalated: number } | null>(null);
  const reviewsClaims = has("CLAIM_REVIEWER", "SENIOR_REVIEWER");
  const seesQueue = reviewsClaims || has("POOL_ADMIN", "PROVIDER_ORG_OWNER");

  const load = useCallback(async () => {
    try {
      if (seesQueue) {
        setQueue(await providerApi<{ waiting: number; escalated: number }>("/review-queue").catch(() => null));
      }
      setClaims(await providerApi<ClaimSummary[]>("/claims"));
    } catch (err) {
      fail(err, "Unable to load claims");
    }
  }, [fail, seesQueue]);
  const open = useCallback(async (claimId: string) => {
    try {
      setDetail(await providerApi<ClaimDetail>(`/claims/${claimId}`));
    } catch (err) {
      fail(err, "Unable to load claim");
    }
  }, [fail]);
  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    void tick;  // statuses, approved and settled amounts change as reviewers and the ledger act
    return () => window.clearTimeout(timer);
  }, [load, tick]);
  const openId = detail?.claim_id;
  useEffect(() => {
    if (!openId || tick === 0) return;
    const timer = window.setTimeout(() => void open(openId), 0);
    return () => window.clearTimeout(timer);
  }, [open, openId, tick]);

  const act = async (path: string, body: object, success: string) => {
    try {
      await providerApi(path, { method: "POST", body: JSON.stringify(body) });
      notify(success);
      await load();
      if (detail) await open(detail.claim_id);
    } catch (err) {
      fail(err, "Action failed");
    }
  };

  const takeNext = async () => {
    try {
      const taken = await providerApi<ClaimSummary>("/claims/take-next", { method: "POST" });
      notify("Claim assigned to you");
      await load();
      await open(taken.claim_id);
    } catch (err) {
      fail(err, "No claim taken");
    }
  };

  const fileClaim = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const created = await providerApi<ClaimSummary>("/claims", {
        method: "POST", body: JSON.stringify({ export_id: form.get("export_id"), claim_token: form.get("claim_token") }),
      });
      notify(`Claim filed: ${created.status}`);
      await load();
      await open(created.claim_id);
    } catch (err) {
      fail(err, "Claim submission failed");
    }
  };

  const list = (s: string | null | undefined) => (s || "").split(",").map((x) => x.trim()).filter(Boolean);
  const assignedToMe = detail?.assigned_reviewers?.includes(me.provider_user_id);
  const appealAssigned = detail?.appeal?.assigned_reviewers.includes(me.provider_user_id);
  const isClaimant = has("CLAIMANT") && detail && !detail.claimant_id;

  return (
    <>
      {mode === "file" && has("CLAIMANT") && (
        <div className="drawer-section">
          <h3>File a claim</h3>
          <p className="muted-text">Use the export id and one-time claim token issued by Secure Token after consent.</p>
          <form className="inline-form" onSubmit={fileClaim}>
            <div className="field-row">
              <input className="field" name="export_id" placeholder="Export id" required />
              <input className="field" name="claim_token" type="password" placeholder="Claim token" autoComplete="off" required />
            </div>
            <button type="submit" className="btn-primary">Submit claim</button>
          </form>
        </div>
      )}

      {mode === "list" && (
      <div className="drawer-section">
        <div className="card-header">
          <h3>Claims</h3>
          <span className="badge">{claims.length}</span>
        </div>
        {queue && (
          <div className="btn-row queue-row">
            <span className="muted-text">Review queue: <strong>{queue.waiting}</strong> waiting for a reviewer
              {queue.escalated ? <>, <strong>{queue.escalated}</strong> escalated to seniors</> : null}</span>
            {reviewsClaims && (
              <button type="button" className="btn-primary" onClick={() => void takeNext()}
                      disabled={queue.waiting + (has("SENIOR_REVIEWER") ? queue.escalated : 0) === 0}>
                Take next claim
              </button>
            )}
          </div>
        )}
        {claims.length === 0 ? <p className="muted-text">No claims visible to you.</p> : (
          <div className="data-table-wrap">
            <table className="data-table" aria-label="Claims">
              <thead><tr><th>Claim</th><th>Type</th><th>Status</th><th>Submitted</th><th>Approved</th><th>Settled</th><th>Review</th></tr></thead>
              <tbody>
                {claims.map((claim) => (
                  <tr key={claim.claim_id} className="clickable" onClick={() => void open(claim.claim_id)}>
                    <td className="cell-primary mono">{claim.claim_id.slice(0, 8)}</td>
                    <td>{(claim.claim_context?.claim_type ?? claim.category ?? "—").replace(/_/g, " ").toLowerCase()}</td>
                    <td><span className={statusBadgeClass(claim.status)}>{claim.status}</span></td>
                    <td>{new Date(claim.submitted_at).toLocaleString()}</td>
                    <td>{claim.credit_quantity ?? "—"}</td>
                    <td>{claim.settled_credits ? `${claim.settled_credits.toLocaleString()} credits` : "—"}</td>
                    <td>{claim.requires_two_person ? "Two-person" : "Single"}{claim.reason_code ? ` · ${claim.reason_code}` : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      )}

      {detail && (
        <div className="drawer-section">
          <div className="card-header">
            <h3>Claim {detail.claim_id.slice(0, 8)}…</h3>
            <span className={statusBadgeClass(detail.status)}>{detail.status} · v{detail.state_version}</span>
          </div>
          <dl className="detail-list">
            <dt>Claim type</dt><dd>{detail.claim_context?.claim_type ?? "—"}</dd>
            <dt>Claimant&apos;s reason</dt><dd>{detail.claim_context?.reason || "—"}</dd>
            {detail.claim_context?.note_to_reviewer && <><dt>Note to reviewer</dt><dd>{detail.claim_context.note_to_reviewer}</dd></>}
            <dt>Evidence sent</dt><dd>{(detail.claim_context?.evidence_categories ?? []).join(", ") || "—"}</dd>
            <dt>Approved credits</dt><dd>{detail.credit_quantity ?? "Not decided"}</dd>
            <dt>Settled</dt><dd>{detail.settled_credits ? `${detail.settled_credits.toLocaleString()} credits · reserve paid ${detail.paid_debit} ${detail.settlement_currency ?? ""}` : "Not settled"}</dd>
          </dl>
          {detail.ledger && detail.ledger.length > 0 && (
            <table className="data-table compact" aria-label="Ledger entries">
              <thead><tr><th>Entry</th><th>Account</th><th>Reserve</th><th>Credits</th><th>When</th></tr></thead>
              <tbody>{detail.ledger.map((e, i) => (
                <tr key={i}><td>{e.entry_type}</td><td>{e.account}</td><td>{e.reserve_delta} {e.currency}</td>
                  <td>{e.credit_delta}</td><td>{new Date(e.created_at).toLocaleString()}</td></tr>))}</tbody>
            </table>
          )}
          <p className="muted-text">
            Status reason {detail.reason_code ?? "—"} · deadline {new Date(detail.deadline_at).toLocaleString()}
            {detail.reserve_debit ? ` · reserve debit ${detail.reserve_debit} ${detail.currency ?? ""} (simulated)` : ""}
          </p>
          {detail.score && (
            <div className="btn-row">
              {Object.entries(detail.score).map(([k, v]) => <span key={k} className="badge">{k} {v ?? "—"}</span>)}
            </div>
          )}
          {detail.gates && (
            <div className="btn-row">
              {Object.entries(detail.gates).map(([gate, state]) => (
                <span key={gate} className={state === "PASS" ? "badge ok" : state === "FAIL" ? "badge err" : "badge warn"}>{gate}</span>
              ))}
            </div>
          )}
          {detail.manual_triggers && detail.manual_triggers.length > 0 && (
            <p className="muted-text">Review triggers: {detail.manual_triggers.join(" · ")}</p>
          )}
          {detail.calculation_lines && (
            <pre className="code-block">
              {detail.calculation_lines.map((l) => `${l.call_ref} ${l.category} ${l.tokens} ${l.eligible ? "eligible" : l.exclusion_reason} ${l.cost}`).join("\n")}
            </pre>
          )}
          {detail.transitions && (
            <div className="sub-list">
              {detail.transitions.map((t) => (
                <div key={t.state_version} className="sub-item">
                  <span className="muted-text">v{t.state_version} {t.from ?? "∅"} → {t.to} · {t.reason ?? ""} · {t.actor_type} · {new Date(t.at).toLocaleString()}</span>
                </div>
              ))}
            </div>
          )}
          {detail.decisions && detail.decisions.length > 0 && (
            <div className="sub-list">
              {detail.decisions.map((d) => (
                <div key={d.decision_id} className="sub-item">
                  <span className="muted-text">{d.kind} {d.outcome} · {d.decider_type} · {d.rationale}</span>
                </div>
              ))}
            </div>
          )}

          {detail.notes !== undefined && (
            <div className="sub-list" aria-label="Internal notes">
              <h3>Internal notes</h3>
              {detail.notes.length === 0 && <p className="muted-text">No notes yet. The claimant never sees these.</p>}
              {detail.notes.map((n, i) => (
                <div key={i} className={`sub-item note-${n.kind}`}>
                  <span className={n.kind === "flag" ? "badge err" : n.kind === "escalation" ? "badge warn" : "badge"}>{n.kind}</span>{" "}
                  {n.text} <span className="muted-text">· {n.by} · {new Date(n.at).toLocaleString()}</span>
                </div>
              ))}
              <form className="inline-form" onSubmit={(event) => {
                event.preventDefault();
                const formElement = event.currentTarget;
                const form = new FormData(formElement);
                void act(`/claims/${detail.claim_id}/notes`, { text: form.get("note"), flag: form.get("flag") === "on" },
                         form.get("flag") === "on" ? "Claim flagged for the pool admins" : "Note added")
                  .then(() => formElement.reset());
              }}>
                <div className="field-row">
                  <input className="field" name="note" placeholder="Add an internal note" aria-label="Internal note" required />
                  {has("POOL_AUDITOR", "POOL_ADMIN", "PROVIDER_ORG_OWNER") && (
                    <label className="checkbox-label"><input type="checkbox" name="flag" /> Flag for attention</label>
                  )}
                  <button type="submit" className="btn-secondary">Add note</button>
                </div>
              </form>
            </div>
          )}

          {has("CLAIM_REVIEWER", "SENIOR_REVIEWER") && assignedToMe && ["MANUAL_REVIEW", "ESCALATED"].includes(detail.status) && (
            <form className="inline-form" onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              void act(`/claims/${detail.claim_id}/decision`, {
                outcome: form.get("outcome"), rationale: form.get("rationale"), evidence_refs: list(String(form.get("refs"))),
                excluded_call_refs: list(String(form.get("excluded"))), expected_state_version: detail.state_version,
              }, "Decision recorded");
            }}>
              <h3>Review decision</h3>
              <select className="field" name="outcome" aria-label="Decision outcome" defaultValue="APPROVE">
                {["APPROVE", "PARTIAL_APPROVE", "REJECT", "WITHHOLD"].map((o) => <option key={o} value={o}>{o}</option>)}
              </select>
              <textarea className="field" name="rationale" placeholder="Rationale (required)" required />
              <div className="field-row">
                <input className="field" name="refs" placeholder="Evidence refs (comma separated)" required />
                <input className="field" name="excluded" placeholder="Excluded call refs (partial approval)" />
              </div>
              <div className="btn-row">
                <button type="submit" className="btn-primary">Record decision</button>
                <button type="button" className="btn-secondary" onClick={(event) => {
                  const text = String(new FormData(event.currentTarget.form ?? undefined).get("rationale") || "").trim();
                  void act(`/claims/${detail.claim_id}/request-information`, {
                    reason: text || "Additional evidence required", categories: ["FAILURE_ATTRIBUTION"],
                    expected_state_version: detail.state_version }, "Information requested from the claimant");
                }}>Ask the claimant for more information</button>
                {detail.status === "MANUAL_REVIEW" && !has("SENIOR_REVIEWER") && (
                  <button type="button" className="btn-secondary" onClick={(event) => {
                    const text = String(new FormData(event.currentTarget.form ?? undefined).get("rationale") || "").trim();
                    void act(`/claims/${detail.claim_id}/escalate`, {
                      reason: text || "Needs a senior reviewer's opinion", expected_state_version: detail.state_version,
                    }, "Escalated to a senior reviewer");
                  }}>Escalate to a senior</button>
                )}
              </div>
            </form>
          )}

          {has("POOL_ADMIN", "PROVIDER_ORG_OWNER") && ["MANUAL_REVIEW", "REVIEW_QUEUE_UNASSIGNED", "ESCALATED", "APPEAL_REVIEW"].includes(detail.status) && (
            <form className="inline-form" onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              void act(`/claims/${detail.claim_id}/assign`, { reviewer_id: form.get("reviewer"), appeal_id: detail.appeal?.appeal_id ?? null }, "Reviewer assigned");
            }}>
              <div className="field-row">
                <input className="field" name="reviewer" placeholder="Reviewer user id" required />
                <button type="submit" className="btn-secondary">Assign reviewer</button>
              </div>
            </form>
          )}

          {isClaimant && detail.status === "MORE_INFO_REQUESTED" && (
            <form className="inline-form" onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              void act(`/claims/${detail.claim_id}/respond-information`, { statement: form.get("statement"), expected_state_version: detail.state_version }, "Response sent");
            }}>
              <textarea className="field" name="statement" placeholder="Your response to the reviewer" required />
              <button type="submit" className="btn-primary">Send response</button>
            </form>
          )}

          {isClaimant && ["SETTLED", "REJECTED", "WITHHELD"].includes(detail.status) && !detail.appeal && (
            <form className="inline-form" onSubmit={(event) => {
              event.preventDefault();
              const form = new FormData(event.currentTarget);
              void act(`/claims/${detail.claim_id}/appeals`, { grounds: form.get("grounds") }, "Appeal submitted");
            }}>
              <h3>Appeal (72 hours from decision)</h3>
              <textarea className="field" name="grounds" placeholder="Grounds for appeal" required />
              <button type="submit" className="btn-primary">Submit appeal</button>
            </form>
          )}

          {isClaimant && ["SUBMITTED", "MANUAL_REVIEW", "REVIEW_QUEUE_UNASSIGNED", "MORE_INFO_REQUESTED"].includes(detail.status) && (
            <button type="button" className="btn-danger" onClick={() => void act(`/claims/${detail.claim_id}/withdraw`, { expected_state_version: detail.state_version }, "Claim withdrawn")}>
              Withdraw claim
            </button>
          )}

          {detail.appeal && (
            <div className="sub-item">
              <div className="card-header">
                <span>Appeal {detail.appeal.appeal_id.slice(0, 8)}…</span>
                <span className={statusBadgeClass(detail.appeal.status)}>{detail.appeal.status}</span>
              </div>
              {has("CLAIM_REVIEWER", "SENIOR_REVIEWER") && appealAssigned && ["APPEAL_REVIEW", "ESCALATED"].includes(detail.appeal.status) && (
                <form className="inline-form" onSubmit={(event) => {
                  event.preventDefault();
                  const form = new FormData(event.currentTarget);
                  void act(`/appeals/${detail.appeal!.appeal_id}/votes`, {
                    outcome: form.get("outcome"), rationale: form.get("rationale"), excluded_call_refs: list(String(form.get("excluded"))),
                    expected_state_version: detail.appeal!.state_version,
                  }, "Appeal vote recorded");
                }}>
                  <select className="field" name="outcome" aria-label="Appeal outcome" defaultValue="UPHELD">
                    {["UPHELD", "CHANGED", "PARTIALLY_CHANGED", "RETURNED_FOR_INFORMATION", "DISMISSED_DUPLICATE"].map((o) => <option key={o} value={o}>{o}</option>)}
                  </select>
                  <textarea className="field" name="rationale" placeholder="Independent rationale (required)" required />
                  <input className="field" name="excluded" placeholder="Excluded call refs (partial change)" />
                  <button type="submit" className="btn-primary">Record appeal vote</button>
                </form>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}

function PoliciesView({ has, notify, fail }: ViewProps) {
  const [policies, setPolicies] = useState<PolicyView[]>([]);
  const load = useCallback(async () => {
    try {
      setPolicies(await providerApi<PolicyView[]>("/policies"));
    } catch (err) {
      fail(err, "Unable to load policies");
    }
  }, [fail]);
  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timer);
  }, [load]);
  const transition = async (policy: PolicyView, action: string) => {
    try {
      await providerApi(`/policies/${policy.policy_version_id}/${action}`, { method: "POST", body: JSON.stringify({ expected_state_version: policy.state_version }) });
      notify(`Policy ${action}d`);
      await load();
    } catch (err) {
      fail(err, `Policy ${action} failed`);
    }
  };
  const draft = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const config = JSON.parse(String(form.get("config"))) as object;
      await providerApi("/policies", { method: "POST", body: JSON.stringify({ name: form.get("name"), config }) });
      notify("Draft policy created");
      await load();
    } catch (err) {
      fail(err, "Draft creation failed (configuration must be valid JSON)");
    }
  };
  return (
    <>
      <div className="drawer-section">
        <h3>Policy versions</h3>
        <p className="muted-text">Author and approver must be different people. Content is hashed at submission and cannot change after.</p>
        <div className="sub-list">
          {policies.map((p) => (
            <div key={p.policy_version_id} className="sub-item">
              <div className="card-header">
                <span>v{p.version_no} · {p.policy_hash ? `${p.policy_hash.slice(0, 12)}…` : "unsubmitted"}</span>
                <span className={statusBadgeClass(p.state)}>{p.state}</span>
              </div>
              <div className="btn-row">
                {p.state === "DRAFT" && has("POLICY_AUTHOR") && <button type="button" className="btn-secondary" onClick={() => void transition(p, "submit")}>Submit</button>}
                {p.state === "SUBMITTED" && has("POLICY_APPROVER") && <button type="button" className="btn-secondary" onClick={() => void transition(p, "approve")}>Approve</button>}
                {p.state === "SUBMITTED" && has("POLICY_APPROVER") && <button type="button" className="btn-secondary" onClick={() => void transition(p, "return")}>Return to author</button>}
                {p.state === "APPROVED" && has("POOL_ADMIN", "PROVIDER_ORG_OWNER") && <button type="button" className="btn-primary" onClick={() => void transition(p, "activate")}>Activate</button>}
                {p.state === "ACTIVE" && has("POOL_ADMIN", "PROVIDER_ORG_OWNER") && <button type="button" className="btn-danger" onClick={() => void transition(p, "disable")}>Disable</button>}
              </div>
            </div>
          ))}
        </div>
      </div>
      {has("POLICY_AUTHOR") && (
        <div className="drawer-section">
          <h3>New draft</h3>
          <form className="inline-form" onSubmit={draft}>
            <input className="field" name="name" placeholder="Policy name" required />
            <textarea className="field" name="config" placeholder="Policy configuration JSON (thresholds fixed by policy v1.0)" required />
            <button type="submit" className="btn-primary">Create draft</button>
          </form>
        </div>
      )}
    </>
  );
}

function LedgerView({ fail }: { fail: ViewProps["fail"] }) {
  const [entries, setEntries] = useState<LedgerEntry[]>([]);
  const [balanced, setBalanced] = useState<boolean | null>(null);
  const tick = useLiveTick(15000);
  useEffect(() => {
    Promise.all([providerApi<LedgerEntry[]>("/ledger"), providerApi<{ balanced: boolean }>("/reconciliation")])
      .then(([rows, recon]) => { setEntries(rows); setBalanced(recon.balanced); })
      .catch((err) => { if (tick === 0) fail(err, "Unable to load ledger"); });
  }, [fail, tick]);
  return (
    <div className="drawer-section">
      <div className="card-header">
        <h3>Simulated ledger (append-only)</h3>
        {balanced !== null && <span className={balanced ? "badge ok" : "badge err"}>{balanced ? "Reconciled" : "Drift detected"}</span>}
      </div>
      <pre className="code-block">
        {entries.map((e) => `${new Date(e.created_at).toISOString()} ${e.account.padEnd(15)} ${e.entry_type.padEnd(22)} ${e.reserve_delta.padStart(14)} ${String(e.credit_delta).padStart(9)} ${e.currency} ${e.claim_id?.slice(0, 8) ?? ""}`).join("\n") || "No entries"}
      </pre>
    </div>
  );
}

/** The pool balance per client: funded, paid out, what is left this cycle. Admins and the owner add funds. */
function ReservesView({ has, notify, fail }: ViewProps) {
  const [rows, setRows] = useState<Reserve[]>([]);
  const tick = useLiveTick(15000);
  const load = useCallback(() => providerApi<Reserve[]>("/reserves").then(setRows)
    .catch((err) => { if (tick === 0) fail(err, "Unable to load the pool balance"); }), [fail, tick]);
  useEffect(() => { void load(); }, [load]);
  const canFund = has("POOL_ADMIN", "PROVIDER_ORG_OWNER");
  const total = (key: "balance" | "funded" | "paid_out") => rows.reduce((sum, r) => sum + Number(r[key]), 0);
  const currency = rows[0]?.currency ?? "";
  const fund = async (reserveId: string, event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const amount = String(new FormData(event.currentTarget).get("amount") ?? "");
    try {
      await providerApi(`/reserves/${reserveId}/fund`, { method: "POST", body: JSON.stringify({ amount }) });
      notify(`Added ${amount} ${currency} to the pool`);
      await load();
    } catch (err) { fail(err, "Funding failed"); }
  };
  return (
    <>
      <div className="stat-grid">
        <div className="stat-card"><div className="stat-label">Pool balance</div><div className="stat-value">{total("balance").toFixed(2)} {currency}</div></div>
        <div className="stat-card"><div className="stat-label">Funded</div><div className="stat-value">{total("funded").toFixed(2)}</div></div>
        <div className="stat-card"><div className="stat-label">Paid out in claims</div><div className="stat-value">{total("paid_out").toFixed(2)}</div></div>
        <div className="stat-card"><div className="stat-label">Clients</div><div className="stat-value">{new Set(rows.map((r) => r.client_ref)).size}</div></div>
      </div>
      <div className="drawer-section">
        <h3>Pools by client</h3>
        {rows.length === 0 ? <p className="muted-text">No pools opened yet.</p> : (
          <table className="data-table">
            <thead><tr><th>Client</th><th>Cycle</th><th>Balance</th><th>Monthly limit</th><th>Paid out</th>{canFund && <th>Add funds</th>}</tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.reserve_id}>
                  <td>{r.client_ref}</td>
                  <td>{new Date(r.cycle_start).toLocaleDateString()} to {new Date(r.cycle_end).toLocaleDateString()}</td>
                  <td><strong>{Number(r.balance).toFixed(2)} {r.currency}</strong></td>
                  <td>{Number(r.monthly_limit).toFixed(2)}</td>
                  <td>{Number(r.paid_out).toFixed(2)}</td>
                  {canFund && (
                    <td>
                      <form className="btn-row" onSubmit={(e) => void fund(r.reserve_id, e)}>
                        <input className="field" name="amount" type="number" min="1" step="0.01" placeholder="Amount"
                               aria-label={`Amount to add for ${r.client_ref}`} required />
                        <button type="submit" className="btn-secondary btn-sm">Add</button>
                      </form>
                    </td>
                  )}
                </tr>
              ))}
            </tbody>
          </table>
        )}
        <p className="muted-text">Simulated money. Every change is an append-only ledger entry; claims are paid from the client's pool.</p>
      </div>
    </>
  );
}

/** Provider people and their roles. The owner and pool admins add people and grant or remove roles. */
function PeopleView({ has, notify, fail }: ViewProps) {
  const [people, setPeople] = useState<ProviderPerson[]>([]);
  const load = useCallback(() => providerApi<ProviderPerson[]>("/users").then(setPeople)
    .catch((err) => fail(err, "Unable to load people")), [fail]);
  useEffect(() => { void load(); }, [load]);
  const canManage = has("POOL_ADMIN", "PROVIDER_ORG_OWNER");
  const grant = async (userId: string, role: string) => {
    try { await providerApi(`/users/${userId}/roles`, { method: "POST", body: JSON.stringify({ role }) });
          notify(`Granted ${role.replace(/_/g, " ").toLowerCase()}`); await load(); }
    catch (err) { fail(err, "Granting the role failed"); }
  };
  const revoke = async (userId: string, role: string) => {
    try { await providerApi(`/users/${userId}/roles/${role}`, { method: "DELETE" });
          notify(`Removed ${role.replace(/_/g, " ").toLowerCase()}`); await load(); }
    catch (err) { fail(err, "Removing the role failed"); }
  };
  const create = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    try {
      await providerApi("/users", { method: "POST", body: JSON.stringify({
        email: form.get("email"), display_name: form.get("display_name"), roles: [form.get("role")],
        password: form.get("password") }) });
      notify("Person added"); element.reset(); await load();
    } catch (err) { fail(err, "Adding the person failed"); }
  };
  return (
    <div className="drawer-section">
      <h3>People ({people.length})</h3>
      <table className="data-table">
        <thead><tr><th>Name</th><th>Email</th><th>Roles</th>{canManage && <th>Grant role</th>}</tr></thead>
        <tbody>
          {people.map((p) => (
            <tr key={p.provider_user_id}>
              <td>{p.display_name}{p.user_kind === "SERVICE" && <span className="badge"> service</span>}</td>
              <td>{p.email}</td>
              <td>{p.roles.map((r) => (
                <span key={r} className="badge">{r.replace(/_/g, " ").toLowerCase()}
                  {canManage && p.user_kind === "HUMAN" && (
                    <button type="button" className="collapse-toggle" aria-label={`Remove ${r} from ${p.display_name}`}
                            onClick={() => void revoke(p.provider_user_id, r)}>×</button>)}
                </span>))}</td>
              {canManage && (
                <td>{p.user_kind === "HUMAN" && (
                  <select className="field" aria-label={`Grant a role to ${p.display_name}`} value=""
                          onChange={(e) => { if (e.target.value) void grant(p.provider_user_id, e.target.value); }}>
                    <option value="">Add role…</option>
                    {GRANTABLE.filter((r) => !p.roles.includes(r)).map((r) => <option key={r} value={r}>{r.replace(/_/g, " ").toLowerCase()}</option>)}
                  </select>)}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
      {canManage && (
        <form className="inline-form" onSubmit={(e) => void create(e)}>
          <h4>Add a person</h4>
          <div className="field-row">
            <input className="field" name="display_name" placeholder="Name" aria-label="Name" required />
            <input className="field" name="email" type="email" placeholder="Email" aria-label="Email" required />
            <input className="field" name="password" type="password" placeholder="Initial password (12+ characters)"
                   aria-label="Initial password" minLength={12} required />
            <select className="field" name="role" aria-label="First role" defaultValue="CLAIMANT">
              {GRANTABLE.map((r) => <option key={r} value={r}>{r.replace(/_/g, " ").toLowerCase()}</option>)}
            </select>
            <button type="submit" className="btn-primary">Add</button>
          </div>
        </form>
      )}
    </div>
  );
}

/** Secure Token projects connected to this provider. Both sides must confirm before claims can be filed. */
type CreatedIntegration = { integration_id: string; provider_org_id: string; client_ref: string; status: string;
                            callback_key_id: string; callback_public_key: string };

function IntegrationsView({ has, notify, fail }: ViewProps) {
  const [rows, setRows] = useState<ProviderIntegrationRow[]>([]);
  const [created, setCreated] = useState<CreatedIntegration | null>(null);
  const load = useCallback(() => providerApi<ProviderIntegrationRow[]>("/integrations").then(setRows)
    .catch((err) => fail(err, "Unable to load integrations")), [fail]);
  useEffect(() => { void load(); }, [load]);
  const canManage = has("PROVIDER_ORG_OWNER");
  const create = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const projects = String(form.get("projects") ?? "").split(/[\s,]+/).filter(Boolean);
    try {
      const result = await providerApi<CreatedIntegration>("/integrations", {
        method: "POST",
        body: JSON.stringify({
          core_issuer: form.get("core_issuer"), client_ref: form.get("client_ref"), allowed_project_refs: projects,
          callback_url: form.get("callback_url") || null, core_key_id: form.get("core_key_id"),
          core_public_key: form.get("core_public_key"),
        }),
      });
      setCreated(result);
      notify("Integration created. Copy the values below into Secure Token.");
      await load();
    } catch (err) { fail(err, "Creating the integration failed"); }
  };
  const revoke = async (id: string) => {
    try { await providerApi(`/integrations/${id}/revoke`, { method: "POST" }); notify("Integration revoked"); await load(); }
    catch (err) { fail(err, "Revoking failed"); }
  };
  return (
    <div className="drawer-section">
      <h3>Connected projects</h3>
      {rows.length === 0 ? <p className="muted-text">No Secure Token project is connected yet.</p> : (
        <table className="data-table">
          <thead><tr><th>Client</th><th>Region</th><th>Status</th><th /></tr></thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.integration_id}>
                <td>{r.client_ref}</td><td>{r.processing_region}</td>
                <td><span className={statusBadgeClass(r.status)}>{r.status.replace(/_/g, " ").toLowerCase()}</span>
                  {r.status === "PENDING" && <div className="field-hint">Waiting for Secure Token: it confirms
                    automatically when the project owner connects with these values.</div>}</td>
                <td>{canManage && r.status !== "REVOKED" && (
                  <button type="button" className="btn-danger btn-sm" onClick={() => void revoke(r.integration_id)}>Revoke</button>)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {canManage && (
        <details>
          <summary className="muted-text">Create integration</summary>
          <form className="inline-form" onSubmit={(e) => void create(e)}>
            <label className="field-label">Core issuer
              <input className="field" name="core_issuer" placeholder="st-core" required />
              <span className="field-hint">Secure Token → Insurance → "Show Core export key" (issuer)</span></label>
            <label className="field-label">Core key id
              <input className="field" name="core_key_id" placeholder="core-..." required />
              <span className="field-hint">Same panel (key_id)</span></label>
            <label className="field-label">Core public key
              <input className="field" name="core_public_key" placeholder="base64 public key" required />
              <span className="field-hint">Same panel (public_key)</span></label>
            <label className="field-label">Client reference
              <input className="field" name="client_ref" placeholder="acme-web" required />
              <span className="field-hint">A short name for this customer; its pool reserve uses it</span></label>
            <label className="field-label">Allowed project ids
              <input className="field" name="projects" placeholder="project id(s), comma separated" required />
              <span className="field-hint">Secure Token → the project's Overview or URL (project_id)</span></label>
            <label className="field-label">Callback URL (optional)
              <input className="field" name="callback_url" placeholder="http://127.0.0.1:8000/core/v1/pool-callbacks/claim-status" />
              <span className="field-hint">Where claim status updates are sent back to Secure Token</span></label>
            <button type="submit" className="btn-primary">Create integration</button>
          </form>
        </details>
      )}
      {created && (
        <div className="sub-item">
          <strong>Copy these into Secure Token → Insurance → Connect a provider by hand</strong>
          <pre className="code-block">{`provider_org_id: ${created.provider_org_id}\nprovider_integration_id: ${created.integration_id}\nclient_ref: ${created.client_ref}\ncallback_key_id: ${created.callback_key_id}\ncallback_public_key: ${created.callback_public_key}`}</pre>
          <p className="field-hint">The service token is the integration service identity's token (People → shown once on creation).</p>
        </div>
      )}
    </div>
  );
}

function AuditView({ fail }: { fail: ViewProps["fail"] }) {
  const [events, setEvents] = useState<AuditEntry[]>([]);
  useEffect(() => {
    providerApi<AuditEntry[]>("/audit/events").then(setEvents).catch((err) => fail(err, "Unable to load audit events"));
  }, [fail]);
  const exportCsv = () => {
    const quote = (v: string) => `"${v.replace(/"/g, '""')}"`;
    const rows = [["when", "actor_type", "action", "entity_type", "entity_id", "result"],
                  ...events.map((e) => [e.occurred_at, e.actor_type, e.action, e.entity_type, e.entity_id ?? "", e.result_code])];
    const blob = new Blob([rows.map((r) => r.map(quote).join(",")).join("\n")], { type: "text/csv" });
    const link = document.createElement("a");
    link.href = URL.createObjectURL(blob);
    link.download = `pool-audit-${new Date().toISOString().slice(0, 10)}.csv`;
    link.click();
    URL.revokeObjectURL(link.href);
  };
  return (
    <div className="drawer-section">
      <div className="card-header">
        <h3>Audit events</h3>
        <button type="button" className="btn-secondary" onClick={exportCsv} disabled={!events.length}>Export CSV</button>
      </div>
      <div className="sub-list">
        {events.map((e) => (
          <div key={e.event_id} className="sub-item">
            <span className="muted-text">{new Date(e.occurred_at).toLocaleString()} · {e.actor_type} · {e.action} · {e.entity_type} {e.entity_id?.slice(0, 8) ?? ""} · {e.result_code}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
