import { MarkdownPreview } from "./MarkdownPreview";
import { FeedbackButton } from "./FeedbackButton";
import { SparkleIcon } from "./Icons";

export type ChatMessage = { id: string; role: "user" | "assistant"; text: string; model?: string | null;
                            modelCallId?: string | null; taskId?: string | null };

/** Animated "working" indicator: three pulsing dots plus an indeterminate bar, announced to screen readers. */
export function WorkingIndicator({ label, detail }: { label: string; detail?: string }) {
  return (
    <div className="assistant-row working-row" role="status" aria-live="polite">
      <div className="assistant-avatar working-avatar"><SparkleIcon size={16} /></div>
      <div className="assistant-card">
        <div className="working-head">
          <span className="typing-dots" aria-hidden="true"><span /><span /><span /></span>
          <span className="card-title">{label}</span>
        </div>
        {detail && <p className="muted-text">{detail}</p>}
        <div className="progress-indeterminate" aria-hidden="true"><span /></div>
      </div>
    </div>
  );
}

/** Plain conversational turns (greetings, questions, progress checks): rendered as chat, not as documents. */
export function ChatThread({ messages, waiting, projectId }: { messages: ChatMessage[]; waiting: boolean;
                                                               projectId?: string | null }) {
  if (messages.length === 0 && !waiting) return null;
  return (
    <div className="copilot-container chat-thread" aria-label="Conversation">
      {messages.map((message) => message.role === "user" ? (
        <div key={message.id} className="copilot-turn">
          <div className="user-bubble-row"><div className="user-bubble"><p>{message.text}</p></div></div>
        </div>
      ) : (
        <div key={message.id} className="copilot-turn">
          <div className="assistant-row">
            <div className="assistant-avatar"><SparkleIcon size={16} /></div>
            <div className="assistant-card chat-reply">
              <div className="chat-text"><MarkdownPreview markdown={message.text} /></div>
              <div className="chat-meta">
                {message.model && <span className="chat-model">{message.model}</span>}
                {projectId && message.model !== "Secure Token" && (
                  <FeedbackButton target={{ targetType: "CHAT_REPLY", targetId: message.modelCallId ?? message.id,
                                            taskId: message.taskId ?? null, projectId,
                                            modelCallId: message.modelCallId ?? null }} />
                )}
              </div>
            </div>
          </div>
        </div>
      ))}
      {waiting && <WorkingIndicator label="Thinking..." />}
    </div>
  );
}
