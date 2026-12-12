import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { FeedbackButton } from "./FeedbackButton";

type Action = { tool: string; target: string; status: string | null; result: string };
type FeedItem = {
  at: string; type: string; plan_task_id: string; step_title: string; role: string;
  from: string | null; to: string | null; reason: string | null;
  step?: number; summary?: string; actions?: Action[]; done?: boolean;
  model?: string | null; latency_ms?: number | null; tokens?: { input: number | null; output: number | null } | null;
  tool?: string; status?: string; evidence?: Record<string, unknown>;
};
type Step = { plan_task_id: string; title: string; role: string; state: string };
type Feed = { items: FeedItem[]; cursor: string | null; active: boolean; steps_total: number; steps_done: number;
              steps?: Step[] };

const DONE = new Set(["SUCCEEDED", "FAILED", "CANCELLED", "SKIPPED"]);

/** Live view of what the agents are doing for one task, like a coding agent's transcript: each step's reasoning
 *  summary, the tools it called and on what, the results, verification and the merge. Streams over SSE and falls
 *  back to polling. Read-only; the server decides what is shown (redacted, no file contents). */
export function AgentFeed({ taskId, projectId, refreshKey = 0 }:
  { taskId: string; projectId: string; refreshKey?: number }) {
  const [items, setItems] = useState<FeedItem[]>([]);
  const [steps, setSteps] = useState<Step[]>([]);
  const [active, setActive] = useState(false);
  const [progress, setProgress] = useState({ done: 0, total: 0 });
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const cursor = useRef<string | null>(null);
  const [elapsed, setElapsed] = useState(0);
  const [stopping, setStopping] = useState(false);
  const pokeRef = useRef<() => void>(() => undefined);

  const stopAgents = async () => {
    setStopping(true);
    try {
      await api(`/api/v1/tasks/${taskId}/stop`, { method: "POST" });
      pokeRef.current();
    } finally {
      setStopping(false);
    }
  };

  useEffect(() => {
    // Mounted per task (key={taskId}), so state starts empty for each task.
    cursor.current = null;
    let closed = false;
    let source: EventSource | null = null;
    let timer: number | undefined;
    const active = { current: false };

    const apply = (feed: Feed) => {
      if (feed.items.length) setItems((old) => [...old, ...feed.items]);
      cursor.current = feed.cursor;
      active.current = feed.active;
      setActive(feed.active);
      setProgress({ done: feed.steps_done, total: feed.steps_total });
      if (feed.steps) setSteps(feed.steps);
    };
    const poll = async () => {
      if (closed) return;
      try {
        const query = cursor.current ? `?after=${encodeURIComponent(cursor.current)}` : "";
        apply(await api<Feed>(`/api/v1/tasks/${taskId}/agent-feed${query}`));
      } catch { /* transient: try again */ }
      // Quiet tasks are still checked (every 5 s): a step started later, e.g. by @agent, then shows up.
      timer = window.setTimeout(poll, active.current ? 2000 : 5000);
    };
    pokeRef.current = () => { window.clearTimeout(timer); void poll(); };
    // First load gives the full history and step list; then stream new items.
    api<Feed>(`/api/v1/tasks/${taskId}/agent-feed`).then((feed) => {
      if (closed) return;
      apply(feed);
      if (typeof EventSource === "undefined") { void poll(); return; }
      const query = cursor.current ? `?after=${encodeURIComponent(cursor.current)}` : "";
      source = new EventSource(`/api/v1/tasks/${taskId}/agent-feed/stream${query}`, { withCredentials: true });
      source.addEventListener("feed", (e) => apply(JSON.parse((e as MessageEvent).data) as Feed));
      source.addEventListener("end", () => { source?.close(); source = null; void poll(); });
      source.onerror = () => { source?.close(); source = null; void poll(); };
    }).catch(() => void poll());
    const tick = window.setInterval(() => setElapsed((seconds) => seconds + 1), 1000);
    return () => { closed = true; source?.close(); window.clearTimeout(timer); window.clearInterval(tick); };
  }, [taskId]);

  // A new agent run was requested from the composer: look now instead of waiting for the next check.
  useEffect(() => { if (refreshKey) pokeRef.current(); }, [refreshKey]);

  if (items.length === 0 && steps.length === 0) return null;
  const tokens = items.reduce((sum, i) => sum + (i.tokens?.input ?? 0) + (i.tokens?.output ?? 0), 0);
  const pct = progress.total ? Math.round((progress.done / progress.total) * 100) : 0;

  return (
    <section className="agent-feed" aria-label="Agent activity" aria-live="polite">
      <header className="agent-feed-head">
        <strong>{active ? <><span className="spinner" aria-hidden /> Agents working</> : "Agent activity"}</strong>
        <span className="muted-text">
          {progress.done}/{progress.total} steps · {tokens.toLocaleString()} tokens reported
          {active ? ` · ${elapsed}s` : ""}
        </span>
        {active && (
          <button type="button" className="btn-danger btn-sm" disabled={stopping} onClick={() => void stopAgents()}
                  title="Stop every running step on this task; an in-flight model call is abandoned">
            {stopping ? "Stopping..." : "Stop agents"}
          </button>
        )}
      </header>
      <div className="progress-bar" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div className={`progress-fill${active ? " live" : ""}`} style={{ width: `${Math.max(pct, active ? 4 : 0)}%` }} />
      </div>
      {steps.length > 0 && (
        <ol className="feed-steps">
          {steps.map((s) => (
            <li key={s.plan_task_id} className={`feed-step state-${s.state.toLowerCase()}`}>
              <span className="badge">{s.role}</span> {s.title}
              <span className="muted-text"> · {DONE.has(s.state) ? s.state.toLowerCase() : s.state === "PLANNED" ? "waiting" : "running"}</span>
              {!DONE.has(s.state) && s.state !== "PLANNED" && <span className="spinner small" aria-hidden />}
            </li>
          ))}
        </ol>
      )}
      <ul className="feed-items">
        {items.map((item, index) => {
          const key = `${item.at}-${index}`;
          if (item.type === "AGENT_STEP") {
            const expanded = open[key] ?? index === items.length - 1;
            return (
              <li key={key} className="feed-thought">
                <button type="button" className="feed-thought-head" aria-expanded={expanded}
                        onClick={() => setOpen((o) => ({ ...o, [key]: !expanded }))}>
                  <span className="feed-icon" aria-hidden>💭</span>
                  <span><strong>{item.role}</strong> · {item.step_title} · step {(item.step ?? 0) + 1}</span>
                  <span className="muted-text">{item.model ?? ""}{item.latency_ms ? ` · ${(item.latency_ms / 1000).toFixed(1)}s` : ""}</span>
                </button>
                {expanded && (
                  <div className="feed-thought-body">
                    {item.summary && <p className="feed-summary">{item.summary}</p>}
                    <FeedbackButton target={{ targetType: "AGENT_STEP", targetId: `${item.plan_task_id}:${item.step ?? 0}`,
                                              taskId, projectId, planTaskId: item.plan_task_id }} />
                    {(item.actions ?? []).map((a, i) => (
                      <div key={i} className="feed-action">
                        <span aria-hidden>🔧</span> <code>{a.tool}</code> {a.target && <code className="muted">{a.target}</code>}
                        <span className={`badge ${a.status === "SUCCESS" ? "success" : a.status ? "danger" : ""}`}>{a.status ?? "…"}</span>
                        {a.result && <pre className="feed-result">{a.result}</pre>}
                      </div>
                    ))}
                  </div>
                )}
              </li>
            );
          }
          if (item.type === "TOOL_CALL") return null; // shown inside the agent step that made it
          return (
            <li key={key} className="feed-event">
              <span className="feed-icon" aria-hidden>{item.to === "SUCCEEDED" ? "✅" : item.to === "FAILED" ? "❌" : "•"}</span>
              <span><strong>{item.step_title}</strong> {item.from ? `${item.from} → ` : ""}{item.to ?? item.type.toLowerCase()}</span>
              {item.reason && <span className="muted-text"> — {item.reason}</span>}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
