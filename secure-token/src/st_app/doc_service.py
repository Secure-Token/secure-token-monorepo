"""Task documents written by a model from the approved requirement, only the ones the task kind needs.

Inputs are what intake already verified: the approved R2 spec (which carries the located code, research sources and
the user's answers), its acceptance criteria and the repository findings. Each document is one model call with
required sections; the output must name every acceptance criterion. When no model is reachable the document falls
back to a template that says so in its first lines, so a template is never mistaken for a written document.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass

from . import core_llm

TEMPLATE_NOTE = "> **Template draft: no model was reachable**, so this is the approved requirement laid out as a " \
                "document, not a written one. Generate again once a model is available."

# Which documents each kind gets. QUESTION and RESEARCH get none: they are answered in the thread.
DOCS_FOR_KIND: dict[str, list[str]] = {
    "BUILD": ["PRD", "ARCHITECTURE", "SDD"],
    "FIX": ["SPEC"],
    "CHANGE": ["SPEC"],
    "QUESTION": [],
    "RESEARCH": [],
}


@dataclass(frozen=True)
class DocKind:
    title: str
    task_class: str
    sections: tuple[str, ...]
    brief: str


KINDS: dict[str, DocKind] = {
    "PRD": DocKind("Product Requirements", "REQUIREMENT_ANALYSIS",
                   ("Problem", "Users and goals", "Scope", "Out of scope", "Acceptance criteria", "Risks"),
                   "what is being built and why, for whom, and how success is judged"),
    "ARCHITECTURE": DocKind("System Architecture", "DESIGN",
                            ("Context", "Components", "Data flow", "Interfaces", "Failure handling", "Decisions"),
                            "how the change fits the existing code: components, data flow, interfaces and trade-offs"),
    "SDD": DocKind("Software Design", "DESIGN",
                   ("Modules and files", "Data model", "Algorithms", "Error handling", "Test plan", "Verification"),
                   "the concrete design: which files and functions change, the data and the tests"),
    "SPEC": DocKind("Change Specification", "REQUIREMENT_ANALYSIS",
                    ("Problem", "Root cause or current behaviour", "Change", "Files", "Tests", "Rollback"),
                    "the precise change to make, the files it touches, and how it is tested and rolled back"),
}

Writer = Callable[[str, str, int, Callable[[str], bool]], str]  # (prompt, task_class, max_tokens, validator) -> text


def criteria_codes(spec: dict) -> list[str]:
    return [str(c.get("criterion_code")) for c in spec.get("acceptance_criteria") or []
            if isinstance(c, dict) and c.get("criterion_code")]


def criteria_lines(spec: dict) -> str:
    return "\n".join(f"- {c.get('criterion_code', 'AC')}: {c.get('description', '')}"
                     for c in spec.get("acceptance_criteria") or [] if isinstance(c, dict)) \
        or "- (no acceptance criteria were recorded)"


def valid(text: str, kind: DocKind, codes: list[str]) -> bool:
    """Every required section is present with content, and every acceptance criterion is referenced."""
    body = core_llm._strip_reasoning(text)
    headings = [h.strip().lower() for h in re.findall(r"^##\s+(.+)$", body, re.MULTILINE)]
    for section in kind.sections:
        if not any(section.lower() in h for h in headings):
            return False
    parts = re.split(r"^##\s+.+$", body, flags=re.MULTILINE)[1:]
    if any(not p.strip() for p in parts):
        return False
    return all(code in body for code in codes)


def prompt_for(doc: str, title: str, spec_markdown: str, spec: dict) -> str:
    kind = KINDS[doc]
    located = "\n".join(f"- {hit.get('path')}" + (f" ({', '.join(hit.get('symbols') or [])})" if hit.get("symbols") else "")
                        for hit in (spec.get("located_code") or [])[:12] if isinstance(hit, dict)) or "- none located"
    sections = "\n".join(f"## {s}" for s in kind.sections)
    return (
        f"You are writing the {kind.title} document for one software task. It covers {kind.brief}.\n"
        "Use ONLY the approved requirement, its acceptance criteria and the repository findings below. Do not invent "
        "files, APIs or numbers that are not supported by them; where something is unknown, say so.\n\n"
        f"Write Markdown that starts with '# {kind.title} - {title}' and then has exactly these sections, each with "
        f"real content:\n{sections}\n\n"
        "Refer to every acceptance criterion by its code (for example AC-01) where it is satisfied or tested.\n\n"
        f"### Approved requirement\n{spec_markdown[:16000]}\n\n"
        f"### Acceptance criteria\n{criteria_lines(spec)}\n\n"
        f"### Code located in the repository\n{located}\n")


def template(doc: str, title: str, spec_markdown: str, spec: dict, source: str) -> str:
    kind = KINDS[doc]
    return (f"# {kind.title} - {title}\n\n{TEMPLATE_NOTE}\n\n{source}\n\n## Approved requirement\n\n{spec_markdown}\n\n"
            f"## Acceptance criteria\n\n{criteria_lines(spec)}\n")


def generate(*, kind: str, title: str, spec_markdown: str, spec: dict, source: str,
             write: Writer) -> dict[str, dict]:
    """Returns ``{DOC: {"markdown": ..., "written_by_model": bool, "error": str | None}}`` for the docs ``kind`` needs."""
    out: dict[str, dict] = {}
    codes = criteria_codes(spec)
    for doc in DOCS_FOR_KIND.get(kind, ["PRD", "ARCHITECTURE", "SDD"]):
        dk = KINDS[doc]
        try:
            def check(t: str, dk: DocKind = dk) -> bool:
                return valid(t, dk, codes)

            text = write(prompt_for(doc, title, spec_markdown, spec), dk.task_class, 6144, check)
            body = core_llm._strip_reasoning(text).strip()
            out[doc] = {"markdown": f"{body}\n\n---\n_{source}_\n", "written_by_model": True, "error": None}
        except Exception as exc:  # noqa: BLE001 - any model failure: a labelled template, never a silent fake
            out[doc] = {"markdown": template(doc, title, spec_markdown, spec, source), "written_by_model": False,
                        "error": str(exc)[:500]}
    return out
