import { useEffect, useState } from "react";
import { useLiveTick } from "../live";
import { api } from "../api";
import { consoleFor } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section, StatCard, StatusBadge } from "../ui/console";
import { ConsoleProps, Dashboard, KPI_KEYS, LANES, laneOf, totalTokens } from "./context";
import { Metric, formatDate, formatMetric, formatNumber } from "./format";

type Quality = Record<string, Metric | number | Record<string, number>>;

/** The role's landing page: the same data, cut differently for owner, admin, member and viewer. */
export function OverviewPage({ session, role, activeProject, tasks, onSelectTask, onNavigate }: ConsoleProps) {
  const [dashboard, setDashboard] = useState<Dashboard | null>(null);
  const [quality, setQuality] = useState<Quality | null>(null);
  const projectId = activeProject?.project_id;
  const tick = useLiveTick();

  useEffect(() => {
    if (!projectId || !role) return;
    let cancelled = false;
    Promise.all([
      api<Dashboard>(`/api/v1/projects/${projectId}/dashboard`).catch(() => null),
      api<Quality>(`/api/v1/projects/${projectId}/quality`).catch(() => null),
    ]).then(([d, q]) => { if (!cancelled) { setDashboard(d); setQuality(q); } });
    return () => { cancelled = true; };
  }, [projectId, role, tick]);

  if (!activeProject || !role) {
    return <EmptyState title="Select a project you belong to.">Choose a project in the sidebar.</EmptyState>;
  }

  const console = consoleFor(role);
  const projectTasks = tasks.filter((t) => t.project_id === activeProject.project_id);
  const laneCount = (key: string) => projectTasks.filter((t) => laneOf(t.state) === key).length;
  const usage = totalTokens(role === "MEMBER" ? dashboard?.my_usage : dashboard?.usage);
  const open = (taskId: string, view: "workspace" | "approvals") => { onSelectTask(taskId); onNavigate(view); };

  const kpis = quality && (
    <Section title="Quality & delivery KPIs" label="Project KPIs">
      <div className="stat-grid">
        {KPI_KEYS.map((key) => (
          <StatCard key={key} label={key.replace(/_/g, " ")} value={formatMetric(quality[key] as Metric | undefined)}
                    hint={(quality[key] as Metric | undefined)?.formula} onClick={() => onNavigate("usage")} />
        ))}
      </div>
    </Section>
  );

  return (
    <div className="copilot-container">
      <PageHeader eyebrow={`${console.name} · ${activeProject.name}`}
                  title={role === "MEMBER" ? `Welcome back, ${session.account.display_name}` : "Overview"}
                  description={console.tagline} />

      <Section title="Reports" badge="download">
        <p className="field-hint">The project report covers every task, its outcome and model usage. Each task's own report
          (requirement, documents, plan, evaluation, usage) is in the list below.</p>
        <div className="btn-row">
          <a className="btn-secondary" href={`/api/v1/projects/${activeProject.project_id}/report?format=pdf`} download>Project report (PDF)</a>
          <a className="btn-secondary" href={`/api/v1/projects/${activeProject.project_id}/report?format=md`} download>Project report (Markdown)</a>
        </div>
        <DataTable label="Task reports" rows={projectTasks.slice(0, 8)} rowKey={(t) => t.task_id}
                   empty="No tasks yet."
                   columns={[
                     { key: "req", header: "Task", primary: true, render: (t) => t.raw_request.slice(0, 80) },
                     { key: "state", header: "Status", render: (t) => <StatusBadge status={t.state} /> },
                     { key: "dl", header: "Report", render: (t) => (
                       <span className="btn-row">
                         <a href={`/api/tasks/${t.task_id}/report?format=pdf`} download>PDF</a>
                         <a href={`/api/tasks/${t.task_id}/report?format=md`} download>Markdown</a>
                       </span>) },
                   ]} />
      </Section>

      {role === "MEMBER" ? (
        <>
          <div className="stat-grid">
            <StatCard label="My tasks" value={dashboard?.my_tasks?.length ?? 0} onClick={() => onNavigate("tasks")} />
            <StatCard label="Awaiting review" value={(dashboard?.my_tasks ?? []).filter((t) => laneOf(t.state) === "review").length}
                      onClick={() => onNavigate("tasks")} />
            <StatCard label="My model calls" value={usage.calls} onClick={() => onNavigate("usage")} />
            <StatCard label="My tokens" value={formatNumber(usage.tokens)} onClick={() => onNavigate("usage")} />
          </div>
          <Section title="My recent tasks" badge={dashboard?.my_tasks?.length ?? 0}>
            <DataTable label="My tasks" rows={dashboard?.my_tasks ?? []} rowKey={(t) => t.task_id}
                       empty="You have no tasks yet. Start one in the agent workspace."
                       onRowClick={(t) => open(t.task_id, "workspace")}
                       columns={[
                         { key: "req", header: "Request", primary: true, render: (t) => t.raw_request },
                         { key: "state", header: "Status", render: (t) => <StatusBadge status={t.state} /> },
                       ]} />
          </Section>
        </>
      ) : (
        <>
          <div className="stat-grid">
            {LANES.map((lane) => <StatCard key={lane.key} label={lane.label} value={laneCount(lane.key)}
                                           onClick={() => onNavigate("tasks")} />)}
          </div>
          {(role === "OWNER" || role === "ADMIN") && (
            <div className="stat-grid">
              <StatCard label="Members" value={dashboard?.members?.length ?? "—"}
                        hint={`${dashboard?.pending_invitations ?? 0} pending invitations`} onClick={() => onNavigate("team")} />
              <StatCard label="Agents" value={dashboard?.agents ?? "—"}
                        hint={`${dashboard?.active_agent_grants ?? 0} active grants`} onClick={() => onNavigate("agents")} />
              <StatCard label="Model calls" value={usage.calls} onClick={() => onNavigate("usage")} />
              <StatCard label="Tokens" value={formatNumber(usage.tokens)} onClick={() => onNavigate("usage")} />
            </div>
          )}
          {role !== "VIEWER" && (
            <Section title="Needs attention" badge={laneCount("review") + laneCount("blocked")}
                     actions={<button type="button" className="btn-secondary" onClick={() => onNavigate("approvals")}>
                       Open {role === "OWNER" ? "approvals" : "approvals queue"}</button>}>
              <DataTable label="Tasks needing attention" rowKey={(t) => t.task_id}
                         rows={projectTasks.filter((t) => ["review", "blocked"].includes(laneOf(t.state)))}
                         empty="Nothing is waiting on you."
                         onRowClick={(t) => open(t.task_id, "approvals")}
                         columns={[
                           { key: "req", header: "Request", primary: true, render: (t) => t.raw_request },
                           { key: "state", header: "Status", render: (t) => <StatusBadge status={t.state} /> },
                         ]} />
            </Section>
          )}
          {kpis}
          {role === "OWNER" && dashboard?.members && (
            <Section title="Team" badge={dashboard.members.length}
                     actions={<button type="button" className="btn-secondary" onClick={() => onNavigate("team")}>Manage team</button>}>
              <DataTable label="Team summary" rows={dashboard.members} rowKey={(m) => m.membership_id}
                         columns={[
                           { key: "name", header: "Name", primary: true, render: (m) => m.display_name },
                           { key: "email", header: "Email", render: (m) => m.email ?? "—" },
                           { key: "role", header: "Role", render: (m) => <span className="badge">{m.role}</span> },
                           { key: "joined", header: "Joined", render: (m) => formatDate(m.joined_at) },
                         ]} />
            </Section>
          )}
        </>
      )}
    </div>
  );
}
