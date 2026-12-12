import { useState } from "react";
import { MarkdownPreview } from "./MarkdownPreview";

/** The task's generated documents: one row each, read in place, downloaded as Markdown or PDF. */
export function DocumentList({ taskId, docs }: { taskId: string; docs: Record<string, string> | null }) {
  const [open, setOpen] = useState<string | null>(null);
  if (!docs || Object.keys(docs).length === 0) return null;
  const entries = Object.entries(docs);
  const title = (name: string, body: string) => body.split("\n").find((l) => l.startsWith("# "))?.slice(2) ?? name;
  const href = (name: string, format: "md" | "pdf") =>
    `/api/tasks/${taskId}/documents/${encodeURIComponent(name)}/download?format=${format}`;
  return (
    <div className="sub-list document-list" aria-label="Generated documents">
      <strong>Documents</strong>
      {entries.map(([name, body]) => {
        const template = body.includes("Template draft");
        return (
          <div className="sub-item document-row" key={name}>
            <div className="document-row-head">
              <button type="button" className="link-btn" aria-expanded={open === name}
                      onClick={() => setOpen(open === name ? null : name)}>
                {title(name, body)}
              </button>
              {template && <span className="badge warn" title="No model was reachable: this is a template, not a written document">template draft</span>}
              <span className="document-actions">
                <a className="btn-secondary btn-small" href={href(name, "md")} download>Markdown</a>
                <a className="btn-secondary btn-small" href={href(name, "pdf")} download>PDF</a>
              </span>
            </div>
            {open === name && <MarkdownPreview markdown={body} />}
          </div>
        );
      })}
    </div>
  );
}
