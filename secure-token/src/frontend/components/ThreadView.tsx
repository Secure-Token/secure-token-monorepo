import { useCallback, useEffect, useRef, useState, type ReactNode } from "react";
import { api } from "../api";
import { DATA_CHANGED } from "../live";
import { FeedbackButton } from "./FeedbackButton";
import { SparkleIcon } from "./Icons";
import { MarkdownPreview } from "./MarkdownPreview";
import { WorkingIndicator } from "./ChatThread";

export type TaskCardData = {
  task_id: string; title: string; kind: string | null; state: string; label: string; percent: number;
  steps_total: number; steps_done: number; active: boolean; needs_user: boolean; open_questions: number;
  /** Plain answer to "did the agents actually do it?" (committed changes, running step N of M, failed at ...). */
  execution?: string;
};
type ThreadMessage = {
  message_id: string; seq: number; role: "user" | "assistant" | "event"; text: string; task_id: string | null;
  model_call_id: string | null; meta: Record<string, unknown>; created_at: string; card?: TaskCardData;
};
export type ThreadData = { conversation_id: string; kind: "WORKSPACE" | "TASK"; task_id: string | null;
                           messages: ThreadMessage[]; cursor: number; cards: Record<string, TaskCardData>;
                           progress?: TaskCardData };

/** One task's progress inside a thread: title, phase, live bar, and a link to the task's own thread. */
export function TaskCard({ card, onOpen, open = false }: { card: TaskCardData; onOpen?: (taskId: string) => void;
                                                          open?: boolean }) {
  const tone = card.state.includes("FAIL") ? "danger" : card.needs_user ? "warning" : card.percent >= 100 ? "success" : "info";
  return (
    <div className={`task-card tone-${tone}${open ? " is-open" : ""}`} role="group" aria-label={`Task: ${card.title}`}>
      <div className="task-card-head">
        <span className="task-card-title">{card.title}</span>
        {card.kind && <span className="badge">{card.kind.toLowerCase()}</span>}
      </div>
      <div className="task-card-status">
        {card.active && <span className="spinner" aria-hidden="true" />}
        <span>{card.label}</span>
        {card.steps_total > 0 && <span className="muted-text">· {card.steps_done}/{card.steps_total} steps</span>}
      </div>
      <div className="progress-bar" role="progressbar" aria-valuemin={0} aria-valuemax={100} aria-valuenow={card.percent}>
        <div className={`progress-fill${card.active ? " live" : ""}`} style={{ width: `${Math.max(4, card.percent)}%` }} />
      </div>
      {card.execution && <div className="task-card-outcome">{card.execution}</div>}
      {onOpen && (
        <button type="button" className="btn-secondary btn-sm" onClick={() => onOpen(card.task_id)} disabled={open}>
          {open ? "Open beside" : card.needs_user ? "Open and answer" : "Open thread"}
        </button>
      )}
    </div>
  );
}

type Props = {
  projectId: string;
  taskId?: string | null;
  refreshKey?: number;
  pendingText?: string | null;
  onOpenTask?: (taskId: string) => void;
  onProgress?: (progress: TaskCardData | null) => void;
  emptyState?: ReactNode;
  /** The task whose thread is open beside this one (its card is marked). */
  activeTaskId?: string | null;
  /** Shown right after the latest message the person sent (the folded agent activity in a task thread). */
  activityToggle?: ReactNode;
};

type ChangedFile = { path: string; status: string; added: number; removed: number; diff: string };

/** Proof of execution: what the agents changed in the repository, the check that ran and the commit. */
function ChangesCard({ message }: { message: ThreadMessage }) {
  const files = (message.meta.files as ChangedFile[] | undefined) ?? [];
  const git = message.meta.git as { branch: string; commit: string } | null | undefined;
  return (
    <div className="changes-card">
      <MarkdownPreview markdown={message.text} />
      {files.map((file) => (
        <details key={file.path} className="diff-file">
          <summary><code>{file.path}</code> <span className="diff-add">+{file.added}</span>{" "}
            <span className="diff-del">−{file.removed}</span> <span className="muted-text">{file.status}</span></summary>
          <pre className="code-block diff-block">{file.diff || "(no text diff)"}</pre>
        </details>
      ))}
      {git && <p className="muted-text">Open the repository in your editor and check out <code>{git.branch}</code> to see
        the commit.</p>}
    </div>
  );
}

