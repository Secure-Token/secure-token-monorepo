import { useState } from "react";
import { labelFor } from "../rbac";
import { Task } from "../types";
import { DataTable, EmptyState, PageHeader, StatusBadge } from "../ui/console";
import { formatDate } from "./format";
import { ConsoleProps, LANES, laneOf } from "./context";

/** Owner/admin: a delivery board across all tasks. Member: their own tasks. Viewer: a read-only report. */
export function TasksPage({ session, role, activeProject, tasks, activeTask, onSelectTask, onNavigate }: ConsoleProps) {
  const [query, setQuery] = useState("");
  if (!activeProject || !role) return <EmptyState title="Select a project you belong to." />;

  const mine = role === "MEMBER";
  const scoped = tasks.filter((t) => t.project_id === activeProject.project_id
    && (!mine || t.user_id === session.account.user_id)
    && t.raw_request.toLowerCase().includes(query.trim().toLowerCase()));
  // Viewers read outcomes; members continue in the agent workspace; managers triage into approvals.
  // Opening a task shows its own thread (its conversation, spec and agent activity) in the workspace.
  const target = "workspace";
  const open = (task: Task) => { onSelectTask(task.task_id); onNavigate(target); };
  const board = role === "OWNER" || role === "ADMIN";

  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title={labelFor(role, "tasks")}
                  description={board ? "Every task in the project, grouped by delivery stage. Open a card to review it."
                    : mine ? "Tasks you started. Open one to continue with the agents."
                    : "All tasks and their outcomes. This view is read-only."}
                  actions={<input className="field" placeholder="Filter tasks" aria-label="Filter tasks" value={query}
                                  onChange={(e) => setQuery(e.target.value)} />} />
      {board ? (
        <div className="kanban" aria-label="Task board">
          {LANES.map((lane) => {
            const cards = scoped.filter((t) => laneOf(t.state) === lane.key);
            return (
              <div key={lane.key} className="kanban-col" aria-label={lane.label}>
                <div className="kanban-col-header"><span>{lane.label}</span><span>{cards.length}</span></div>
                {cards.map((task) => (
                  <button type="button" key={task.task_id} onClick={() => open(task)}
                          className={`kanban-card${activeTask?.task_id === task.task_id ? " active" : ""}`}>
                    <span className="kanban-title">{task.raw_request}</span>
                    <span className="kanban-meta"><StatusBadge status={task.state} /><span>{formatDate(task.created_at)}</span></span>
                  </button>
                ))}
              </div>
            );
          })}
        </div>
      ) : (
        <DataTable label="Task list" rows={scoped} rowKey={(t) => t.task_id} onRowClick={open}
                   empty={mine ? "You have not started any tasks yet." : "No tasks in this project yet."}
                   columns={[
                     { key: "req", header: "Request", primary: true, render: (t) => t.raw_request },
                     { key: "state", header: "Status", render: (t) => <StatusBadge status={t.state} /> },
                     { key: "outcome", header: "Outcome", render: (t) => t.final_outcome ?? "—" },
                     { key: "created", header: "Created", render: (t) => formatDate(t.created_at) },
                   ]} />
      )}
    </div>
  );
}
