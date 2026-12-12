import { PoolClaimPanel } from "../components/PoolClaimPanel";
import { capabilities } from "../rbac";
import { EmptyState, PageHeader, Section } from "../ui/console";
import { ConsoleProps } from "./context";

/** Simulated insurance pool (spec 16). Claims are filed by project OWNERs and ADMINs on behalf of the project; pool
 *  administration lives in the separate provider portal (/provider) with its own sign-in and roles. */
export function InsurancePage({ session, role, activeProject, activeTask, tasks, onNotify }: ConsoleProps) {
  if (!activeProject) return <EmptyState title="Select a project you belong to." />;
  const can = capabilities(role);
  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title="Insurance"
                  description={<>
                    {can.fileClaim
                      ? "File a claim for a finished task: pick it, say why, choose what evidence to include, preview exactly what is sent, then sign and send."
                      : "Claims are filed by project owners and admins. You can follow claims about your tasks here."}
                    {" "}Provider staff use the <a href="/provider">provider portal</a>.
                  </>}
                  actions={<span className="badge warn">SIMULATION</span>} />
      <Section title="Claims">
        <PoolClaimPanel session={session} activeProject={activeProject} activeTask={activeTask} tasks={tasks}
                        onNotify={onNotify} />
      </Section>
    </div>
  );
}