/** A stored chat thread (the workspace thread, or one task's thread), refreshed while work is running. */
export function ThreadView({ projectId, taskId, refreshKey = 0, pendingText, onOpenTask, onProgress, emptyState,
                             activeTaskId = null, activityToggle }: Props) {
  const [data, setData] = useState<ThreadData | null>(null);
  const [error, setError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement | null>(null);
  const lastSeq = useRef(0);
  const path = taskId ? `/api/v1/tasks/${taskId}/messages` : `/api/v1/projects/${projectId}/messages`;

  const load = useCallback(async () => {
    try {
      const next = await api<ThreadData>(path);
      setData(next);
      setError(null);
      onProgress?.(next.progress ?? null);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Could not load the conversation");
    }
  }, [path, onProgress]);

  useEffect(() => {
    const first = setTimeout(() => { void load(); }, 0);
    return () => clearTimeout(first);
  }, [load, refreshKey]);

  const running = !!data && (Object.values(data.cards).some((c) => c.active) || !!data.progress?.active);
  useEffect(() => {
    // poll quickly while a task card is moving, slowly otherwise; pause while the tab is hidden
    const timer = setInterval(() => { if (document.visibilityState === "visible") void load(); }, running ? 2000 : 6000);
    const onChange = () => { void load(); };
    window.addEventListener(DATA_CHANGED, onChange);
    return () => { clearInterval(timer); window.removeEventListener(DATA_CHANGED, onChange); };
  }, [load, running]);

  const count = data?.messages.length ?? 0;
  useEffect(() => {
    const seq = data?.messages.at(-1)?.seq ?? 0;
    if ((seq > lastSeq.current || pendingText) && endRef.current?.scrollIntoView) {
      endRef.current.scrollIntoView({ behavior: "smooth", block: "end" });
    }
    lastSeq.current = seq;
  }, [count, data, pendingText]);

  if (!data && !error) return <WorkingIndicator label="Loading the conversation..." />;
  if (data && data.messages.length === 0 && !pendingText && emptyState) return <>{emptyState}</>;
  const lastUser = data ? data.messages.map((m) => m.role).lastIndexOf("user") : -1;

  return (
    <div className="copilot-container chat-thread" aria-label={taskId ? "Task conversation" : "Workspace conversation"}>
      {error && <p className="error-text" role="alert">{error}</p>}
      {data?.messages.map((message, index) => {
        const card = message.task_id ? data.cards[message.task_id] ?? message.card : undefined;
        if (message.role === "user") {
          const comment = message.meta.kind === "review_comment";
          return (
            <div key={message.message_id} className="copilot-turn">
              <div className="user-bubble-row">
                <div className={`user-bubble${comment ? " review-comment" : ""}`}>
                  {comment && <div className="bubble-label">Review comment</div>}
                  <p>{message.text}</p>
                </div>
              </div>
              {index === lastUser && activityToggle}
            </div>
          );
        }
        if (message.role === "event") {
          return (
            <div key={message.message_id} className="copilot-turn thread-event">
              {card && message.meta.card ? <TaskCard card={card} onOpen={onOpenTask} open={card.task_id === activeTaskId} /> : (
                <button type="button" className="thread-note" disabled={!message.task_id || !onOpenTask}
                        onClick={() => message.task_id && onOpenTask?.(message.task_id)}>
                  <MarkdownPreview markdown={message.text} />
                </button>
              )}
            </div>
          );
        }
        const kind = String(message.meta.kind ?? "");
        if (kind === "changes") {
          return (
            <div key={message.message_id} className="copilot-turn">
              <div className="assistant-row">
                <div className="assistant-avatar"><SparkleIcon size={16} /></div>
                <div className="assistant-card chat-reply changes-message"><ChangesCard message={message} /></div>
              </div>
            </div>
          );
        }
        return (
          <div key={message.message_id} className="copilot-turn">
            <div className="assistant-row">
              <div className="assistant-avatar"><SparkleIcon size={16} /></div>
              <div className={`assistant-card chat-reply${kind === "spec" ? " spec-message" : ""}${kind === "error" ? " error-message" : ""}`}>
                {kind === "spec" && <div className="card-title">Spec ready for review</div>}
                {kind === "questions" && <div className="card-title">A few questions</div>}
                <MarkdownPreview markdown={message.text} />
                <div className="chat-meta">
                  {typeof message.meta.model === "string" && <span className="chat-model">{message.meta.model}</span>}
                  {message.model_call_id && (
                    <FeedbackButton target={{ targetType: "CHAT_REPLY", targetId: message.model_call_id,
                                              taskId: message.task_id, projectId,
                                              modelCallId: message.model_call_id }} />
                  )}
                </div>
              </div>
            </div>
          </div>
        );
      })}
      {lastUser < 0 && activityToggle}
      {pendingText && (
        <>
          <div className="copilot-turn">
            <div className="user-bubble-row"><div className="user-bubble"><p>{pendingText}</p></div></div>
          </div>
          <WorkingIndicator label="Thinking..." />
        </>
      )}
      <div ref={endRef} />
    </div>
  );
}
