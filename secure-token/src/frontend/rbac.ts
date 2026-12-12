/**
 * Role model for the UI: which console each project role gets, what it navigates, and which actions it is offered.
 * This only shapes the interface; every action is still authorized by the server (authz.require_project_role /
 * enforce_core_access), which is the enforcement point. Keep in step with identity_routes.NAVIGATION.
 */
export type Role = "OWNER" | "ADMIN" | "REVIEWER" | "MEMBER" | "VIEWER";
export type View =
  | "overview" | "workspace" | "tasks" | "approvals" | "projects" | "team" | "agents" | "usage" | "security" | "insurance"
  | "feedback" | "inbox" | "studio";

export type Capabilities = {
  createTask: boolean;
  connectRepository: boolean;
  viewMembers: boolean;
  manageTeam: boolean;
  inviteAdmin: boolean;
  transferOwnership: boolean;
  manageAgents: boolean;
  viewAgents: boolean;
  approveSnapshot: boolean;
  waiveArtifact: boolean;
  acceptArtifact: boolean;
  createPlan: boolean;
  review: boolean;
  approveCorrection: boolean;
  fileClaim: boolean;
  viewUsage: boolean;
  viewSecurityEvents: boolean;
  raiseEscalation: boolean;
  handleEscalation: boolean;
  manageBudget: boolean;
  archiveProject: boolean;
  exportAudit: boolean;
  exportUsage: boolean;
  commentReview: boolean;
  readOnly: boolean;
};

const NONE: Capabilities = {
  createTask: false, connectRepository: false, viewMembers: false, manageTeam: false, inviteAdmin: false,
  transferOwnership: false, manageAgents: false, viewAgents: false, approveSnapshot: false, waiveArtifact: false,
  acceptArtifact: false, createPlan: false, review: false, approveCorrection: false, fileClaim: false,
  viewUsage: false, viewSecurityEvents: false, raiseEscalation: false, handleEscalation: false, manageBudget: false,
  archiveProject: false, exportAudit: false, exportUsage: false, commentReview: false, readOnly: true,
};

export function capabilities(role: Role | null | undefined): Capabilities {
  switch (role) {
    case "OWNER":
      return { ...NONE, createTask: true, connectRepository: true, viewMembers: true, manageTeam: true,
               inviteAdmin: true, transferOwnership: true, manageAgents: true, viewAgents: true,
               approveSnapshot: true, waiveArtifact: true, acceptArtifact: true, createPlan: true, review: true,
               approveCorrection: true, fileClaim: true, viewUsage: true, viewSecurityEvents: true,
               handleEscalation: true, manageBudget: true, archiveProject: true, exportAudit: true, exportUsage: true,
               commentReview: true, readOnly: false };
    case "ADMIN":
      return { ...NONE, createTask: true, connectRepository: true, viewMembers: true, manageTeam: true,
               manageAgents: true, viewAgents: true, approveSnapshot: true, waiveArtifact: true, acceptArtifact: true,
               createPlan: true, review: true, approveCorrection: true, fileClaim: true, viewUsage: true,
               viewSecurityEvents: true, raiseEscalation: true, handleEscalation: true, manageBudget: true,
               exportUsage: true, commentReview: true, readOnly: false };
    case "MEMBER":
      return { ...NONE, createTask: true, viewMembers: true, viewAgents: true, acceptArtifact: true, createPlan: true,
               review: true, viewUsage: true, raiseEscalation: true, exportUsage: true, readOnly: false };
    case "REVIEWER":
      return { ...NONE, viewMembers: true, viewAgents: true, approveSnapshot: true, acceptArtifact: true,
               review: true, viewUsage: true, raiseEscalation: true, exportUsage: true, commentReview: true,
               readOnly: false };
    case "VIEWER":
      return { ...NONE, viewUsage: true, raiseEscalation: true, exportUsage: true };
    default:
      return NONE;
  }
}

export type NavItem = { view: View; label: string };
export type NavGroup = { label: string | null; items: NavItem[] };
export type Console = { kind: string; name: string; tagline: string; home: View; groups: NavGroup[] };

const item = (view: View, label: string): NavItem => ({ view, label });

