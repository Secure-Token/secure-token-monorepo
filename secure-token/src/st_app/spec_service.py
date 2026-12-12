"""Intake specs: the document the user relies on, chosen by what the request is (intent.py).

A request is analysed once (``analyze``):

* the repository is indexed incrementally and the request is located in the code (code_index.locate);
* the intent (FIX / CHANGE / BUILD / RESEARCH / QUESTION) is classified, with a small model fallback when unsure;
* research runs when it helps (research.should_research), grounded in the located code;
* the model writes only the judgement sections; the facts are written by the server and cannot be invented:
  "Located Code" and "Impact Map" come from the index, "Agent Workflow" from the planner's own templates
  (planner.preview_workflow), "Sources" from the research run.

FIX and CHANGE produce a fix or change spec (no PRD/SDD); BUILD produces the requirements review that later
selects PRD/SDD/architecture documents; RESEARCH and QUESTION produce a cited brief or answer and no plan.
Every model call goes through the metered gateway and the configured provider chain.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from . import code_index, core_llm, input_text, research
from .cancellation import RunCancelled
from .context_service import ContextError, index_repository
from .gateway import CallRequest, GatewayError
from .intent import PLANNER_CATEGORY, Intent, classify_intake
from .planner import preview_workflow

MODEL_SECTIONS: dict[str, list[str]] = {
    "FIX": ["Original Request", "Symptom", "Reproduction", "Root-Cause Hypothesis", "Planned Changes",
            "Verification", "Rollback", "Open Questions"],
    "CHANGE": ["Original Request", "Change Summary", "Planned Changes", "Tests", "API and Security Notes",
               "Measurable Acceptance Criteria", "Open Questions"],
    "BUILD": ["Original User Request", "Explicit Requirements", "Repository-Derived Findings",
              "Model Recommendations", "Expected Outcomes", "Scope and Exclusions", "Constraints and Assumptions",
              "Proposed User Journey and Implementation Flow", "Measurable Acceptance Criteria", "Open Questions"],
    "RESEARCH": ["Question", "Findings", "Comparison", "Recommendation", "Risks and Unknowns"],
    "QUESTION": ["Answer", "Where in the Code"],
}
TITLES = {"FIX": "Fix spec", "CHANGE": "Change spec", "BUILD": "Requirements review", "RESEARCH": "Research brief",
          "QUESTION": "Answer"}
CRITERIA = {
    "FIX": [("AC-01", "The reported defect no longer reproduces", "MANDATORY"),
            ("AC-02", "The existing test suite passes with no new failures", "MANDATORY")],
    "CHANGE": [("AC-01", "The change behaves as the approved change spec describes", "MANDATORY"),
               ("AC-02", "Callers in the impact map keep working (tests pass)", "MANDATORY")],
    "BUILD": [("AC-01", "Requirements review accepted and verified", "MANDATORY")],
}
GUIDANCE = {
    "FIX": "Diagnose the defect from the located code. Do not propose new features. Planned Changes must name the "
           "file and function to edit and the minimal edit. Verification must name the commands to run.",
    "CHANGE": "Describe exactly what changes and what must keep working. Planned Changes must be per file. Use the "
              "impact map: every caller listed there needs a test or an explicit reason it is unaffected.",
    "BUILD": "Separate explicit user requirements from recommendations. Recommendations must cite sources by "
             "source_id. Do not write a PRD, SDD or architecture document here.",
    "RESEARCH": "Compare options with evidence. Every claim that comes from a source cites it by source_id. "
                "End with one recommendation and the conditions under which it would change.",
    "QUESTION": "Answer directly and briefly. Point to the code (path and symbol) the answer comes from. Cite web "
                "sources by source_id only when the code does not answer it.",
}


class SpecGenerationError(RuntimeError):
    """The model could not produce the spec; the caller reports a visible 502."""


@dataclass
class Analysis:
    intent: Intent
    located: list[dict] = field(default_factory=list)
    impact: list[dict] = field(default_factory=list)
    workflow: list[dict] = field(default_factory=list)
    research: research.ResearchResult | None = None
    markdown: str = ""
    model_markdown: str = ""

    @property
    def kind(self) -> str:
        return self.intent.kind

    def formal_spec(self) -> dict[str, Any]:
        spec: dict[str, Any] = {"task_kind": self.kind, "intent": self.intent.as_json(), "workflow": self.workflow,
                                "located_code": self.located, "impact": self.impact,
                                "research": {"status": self.research.status, "queries": self.research.queries,
                                             "research_run_id": self.research.research_run_id,
                                             "sources": [{k: s.get(k) for k in ("source_id", "title", "url")}
                                                         for s in self.research.sources]}
                                if self.research else {"status": "SKIPPED"}}
        if self.kind in PLANNER_CATEGORY:
            spec["task_category"] = PLANNER_CATEGORY[self.kind]
        if self.kind in ("FIX", "CHANGE") and self.located:
            spec["affected_files"] = [hit["path"] for hit in self.located[:3]]
        return spec

    def criteria(self) -> list[tuple[str, str, str]]:
        return CRITERIA.get(self.kind, [])


# ----------------------------------------------------------------------------------------------- model calls
def _call(project_id: str, task_id: str, *, prompt: str, stage: str, task_class: str, role: str,
          template: str, max_tokens: int, validator) -> str:
    core_llm.ensure_local_model_registered()
    core_llm.ensure_central_models_registered()
    errors: list[str] = []
    for model_key in core_llm.model_chain(task_class):
        try:
            return core_llm.GATEWAY.call(CallRequest(
                project_id=project_id, task_id=task_id, stage=stage, task_class=task_class, call_role=role,
                prompt=prompt, max_output_tokens=max_tokens, timeout_seconds=600.0,
                prompt_template_version=template, pinned_model_key=model_key, validator=validator)).text.strip()
        except GatewayError as exc:
            if exc.error_class == "CANCELLED":
                raise RunCancelled("stopped by the user") from exc
            errors.append(f"{model_key}: {_plain_error(exc)}")
            if exc.error_class in core_llm.NO_FAILOVER:
                break
    raise SpecGenerationError("; ".join(errors) or "no model available")


def _plain_error(exc: GatewayError) -> str:
    """One readable reason per model, e.g. 'timed out', 'rate limited', 'no credit'."""
    text = str(exc)
    for needle, said in (("429", "rate limited"), ("402", "no credit or paid only"), ("401", "API key rejected"),
                         ("403", "access refused"), ("Timeout", "timed out"), ("ConnectError", "not reachable"),
                         ("ConnectionError", "not reachable"), ("INVALID_RESPONSE", "unusable answer")):
        if needle in text:
            return said
    return {"MODEL_TIMEOUT": "timed out", "PROVIDER_FAILURE": "provider error",
            "MODEL_UNAVAILABLE": "unavailable"}.get(exc.error_class, exc.error_class.lower().replace("_", " "))


def _model_classifier(project_id: str, task_id: str):
    def classify(text: str) -> str | None:
        prompt = ("Classify this software request as exactly one word: FIX (a defect), CHANGE (modify existing "
                  "behaviour), BUILD (new capability), RESEARCH (investigate or compare options) or QUESTION (asks "
                  f"for an explanation). Reply with the word only.\n\nRequest:\n{text[:2000]}")
        try:
            answer = _call(project_id, task_id, prompt=prompt, stage="REQUIREMENT_ANALYSIS", task_class="CLASSIFY",
                           role="REQUIREMENT_ANALYST", template="intent-classify/v1", max_tokens=16,
                           validator=lambda out: bool(out.strip()))
        except SpecGenerationError:
            return None
        match = re.search(r"\b(FIX|CHANGE|BUILD|RESEARCH|QUESTION)\b", core_llm._strip_reasoning(answer).upper())
        return match.group(1) if match else None
    return classify


# ----------------------------------------------------------------------------------------------- sections
def _has_sections(text: str, sections: list[str]) -> bool:
    found = {h.strip().lower() for h in re.findall(r"^##\s+(.+)$", text, re.MULTILINE)}
    return sum(1 for s in sections if s.lower() in found) >= max(1, len(sections) - 2)


def located_section(located: list[dict]) -> str:
    if not located:
        return "- No matching code was found in the index; the first agent step will search for it."
    lines = []
    for hit in located:
        symbols = "; ".join(hit.get("symbols") or []) or "whole file"
        lines.append(f"- `{hit['path']}`: {symbols} ({', '.join(hit.get('evidence') or ['matched'])})")
    return "\n".join(lines)


def impact_section(impact: list[dict]) -> str:
    if not impact:
        return "- No other indexed file uses the symbols defined in the files to change."
    return "\n".join(f"- `{row['path']}` uses {', '.join(row['names'])} ({row['uses']} references)" for row in impact)


def workflow_section(workflow: list[dict]) -> str:
    if not workflow:
        return "- No execution: this request is answered, not implemented."
    lines = ["| # | Step | Agent | What it does | May change |", "|---|---|---|---|---|"]
    for number, step in enumerate(workflow, 1):
        writes = ", ".join(f"`{p}`" for p in step["write_paths"]) or "nothing (read-only)"
        lines.append(f"| {number} | {step['title']} | {step['agent']} | {step['does']} | {writes} |")
    lines.append("")
    lines.append("Each step runs under a task-scoped grant for that agent only; changed files are merged after "
                 "verification and shown per step for review.")
    return "\n".join(lines)


def sources_section(result: research.ResearchResult | None) -> str:
    if result is None:
        return "- Research was not needed: the request is answered from the repository."
    if result.status == "NOT_CONFIGURED":
        return "- Web research is not configured (set TAVILY_API_KEY). Repository sources only."
    web = result.web_sources()
    lines = [f"- [{s['source_id']}: {s['title'] or s['url']}]({s['url']})" for s in web]
    lines += [f"- {s['source_id']}: `{s['title']}`" for s in result.sources if s["source_id"].startswith("REPO-")]
    queries = "; ".join(result.queries)
    return "\n".join(lines or ["- No usable sources were found."]) + (f"\n\nQueries: {queries}" if queries else "")


def assemble(kind: str, model_markdown: str, analysis: Analysis) -> str:
    """The model's sections, with the server-written factual sections inserted where a reader expects them."""
    server = {
        "Located Code": located_section(analysis.located) if kind in ("FIX", "CHANGE", "QUESTION") else None,
        "Impact Map": impact_section(analysis.impact) if kind == "CHANGE" else None,
        "Agent Workflow": workflow_section(analysis.workflow) if kind in ("FIX", "CHANGE", "BUILD") else None,
        "Sources": sources_section(analysis.research) if analysis.research or kind in ("BUILD", "RESEARCH") else None,
    }
    body = model_markdown.strip()
    for name in server:  # the model must not author the factual sections
        body = re.sub(rf"(?ims)^##\s+{re.escape(name)}\s*$.*?(?=^##\s|\Z)", "", body).strip()
    insert_after = {"Located Code": ("Reproduction", "Original Request", "Answer"),
                    "Impact Map": ("Change Summary",), "Agent Workflow": ("Planned Changes",
                                                                         "Proposed User Journey and Implementation Flow")}
    for name, anchors in insert_after.items():
        text = server[name]
        if text is None:
            continue
        block = f"## {name}\n{text}\n\n"
        for anchor in anchors:
            match = re.search(rf"(?ims)^##\s+{re.escape(anchor)}\s*$.*?(?=^##\s|\Z)", body)
            if match:
                body = body[:match.end()].rstrip() + "\n\n" + block + body[match.end():].lstrip()
                break
        else:
            body = body + "\n\n" + block
    if server["Sources"] is not None:
        body = body.rstrip() + f"\n\n## Sources\n{server['Sources']}\n"
    return f"# {TITLES[kind]}\n\n{body.strip()}\n"


