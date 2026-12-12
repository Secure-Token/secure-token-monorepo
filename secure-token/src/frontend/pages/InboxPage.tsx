import { FormEvent, useCallback, useEffect, useState } from "react";
import { useLiveTick } from "../live";
import { api } from "../api";
import { escalationTarget } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section, StatCard, StatusBadge } from "../ui/console";
import { formatDate } from "./format";
import { ConsoleProps } from "./context";

type Escalation = {
  escalation_id: string; task_id: string | null; kind: string; raised_by: string; raised_by_role: string;
  tier: string; state: string; subject: string; body: string; target_type: string | null; target_id: string | null;
  requested_role: string | null; resolution_note: string | null; created_at: string; closed_at: string | null;
  can_act?: boolean;
  events?: { actor_role: string; action: string; to_state: string; to_tier: string; note: string | null; created_at: string }[];
};

const KINDS = [
  { value: "REPORT", label: "Report a problem" },
  { value: "APPEAL", label: "Appeal a decision" },
  { value: "ACCESS_REQUEST", label: "Request a different role" },
];

/** Reports, appeals and access requests travelling up the chain: viewers, members and reviewers to the admins;
 *  admins to the owner. Handlers see what is waiting for them; everyone sees what they raised. */
export function InboxPage({ role, activeProject, onNotify, onSelectTask, onNavigate, session }: ConsoleProps) {
  const userId = session.account.user_id;
  const [rows, setRows] = useState<Escalation[] | null>(null);
  const [filter, setFilter] = useState("OPEN");
  const [selected, setSelected] = useState<Escalation | null>(null);
  const [note, setNote] = useState("");
  const [draft, setDraft] = useState({ kind: "REPORT", subject: "", body: "", target_id: "", requested_role: "MEMBER" });
  const projectId = activeProject?.project_id;
  const target = escalationTarget(role);

  const tick = useLiveTick(15000);
  const load = useCallback(async () => {
    if (!projectId) return;
    try {
      setRows(await api<Escalation[]>(`/api/v1/projects/${projectId}/escalations`));
    } catch (err) {
      setRows([]);
      onNotify(err instanceof Error ? err.message : "Unable to load the inbox", true);
    }
  }, [projectId, onNotify]);
  useEffect(() => {
    const handle = window.setTimeout(() => void load(), 0);
    void tick;
    return () => window.clearTimeout(handle);
  }, [load, tick]);

  const open = async (row: Escalation) => {
    try {
      setSelected({ ...row, ...(await api<Escalation>(`/api/v1/projects/${projectId}/escalations/${row.escalation_id}`)) });
      setNote("");
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to open", true);
    }
  };

  const act = async (row: Escalation, action: string) => {
    try {
      await api(`/api/v1/projects/${projectId}/escalations/${row.escalation_id}/actions`, {
        method: "POST", body: JSON.stringify({ action, note: note || null }) });
      onNotify(`${action.charAt(0)}${action.slice(1).toLowerCase()}d`);
      setSelected(null);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to update", true);
    }
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    const body: Record<string, string> = { kind: draft.kind, subject: draft.subject, body: draft.body };
    if (draft.kind === "APPEAL") Object.assign(body, { target_type: "decision", target_id: draft.target_id });
    if (draft.kind === "ACCESS_REQUEST") body.requested_role = draft.requested_role;
    try {
      await api(`/api/v1/projects/${projectId}/escalations`, { method: "POST", body: JSON.stringify(body) });
      onNotify(`Sent to the project ${target?.toLowerCase()}`);
      setDraft({ ...draft, subject: "", body: "", target_id: "" });
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to send", true);
    }
  };

  if (!activeProject) return <EmptyState title="Select a project to see the inbox." />;
  const all = rows ?? [];
  const waiting = all.filter((r) => r.can_act && (r.state === "OPEN" || r.state === "ACKNOWLEDGED"));
  const mine = all.filter((r) => r.raised_by === userId);
  const shown = filter === "WAITING" ? waiting : filter === "MINE" ? mine
    : all.filter((r) => filter === "ALL" || r.state === filter);
  const isOpen = (r: Escalation) => r.state === "OPEN" || r.state === "ACKNOWLEDGED";

  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title="Inbox"
                  description={target ? `Reports, appeals and access requests. Yours go to the project ${target.toLowerCase()}.`
                                      : "Escalations from your admins and anything they forwarded to you."} />
      <div className="stat-grid">
        <StatCard label="waiting for you" value={waiting.length} active={filter === "WAITING"}
                  onClick={() => setFilter(filter === "WAITING" ? "ALL" : "WAITING")} />
        <StatCard label="raised by you" value={mine.length} active={filter === "MINE"}
                  onClick={() => setFilter(filter === "MINE" ? "ALL" : "MINE")} />
        {["OPEN", "RESOLVED", "REJECTED"].map((s) => (
          <StatCard key={s} label={s.toLowerCase()} value={all.filter((r) => r.state === s).length}
                    active={filter === s} onClick={() => setFilter(filter === s ? "ALL" : s)} />
        ))}
      </div>
      {target && (
        <Section title={`Raise to the ${target.toLowerCase()}`}>
          <form className="form-grid" onSubmit={(e) => void submit(e)}>
            <label>Kind
              <select value={draft.kind} onChange={(e) => setDraft({ ...draft, kind: e.target.value })}>
                {KINDS.map((k) => <option key={k.value} value={k.value}>{k.label}</option>)}
              </select>
            </label>
            {draft.kind === "APPEAL" && (
              <label>Decision or item id
                <input required value={draft.target_id} onChange={(e) => setDraft({ ...draft, target_id: e.target.value })} />
              </label>
            )}
            {draft.kind === "ACCESS_REQUEST" && (
              <label>Role you need
                <select value={draft.requested_role} onChange={(e) => setDraft({ ...draft, requested_role: e.target.value })}>
                  {["VIEWER", "REVIEWER", "MEMBER", "ADMIN"].filter((r) => r !== role).map((r) => <option key={r}>{r}</option>)}
                </select>
              </label>
            )}
            <label>Subject
              <input required minLength={3} maxLength={200} value={draft.subject}
                     onChange={(e) => setDraft({ ...draft, subject: e.target.value })} />
            </label>
            <label>Details
              <textarea required minLength={3} rows={3} value={draft.body}
                        onChange={(e) => setDraft({ ...draft, body: e.target.value })} />
            </label>
            <div className="btn-row"><button type="submit" className="btn-primary">Send</button></div>
          </form>
        </Section>
      )}
      <Section title="Escalations" badge={shown.length}>
        <DataTable label="Escalations" rows={shown} rowKey={(r) => r.escalation_id} empty="Nothing here."
                   onRowClick={(r) => void open(r)}
                   columns={[
                     { key: "when", header: "When", render: (r) => formatDate(r.created_at) },
                     { key: "kind", header: "Kind", render: (r) => r.kind.replace("_", " ").toLowerCase() },
                     { key: "subject", header: "Subject", primary: true, render: (r) => r.subject },
                     { key: "from", header: "From", render: (r) => r.raised_by_role.toLowerCase() },
                     { key: "with", header: "With", render: (r) => r.tier.toLowerCase() },
                     { key: "state", header: "Status", render: (r) => <StatusBadge status={r.state} /> },
                   ]} />
      </Section>
      {selected && (
        <Section title={selected.subject}>
          <dl className="detail-list">
            <dt>Details</dt><dd>{selected.body}</dd>
            <dt>Kind</dt><dd>{selected.kind}{selected.requested_role ? ` → ${selected.requested_role}` : ""}
              {selected.target_id ? <> · <code>{selected.target_id}</code></> : null}</dd>
            <dt>Status</dt><dd>{selected.state} (with the {selected.tier.toLowerCase()})</dd>
            {selected.resolution_note && <><dt>Outcome</dt><dd>{selected.resolution_note}</dd></>}
          </dl>
          {selected.events && (
            <ol className="timeline">
              {selected.events.map((e, i) => (
                <li key={i}>{formatDate(e.created_at)} · {e.actor_role.toLowerCase()} {e.action.toLowerCase()}
                  {e.note ? `: ${e.note}` : ""}</li>
              ))}
            </ol>
          )}
          {(isOpen(selected) || selected.can_act) && (
            <label>Note<textarea rows={2} value={note} onChange={(e) => setNote(e.target.value)} /></label>
          )}
          <div className="btn-row">
            {selected.task_id && <button type="button" className="btn-secondary"
                                         onClick={() => { onSelectTask(selected.task_id as string); onNavigate("workspace"); }}>Open the task</button>}
            {selected.can_act && isOpen(selected) && (
              <>
                {selected.state === "OPEN" && <button type="button" className="btn-secondary" onClick={() => void act(selected, "ACKNOWLEDGE")}>Acknowledge</button>}
                <button type="button" className="btn-primary" onClick={() => void act(selected, "RESOLVE")}>Resolve</button>
                <button type="button" className="btn-secondary" disabled={!note} onClick={() => void act(selected, "REJECT")}>Reject</button>
                {selected.tier === "ADMIN" && role === "ADMIN" &&
                  <button type="button" className="btn-secondary" onClick={() => void act(selected, "ESCALATE")}>Forward to owner</button>}
              </>
            )}
            {selected.raised_by === userId && isOpen(selected) &&
              <button type="button" className="btn-secondary" onClick={() => void act(selected, "WITHDRAW")}>Withdraw</button>}
          </div>
        </Section>
      )}
    </div>
  );
}
