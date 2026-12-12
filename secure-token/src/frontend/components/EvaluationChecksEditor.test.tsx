import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { EvaluationChecksEditor } from "./EvaluationChecksEditor";
import { RequirementsReviewPanel } from "./RequirementsReviewPanel";
import { CheckDraft, createDraft, draftsFromFormalSpec } from "./evaluationChecks";
import { RequirementsReview } from "../types";

const existing = draftsFromFormalSpec({
  evaluation_checks: {
    "AC-01": [
      { type: "command", tool_name: "run_tests", arguments: { executable: "pytest", arguments: ["-q", "tests/test_tokens.py"] } },
      { type: "file_changed", path: "src/tokens.py" },
    ],
  },
});

function render(drafts: CheckDraft[], readOnly = false) {
  return renderToStaticMarkup(createElement(EvaluationChecksEditor, { drafts, readOnly, onChange: () => undefined }));
}

const review: RequirementsReview = {
  review_id: "review-1",
  task_id: "task-1",
  version_no: 1,
  review_json: { title: "Repository review" },
  document_markdown: "# Repository review",
  document_sha256: "f".repeat(64),
  review_sha256: "a".repeat(64),
  state: "DRAFT",
  model_id: "qwen3:4b",
  accepted_at: null,
  created_at: "2026-12-05T10:00:00Z",
};

function renderPanel(overrides: Partial<Parameters<typeof RequirementsReviewPanel>[0]> = {}) {
  return renderToStaticMarkup(createElement(RequirementsReviewPanel, {
    review, history: [review], markdown: review.document_markdown, tab: "edit",
    saveState: "dirty", loading: false, error: null,
    onChange: () => undefined, onChangeTab: () => undefined, onSave: () => undefined,
    onAccept: () => undefined, onRetry: () => undefined,
    checks: existing, onChangeChecks: () => undefined,
    ...overrides,
  }));
}

describe("evaluation checks editor", () => {
  it("renders existing checks as labelled, editable fields", () => {
    const html = render(existing);
    expect(html).toContain("Evaluation checks · AC-01");
    expect(html).toContain("2 checks");
    expect(html).toContain("Check 1 executable");
    expect(html).toContain('value="-q tests/test_tokens.py"');
    expect(html).toContain("Check 2 file path");
    expect(html).toContain('value="src/tokens.py"');
    expect(html).toContain("Remove check 1");
    expect(html).toContain("Add evaluation check");
    expect(html).not.toContain("No checks declared");
    expect(html).not.toContain('role="alert"');
  });

  it("shows the advisory-only hint when no checks are declared", () => {
    const html = render([]);
    expect(html).toContain("No checks declared");
    expect(html).toContain("INCONCLUSIVE / NOT_ASSESSED");
    expect(html).toContain("Add evaluation check");
  });

  it("blocks an empty file path with an inline message", () => {
    const html = render([createDraft("file_exists")]);
    expect(html).toContain('role="alert"');
    expect(html).toContain("Check 1 (File exists) needs a file path.");
  });

  it("is read-only when the requirement is accepted", () => {
    const html = render(existing, true);
    expect(html).toContain("Run tests: pytest -q tests/test_tokens.py");
    expect(html).toContain("File changed: src/tokens.py");
    expect(html).not.toContain("<input");
    expect(html).not.toContain("<select");
    expect(html).not.toContain("Add evaluation check");
    expect(html).not.toContain("Remove check");
  });
});

describe("requirements review panel with checks", () => {
  it("shows the editor and keeps save enabled for valid dirty edits", () => {
    const html = renderPanel();
    expect(html).toContain("Evaluation checks · AC-01");
    expect(html).not.toMatch(/disabled=""[^>]*>Save edits and reevaluate/);
  });

  it("disables saving while a file check has an empty path", () => {
    const html = renderPanel({ checks: [createDraft("file_unchanged")] });
    expect(html).toMatch(/disabled=""[^>]*>Save edits and reevaluate/);
    expect(html).toContain("needs a file path");
  });

  it("renders checks read-only once the review is accepted", () => {
    const html = renderPanel({ review: { ...review, state: "ACCEPTED" } });
    expect(html).toContain("File changed: src/tokens.py");
    expect(html).not.toContain("Add evaluation check");
    expect(html).not.toContain("Check 1 executable");
  });
});
