import { FormEvent, useMemo, useRef, useState } from "react";
import { FeedbackButton } from "./FeedbackButton";
import { api } from "../api";
import { newRun, wasStopped, type Run } from "../runs";
import {
  ClarificationQuestion,
  ContextReconstruction,
  Project,
  ProjectSnapshot,
  RequirementFinding,
  RequirementVersion,
  RoutingDecision,
  Task,
  ToolExecutionResult,
  ToolOperation,
} from "../types";
import { WorkingIndicator } from "./ChatThread";
import { capabilities, type Capabilities } from "../rbac";
import { DocumentList } from "./DocumentList";
import { parseToolCommand } from "./composerUtils";
import { SparkleIcon, TerminalIcon } from "./Icons";
import { MarkdownPreview } from "./MarkdownPreview";
import { EvaluationChecksEditor } from "./EvaluationChecksEditor";
import { CheckDraft, draftsFromFormalSpec, draftsToPayload, validateDrafts } from "./evaluationChecks";

type CopilotStreamProps = {
  /** What the signed-in user may do in this project (VIEWER: read and download only). */
  can?: Capabilities;
  displayName?: string;
  recentTasks?: Task[];
  onOpenTask?: (taskId: string) => void;
  activeProject: Project | null;
  activeTask: Task | null;
  analyzing: boolean;
  analysisError: string | null;
  versions: RequirementVersion[];
  findings: RequirementFinding[];
  questions: ClarificationQuestion[];
  snapshots: ProjectSnapshot[];
  reconstruction: ContextReconstruction | null;
  toolOperations: ToolOperation[];
  routingDecision: RoutingDecision | null;
  taskChatResponse: { response: string; model: string } | null;
  showToolRunner: boolean;
  onToggleToolRunner: () => void;
  onPromptSuggestion: (text: string) => void;
  onOpenSettings: () => void;
  onRefreshTaskData: (taskId: string, userId: string) => Promise<void>;
  onRefreshAll: () => Promise<void>;
  onNotify: (msg: string, isError?: boolean) => void;
};

const TOOL_NAMES = [
  "read_file",
  "list_directory",
  "search_code",
  "create_file",
  "modify_file",
  "apply_patch",
  "inspect_diff",
  "run_command",
  "run_tests",
] as const;

