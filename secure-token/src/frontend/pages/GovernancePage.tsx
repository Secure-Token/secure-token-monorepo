import { useState } from "react";
import { WorkflowPanel } from "../components/WorkflowPanel";
import { capabilities, labelFor } from "../rbac";
import { EmptyState, PageHeader, StatCard, StatusBadge } from "../ui/console";
import { formatDate } from "./format";
import { ConsoleProps, LANES, laneOf } from "./context";

const DESCRIPTIONS = {
  OWNER: "Approve snapshots and corrections, waive optional artifacts and sign off reviews.",
  ADMIN: "Clear the queue: tasks waiting on review come first. Approve snapshots, corrections and waivers.",
  REVIEWER: "Your queue: specs, snapshots and agent changes waiting for a reviewer's decision.",
  MEMBER: "Plan tasks, accept their artifacts and review your teammates' work.",
  VIEWER: "Delivered artifacts, snapshots, plans and evaluations. Actions are hidden for read-only roles.",
} as const;

/** Artifacts, snapshots, plans, reviews, quality and usage, with a task list beside the detail. */
export function GovernancePage({ role, activeProject, tasks, activeTask, onSelectTask, onNotify }: ConsoleProps) {
  const [lane, setLane] = useState<string | null>(null);
  if (!activeProject || !role) return <EmptyState title="Select a project you belong to." />;
  const priority = (state: string) => ({ review: 0, blocked: 1, ready: 2, intake: 3, progress: 4, done: 5 }[laneOf(state)] ?? 6);
  const projectTasks = tasks.filter((t) => t.project_id === activeProject.project_id);
  const queue = projectTasks
    .filter((t) => lane === null || laneOf(t.state) === lane)
    .sort((a, b) => priority(a.state) - priority(b.state) || b.created_at.localeCompare(a.created_at));

  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title={labelFor(role, "approvals")}
                  description={`${DESCRIPTIONS[role]}${capabilities(role).readOnly && role !== "VIEWER" ? " Actions are hidden for read-only roles." : ""}`} />
      <div className="stat-grid" aria-label="Filter the queue by stage">
        {LANES.map((l) => (
          <StatCard key={l.key} label={l.label} value={projectTasks.filter((t) => laneOf(t.state) === l.key).length}
                    active={lane === l.key} onClick={() => setLane(lane === l.key ? null : l.key)} />
        ))}
      </div>
      <div className="split">
        <nav className="list-pane" aria-label="Task queue">
          {lane && (
            <button type="button" className="btn-link" onClick={() => setLane(null)}>
              Showing {LANES.find((l) => l.key === lane)?.label.toLowerCase()} only - show all
            </button>
          )}
          {queue.length === 0 && <EmptyState title={lane ? "No tasks in this stage." : "No tasks yet."} />}
          {queue.map((task) => (
            <button type="button" key={task.task_id} onClick={() => onSelectTask(task.task_id)}
                    className={`list-row${activeTask?.task_id === task.task_id ? " active" : ""}`}>
              <span className="row-title">{task.raw_request}</span>
              <span className="row-meta"><StatusBadge status={task.state} /><span>{formatDate(task.created_at)}</span></span>
            </button>
          ))}
        </nav>
        <div>
          {activeTask && activeTask.project_id === activeProject.project_id ? (
            <WorkflowPanel key={activeTask.task_id} taskId={activeTask.task_id} projectId={activeProject.project_id}
                           role={role} onNotify={onNotify} />
          ) : (
            <div className="drawer-section">
              <EmptyState title="Select a task">
                Pick a task from the list to see its artifacts, snapshots, plans, reviews and quality.
              </EmptyState>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
