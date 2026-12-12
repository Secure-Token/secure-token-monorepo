import { Session } from "../components/AuthGate";
import { ConnectRepositoryForm } from "../components/ConnectRepositoryForm";
import { Role, roleSummary } from "../rbac";
import { Project } from "../types";
import { PageHeader, Section } from "../ui/console";
import { formatDate } from "./format";

type Props = {
  session: Session;
  role: Role | null;
  projects: Project[];
  selectedProjectId: string;
  onSelectProject: (projectId: string) => void;
  onRefresh: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
};

/** Every project the account belongs to and its role there. Owners/admins (and new accounts) can connect repositories. */
export function ProjectsPage({ session, projects, selectedProjectId, onSelectProject, onRefresh, onNotify }: Props) {
  const roleOf = (projectId: string): Role | null =>
    session.projects.find((p) => p.project_id === projectId)?.role ?? null;

  return (
    <div className="copilot-container">
      <PageHeader title="Projects" description={session.account.org_role === "OWNER"
        ? "You own the organization: every project is listed here. Open a project's Team page to assign its admins."
        : "The projects you belong to. What you see in each depends on your role there."} />
      <Section title="Your projects" badge={projects.length}>
        {projects.length === 0 ? (
          <p className="muted-text">{session.account.can_create_project
            ? "No projects yet. Connect a repository below to create the first one."
            : "You are not in any project yet. The organization owner or a project admin adds you to one."}</p>
        ) : (
          <div className="suggestion-grid" aria-label="Project list">
            {projects.map((project) => {
              const projectRole = roleOf(project.project_id);
              return (
                <button type="button" key={project.project_id} className="suggestion-card"
                        aria-pressed={project.project_id === selectedProjectId}
                        onClick={() => onSelectProject(project.project_id)}>
                  <strong>{project.name}</strong>
                  <span className="badge accent">{projectRole ?? "NO ACCESS"}</span>
                  <span>{project.is_authorized ? "Repository authorized" : "Repository not authorized"} · {formatDate(project.created_at)}</span>
                  <span>{roleSummary(projectRole)}</span>
                </button>
              );
            })}
          </div>
        )}
      </Section>
      {session.account.can_create_project ? (
        <ConnectRepositoryForm userId={session.account.user_id} onRefresh={onRefresh} onNotify={onNotify} />
      ) : (
        <Section title="New projects">
          <p className="muted-text">Only the organization owner creates projects. They assign each project to its admins,
            and admins add the rest of the team.</p>
        </Section>
      )}
    </div>
  );
}
