import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { RequirementsReviewPanel } from "./RequirementsReviewPanel";
import { RequirementsReview } from "../types";

const review: RequirementsReview = {
  review_id: "review-1",
  task_id: "task-1",
  version_no: 1,
  review_json: { title: "Repository review" },
  document_markdown: "# Repository review\n\n## Acceptance criteria\n\n- Test the connected repo.",
  document_sha256: "f".repeat(64),
  review_sha256: "a".repeat(64),
  state: "DRAFT",
  model_id: "qwen3:4b",
  accepted_at: null,
  created_at: "2026-12-05T10:00:00Z",
};

function render(overrides: Partial<Parameters<typeof RequirementsReviewPanel>[0]> = {}) {
  return renderToStaticMarkup(createElement(RequirementsReviewPanel, {
    review, history: [review], markdown: review.document_markdown, tab: "edit",
    saveState: "saved", loading: false, error: null,
    onChange: () => undefined, onChangeTab: () => undefined, onSave: () => undefined,
    onAccept: () => undefined, onRetry: () => undefined,
    ...overrides,
  }));
}

describe("requirements review UI", () => {
  it("renders an editable Markdown document without displaying presnapshot hashes", () => {
    const html = render();
    expect(html).toContain("Editable Markdown requirements review");
    expect(html).toContain("Save edits and reevaluate");
    expect(html).not.toContain("source_snapshot_id");
    expect(html).not.toContain("a".repeat(64));
    expect(html).not.toContain("f".repeat(64));
  });

  it("renders formatted preview and version history", () => {
    const html = render({ tab: "preview", history: [review, { ...review, review_id: "review-0", version_no: 2 }] });
    expect(html).toContain("Formatted Markdown preview");
    expect(html).toContain("<h1>Repository review</h1>");
    expect(html).toContain("<ul><li>Test the connected repo.</li></ul>");
    expect(html).toContain("Revision history");
  });

  it("does not render unsafe Markdown links", () => {
    const html = render({ tab: "preview", markdown: "[unsafe](javascript:alert(1))" });
    expect(html).not.toContain("href=\"javascript:");
    expect(html).toContain("unsafe");
  });

  it("keeps acceptance disabled while edits are unsaved", () => {
    const html = render({ saveState: "dirty" });
    expect(html).toContain("Unsaved edits");
    expect(html).toMatch(/Accept requirements<\/button>/);
    expect(html).toMatch(/disabled=""[^>]*>Accept requirements/);
  });

  it("shows progress and a visible retry action for analysis failures", () => {
    const html = render({ review: null, loading: false, error: "Qwen is unavailable" });
    expect(html).toContain("Qwen is unavailable");
    expect(html).toContain("Retry analysis");
    expect(html).toContain('role="alert"');
  });

  it("renders only a read-only preview after the review is accepted", () => {
    const html = render({ review: { ...review, state: "ACCEPTED" } });
    expect(html).toContain("ACCEPTED");
    expect(html).not.toContain("Editable Markdown requirements review");
    expect(html).not.toContain("Accept requirements");
  });
});