def revision_block(revision: dict | None) -> str:
    """The reviewer's edits and answers, for a re-evaluation. The model must rewrite, not repeat."""
    if not revision:
        return ""
    answers = "\n".join(f"- Q: {a.get('question', '')}\n  A: {a.get('answer', '')}"
                        for a in revision.get("answers") or [] if a.get("answer")) or "(none)"
    return ("\n\nThis is a RE-EVALUATION. The reviewer edited the previous spec and answered questions. Treat "
            "their edits and answers as corrections and new requirements that override the previous spec. Write "
            "a NEW spec that reflects them; do not copy the previous text unchanged. Re-check the located code "
            "and repository excerpts above against the edits.\n\n"
            f"Previous spec (version {revision.get('previous_label', '?')}):\n"
            f"{str(revision.get('previous_markdown') or '')[:6000]}\n\n"
            f"Reviewer's edited spec:\n{str(revision.get('edited_markdown') or '')[:8000]}\n\n"
            f"Answers to clarification questions:\n{answers}\n")


def build_prompt(raw_request: str, analysis: Analysis, repo_context: dict, revision: dict | None = None) -> str:
    kind = analysis.kind
    sections = MODEL_SECTIONS[kind]
    files = "\n".join(f"### File: {item['path']}\n```\n{item['excerpt'][:1500]}\n```"
                      for item in repo_context.get("extracted_files", [])[:12]) or "(no readable files)"
    located = json.dumps(analysis.located, indent=1)[:4000]
    impact = json.dumps(analysis.impact, indent=1)[:2000]
    workflow = json.dumps([{k: s[k] for k in ("title", "agent", "does", "write_paths")} for s in analysis.workflow],
                          indent=1)[:3000]
    sources = research.prompt_block(analysis.research.sources) if analysis.research else "No research was run."
    return (f"You are Secure Token's requirement analyst writing a {TITLES[kind].lower()} for a {kind} request.\n"
            f"{GUIDANCE[kind]}\n"
            "Write Markdown with ONLY these H2 sections, in this order:\n"
            + "\n".join(f"- ## {s}" for s in sections)
            + "\nThe server adds the located code, impact map, agent workflow and sources itself: do not write "
              "them. Do not include raw internal hashes or secrets.\n\n"
              f"User request:\n{raw_request}\n\n"
              f"{input_text.prompt_block(repo_context.get('attachments') or [])}"
              f"Located code (from the code index):\n{located}\n\n"
              f"Impact (files that use the located symbols):\n{impact}\n\n"
              f"Planned agent workflow:\n{workflow}\n\n"
              f"{sources}\n\n"
              f"Repository excerpts (branch={repo_context.get('branch') or 'unknown'}):\n{files}\n"
            + revision_block(revision))


