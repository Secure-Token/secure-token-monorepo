import { RequirementsReview } from "../types";
import { MarkdownDocument } from "./MarkdownDocument";
import { EvaluationChecksEditor } from "./EvaluationChecksEditor";
import { CheckDraft, validateDrafts } from "./evaluationChecks";

export type ReviewSaveState = "saved" | "dirty" | "saving" | "error";

type Props = {
  review: RequirementsReview | null;
  history: RequirementsReview[];
  markdown: string;
  tab: "edit" | "preview";
  saveState: ReviewSaveState;
  loading: boolean;
  error: string | null;
  onChange: (value: string) => void;
  onChangeTab: (tab: "edit" | "preview") => void;
  onSave: () => void;
  onAccept: () => void;
  onRetry: () => void;
  /** AC-01 evaluation checks. The parent should mark the review dirty when onChangeChecks fires. */
  checks?: CheckDraft[];
  onChangeChecks?: (checks: CheckDraft[]) => void;
};

function versionLabel(review: RequirementsReview): string {
  return `v1.${review.version_no - 1}`;
}

export function RequirementsReviewPanel({
  review, history, markdown, tab, saveState, loading, error,
  onChange, onChangeTab, onSave, onAccept, onRetry, checks, onChangeChecks,
}: Props) {
  const accepted = review?.state === "ACCEPTED";
  const checksError = checks && !accepted ? validateDrafts(checks) : null;
  const stateLabel = saveState === "saving" ? "Saving and reevaluating…"
    : saveState === "dirty" ? "Unsaved edits"
      : saveState === "error" ? "Save failed"
        : "Saved";

  return (
    <section className="requirements-review-document" aria-label="Requirements review document">
      <div className="review-document-toolbar">
        <div>
          <p className="review-eyebrow">REQUIREMENTS REVIEW</p>
          <h2>{String(review?.review_json.title || "Requirements review")}</h2>
          {review && <div className="review-meta-row">
            <span className={`badge ${accepted ? "ok" : "warn"}`}>{versionLabel(review)} · {review.state}</span>
            <span className={`review-save-state ${saveState}`}>{stateLabel}</span>
            <span className="muted-text">{review.model_id}</span>
          </div>}
        </div>
        {review && <div className="review-view-switch" role="tablist" aria-label="Review document view">
          <button type="button" role="tab" aria-selected={tab === "edit"} className={tab === "edit" ? "active" : ""} onClick={() => onChangeTab("edit")}>Edit</button>
          <button type="button" role="tab" aria-selected={tab === "preview"} className={tab === "preview" ? "active" : ""} onClick={() => onChangeTab("preview")}>Preview</button>
        </div>}
      </div>

      {loading && <div className="review-progress" role="status">
        <span className="review-progress-indicator" />
        <div><strong>Analyzing request and connected repository</strong><span>Checking the captured files, then asking Qwen to prepare the review.</span></div>
      </div>}
      {error && <div className="review-error" role="alert"><span>{error}</span><button type="button" className="btn-secondary" onClick={onRetry}>Retry analysis</button></div>}
      {!loading && review && <>
        <p className="review-document-intro">Review the requested scope and recommendations before Secure Token generates the project documents. Presnapshot details remain private.</p>
        <div className="review-document-body">
          {tab === "edit" && !accepted
            ? <textarea className="review-markdown-editor" aria-label="Editable Markdown requirements review" value={markdown} onChange={(event) => onChange(event.target.value)} spellCheck />
            : <div className="review-markdown-preview" aria-label="Requirements review preview"><MarkdownDocument markdown={markdown || review.document_markdown} /></div>}
        </div>
        {checks && <div className="review-document-checks">
          <EvaluationChecksEditor drafts={checks} readOnly={accepted || !onChangeChecks} onChange={(next) => onChangeChecks?.(next)} />
        </div>}
        <div className="review-document-footer">
          <span className="muted-text">{tab === "edit" && !accepted ? "Markdown supported · edits are reevaluated into a new version" : "Formatted Markdown preview"}</span>
          {!accepted && <div className="btn-row">
            <button type="button" className="btn-secondary" disabled={(saveState !== "dirty" && saveState !== "error") || Boolean(checksError)} onClick={onSave}>{saveState === "saving" ? "Reevaluating…" : saveState === "error" ? "Retry save and reevaluate" : "Save edits and reevaluate"}</button>
            <button type="button" className="btn-primary" disabled={saveState !== "saved"} onClick={onAccept}>Accept requirements</button>
          </div>}
        </div>
      </>}
      {!loading && !error && !review && <p className="muted-text">Requirements review is not available.</p>}

      {history.length > 1 && <details className="review-history">
        <summary>Revision history <span>{history.length} versions</span></summary>
        <ol>{[...history].reverse().map((entry) => <li key={entry.review_id}>
          <details>
            <summary><strong>{versionLabel(entry)}</strong><span className={`badge ${entry.state === "ACCEPTED" ? "ok" : "accent"}`}>{entry.state}</span>
              {entry.created_at && <time dateTime={entry.created_at}>{new Date(entry.created_at).toLocaleString()}</time>}</summary>
            <div className="review-history-preview"><MarkdownDocument markdown={entry.document_markdown} /></div>
          </details>
        </li>)}</ol>
      </details>}
    </section>
  );
}