export function CopilotStream({
  can = capabilities("OWNER"),
  displayName,
  recentTasks = [],
  onOpenTask,
  activeProject,
  activeTask,
  analyzing,
  analysisError,
  versions,
  findings,
  questions,
  toolOperations,
  routingDecision,
  taskChatResponse,
  showToolRunner,
  onToggleToolRunner,
  onRefreshTaskData,
  onRefreshAll,
  onNotify,
}: CopilotStreamProps) {
  const [editorMode, setEditorMode] = useState<"preview" | "edit">("preview");
  const [editedMarkdown, setEditedMarkdown] = useState<string | null>(null);
  const [saveState, setSaveState] = useState<"idle" | "saving" | "saved" | "failed">("idle");
  const [selectedVersionId, setSelectedVersionId] = useState<string | null>(null);
  const [generatedDocs, setGeneratedDocs] = useState<Record<string, string> | null>(null);
  const [toolOutput, setToolOutput] = useState<ToolExecutionResult | null>(null);
  const [answerDrafts, setAnswerDrafts] = useState<Record<string, string>>({});
  const [rejectReason, setRejectReason] = useState("");
  const runRef = useRef<Run | null>(null);
  const [rewriting, setRewriting] = useState(false);
  const [actionBusy, setActionBusy] = useState<"documents" | "handoff" | null>(null);
  const [editedChecks, setEditedChecks] = useState<CheckDraft[] | null>(null);
  type CheckResult = { tool_name: string; arguments: unknown; status: string | null; exit_code: number | null; error: string | null };
  const [checkRun, setCheckRun] = useState<"running" | CheckResult[] | null>(null);

  const latestVersion = versions.length > 0 ? versions[versions.length - 1] : null;
  const viewedVersion =
    (selectedVersionId ? versions.find((v) => v.requirement_version_id === selectedVersionId) : null) || latestVersion;
  const draftMarkdown = editedMarkdown ?? (viewedVersion?.description || "");
  const viewedFormalSpec = viewedVersion?.formal_spec_json;
  const initialChecks = useMemo(() => draftsFromFormalSpec(viewedFormalSpec), [viewedFormalSpec]);
  const checkDrafts = editedChecks ?? initialChecks;
  const checksReadOnly = viewedVersion?.approval_state === "APPROVED";
  const checksError = checksReadOnly ? null : validateDrafts(checkDrafts);

  if (!activeTask) {
    return (
      <div className="copilot-container">
        <section className="welcome-hero" aria-label="Copilot welcome">
          <h1 className="welcome-title">Hello{displayName ? `, ${displayName.split(" ")[0]}` : ""}</h1>
          <p className="welcome-subtitle">
            {can.createTask ? "Ask a question, or describe work to plan, build or fix." : "Open a task to follow it, read its documents and download reports."}
          </p>

          {!activeProject && can.createTask && (
            <div className="assistant-row" style={{ marginTop: "12px" }}>
              <div className="assistant-avatar">
                <SparkleIcon size={16} />
              </div>
              <div className="assistant-card">
                <div className="card-header">
                  <span className="card-title">No project yet</span>
                  <span className="badge warn">Setup</span>
                </div>
                <p className="muted-text">
                  Create a project on the Projects page and connect its repository, so Secure Token can read the code.
                </p>
              </div>
            </div>
          )}

          {recentTasks.length > 0 && onOpenTask && (
            <div className="suggestion-grid" aria-label="Recent tasks">
              {recentTasks.map((t) => (
                <button key={t.task_id} type="button" className="suggestion-card" onClick={() => onOpenTask(t.task_id)}>
                  <strong>{t.raw_request.split("\n")[0].slice(0, 70)}</strong>
                  <span>{t.state.toLowerCase().replace(/_/g, " ")}</span>
                </button>
              ))}
            </div>
          )}
        </section>
      </div>
    );
  }

  const versionLabel = (v: RequirementVersion) =>
    String((v.formal_spec_json as Record<string, unknown> | undefined)?.review_version || `1.${v.version_no - 1}`);

  const latestSpec = (latestVersion?.formal_spec_json ?? {}) as {
    task_kind?: string; intent?: { confidence?: number; evidence?: string[] };
    workflow?: { title: string; agent: string; does: string; write_paths: string[] }[];
    located_code?: { path: string; symbols?: string[] }[];
  };
  const kind = latestSpec.task_kind ?? "BUILD";
  const docLabel = kind === "FIX" ? "fix spec" : kind === "CHANGE" ? "change spec" : "PRD / Architecture / SDD";
  const specDocs = (latestVersion?.formal_spec_json as { generated_documents?: Record<string, string> } | undefined)
    ?.generated_documents ?? null;
  const shownDocs = generatedDocs ?? specDocs;
  // Questions and research get an answer in the thread: no spec to review, no documents, no handoff.
  const conversational = kind === "QUESTION" || kind === "RESEARCH" || activeTask.state === "ANSWERED";
  // VIEWER: reads the spec and the documents and downloads reports; never edits, approves or hands off.
  const readOnly = can.readOnly;
  const isLatestApproved =
    latestVersion?.approval_state === "APPROVED" && latestVersion?.readiness_state === "R2";

  const runChecks = async () => {
    setCheckRun("running");
    try {
      const out = await api<{ results: CheckResult[] }>(`/api/tasks/${activeTask.task_id}/checks/run`, { method: "POST" });
      setCheckRun(out.results);
      onNotify(`${out.results.filter((r) => r.exit_code === 0).length} of ${out.results.length} checks passed`);
    } catch (err) {
      setCheckRun(null);
      onNotify(err instanceof Error ? err.message : "Could not run the checks", true);
    }
  };

  const retryAnalysis = async () => {
    const run = newRun();
    runRef.current = run;
    setRewriting(true);
    try {
      await api(`/api/tasks/${activeTask.task_id}/analyze-review`, { method: "POST", ...run.init });
      await onRefreshAll();
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
      onNotify("Repository analyzed and the spec written");
    } catch (err) {
      onNotify(wasStopped(err) ? "Stopped. Nothing was saved."
        : err instanceof Error ? err.message : "Repository analysis failed", !wasStopped(err));
    } finally {
      runRef.current = null;
      setRewriting(false);
    }
  };

  const stopRewrite = () => void runRef.current?.stop();

  const saveAndReevaluate = async () => {
    if (!draftMarkdown.trim() || rewriting) return;
    if (checksError) {
      onNotify(checksError, true);
      return;
    }
    setSaveState("saving");
    const run = newRun();
    runRef.current = run;
    setRewriting(true);
    try {
      // The server reads the repository again and has the model rewrite the spec from these edits and answers.
      const next = await api<RequirementVersion>(`/api/tasks/${activeTask.task_id}/review/reevaluate`, {
        method: "POST",
        body: JSON.stringify({
          markdown: draftMarkdown,
          actor_user_id: activeTask.user_id,
          // Always the full object (`{}` when all removed) so the user's edits are authoritative.
          evaluation_checks: draftsToPayload(checkDrafts),
        }),
        ...run.init,
      });
      setSaveState("saved");
      setSelectedVersionId(next.requirement_version_id);
      setEditedMarkdown(null);
      setEditorMode("preview");
      setEditedChecks(null);
      setGeneratedDocs(null);
      onNotify(`Rewritten from your edits as v${versionLabel(next)}`);
      await onRefreshAll();
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
    } catch (err) {
      setSaveState(wasStopped(err) ? "idle" : "failed");
      onNotify(wasStopped(err) ? "Stopped. Your edits are still in the editor."
        : err instanceof Error ? err.message : "Failed to save review", !wasStopped(err));
    } finally {
      runRef.current = null;
      setRewriting(false);
    }
  };

  const approveVersion = async (versionId: string) => {
    try {
      await api(`/api/requirements/${versionId}/approve`, {
        method: "POST",
        body: JSON.stringify({ approved_by: activeTask.user_id }),
      });
      onNotify("Requirements review accepted at R2");
      await onRefreshAll();
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Approval blocked", true);
    }
  };

  const rejectVersion = async (versionId: string) => {
    if (!rejectReason.trim()) {
      onNotify("Provide a rejection reason first", true);
      return;
    }
    try {
      await api(`/api/requirements/${versionId}/reject`, {
        method: "POST",
        body: JSON.stringify({ rejected_by: activeTask.user_id, reason: rejectReason.trim() }),
      });
      setRejectReason("");
      onNotify("Requirements review rejected");
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Rejection failed", true);
    }
  };

  const generateDocuments = async () => {
    if (actionBusy) return;
    setActionBusy("documents");
    try {
      const res = await api<{ documents: { prd: string; architecture: string; sdd: string } }>(
        `/api/tasks/${activeTask.task_id}/generate-documents`,
        { method: "POST" },
      );
      setGeneratedDocs(res.documents);
      onNotify("PRD, Architecture, and SDD generated");
      await onRefreshAll();
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Document generation blocked", true);
    } finally {
      setActionBusy(null);
    }
  };

  const acceptAndHandoff = async () => {
    if (actionBusy) return;
    setActionBusy("handoff");
    try {
      await api(`/api/tasks/${activeTask.task_id}/handoff`, {
        method: "POST",
      });
      onNotify("Handed off. The agents are working; follow their progress in this task's thread.");
      await onRefreshAll();
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Handoff blocked", true);
    } finally {
      setActionBusy(null);
    }
  };

  const submitClarificationAnswer = async (questionId: string) => {
    const text = (answerDrafts[questionId] || "").trim();
    if (!text) return;
    try {
      await api(`/api/requirements/questions/${questionId}/answers`, {
        method: "POST",
        body: JSON.stringify({ answer_text: text, answered_by: activeTask.user_id }),
      });
      setAnswerDrafts((prev) => ({ ...prev, [questionId]: "" }));
      onNotify("Clarification answer recorded");
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Failed to record answer", true);
    }
  };

  const runWorkspaceTool = async (event: FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    try {
      const args = parseToolCommand(`/tool x ${String(form.get("arguments") || "{}")}`)?.args ?? {};
      const res = await api<ToolExecutionResult>("/api/tools/execute", {
        method: "POST",
        body: JSON.stringify({
          task_id: activeTask.task_id,
          user_id: activeTask.user_id,
          tool_name: form.get("tool"),
          arguments: args,
        }),
      });
      setToolOutput(res);
      onNotify(`${res.tool_name}: ${res.status}`);
      await onRefreshTaskData(activeTask.task_id, activeTask.user_id);
    } catch (err) {
      onNotify(err instanceof Error ? err.message : "Tool execution failed", true);
    }
  };

  return (
    <div className="copilot-container">
      {/* User Prompt Turn */}
      <div className="copilot-turn">
        <div className="user-bubble-row">
          <div className="user-bubble">
            <p>{activeTask.raw_request}</p>
            <div className="turn-meta-row">
              <span className="badge accent">{activeTask.state}</span>
              {activeTask.final_outcome && <span className="badge ok">{activeTask.final_outcome}</span>}
              {routingDecision && (
                <span>
                  {routingDecision.provider_id} / {routingDecision.model_id}
                </span>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* LLM Chat Response Turn */}
      {taskChatResponse && (
        <div className="copilot-turn">
          <div className="assistant-row">
            <div className="assistant-avatar">
              <SparkleIcon size={16} />
            </div>
            <div className="assistant-card">
              <div className="card-header">
                <span className="card-title">Secure Token response</span>
                <span className="badge accent">{taskChatResponse.model}</span>
              </div>
              <p className="muted-text">{taskChatResponse.response}</p>
            </div>
          </div>
        </div>
      )}

      {/* Progress / Error State */}
      {analyzing && (
        <div className="copilot-turn">
          <WorkingIndicator label="Agents are working on your request..."
                            detail="Indexing the repository, classifying the request, researching where useful and drafting the spec. Local models can take a few minutes." />
        </div>
      )}

      {analysisError && !analyzing && (
        <div className="copilot-turn">
          <div className="assistant-row">
            <div className="assistant-avatar">
              <SparkleIcon size={16} />
            </div>
            <div className="assistant-card">
              <div className="card-header">
                <span className="card-title">Repository analysis failed</span>
                <span className="badge err">Blocked</span>
              </div>
              <p className="muted-text">{analysisError}</p>
              <div className="btn-row">
                <button type="button" className="btn-primary" onClick={() => void retryAnalysis()}>
                  Retry analysis
                </button>
              </div>
            </div>
          </div>
        </div>
      )}

      {!conversational && readOnly && (
        <div className="copilot-turn">
          <div className="assistant-row">
            <div className="assistant-avatar"><SparkleIcon size={16} /></div>
            <div className="assistant-card">
              <div className="card-header">
                <span className="card-title">Requirement</span>
                {viewedVersion && <span className="badge accent">v{versionLabel(viewedVersion)} · {viewedVersion.approval_state}</span>}
              </div>
              {viewedVersion ? <MarkdownPreview markdown={viewedVersion.description} />
                : <p className="muted-text">No spec has been written for this task yet.</p>}
              <DocumentList taskId={activeTask.task_id} docs={shownDocs} />
            </div>
          </div>
        </div>
      )}

      {!conversational && !readOnly && (<>
      {/* Turn 1: Editable Markdown Requirements Review */}
      <div className="copilot-turn">
        <div className="assistant-row">
          <div className="assistant-avatar">
            <SparkleIcon size={16} />
          </div>
          <div className="assistant-card">
            <div className="card-header">
              <div className="card-title">
                <span>Requirements Review</span>
                {viewedVersion && (
                  <>
                    <span className="badge accent">v{versionLabel(viewedVersion)}</span>
                    <span
                      className={`badge ${
                        viewedVersion.approval_state === "APPROVED"
                          ? "ok"
                          : viewedVersion.approval_state === "REJECTED"
                            ? "err"
                            : "warn"
                      }`}
                    >
                      {viewedVersion.approval_state}
                    </span>
                  </>
                )}
              </div>

              {versions.length > 0 && (
                <select
                  className="field"
                  style={{ width: "auto", padding: "5px 10px" }}
                  aria-label="Review version history"
                  value={viewedVersion?.requirement_version_id || ""}
                  onChange={(e) => {
                    setSelectedVersionId(e.target.value);
                    setEditedMarkdown(null);
                    setEditedChecks(null);
                    setSaveState("idle");
                  }}
                >
                  {versions.map((v) => (
                    <option key={v.requirement_version_id} value={v.requirement_version_id}>
                      v{versionLabel(v)} ({v.approval_state})
                    </option>
                  ))}
                </select>
              )}
            </div>

            {!viewedVersion ? (
              <div className="inline-form">
                <p className="muted-text">
                  No requirements review has been generated for this task yet.
                </p>
                <div className="btn-row">
                  <button type="button" className="btn-primary" onClick={() => void retryAnalysis()}>
                    Analyze repository &amp; generate review
                  </button>
                </div>
              </div>
            ) : (
              <>
                <div className="md-toolbar">
                  <div className="md-tabs" role="tablist">
                    <button
                      type="button"
                      role="tab"
                      aria-selected={editorMode === "preview"}
                      className={`md-tab${editorMode === "preview" ? " active" : ""}`}
                      onClick={() => setEditorMode("preview")}
                    >
                      Preview
                    </button>
                    <button
                      type="button"
                      role="tab"
                      aria-selected={editorMode === "edit"}
                      className={`md-tab${editorMode === "edit" ? " active" : ""}`}
                      onClick={() => setEditorMode("edit")}
                    >
                      Edit Markdown
                    </button>
                  </div>
                  <span className={saveState === "failed" ? "badge err" : "muted-text"}>
                    {saveState === "saving" && "Re-reading the repository and rewriting..."}
                    {saveState === "saved" && "Saved"}
                    {saveState === "failed" && "Save failed"}
                  </span>
                </div>

                {editorMode === "edit" ? (
                  <textarea
                    className="field md-editor-textarea"
                    aria-label="Requirements review Markdown editor"
                    value={draftMarkdown}
                    onChange={(e) => {
                      setEditedMarkdown(e.target.value);
                      setSaveState("idle");
                    }}
                  />
                ) : (
                  <MarkdownPreview markdown={draftMarkdown} />
                )}

                <EvaluationChecksEditor
                  drafts={checkDrafts}
                  readOnly={checksReadOnly}
                  onChange={(next) => {
                    setEditedChecks(next);
                    setSaveState("idle");
                  }}
                />
                {checksReadOnly && checkDrafts.some((d) => d.kind === "run_tests" || d.kind === "run_command") && (
                  <div className="btn-row">
                    <button type="button" className="btn-secondary" disabled={checkRun === "running"}
                            onClick={() => void runChecks()}
                            title="Run the approved command checks now, in the sandbox; the evaluation uses their results">
                      {checkRun === "running" ? "Running checks..." : "Run checks"}
                    </button>
                  </div>
                )}
                {Array.isArray(checkRun) && (
                  <ul className="file-list" aria-label="Check results">
                    {checkRun.map((r, i) => (
                      <li key={i}><code>{r.tool_name} {JSON.stringify(r.arguments)}</code>{" "}
                        <span className={`badge ${r.exit_code === 0 ? "ok" : "err"}`}>
                          {r.error ? r.error : r.exit_code === null ? (r.status ?? "no result") : `exit ${r.exit_code}`}
                        </span></li>
                    ))}
                  </ul>
                )}
                {rewriting && (
                  <WorkingIndicator label="Rewriting the spec"
                                    detail="Reading the repository again and applying your edits and answers" />
                )}
                <div className="btn-row">
                  {rewriting ? (
                    <button type="button" className="btn-danger" onClick={stopRewrite}>Stop</button>
                  ) : (
                    <button type="button" className="btn-secondary" onClick={() => void saveAndReevaluate()}
                            disabled={Boolean(checksError)}
                            title="The model rewrites the spec from your edits and answers">
                      Save &amp; Reevaluate
                    </button>
                  )}
                  {viewedVersion.approval_state === "PENDING" && (
                    <>
                      <button
                        type="button"
                        className="btn-primary"
                        onClick={() => void approveVersion(viewedVersion.requirement_version_id)}
                      >
                        Accept Review v{versionLabel(viewedVersion)}
                      </button>
                      <input
                        className="field"
                        style={{ maxWidth: "220px" }}
                        placeholder="Rejection reason"
                        value={rejectReason}
                        onChange={(e) => setRejectReason(e.target.value)}
                      />
                      <button
                        type="button"
                        className="btn-danger"
                        onClick={() => void rejectVersion(viewedVersion.requirement_version_id)}
                      >
                        Reject
                      </button>
                    </>
                  )}
                </div>

                {findings.length > 0 && (
                  <div className="sub-list">
                    {findings.map((finding) => (
                      <div key={finding.finding_id} className="sub-item">
                        <div className="card-header">
                          <span className="badge">{finding.finding_type}</span>
                          <span className={`badge ${finding.resolved ? "ok" : "warn"}`}>
                            {finding.category} · {finding.resolved ? "RESOLVED" : "OPEN"}
                          </span>
                        </div>
                        <span>{finding.description}</span>
                      </div>
                    ))}
                  </div>
                )}

                {questions.filter((q) => q.status === "OPEN").length > 0 && (
                  <div className="sub-list">
                    {questions
                      .filter((q) => q.status === "OPEN")
                      .map((question) => (
                        <div key={question.question_id} className="sub-item">
                          <strong>Clarification needed</strong>
                          <span>{question.question}</span>
                          <div className="field-row">
                            <input
                              className="field"
                              placeholder="Provide verified clarification..."
                              value={answerDrafts[question.question_id] || ""}
                              onChange={(event) =>
                                setAnswerDrafts((prev) => ({
                                  ...prev,
                                  [question.question_id]: event.target.value,
                                }))
                              }
                            />
                            <button
                              type="button"
                              className="btn-primary"
                              onClick={() => void submitClarificationAnswer(question.question_id)}
                            >
                              Submit answer
                            </button>
                          </div>
                        </div>
                      ))}
                  </div>
                )}
              </>
            )}
          </div>
        </div>
      </div>

      {/* Turn 2: Document Generation & Harness Handoff Gates */}
      <div className="copilot-turn">
        <div className="assistant-row">
          <div className="assistant-avatar">
            <SparkleIcon size={16} />
          </div>
          <div className="assistant-card">
            <div className="card-header">
              <span className="card-title">Document Generation &amp; Harness Handoff</span>
              <span className={`badge ${isLatestApproved ? "ok" : "warn"}`}>
                {isLatestApproved ? "Review Accepted" : "Accept Review First"}
              </span>
            </div>
            <p className="muted-text">
              {kind === "FIX" || kind === "CHANGE"
                ? `This is a ${kind} request: you get a ${docLabel} and the agent workflow, not a PRD. They are generated after the spec is approved.`
                : "PRD, Architecture, and SDD documents are generated only after the current requirements review version is accepted."}
              {" "}Harness handoff runs only after those documents are accepted.
            </p>
            <div className="kind-row">
              <span className="badge accent">{kind}</span>
              {latestVersion && activeTask && (
                <FeedbackButton target={{ targetType: "SPEC", targetId: latestVersion.requirement_version_id,
                                          taskId: activeTask.task_id, projectId: activeTask.project_id }}
                                onDone={(m) => onNotify(m)} />
              )}
              {latestSpec.intent?.confidence !== undefined && (
                <span className="muted-text">
                  confidence {Math.round((latestSpec.intent.confidence ?? 0) * 100)}%
                  {latestSpec.intent.evidence?.length ? ` · ${latestSpec.intent.evidence.slice(0, 3).join("; ")}` : ""}
                </span>
              )}
            </div>
            {latestSpec.located_code && latestSpec.located_code.length > 0 && (
              <div className="sub-list">
                <strong>Located code</strong>
                <ul className="file-list">
                  {latestSpec.located_code.slice(0, 8).map((hit) => (
                    <li key={hit.path}><code>{hit.path}</code>{hit.symbols?.length ? ` — ${hit.symbols.slice(0, 4).join(", ")}` : ""}</li>
                  ))}
                </ul>
              </div>
            )}
            {latestSpec.workflow && latestSpec.workflow.length > 0 && (
              <table className="data-table compact" aria-label="Agent workflow">
                <thead><tr><th>#</th><th>Step</th><th>Agent</th><th>What it does</th><th>May change</th></tr></thead>
                <tbody>
                  {latestSpec.workflow.map((step, i) => (
                    <tr key={`${step.title}-${i}`}>
                      <td>{i + 1}</td><td>{step.title}</td><td><span className="badge">{step.agent}</span></td>
                      <td>{step.does}</td>
                      <td>{step.write_paths.length ? step.write_paths.map((p) => <code key={p}>{p} </code>) : "read-only"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
            <div className="btn-row">
              <button
                type="button"
                className="btn-primary"
                disabled={!isLatestApproved || actionBusy !== null}
                onClick={() => void generateDocuments()}
              >
                {actionBusy === "documents" ? "Generating..." : `Generate ${docLabel}`}
              </button>
              <button
                type="button"
                className="btn-secondary"
                disabled={!isLatestApproved || !shownDocs || actionBusy !== null}
                onClick={() => void acceptAndHandoff()}
              >
                {actionBusy === "handoff" ? "Sending to harness..." : <>Accept Documents &amp; Send to Harness</>}
              </button>
            </div>

            {actionBusy && (
              <WorkingIndicator label={actionBusy === "documents" ? "Writing the documents..." : "Handing off to the agents..."}
                                detail={actionBusy === "handoff" ? "Capturing the snapshot, planning the steps and assigning agents." : undefined} />
            )}

            <DocumentList taskId={activeTask.task_id} docs={shownDocs} />

          </div>
        </div>
      </div>

      </>)}

      {/* Turn 3: Controlled Coding Agent Tools */}
      {(showToolRunner || toolOperations.length > 0) && (
        <div className="copilot-turn">
          <div className="assistant-row">
            <div className="assistant-avatar">
              <TerminalIcon size={15} />
            </div>
            <div className="assistant-card">
              <div className="card-header">
                <div className="card-title">
                  <span>Controlled Workspace Tools</span>
                  <span className="badge">{toolOperations.length} operations</span>
                </div>
                <button type="button" className="collapse-toggle" onClick={onToggleToolRunner}>
                  {showToolRunner ? "Collapse runner" : "Open runner"}
                </button>
              </div>

              {showToolRunner && (
                <form className="inline-form" onSubmit={runWorkspaceTool}>
                  <div className="field-row">
                    <select className="field" name="tool" aria-label="Tool name" defaultValue="list_directory">
                      {TOOL_NAMES.map((tool) => (
                        <option key={tool} value={tool}>
                          {tool}
                        </option>
                      ))}
                    </select>
                    <button type="submit" className="btn-primary">
                      Execute tool
                    </button>
                  </div>
                  <textarea
                    className="field"
                    name="arguments"
                    defaultValue='{"path":"."}'
                    placeholder='{"path":"README.md"}'
                  />
                </form>
              )}

              {toolOutput && (
                <pre className="code-block">{JSON.stringify(toolOutput.output, null, 2)}</pre>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
