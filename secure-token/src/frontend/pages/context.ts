import { Session } from "../components/AuthGate";
import { Role, View } from "../rbac";
import { Project, Task } from "../types";

/** What every console page receives from the shell. */
export type ConsoleProps = {
  session: Session;
  role: Role | null;
  activeProject: Project | null;
  tasks: Task[];
  activeTask: Task | null;
  onSelectTask: (taskId: string | null) => void;
  onNavigate: (view: View) => void;
  onNotify: (msg: string, isError?: boolean) => void;
};

export type UsageByClass = Record<string, {
  calls: number; input_tokens: number | null; output_tokens: number | null; calls_with_reported_usage: number;
}>;

export type Dashboard = {
  role: Role;
  task_counts: Record<string, number>;
  usage: UsageByClass;
  members?: { membership_id: string; display_name: string; email?: string; role: Role; joined_at?: string }[];
  pending_invitations?: number;
  agents?: number;
  active_agent_grants?: number;
  my_tasks?: { task_id: string; state: string; raw_request: string }[];
  my_usage?: UsageByClass;
};

export const KPI_KEYS = ["task_success_rate", "first_pass_acceptance", "mandatory_critical_pass_rate",
                         "recovery_success", "handoff_rejection_rate", "file_conflict_rate"];

/** Task states grouped into delivery lanes for the board and the overview. */
export const LANES: { key: string; label: string; states: string[] }[] = [
  { key: "intake", label: "Intake", states: ["CREATED", "ANALYZING", "CONTEXT_RETRIEVAL", "CONTEXT_VALIDATION"] },
  { key: "review", label: "In review", states: ["REVIEW_PENDING", "DRAFT", "PENDING", "DOCUMENTS_GENERATED"] },
  { key: "ready", label: "Ready", states: ["APPROVED", "READY_FOR_EXECUTION"] },
  { key: "progress", label: "In progress", states: [] },
  { key: "done", label: "Done", states: ["COMPLETED", "ACCEPTED", "EVALUATED", "SUCCEEDED"] },
  { key: "blocked", label: "Blocked", states: ["FAILED", "REJECTED", "BLOCKED", "CANCELLED"] },
];

export function laneOf(state: string): string {
  return LANES.find((lane) => lane.states.includes(state))?.key ?? "progress";
}

export function totalTokens(usage: UsageByClass | undefined): { calls: number; tokens: number | null } {
  let calls = 0;
  let tokens: number | null = null;
  for (const entry of Object.values(usage ?? {})) {
    calls += entry.calls;
    if (entry.input_tokens !== null || entry.output_tokens !== null) {
      tokens = (tokens ?? 0) + (entry.input_tokens ?? 0) + (entry.output_tokens ?? 0);
    }
  }
  return { calls, tokens };
}
