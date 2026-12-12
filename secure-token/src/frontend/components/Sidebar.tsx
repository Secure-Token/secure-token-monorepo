import { useState } from "react";
import { Console, View } from "../rbac";
import { Project, Task } from "../types";
import { MenuIcon, PlusIcon } from "./Icons";

type SidebarProps = {
  collapsed: boolean;
  onToggleCollapse: () => void;
  console: Console;
  projects: Project[];
  /** The signed-in user's role in each project, shown in the switcher. */
  projectRoles?: Record<string, string>;
  selectedProjectId: string;
  onSelectProject: (projectId: string) => void;
  view: View;
  onSelectView: (view: View) => void;
  /** Recent tasks are listed only where the role works with the agents (the workspace). */
  tasks: Task[] | null;
  selectedTaskId: string | null;
  onSelectTask: (taskId: string | null) => void;
  canCreateTask: boolean;
};

/** Role console navigation: console identity, project switcher, the role's own page groups, then recent tasks. */
export function Sidebar({
  collapsed, onToggleCollapse, console, projects, projectRoles = {}, selectedProjectId, onSelectProject, view,
  onSelectView, tasks, selectedTaskId, onSelectTask, canCreateTask,
}: SidebarProps) {
  const [switcherOpen, setSwitcherOpen] = useState(false);
  const [filter, setFilter] = useState("");
  const [tasksOpen, setTasksOpen] = useState(true);
  const current = projects.find((p) => p.project_id === selectedProjectId);
  const visible = projects.filter((p) => p.name.toLowerCase().includes(filter.trim().toLowerCase()));
  const choose = (projectId: string) => {
    onSelectProject(projectId);
    setSwitcherOpen(false);
    setFilter("");
  };
  return (
    <aside className={`gemini-sidebar${collapsed ? " collapsed" : ""}`} aria-label="Console navigation">
      <div className="sidebar-top">
        <button type="button" className="icon-btn" onClick={onToggleCollapse}
                title={collapsed ? "Expand sidebar" : "Collapse sidebar"}
                aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}>
          <MenuIcon />
        </button>
      </div>

      {canCreateTask && (
        <button type="button" className="new-chat-btn" title="New task"
                onClick={() => { onSelectTask(null); onSelectView("workspace"); }}>
          <PlusIcon />
          {!collapsed && <span>New task</span>}
        </button>
      )}

      {!collapsed && (
        <>
          <div className="console-identity">
            <div className="console-kind">{console.kind}</div>
            <div className="console-name">{console.name}</div>
          </div>

          <div className="project-switcher">
            <button type="button" className="project-switcher-trigger" aria-haspopup="listbox" aria-expanded={switcherOpen}
                    aria-label="Active workspace project" onClick={() => setSwitcherOpen((open) => !open)}>
              <span className="project-switcher-name">{current?.name ?? "No project registered"}</span>
              {current && projectRoles[current.project_id] && (
                <span className="badge accent">{projectRoles[current.project_id]}</span>
              )}
              <span className="project-switcher-caret" aria-hidden="true">{switcherOpen ? "\u25B4" : "\u25BE"}</span>
            </button>
            {switcherOpen && (
              <div className="project-switcher-menu">
                {projects.length > 5 && (
                  <input className="field" placeholder="Find a project" aria-label="Find a project" value={filter}
                         autoFocus onChange={(event) => setFilter(event.target.value)} />
                )}
                <ul role="listbox" aria-label="Your projects">
                  {visible.map((project) => (
                    <li key={project.project_id} role="option" aria-selected={project.project_id === selectedProjectId}>
                      <button type="button" className={`project-option${project.project_id === selectedProjectId ? " active" : ""}`}
                              onClick={() => choose(project.project_id)}>
                        <span>{project.name}</span>
                        {projectRoles[project.project_id] && <span className="project-option-role">{projectRoles[project.project_id]}</span>}
                      </button>
                    </li>
                  ))}
                  {visible.length === 0 && <li className="muted-text project-option-empty">No matching project</li>}
                </ul>
              </div>
            )}
          </div>

          <nav aria-label="Pages">
            {console.groups.map((group, index) => (
              <div key={group.label ?? `group-${index}`} className="nav-group">
                {group.label && <div className="nav-group-label">{group.label}</div>}
                {group.items.map((entry) => (
                  <button type="button" key={entry.view}
                          className={`nav-item${view === entry.view ? " active" : ""}`}
                          aria-current={view === entry.view ? "page" : undefined}
                          onClick={() => onSelectView(entry.view)}>
                    {entry.label}
                  </button>
                ))}
              </div>
            ))}
          </nav>

          {tasks && (
            <>
              <button type="button" className="nav-group-toggle" aria-expanded={tasksOpen}
                      onClick={() => setTasksOpen((open) => !open)}>
                <span>Recent tasks</span>
                <span className="nav-count">{tasks.length}</span>
                <span aria-hidden="true">{tasksOpen ? "\u25B4" : "\u25BE"}</span>
              </button>
              {tasksOpen && <div className="sidebar-history">
                {tasks.length === 0 ? (
                  <p className="muted-text" style={{ padding: "6px 10px" }}>No tasks yet. Describe one below to start.</p>
                ) : tasks.map((task) => (
                  <button type="button" key={task.task_id}
                          className={`history-item${selectedTaskId === task.task_id ? " active" : ""}`}
                          onClick={() => onSelectTask(task.task_id)}>
                    <span className="history-title">{task.raw_request}</span>
                    <span className="history-meta"><span>{task.state.replace(/_/g, " ").toLowerCase()}</span><span>{new Date(task.created_at).toLocaleDateString()}</span></span>
                  </button>
                ))}
              </div>}
            </>
          )}
        </>
      )}
    </aside>
  );
}
