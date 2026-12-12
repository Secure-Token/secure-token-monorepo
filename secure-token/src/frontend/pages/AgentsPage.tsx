import { FormEvent, useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { capabilities, labelFor, Role } from "../rbac";
import { DataTable, EmptyState, PageHeader, Section, StatusBadge } from "../ui/console";
import { ConsoleProps } from "./context";

type Agent = { agent_id: string; agent_name: string; agent_type: string; status: string; custom?: boolean;
               instructions?: string | null };

const MAX_INSTRUCTIONS = 20000;

/** Read an uploaded .md file as the agent's instructions (the server checks size and refuses secrets). */
async function readInstructions(file: File | null): Promise<string | null> {
  if (!file || file.size === 0) return null;
  if (!/\.(md|markdown|txt)$/i.test(file.name)) throw new Error("Upload a .md (or .txt) file");
  if (file.size > MAX_INSTRUCTIONS * 4) throw new Error("The instructions file is too large (20,000 characters max)");
  return (await file.text()).slice(0, MAX_INSTRUCTIONS);
}
type Grant = {
  grant_id: string; agent_id: string; allowed_tools: string[]; model_classes: string[];
  max_calls: number | null; expires_at: string; revoked_at: string | null; grant_version: number;
};

const AGENT_TYPES = ["CONTEXT_CURATOR", "PLANNER", "IMPLEMENTER", "TESTER", "REVIEWER", "DOC_GENERATOR"];

/** Agents and their least-privilege grants (spec 02/09). Grants are short-lived; the server enforces every rule. */
export function AgentsSection({ projectId, role, onNotify }: { projectId: string; role: Role; onNotify: ConsoleProps["onNotify"] }) {
  const can = capabilities(role);
  const [agents, setAgents] = useState<Agent[]>([]);
  const [grants, setGrants] = useState<Grant[]>([]);

  const load = useCallback(async () => {
    if (!can.viewAgents) return;
    try {
      setAgents(await api<Agent[]>(`/api/v1/projects/${projectId}/agents`));
      setGrants(can.manageAgents ? await api<Grant[]>(`/api/v1/projects/${projectId}/agent-grants`) : []);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Unable to load agents", true);
    }
  }, [projectId, can.viewAgents, can.manageAgents, onNotify]);

  useEffect(() => {
    const timer = window.setTimeout(() => void load(), 0);
    return () => window.clearTimeout(timer);
  }, [load]);

  const createAgent = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const element = event.currentTarget;
    const form = new FormData(element);
    try {
      const fromFile = await readInstructions(form.get("instructions_file") as File | null);
      const typed = String(form.get("instructions") ?? "").trim();
      const instructions = [typed, fromFile ?? ""].filter(Boolean).join("\n\n") || null;
      await api(`/api/v1/projects/${projectId}/agents`, {
        method: "POST", body: JSON.stringify({ agent_name: form.get("agent_name"), agent_type: form.get("agent_type"),
                                              instructions }),
      });
      onNotify(instructions ? "Custom agent created. It is preferred for its role and follows your instructions."
        : "Agent created");
      element.reset();
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Agent creation failed", true);
    }
  };

  const grant = async (agentId: string) => {
    try {
      await api(`/api/v1/projects/${projectId}/agent-grants`, {
        method: "POST", body: JSON.stringify({ agent_id: agentId, model_classes: ["LOCAL"], expires_in_minutes: 120 }),
      });
      onNotify("Grant issued for 120 minutes (local models only)");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Grant failed", true);
    }
  };

  const revoke = async (grantId: string) => {
    try {
      await api(`/api/v1/projects/${projectId}/agent-grants/${grantId}/revoke`, { method: "POST" });
      onNotify("Grant revoked");
      await load();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Revoke failed", true);
    }
  };

  if (!can.viewAgents) {
    return (
      <Section title="Agents">
        <p className="muted-text">Agent identities are visible to project members.</p>
      </Section>
    );
  }

  const liveGrants = (agentId: string) => grants.filter((g) => g.agent_id === agentId && !g.revoked_at);
  return (
    <Section title="Agents" badge={agents.length} label="Agents">
      <DataTable label="Agent list" rows={agents} rowKey={(a) => a.agent_id}
                 empty="No agents. Plans assign work to members until agents exist."
                 columns={[
                   { key: "name", header: "Agent", primary: true, render: (a) => (
                     <span>{a.agent_name}{a.custom && <span className="badge" title="Follows custom instructions"> custom</span>}</span>) },
                   { key: "type", header: "Role", render: (a) => <span className="badge">{a.agent_type.replace(/_/g, " ")}</span> },
                   { key: "status", header: "Status", render: (a) => <StatusBadge status={a.status} /> },
                   ...(can.manageAgents ? [{
                     key: "grant", header: "Access grant", render: (a: Agent) => {
                       const live = liveGrants(a.agent_id);
                       return live.length === 0 ? (
                         <button type="button" className="btn-secondary" onClick={() => void grant(a.agent_id)}>Issue grant</button>
                       ) : live.map((g) => (
                         <div key={g.grant_id} className="btn-row">
                           <span className="muted-text">
                             v{g.grant_version} · {g.model_classes.join("/") || "no models"} · until {new Date(g.expires_at).toLocaleTimeString()}
                           </span>
                           <button type="button" className="btn-danger" onClick={() => void revoke(g.grant_id)}>Revoke</button>
                         </div>
                       ));
                     },
                   }] : []),
                 ]} />
      {can.manageAgents && agents.some((a) => a.custom) && (
        <div className="drawer-section">
          <h3>Custom instructions</h3>
          {agents.filter((a) => a.custom).map((a) => (
            <details key={a.agent_id}>
              <summary>{a.agent_name} · {a.agent_type.replace(/_/g, " ").toLowerCase()}</summary>
              <form className="inline-form" onSubmit={(event) => {
                event.preventDefault();
                const text = String(new FormData(event.currentTarget).get("instructions") ?? "");
                void api(`/api/v1/projects/${projectId}/agents/${a.agent_id}/instructions`, {
                  method: "PUT", body: JSON.stringify({ instructions: text }) })
                  .then(() => { onNotify("Instructions saved"); return load(); })
                  .catch((err) => onNotify(err instanceof Error ? err.message : "Saving failed", true));
              }}>
                <textarea className="field" name="instructions" rows={6} maxLength={MAX_INSTRUCTIONS}
                          defaultValue={a.instructions ?? ""} aria-label={`Instructions for ${a.agent_name}`} />
                <div className="btn-row">
                  <button type="submit" className="btn-secondary btn-sm">Save instructions</button>
                  <button type="button" className="btn-danger btn-sm" onClick={() => {
                    if (!window.confirm(`Delete the custom agent ${a.agent_name}? Its open grants are revoked; its past runs stay in the history.`)) return;
                    void api(`/api/v1/projects/${projectId}/agents/${a.agent_id}`, { method: "DELETE" })
                      .then(() => { onNotify(`${a.agent_name} deleted`); return load(); })
                      .catch((err) => onNotify(err instanceof Error ? err.message : "Delete failed", true));
                  }}>Delete agent</button>
                </div>
                <p className="field-hint">Tag it in a task's thread as <code>@agent:{a.agent_name.replace(/ /g, "-")}</code>.</p>
              </form>
            </details>
          ))}
        </div>
      )}
      {can.manageAgents && (
        <form className="inline-form" onSubmit={(event) => void createAgent(event)}>
          <div className="field-row">
            <input className="field" name="agent_name" placeholder="Agent name" aria-label="Agent name" required />
            <select className="field" name="agent_type" aria-label="Agent type" defaultValue="IMPLEMENTER">
              {AGENT_TYPES.map((t) => <option key={t} value={t}>{t}</option>)}
            </select>
          </div>
          <textarea className="field" name="instructions" rows={4} maxLength={MAX_INSTRUCTIONS}
                    aria-label="Agent instructions"
                    placeholder={"Optional: how this agent should work. For example:\n- Follow our style guide: small functions, type hints\n- Always add a test for every fix"} />
          <div className="field-row">
            <label className="muted-text">Or upload instructions (.md)
              <input type="file" name="instructions_file" accept=".md,.markdown,.txt" aria-label="Instructions file" />
            </label>
            <button type="submit" className="btn-primary">Create agent</button>
          </div>
          <p className="muted-text">Instructions guide how the agent works. They never give it more tools, files or budget
            than its role and grant allow. Do not put keys or passwords in them.</p>
        </form>
      )}
    </Section>
  );
}

/** Agents and their least-privilege grants (spec 02/09). Owners/admins manage them; members see who is working. */
export function AgentsPage({ role, activeProject, onNotify }: ConsoleProps) {
  if (!activeProject || !role) return <EmptyState title="Select a project you belong to." />;
  return (
    <div className="copilot-container">
      <PageHeader eyebrow={activeProject.name} title={labelFor(role, "agents")}
                  description={capabilities(role).manageAgents
                    ? "Create agent identities and issue short-lived, local-model grants. Revoke at any time."
                    : "The agents that can be assigned work in this project."} />
      <AgentsSection projectId={activeProject.project_id} role={role} onNotify={onNotify} />
    </div>
  );
}
