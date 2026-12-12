import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { Session } from "../components/AuthGate";
import { Role } from "../rbac";
import { Project, Task } from "../types";
import { formatMetric } from "./format";
import { GovernancePage } from "./GovernancePage";
import { InsurancePage } from "./InsurancePage";
import { ProjectsPage } from "./ProjectsPage";
import { AgentsSection } from "./AgentsPage";
import { ConsoleProps } from "./context";
import { OverviewPage } from "./OverviewPage";
import { TasksPage } from "./TasksPage";
import { TeamPage } from "./TeamPage";

const project: Project = { project_id: "p1", owner_user_id: "u1", name: "Demo", repository_path: "/repo",
                           is_authorized: true, created_at: "2026-01-01T00:00:00Z" };
const task = { task_id: "t1", project_id: "p1", raw_request: "fix bug", state: "CREATED" } as Task;
const noop = () => undefined;
const refresh = async () => undefined;

function props(role: Role | null, activeTask: Task | null = null): ConsoleProps {
  return { session: session(role), role, activeProject: project, tasks: [task], activeTask,
           onSelectTask: noop, onNavigate: noop, onNotify: noop };
}

function session(role: Role | null): Session {
  return {
    account: { user_id: "u1", email: "a@example.test", display_name: "Ada", account_status: "ACTIVE", totp_enabled: true },
    projects: role ? [{ project_id: "p1", name: "Demo", role, dashboard_route: "/p/p1" }] : [],
  };
}

describe("Projects page", () => {
  it("shows the caller's role per project; only the organization owner can create a project", () => {
    for (const role of ["OWNER", "ADMIN", "REVIEWER", "MEMBER", "VIEWER", null] as (Role | null)[]) {
      const html = renderToStaticMarkup(
        <ProjectsPage session={session(role)} role={role} projects={[project]} selectedProjectId="p1"
                      onSelectProject={noop} onRefresh={refresh} onNotify={noop} />);
      expect(html).toContain(role ?? "NO ACCESS");
      expect(html).not.toContain("Create project");
      expect(html).toContain("Only the organization owner creates projects");
    }
    const owner = session("OWNER");
    owner.account = { ...owner.account, org_role: "OWNER", can_create_project: true };
    expect(renderToStaticMarkup(
      <ProjectsPage session={owner} role="OWNER" projects={[project]} selectedProjectId="p1"
                    onSelectProject={noop} onRefresh={refresh} onNotify={noop} />)).toContain("Create project");
  });

  it("never shows an empty ratio as 0%", () => {
    expect(formatMetric({ key: "k", formula: "", numerator: 0, denominator: 0, value: null })).toBe("n/a");
    expect(formatMetric({ key: "k", formula: "", numerator: 3, denominator: 4, value: 0.75 })).toBe("75% (3/4)");
  });
});

describe("Team page by role", () => {
  const render = (role: Role) => renderToStaticMarkup(<TeamPage {...props(role)} />);
  const agents = (role: Role) => renderToStaticMarkup(<AgentsSection projectId="p1" role={role} onNotify={noop} />);

  it("OWNER and ADMIN can invite and manage agents; only the owner can transfer ownership", () => {
    for (const role of ["OWNER", "ADMIN"] as Role[]) {
      expect(render(role)).toContain(">Send invitation<");
      expect(agents(role)).toContain("Create agent");
    }
    expect(render("OWNER")).toContain("Transfer ownership");
    expect(render("ADMIN")).not.toContain("Transfer ownership");
  });

  it("MEMBER sees agents read-only and cannot invite", () => {
    expect(render("MEMBER")).not.toContain(">Send invitation<");
    expect(agents("MEMBER")).not.toContain("Create agent");
  });

  it("VIEWER gets a notice instead of the member directory and agent controls", () => {
    expect(render("VIEWER")).toContain("Viewers cannot see the member list");
    expect(agents("VIEWER")).toContain("visible to project members");
  });

  it("asks non-members to pick a project", () => {
    expect(renderToStaticMarkup(<TeamPage {...props(null)} />))
      .toContain("Select a project you belong to");
  });
});

describe("Insurance and governance pages by role", () => {
  it("owners and admins are told they can file claims; members only follow them", () => {
    const owner = renderToStaticMarkup(<InsurancePage {...props("OWNER", task)} />);
    const admin = renderToStaticMarkup(<InsurancePage {...props("ADMIN", task)} />);
    const member = renderToStaticMarkup(<InsurancePage {...props("MEMBER", task)} />);
    expect(owner).toContain("File a claim for a finished task");
    expect(admin).toContain("File a claim for a finished task");
    expect(member).toContain("filed by project owners and admins");
    expect(owner).toContain("SIMULATION");
  });

  it("governance marks read-only roles and needs a selected task", () => {
    expect(renderToStaticMarkup(<GovernancePage {...props("VIEWER")} />))
      .toContain("Actions are hidden for read-only roles");
    expect(renderToStaticMarkup(<GovernancePage {...props("OWNER")} />))
      .toContain("Select a task");
  });
});

describe("Role consoles", () => {
  it("each role lands on a differently framed overview", () => {
    expect(renderToStaticMarkup(<OverviewPage {...props("OWNER")} />)).toContain("Organization console");
    expect(renderToStaticMarkup(<OverviewPage {...props("ADMIN")} />)).toContain("Operations console");
    expect(renderToStaticMarkup(<OverviewPage {...props("MEMBER")} />)).toContain("Welcome back, Ada");
    expect(renderToStaticMarkup(<OverviewPage {...props("VIEWER")} />)).toContain("Reports");
    expect(renderToStaticMarkup(<OverviewPage {...props("VIEWER")} />)).not.toContain("Needs attention");
  });

  it("owners and admins get a task board; viewers a read-only list", () => {
    expect(renderToStaticMarkup(<TasksPage {...props("ADMIN")} />)).toContain('aria-label="Task board"');
    const viewer = renderToStaticMarkup(<TasksPage {...props("VIEWER")} />);
    expect(viewer).toContain('aria-label="Task list"');
    expect(viewer).toContain("read-only");
  });
});
