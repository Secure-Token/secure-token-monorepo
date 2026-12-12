import { useEffect, useState } from "react";
import { useLiveTick } from "../live";
import { api } from "../api";
import { capabilities } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section, StatCard, StatusBadge } from "../ui/console";
import { formatDate } from "./format";
import { ConsoleProps } from "./context";

type SecurityEvent = {
  event_type: string; actor_type: string; actor_id: string | null; outcome: string; reason_code: string | null;
  target_type: string | null; target_id: string | null; occurred_at: string;
};

/** Access and administration events for the project (owner/admin see all; the server enforces scope). */
export function SecurityPage({ role, activeProject, onNotify }: ConsoleProps) {
  const [events, setEvents] = useState<SecurityEvent[] | null>(null);
  const [outcome, setOutcome] = useState("ALL");
  const [selected, setSelected] = useState<SecurityEvent | null>(null);
  const projectId = activeProject?.project_id;
  const allowed = capabilities(role).viewSecurityEvents;
  const tick = useLiveTick(15000);

  useEffect(() => {
    if (!projectId || !allowed) return;
    let cancelled = false;
    api<SecurityEvent[]>(`/api/v1/projects/${projectId}/security-events`)
      .then((rows) => { if (!cancelled) setEvents(rows); })
      .catch((err) => {
        if (!cancelled && tick === 0) { setEvents([]); onNotify(err instanceof Error ? err.message : "Unable to load events", true); }
      });
    return () => { cancelled = true; };
  }, [projectId, allowed, onNotify, tick]);

  if (!activeProject || !allowed) return <EmptyState title="Security events are available to owners and admins." />;
  const outcomes = ["ALL", ...new Set((events ?? []).map((e) => e.outcome))];
  const rows = (events ?? []).filter((e) => outcome === "ALL" || e.outcome === outcome);
  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title="Security"
                  description="Sign-ins, permission denials and administrative changes, newest first."
                  actions={
                    <select className="field" aria-label="Filter by outcome" value={outcome}
                            onChange={(e) => setOutcome(e.target.value)}>
                      {outcomes.map((o) => <option key={o} value={o}>{o === "ALL" ? "All outcomes" : o}</option>)}
                    </select>
                  } />
      <div className="stat-grid" aria-label="Events by outcome">
        {outcomes.map((o) => (
          <StatCard key={o} label={o === "ALL" ? "All events" : o.toLowerCase()}
                    value={o === "ALL" ? (events ?? []).length : (events ?? []).filter((e) => e.outcome === o).length}
                    active={outcome === o} onClick={() => { setOutcome(o); setSelected(null); }} />
        ))}
      </div>
      {selected && (
        <Section title={selected.event_type.replace(/_/g, " ")} label="Event detail"
                 actions={<button type="button" className="btn-secondary" onClick={() => setSelected(null)}>Close</button>}>
          <dl className="detail-list">
            <dt>When</dt><dd>{new Date(selected.occurred_at).toLocaleString()}</dd>
            <dt>Outcome</dt><dd><StatusBadge status={selected.outcome} /></dd>
            <dt>Reason</dt><dd>{selected.reason_code ?? "—"}</dd>
            <dt>Actor</dt><dd className="mono">{selected.actor_type}: {selected.actor_id ?? "—"}</dd>
            <dt>Target</dt><dd className="mono">{selected.target_type ? `${selected.target_type}: ${selected.target_id ?? "—"}` : "—"}</dd>
          </dl>
        </Section>
      )}
      <Section title="Security events" badge={rows.length}>
        {events === null ? <p className="muted-text">Loading…</p> : (
          <DataTable label="Security events" rows={rows} empty="No security events recorded."
                     onRowClick={(e) => setSelected(e)}
                     rowKey={(e) => `${e.occurred_at}-${e.event_type}-${e.actor_id}-${e.target_id}`}
                     columns={[
                       { key: "time", header: "When", render: (e) => formatDate(e.occurred_at) },
                       { key: "event", header: "Event", primary: true, render: (e) => e.event_type.replace(/_/g, " ") },
                       { key: "outcome", header: "Outcome", render: (e) => <StatusBadge status={e.outcome} /> },
                       { key: "actor", header: "Actor", render: (e) => <span className="mono">{e.actor_type}:{e.actor_id?.slice(0, 8) ?? "—"}</span> },
                       { key: "target", header: "Target", render: (e) => e.target_type ? `${e.target_type} ${e.target_id?.slice(0, 8) ?? ""}` : "—" },
                       { key: "reason", header: "Reason", render: (e) => e.reason_code ?? "—" },
                     ]} />
        )}
      </Section>
    </div>
  );
}
