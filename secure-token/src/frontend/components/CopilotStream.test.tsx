import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { CopilotStream } from "./CopilotStream";
import { DocumentList } from "./DocumentList";
import { capabilities } from "../rbac";
import type { Project, RequirementVersion, Task } from "../types";

const project = { project_id: "p1", name: "Demo", repository_path: ".", is_authorized: true,
  owner_user_id: "u1", created_at: "2026-12-10T10:00:00Z" } as Project;
const task = (overrides: Partial<Task> = {}): Task => ({
  task_id: "t1", project_id: "p1", user_id: "u1", raw_request: "Fix the BOM bug", state: "REVIEW_PENDING",
  final_outcome: null, correction_budget_total: 2, correction_budget_used: 0, max_task_tokens: 1000,
  created_at: "2026-12-10T10:00:00Z", ...overrides });
const version = (spec: Record<string, unknown> = {}): RequirementVersion => ({
  requirement_version_id: "v1", requirement_id: "r1", version_no: 1, readiness_state: "R2",
  approval_state: "APPROVED", description: "# Fix spec\n\nDo it.", formal_spec_json: spec,
} as unknown as RequirementVersion);

function render(opts: { role?: "OWNER" | "VIEWER"; t?: Task | null; versions?: RequirementVersion[];
                        analyzing?: boolean; displayName?: string; recent?: Task[] } = {}) {
  return renderToStaticMarkup(createElement(CopilotStream, {
    can: capabilities(opts.role ?? "OWNER"), displayName: opts.displayName, recentTasks: opts.recent ?? [],
    onOpenTask: () => undefined, activeProject: project, activeTask: opts.t === undefined ? task() : opts.t,
    analyzing: opts.analyzing ?? false, analysisError: null, versions: opts.versions ?? [version()],
    findings: [], questions: [], snapshots: [], reconstruction: null, toolOperations: [], routingDecision: null,
    taskChatResponse: null, showToolRunner: false, onToggleToolRunner: () => undefined,
    onPromptSuggestion: () => undefined, onOpenSettings: () => undefined,
    onRefreshTaskData: async () => undefined, onRefreshAll: async () => undefined, onNotify: () => undefined,
  }));
}

describe("CopilotStream gating", () => {
  it("shows review editing and the handoff controls to an owner", () => {
    const html = render();
    expect(html).toContain("Requirements Review");
    expect(html).toContain("Send to Harness");
  });

  it("never shows editing, generation or handoff to a viewer, but shows the spec", () => {
    const html = render({ role: "VIEWER", versions: [version({ generated_documents: { SPEC: "# Fix spec\n\nx" } })] });
    expect(html).not.toContain("Send to Harness");
    expect(html).not.toContain("Save &amp; Reevaluate");
    expect(html).not.toContain("Generate ");
    expect(html).toContain("Do it.");
    expect(html).toContain("download?format=pdf");
  });

  it("shows no review or document panels for a question", () => {
    for (const html of [render({ t: task({ state: "ANSWERED" }) }),
                        render({ versions: [version({ task_kind: "QUESTION" })] })]) {
      expect(html).not.toContain("Requirements Review");
      expect(html).not.toContain("Document Generation");
    }
  });

  it("shows the working indicator only when this task is being analysed", () => {
    expect(render({ analyzing: false })).not.toContain("Agents are working");
    expect(render({ analyzing: true })).toContain("Agents are working");
  });

  it("greets by name and offers recent tasks instead of canned prompts", () => {
    const html = render({ t: null, displayName: "Ada Lovelace", recent: [task({ raw_request: "Add CSV export" })] });
    expect(html).toContain("Hello, Ada");
    expect(html).toContain("Add CSV export");
    expect(html).not.toContain("Scoped refactor");
    expect(html).not.toContain("Hello, Developer");
  });
});

describe("DocumentList", () => {
  it("lists each document with Markdown and PDF downloads and flags template drafts", () => {
    const html = renderToStaticMarkup(createElement(DocumentList, {
      taskId: "t1", docs: { PRD: "# PRD - X\n\n> Template draft: no model was reachable", SDD: "# SDD - X\n\nok" } }));
    expect(html).toContain("/api/tasks/t1/documents/PRD/download?format=md");
    expect(html).toContain("/api/tasks/t1/documents/SDD/download?format=pdf");
    expect(html).toContain("template draft");
    expect(html.match(/template draft/g)?.length).toBe(1);
  });

  it("renders nothing without documents", () => {
    expect(renderToStaticMarkup(createElement(DocumentList, { taskId: "t1", docs: null }))).toBe("");
  });
});
