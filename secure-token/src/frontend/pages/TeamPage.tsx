import { TeamPanel } from "../components/TeamPanel";
import { capabilities, labelFor, roleSummary } from "../rbac";
import { EmptyState, PageHeader } from "../ui/console";
import { ConsoleProps } from "./context";

/** Members, invitations and (owner only) ownership transfer. Members get a read-only directory. */
export function TeamPage({ session, role, activeProject, onNotify }: ConsoleProps) {
  if (!activeProject || !role) return <EmptyState title="Select a project you belong to." />;
  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title={labelFor(role, "team")}
                  description={capabilities(role).manageTeam ? roleSummary(role) : "Who works on this project and in which role."} />
      <TeamPanel projectId={activeProject.project_id} role={role} currentUserId={session.account.user_id} onNotify={onNotify} />
    </div>
  );
}
