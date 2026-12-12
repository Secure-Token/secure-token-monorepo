import { useCallback, useEffect, useState } from "react";
import { useLiveTick } from "../live";
import { api } from "../api";
import { capabilities } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section, StatCard, StatusBadge } from "../ui/console";
import { formatDate } from "./format";
import { ConsoleProps } from "./context";

type Feedback = {
  feedback_id: string; task_id: string | null; target_type: string; target_id: string | null; actor_id: string;
  category: string; severity: string; reason: string; disposition: string; created_at: string; resolved_at: string | null;
};

/** "Not satisfied" reports on agent output. Owners and admins see and resolve all; others see their own. */
export function FeedbackPage({ role, activeProject, onNotify, onSelectTask, onNavigate }: ConsoleProps) {
  const [rows, setRows] = useState<Feedback[] | null>(null);
  const [filter, setFilter] = useState("OPEN");
  const [selected, setSelected] = useState<Feedback | null>(null);
  const projectId = activeProject?.project_id;
  const canResolve = capabilities(role).manageTeam;

  const tick = useLiveTick(15000);
  const load = useCallback(async () => {
    if (!projectId) return;
    try {
      setRows(await api<Feedback[]>(`/api/v1/projects/${projectId}/feedback`));
    } catch (err) {
      setRows([]);
      onNotify(err instanceof Error ? err.message : "Unable to load feedback", true);
    }
  }, [projectId, onNotify]);
  useEffect(() => {
    const handle = window.setTimeout(() => void load(), 0);  // load after render, not inside the effect body
    void tick;
    return () => window.clearTimeout(handle);
  }, [load, tick]);

  const resolve = async (row: Feedback, disposition: string) => {
    try {
      await api(`/api/v1/projects/${projectId}/feedback/${row.feedback_id}/resolve`, {
        method: "POST", body: JSON.stringify({ disposition }) });
      onNotify(`Feedback marked ${disposition.toLowerCase()}`);
      setSelected(null);
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to resolve", true);
    }
  };

  if (!activeProject) return <EmptyState title="Select a project to see feedback." />;
  const all = rows ?? [];
  const shown = all.filter((r) => filter === "ALL" || r.disposition === filter);
  const count = (d: string) => all.filter((r) => r.disposition === d).length;
  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title="Feedback"
                  description={canResolve ? "Outputs people marked as not satisfactory. Review each and record what you did."
                                          : "The feedback you gave on agent output and what happened to it."} />
      <div className="stat-grid">
        {["OPEN", "ACCEPTED", "FIXED", "REJECTED"].map((d) => (
          <StatCard key={d} label={d.toLowerCase()} value={count(d)} active={filter === d}
                    onClick={() => setFilter(filter === d ? "ALL" : d)} />
        ))}
      </div>
      <Section title={filter === "ALL" ? "All feedback" : `${filter.toLowerCase()} feedback`} badge={shown.length}>
        <DataTable label="Feedback" rows={shown} rowKey={(r) => r.feedback_id} empty="Nothing here."
                   onRowClick={(r) => setSelected(r)}
                   columns={[
                     { key: "when", header: "When", render: (r) => formatDate(r.created_at) },
                     { key: "what", header: "Output", render: (r) => r.target_type.replace("_", " ").toLowerCase() },
                     { key: "category", header: "Problem", primary: true, render: (r) => r.category.replace("_", " ").toLowerCase() },
                     { key: "severity", header: "Severity", render: (r) => <StatusBadge status={r.severity} /> },
                     { key: "reason", header: "Reason", render: (r) => r.reason.slice(0, 90) },
                     { key: "status", header: "Status", render: (r) => <StatusBadge status={r.disposition} /> },
                   ]} />
      </Section>
      {selected && (
        <Section title="Feedback detail">
          <dl className="detail-list">
            <dt>Reason</dt><dd>{selected.reason}</dd>
            <dt>Output</dt><dd>{selected.target_type} {selected.target_id ? <code>{selected.target_id}</code> : null}</dd>
            <dt>Problem</dt><dd>{selected.category} · {selected.severity}</dd>
            <dt>Given</dt><dd>{formatDate(selected.created_at)}</dd>
            <dt>Status</dt><dd>{selected.disposition}{selected.resolved_at ? ` (${formatDate(selected.resolved_at)})` : ""}</dd>
          </dl>
          <div className="btn-row">
            {selected.task_id && <button type="button" className="btn-secondary"
                                         onClick={() => { onSelectTask(selected.task_id as string); onNavigate("workspace"); }}>Open the task</button>}
            {canResolve && selected.disposition === "OPEN" && (
              <>
                <button type="button" className="btn-primary" onClick={() => void resolve(selected, "ACCEPTED")}>Accept</button>
                <button type="button" className="btn-secondary" onClick={() => void resolve(selected, "FIXED")}>Mark fixed</button>
                <button type="button" className="btn-secondary" onClick={() => void resolve(selected, "REJECTED")}>Reject</button>
              </>
            )}
          </div>
        </Section>
      )}
    </div>
  );
}
