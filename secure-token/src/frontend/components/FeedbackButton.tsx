import { FormEvent, useState } from "react";
import { api } from "../api";

export type FeedbackTarget = {
  targetType: "CHAT_REPLY" | "SPEC" | "DOCUMENT" | "PLAN_TASK" | "AGENT_STEP" | "TASK";
  targetId?: string | null;
  taskId?: string | null;
  projectId: string;
  modelCallId?: string | null;
  agentRunId?: string | null;
  planTaskId?: string | null;
};

const CATEGORIES: [string, string][] = [
  ["WRONG", "Wrong or misleading"], ["INCOMPLETE", "Incomplete"], ["BROKE_SOMETHING", "Broke something"],
  ["TOO_SLOW", "Too slow or too costly"], ["UNSAFE", "Unsafe"], ["OTHER", "Other"],
];

/** "Not satisfied" on any agent output. Every project member, viewers included, may use it; a reason is required. */
export function FeedbackButton({ target, onDone }: { target: FeedbackTarget; onDone?: (message: string) => void }) {
  const [open, setOpen] = useState(false);
  const [sent, setSent] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const submit = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    setBusy(true);
    setError(null);
    const body = JSON.stringify({
      target_type: target.targetType, target_id: target.targetId ?? null, category: form.get("category"),
      severity: form.get("severity"), reason: String(form.get("reason") || "").trim(),
      model_call_id: target.modelCallId ?? null, agent_run_id: target.agentRunId ?? null,
      plan_task_id: target.planTaskId ?? null,
    });
    try {
      await api(target.taskId ? `/api/v1/tasks/${target.taskId}/feedback`
                              : `/api/v1/projects/${target.projectId}/conversation-feedback`, { method: "POST", body });
      setSent(true);
      setOpen(false);
      onDone?.("Thanks: your feedback was recorded for the project owner and admins.");
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not send feedback");
    } finally {
      setBusy(false);
    }
  };

  if (sent) return <span className="feedback-sent muted-text">👎 Feedback sent</span>;
  return (
    <span className="feedback">
      <button type="button" className="btn-link feedback-toggle" aria-expanded={open} onClick={() => setOpen((o) => !o)}
              title="Mark this output as not satisfactory">👎 Not satisfied</button>
      {open && (
        <form className="feedback-form" onSubmit={submit}>
          <div className="field-row">
            <select className="field" name="category" aria-label="What was wrong" defaultValue="WRONG">
              {CATEGORIES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
            </select>
            <select className="field" name="severity" aria-label="How serious" defaultValue="MEDIUM">
              <option value="LOW">Minor</option><option value="MEDIUM">Moderate</option><option value="HIGH">Serious</option>
            </select>
          </div>
          <textarea className="field" name="reason" rows={2} required minLength={3}
                    placeholder="What was wrong, and what did you expect?" aria-label="Reason" />
          {error && <p className="error-text">{error}</p>}
          <div className="btn-row">
            <button type="submit" className="btn-primary" disabled={busy}>{busy ? "Sending..." : "Send feedback"}</button>
            <button type="button" className="btn-secondary" onClick={() => setOpen(false)}>Cancel</button>
          </div>
        </form>
      )}
    </span>
  );
}