# ----------------------------------------------------------------------------------------------- entry point
def analyze(db: Session, *, project_id: str, task_id: str, raw_request: str, repo_context: dict,
            actor_id: str, searcher: research.Searcher | None = None,
            explicit_paths: list[str] | None = None, revision: dict | None = None,
            kind: str | None = None) -> Analysis:
    """``revision`` (re-evaluation): the previous and edited spec plus answers, fed to the model so it rewrites
    the spec from the repository context again. ``kind`` keeps the task's kind fixed across re-evaluations."""
    root = repo_context.get("repository_path")
    if root:
        try:
            index_repository(db, project_id, actor_type="USER", actor_id=actor_id, commit_sha=repo_context.get("commit"),
                             root=Path(root))
        except ContextError:
            pass  # an unindexable repository still gets a spec; locate() just finds less
    located = code_index.locate(db, project_id, raw_request) if root else []
    if explicit_paths:  # @-tagged by the user: always first, ahead of anything the index guessed
        tagged = [{"path": p, "symbols": [], "evidence": ["tagged by the user"]} for p in explicit_paths]
        located = tagged + [hit for hit in located if hit["path"] not in set(explicit_paths)]
    if kind:
        intent = Intent(kind=kind, confidence=1.0, evidence=["kept from the previous version"], source="RULES")
    else:
        intent = classify_intake(raw_request, located, model=_model_classifier(project_id, task_id))
    analysis = Analysis(intent=intent, located=located)
    if intent.kind == "CHANGE" and located:
        analysis.impact = code_index.impact(db, project_id, [hit["path"] for hit in located[:3]])
    if intent.executable:
        mode = {"FIX": "DEBUG", "CHANGE": "CHANGE", "BUILD": "BUILD"}[intent.kind]
        analysis.workflow = preview_workflow(mode, [hit["path"] for hit in located[:3]])
    new_deps = bool(research.KNOWN_TECH.search(raw_request)) and intent.kind == "CHANGE"
    if research.should_research(intent.kind, intent.confidence, located, new_dependencies=new_deps,
                                raw_request=raw_request):
        analysis.research = research.research(db, project_id=project_id, task_id=task_id, raw_request=raw_request,
                                              kind=intent.kind, located=located, search=searcher)
    prompt = build_prompt(raw_request, analysis, repo_context, revision)
    sections = MODEL_SECTIONS[intent.kind]
    model_text = _call(project_id, task_id, prompt=prompt, stage="REQUIREMENT_ANALYSIS",
                       task_class="REQUIREMENT_ANALYSIS", role="REQUIREMENT_ANALYST",
                       template=f"intake-spec-{intent.kind.lower()}/{'revise-v1' if revision else 'v1'}",
                       max_tokens=8192,
                       validator=lambda text: _has_sections(core_llm._strip_reasoning(text), sections))
    analysis.model_markdown = core_llm._strip_reasoning(model_text)
    analysis.markdown = assemble(intent.kind, analysis.model_markdown, analysis)
    return analysis


def workflow_markdown(workflow: list[dict]) -> str:
    return "# Agent workflow\n\n" + workflow_section(workflow) + "\n"