/** One console per role: its own name, home page, navigation groups and labels. */
export function consoleFor(role: Role | null | undefined): Console {
  switch (role) {
    case "OWNER":
      return {
        kind: "Owner", name: "Organization console", home: "overview",
        tagline: "Full control of the project: people, agents, approvals, spend, security and insurance.",
        groups: [
          { label: null, items: [item("overview", "Overview")] },
          { label: "Work", items: [item("workspace", "Agent workspace"), item("tasks", "Task board"),
                                   item("approvals", "Approvals"), item("studio", "Studio")] },
          { label: "Organization", items: [item("projects", "Projects"), item("team", "Team & roles"),
                                           item("agents", "Agents")] },
          { label: "Governance", items: [item("usage", "Usage & spend"), item("security", "Security"),
                                         item("feedback", "Feedback"), item("inbox", "Escalations"),
                                         item("insurance", "Insurance")] },
        ],
      };
    case "ADMIN":
      return {
        kind: "Admin", name: "Operations console", home: "overview",
        tagline: "Run delivery: triage tasks, clear the approvals queue, manage the team and agents.",
        groups: [
          { label: null, items: [item("overview", "Overview")] },
          { label: "Delivery", items: [item("tasks", "Task board"), item("approvals", "Approvals queue"),
                                       item("workspace", "Agent workspace"), item("studio", "Studio")] },
          { label: "People", items: [item("team", "Team"), item("agents", "Agents")] },
          { label: "Oversight", items: [item("usage", "Usage"), item("security", "Security"),
                                        item("feedback", "Feedback"), item("inbox", "Escalations"),
                                        item("insurance", "Insurance"), item("projects", "Projects")] },
        ],
      };
    case "MEMBER":
      return {
        kind: "Member", name: "My work", home: "workspace",
        tagline: "Work with agents on your tasks, review plans, and follow your own usage.",
        groups: [
          { label: null, items: [item("workspace", "Agent workspace"), item("overview", "Home"), item("studio", "Studio")] },
          { label: "My work", items: [item("tasks", "My tasks"), item("approvals", "Reviews & plans"),
                                      item("usage", "My usage"), item("feedback", "My feedback"),
                                      item("inbox", "Reports & appeals")] },
          { label: "Project", items: [item("team", "Team directory"), item("agents", "Agents"),
                                      item("projects", "Projects")] },
        ],
      };
    case "REVIEWER":
      return {
        kind: "Reviewer", name: "Review desk", home: "approvals",
        tagline: "Review and approve specs, snapshots and agent changes. You do not start or change work.",
        groups: [
          { label: null, items: [item("approvals", "Review queue"), item("overview", "Home"),
                                 item("workspace", "Task threads"), item("studio", "Designs")] },
          { label: "Work", items: [item("tasks", "Tasks"), item("usage", "Usage"), item("feedback", "My feedback"),
                                   item("inbox", "Reports & appeals")] },
          { label: "Project", items: [item("team", "Team directory"), item("agents", "Agents"),
                                      item("projects", "Projects")] },
        ],
      };
    case "VIEWER":
      return {
        kind: "Viewer", name: "Reports", home: "overview",
        tagline: "Read-only reporting on tasks, delivered artifacts and usage.",
        groups: [
          { label: null, items: [item("overview", "Overview"), item("workspace", "Task threads"), item("studio", "Designs")] },
          { label: "Reports", items: [item("tasks", "Tasks"), item("approvals", "Artifacts & snapshots"),
                                      item("usage", "Usage"), item("feedback", "My feedback"),
                                      item("inbox", "Reports & requests"), item("projects", "Projects")] },
        ],
      };
    default:
      return {
        kind: "Account", name: "Get started", home: "projects",
        tagline: "You are not a member of this project. Connect a repository or accept an invitation.",
        groups: [{ label: null, items: [item("projects", "Projects")] }],
      };
  }
}

/** Who receives what this role raises: VIEWER/MEMBER/REVIEWER -> ADMIN -> OWNER; the owner raises to no one. */
export function escalationTarget(role: Role | null | undefined): "ADMIN" | "OWNER" | null {
  if (role === "VIEWER" || role === "MEMBER" || role === "REVIEWER") return "ADMIN";
  if (role === "ADMIN") return "OWNER";
  return null;
}

export function viewsFor(role: Role | null | undefined): View[] {
  return consoleFor(role).groups.flatMap((group) => group.items.map((entry) => entry.view));
}

export function labelFor(role: Role | null | undefined, view: View): string {
  return consoleFor(role).groups.flatMap((group) => group.items).find((entry) => entry.view === view)?.label ?? view;
}

export function roleSummary(role: Role | null | undefined): string {
  switch (role) {
    case "OWNER": return "Full control: team, agents, approvals, waivers, budgets and claims.";
    case "ADMIN": return "Manage team and agents, approve snapshots and waivers, file insurance claims. Ownership stays with the owner.";
    case "MEMBER": return "Create tasks, accept artifacts, plan and review others' work.";
    case "REVIEWER": return "Review and approve specs, snapshots and agent changes; cannot start work or manage people.";
    case "VIEWER": return "Read-only access to tasks, governance state and usage.";
    default: return "You are not a member of this project.";
  }
}
