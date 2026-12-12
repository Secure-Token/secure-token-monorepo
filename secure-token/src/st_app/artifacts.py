"""Child 07 selective artifact generation.

Deterministic: the same requirement features always give the same selection (no model decides whether a PRD is
needed). Security/API/data/test contracts are mandatory and cannot be skipped. NO_ARTIFACT is recorded
explicitly. Generation uses deterministic templates over the accepted Requirement Contract only (ART-04): no
invented decisions, unresolved items are marked UNRESOLVED and listed. Artifacts bind to the exact requirement
version/hash and PRE snapshot; accepted artifacts are immutable; a requirement change makes only artifacts whose
source inputs changed STALE, and regeneration creates a new version that supersedes the old one.
"""
from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .artifact_models import (
    ArtifactDecisionItem,
    ArtifactDecisionManifest,
    GeneratedArtifact,
)
from .harness import HarnessError
from .models import (
    AcceptanceCriterion,
    Requirement,
    RequirementFinding,
    RequirementVersion,
    Task,
    utcnow,
)

CLASSIFIER_VERSION = "art-cls-v1"
TEMPLATE_VERSION = "tpl-v1"
MANDATORY_TYPES = {"SECURITY_DECISION", "API_CONTRACT", "DATA_CONTRACT", "TEST_PLAN"}
SECTIONS = {
    "PRD": ["Problem", "Actors", "Outcome", "Scope", "Non-goals", "Functional requirements", "Constraints",
            "Success measures", "Acceptance criteria"],
    "UX_JOURNEY": ["Persona and role", "Entry and exit", "Screens", "Fields", "States", "Errors, empty and loading",
                   "Permissions", "Accessibility"],
    "ADR": ["Context", "Decision", "Alternatives rejected", "Rationale", "Consequences", "Failure behavior", "Migration"],
    "SECURITY_DECISION": ["Boundary", "Permission matrix", "Threat scenarios", "Negative tests", "Secret handling"],
    "API_CONTRACT": ["Endpoints and events", "Schema", "Validation", "Authorization", "Idempotency", "Errors",
                     "Compatibility"],
    "DATA_CONTRACT": ["Entities", "Constraints", "Ownership", "Retention", "Migration plan", "Rollback and recovery",
                      "Migration tests"],
    "IMPLEMENTATION_PLAN": ["Task DAG", "Dependencies", "Owners", "Outputs", "Tools", "Rollback"],
    "TEST_PLAN": ["Cases", "Fixtures", "Evidence", "Gates"],
    "RUNBOOK": ["Prerequisites", "Commands", "Recovery and reset"],
    "DOCUMENT_BRIEF": ["Purpose", "Source requirement", "Audience"],
}
AUDIENCE = {"PRD": ["OWNER", "ADMIN", "MEMBER"], "UX_JOURNEY": ["MEMBER"], "ADR": ["ADMIN", "MEMBER"],
            "SECURITY_DECISION": ["OWNER", "ADMIN"], "API_CONTRACT": ["MEMBER"], "DATA_CONTRACT": ["ADMIN", "MEMBER"],
            "IMPLEMENTATION_PLAN": ["MEMBER"], "TEST_PLAN": ["MEMBER"], "RUNBOOK": ["ADMIN"],
            "DOCUMENT_BRIEF": ["MEMBER"]}
KEYWORDS = {
    "security": r"\b(auth\w*|rbac|permission\w*|password\w*|secret\w*|token\w*|tenant\w*|encrypt\w*|login|session\w*|acl)\b",
    "schema": r"\b(schema|migration\w*|table|column\w*|database|index(es)?)\b",
    "api": r"\b(api|endpoint\w*|route\w*|webhook\w*|event\w*|grpc|rest)\b",
    "user_facing": r"\b(ui|screen\w*|page\w*|form\w*|dashboard\w*|button\w*|user[- ]facing|journey)\b",
    "operator": r"\b(environment variable\w*|env var\w*|setup|deploy\w*|startup|runbook|operator\w*)\b",
    "docs_only": r"\b(docs?[- ]only|documentation only|readme)\b",
}


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def current_requirement(db: Session, task_id: str) -> RequirementVersion | None:
    return db.execute(select(RequirementVersion).join(Requirement).where(
        Requirement.task_id == task_id, RequirementVersion.approval_state == "APPROVED")
        .order_by(RequirementVersion.approved_at.desc(), RequirementVersion.version_no.desc()).limit(1)).scalar()


def _criteria(db: Session, version: RequirementVersion) -> list[AcceptanceCriterion]:
    return list(db.scalars(select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id == version.requirement_version_id)
        .order_by(AcceptanceCriterion.criterion_code)).all())


def _as_list(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


def extract_features(db: Session, version: RequirementVersion) -> dict:
    """Deterministic feature vector from the structured contract; explicit flags win over keyword hints."""
    spec = version.formal_spec_json or {}
    text = " ".join([version.description or "", json.dumps(spec.get("functional_requirements", []), default=str)]).lower()
    text = re.sub(r"[_./]", " ", text)  # split identifiers (verify_password -> verify password)
    hint = {name: bool(re.search(pattern, text)) for name, pattern in KEYWORDS.items()}
    modules = _as_list(spec.get("affected_modules") or spec.get("modules"))
    actors = _as_list(spec.get("actors"))

    def flag(key: str, fallback: bool) -> bool:
        return bool(spec[key]) if key in spec else fallback

    category = str(spec.get("task_category") or ("DOCS" if hint["docs_only"] else "CHANGE")).upper()
    return {
        "task_category": category,
        "modules": len(modules), "actors": len(actors), "acceptance_criteria": len(_criteria(db, version)),
        "dependencies": len(_as_list(spec.get("dependencies"))),
        "security_boundary": flag("security_boundary", hint["security"]),
        "schema_change": flag("schema_change", hint["schema"]),
        "interface_change": flag("interface_change", hint["api"]),
        "user_facing": flag("user_facing", hint["user_facing"]),
        "multi_step": flag("multi_step", len(_as_list(spec.get("workflows"))) > 1),
        "new_subsystem": flag("new_subsystem", category in ("NEW_MODULE", "SUBSYSTEM")),
        "operator_setup": flag("operator_setup", hint["operator"]),
        "multi_agent": flag("multi_agent", len(modules) > 1),
        "new_feature": category in ("FEATURE", "NEW_FEATURE") or flag("new_feature", False),
    }


def select_artifacts(features: dict) -> list[dict]:
    """Smallest sufficient artifact set (child 07 fixed matrix). Every type gets a recorded decision."""
    f = features
    docs_only = f["task_category"] == "DOCS"
    protected_mutation = not docs_only
    rules = {
        "SECURITY_DECISION": (f["security_boundary"], "AUTH_BOUNDARY_CHANGE", "Auth/RBAC/data-boundary change: mandatory regardless of size"),
        "DATA_CONTRACT": (f["schema_change"], "SCHEMA_CHANGE", "Schema change needs data contract, migration and rollback plan"),
        "API_CONTRACT": (f["interface_change"], "INTERFACE_CHANGE", "API/event change needs compatibility and error contract"),
        "ADR": (f["new_subsystem"], "NEW_SUBSYSTEM", "New subsystem or material trade-off"),
        "PRD": (f["new_feature"] or f["actors"] > 1 or (f["user_facing"] and f["multi_step"]), "NEW_CAPABILITY",
                "New user-facing capability or multiple actors/outcomes"),
        "UX_JOURNEY": (f["user_facing"] and (f["new_feature"] or f["multi_step"]), "USER_JOURNEY",
                       "Multi-step or new user-facing journey"),
        "IMPLEMENTATION_PLAN": (f["modules"] > 1 or f["dependencies"] > 0 or f["multi_agent"] or f["schema_change"],
                                "MULTI_TASK", "More than one assignable task, module, dependency or migration"),
        "TEST_PLAN": (protected_mutation, "PROTECTED_MUTATION", "Every protected mutation needs a test plan"),
        "RUNBOOK": (f["operator_setup"], "OPERATOR_SETUP", "New operator setup, env vars, startup or recovery flow"),
        "DOCUMENT_BRIEF": (docs_only, "DOCS_ONLY", "Docs-only change: brief linked to the source requirement"),
    }
    out = []
    for artifact_type, (generate, code, why) in rules.items():
        mandatory = generate and artifact_type in MANDATORY_TYPES
        out.append({"artifact_type": artifact_type, "decision": "GENERATE" if generate else "SKIP",
                    "reason_code": code if generate else "NOT_APPLICABLE",
                    "rationale": why if generate else f"Skipped: {why.lower()} does not apply",
                    "required": generate, "mandatory": mandatory, "sections": SECTIONS[artifact_type] if generate else [],
                    "audience": AUDIENCE[artifact_type], "estimated_tokens": 0})
    if not any(o["decision"] == "GENERATE" and o["artifact_type"] not in ("TEST_PLAN", "DOCUMENT_BRIEF") for o in out):
        out.append({"artifact_type": "NO_ARTIFACT", "decision": "SKIP", "reason_code": "CONTRACT_SUFFICIENT",
                    "rationale": "Requirement contract and task record are sufficient; only the compact test plan is "
                                 "generated", "required": False, "mandatory": False, "sections": [], "audience": [],
                    "estimated_tokens": 0})
    return out


def _manifest_view_items(db: Session, manifest: ArtifactDecisionManifest) -> list[ArtifactDecisionItem]:
    return list(db.scalars(select(ArtifactDecisionItem).where(ArtifactDecisionItem.manifest_id == manifest.manifest_id)
                           .order_by(ArtifactDecisionItem.artifact_type)).all())


def _manifest_hash(db: Session, manifest: ArtifactDecisionManifest) -> str:
    return _hash({"requirement_hash": manifest.requirement_hash, "items": [
        {"type": i.artifact_type, "decision": i.decision, "sections": i.sections, "waived": bool(i.waived_by_user_id)}
        for i in _manifest_view_items(db, manifest)]})


def propose_manifest(db: Session, task_id: str, *, user_id: str) -> ArtifactDecisionManifest:
    version = current_requirement(db, task_id)
    if version is None or version.readiness_state != "R2":
        raise HarnessError("REQUIREMENT_NOT_APPROVED", "artifact selection runs after an approved R2 requirement")
    existing = db.scalar(select(ArtifactDecisionManifest).where(
        ArtifactDecisionManifest.task_id == task_id, ArtifactDecisionManifest.status != "SUPERSEDED",
        ArtifactDecisionManifest.requirement_version_id == version.requirement_version_id))
    if existing is not None:
        return existing  # idempotent: one live manifest per requirement version
    for old in db.scalars(select(ArtifactDecisionManifest).where(ArtifactDecisionManifest.task_id == task_id,
                                                                 ArtifactDecisionManifest.status != "SUPERSEDED")).all():
        old.status = "SUPERSEDED"
    task = db.get_one(Task, task_id)
    features = extract_features(db, version)
    manifest = ArtifactDecisionManifest(project_id=task.project_id, task_id=task_id,
                                        requirement_version_id=version.requirement_version_id,
                                        requirement_hash=version.requirement_hash, classifier_version=CLASSIFIER_VERSION,
                                        features=features, created_by_user_id=user_id)
    db.add(manifest)
    db.flush()
    for item in select_artifacts(features):
        db.add(ArtifactDecisionItem(manifest_id=manifest.manifest_id, template_version=TEMPLATE_VERSION, **item))
    db.flush()
    return manifest


def _draft(db: Session, manifest_id: str) -> ArtifactDecisionManifest:
    manifest = db.get(ArtifactDecisionManifest, manifest_id)
    if manifest is None:
        raise HarnessError("NOT_FOUND", "manifest not found", status=404)
    if manifest.status != "DRAFT":
        raise HarnessError("INVALID_STATE", f"manifest is {manifest.status}")
    return manifest


def request_artifact(db: Session, manifest_id: str, artifact_type: str, *, reason: str) -> ArtifactDecisionItem:
    """The user may always ask for an additional artifact."""
    _draft(db, manifest_id)
    if artifact_type not in SECTIONS:
        raise HarnessError("INVALID_ARTIFACT", artifact_type, status=422)
    item = db.scalar(select(ArtifactDecisionItem).where(ArtifactDecisionItem.manifest_id == manifest_id,
                                                        ArtifactDecisionItem.artifact_type == artifact_type))
    if item is None:
        raise HarnessError("NOT_FOUND", f"{artifact_type} has no decision row", status=404)
    if item.decision == "GENERATE":
        return item
    item.decision, item.source, item.reason_code = "GENERATE", "USER", "USER_REQUESTED"
    item.rationale, item.required, item.sections = reason[:2000], True, SECTIONS[artifact_type]
    db.flush()
    return item


def waive_artifact(db: Session, manifest_id: str, artifact_type: str, *, user_id: str, role: str,
                   reason: str) -> ArtifactDecisionItem:
    """Only OWNER/ADMIN may skip a selected optional artifact; mandatory contracts can never be skipped."""
    _draft(db, manifest_id)
    if role not in ("OWNER", "ADMIN"):
        raise HarnessError("FORBIDDEN", "only OWNER/ADMIN may skip a selected artifact", status=403)
    if not reason.strip():
        raise HarnessError("REASON_REQUIRED", "skipping a selected artifact needs a reason", status=422)
    item = db.scalar(select(ArtifactDecisionItem).where(ArtifactDecisionItem.manifest_id == manifest_id,
                                                        ArtifactDecisionItem.artifact_type == artifact_type))
    if item is None or item.decision != "GENERATE":
        raise HarnessError("NOT_SELECTED", f"{artifact_type} is not selected", status=409)
    if item.mandatory:
        raise HarnessError("MANDATORY_ARTIFACT", f"{artifact_type} is mandatory and cannot be skipped", status=403)
    item.decision, item.required, item.waived_by_user_id, item.waive_reason = "SKIP", False, user_id, reason[:2000]
    db.flush()
    return item


def accept_manifest(db: Session, manifest_id: str, *, user_id: str, role: str, manifest_hash: str) -> ArtifactDecisionManifest:
    manifest = _draft(db, manifest_id)
    if role not in ("OWNER", "ADMIN", "REVIEWER", "MEMBER"):
        raise HarnessError("FORBIDDEN", "viewers cannot accept a manifest", status=403)
    version = current_requirement(db, manifest.task_id)
    if version is None or version.requirement_version_id != manifest.requirement_version_id:
        manifest.status = "SUPERSEDED"
        db.flush()
        raise HarnessError("STALE", "the requirement changed; propose a new manifest")
    current = _manifest_hash(db, manifest)
    if manifest_hash != current:
        raise HarnessError("HASH_MISMATCH", "the manifest changed since it was displayed")
    manifest.status, manifest.manifest_hash = "ACCEPTED", current
    manifest.accepted_by_user_id, manifest.accepted_at = user_id, utcnow()
    db.flush()
    return manifest


# ------------------------------------------------------------------ generation
def _source_inputs(db: Session, artifact_type: str, version: RequirementVersion) -> tuple[dict[str, Any], list[str]]:
    """The exact contract fields an artifact type is built from (drives scoped staleness)."""
    spec = version.formal_spec_json or {}
    criteria = [{"code": c.criterion_code, "description": c.description, "criticality": c.criticality}
                for c in _criteria(db, version)]
    base = {"description": version.description}
    table: dict[str, dict[str, Any]] = {
        "PRD": {**base, "functional_requirements": spec.get("functional_requirements"), "actors": spec.get("actors"),
                "scope": spec.get("scope"), "non_goals": spec.get("non_goals"), "criteria": criteria},
        "UX_JOURNEY": {**base, "actors": spec.get("actors"), "workflows": spec.get("workflows")},
        "ADR": {**base, "decisions": spec.get("decisions"), "constraints": spec.get("constraints")},
        "SECURITY_DECISION": {**base, "security": spec.get("security"), "roles": spec.get("roles"),
                              "criteria": criteria},
        "API_CONTRACT": {**base, "interfaces": spec.get("interfaces"), "criteria": criteria},
        "DATA_CONTRACT": {**base, "entities": spec.get("entities"), "retention": spec.get("retention")},
        "IMPLEMENTATION_PLAN": {**base, "modules": spec.get("affected_modules") or spec.get("modules"),
                                "dependencies": spec.get("dependencies")},
        "TEST_PLAN": {"criteria": criteria},
        "RUNBOOK": {**base, "operations": spec.get("operations")},
        "DOCUMENT_BRIEF": {**base},
    }
    pick = table[artifact_type]
    return pick, [c["code"] for c in criteria if artifact_type in ("PRD", "SECURITY_DECISION", "API_CONTRACT",
                                                                   "TEST_PLAN")]


def _section_body(artifact_type: str, section: str, inputs: dict, db: Session, version: RequirementVersion) -> str | None:
    """Content only from the contract. None => UNRESOLVED (never invented)."""
    criteria = inputs.get("criteria") or []
    spec = version.formal_spec_json or {}

    def bullets(values) -> str | None:
        values = _as_list(values)
        return "\n".join(f"- {v if not isinstance(v, dict) else json.dumps(v, sort_keys=True)}" for v in values) or None

    table = {
        ("PRD", "Problem"): inputs.get("description"), ("PRD", "Actors"): bullets(inputs.get("actors")),
        ("PRD", "Outcome"): spec.get("expected_outcome"), ("PRD", "Scope"): bullets(inputs.get("scope")),
        ("PRD", "Non-goals"): bullets(inputs.get("non_goals")),
        ("PRD", "Functional requirements"): bullets(inputs.get("functional_requirements")),
        ("PRD", "Constraints"): bullets(spec.get("constraints")), ("PRD", "Success measures"): bullets(spec.get("metrics")),
        ("UX_JOURNEY", "Persona and role"): bullets(inputs.get("actors")),
        ("UX_JOURNEY", "Screens"): bullets(inputs.get("workflows")),
        ("ADR", "Context"): inputs.get("description"), ("ADR", "Decision"): bullets(inputs.get("decisions")),
        ("SECURITY_DECISION", "Boundary"): inputs.get("description"),
        ("SECURITY_DECISION", "Permission matrix"): bullets(inputs.get("roles")),
        ("API_CONTRACT", "Endpoints and events"): bullets(inputs.get("interfaces")),
        ("DATA_CONTRACT", "Entities"): bullets(inputs.get("entities")),
        ("DATA_CONTRACT", "Retention"): bullets(inputs.get("retention")),
        ("IMPLEMENTATION_PLAN", "Task DAG"): bullets(inputs.get("modules")),
        ("IMPLEMENTATION_PLAN", "Dependencies"): bullets(inputs.get("dependencies")),
        ("RUNBOOK", "Commands"): bullets(inputs.get("operations")),
        ("DOCUMENT_BRIEF", "Purpose"): inputs.get("description"),
        ("DOCUMENT_BRIEF", "Source requirement"): f"Approved requirement v1.{version.version_no - 1}",
    }
    if section in ("Acceptance criteria", "Cases", "Negative tests", "Errors"):
        rows = [c for c in criteria if section != "Negative tests" or c["criticality"] in ("MANDATORY", "CRITICAL")]
        return "\n".join(f"- **{c['code']}** ({c['criticality']}): {c['description']}" for c in rows) or None
    if section == "Gates":
        gated = [c["code"] for c in criteria if c["criticality"] in ("MANDATORY", "CRITICAL")]
        return ("Deterministic evidence required for: " + ", ".join(gated)) if gated else None
    value = table.get((artifact_type, section))
    return value if value else None


def generate_artifact(db: Session, item: ArtifactDecisionItem, *, user_id: str, change_reason: str | None = None,
                      supersedes: GeneratedArtifact | None = None) -> GeneratedArtifact:
    from .snapshots import current_pre_snapshot

    manifest = db.get_one(ArtifactDecisionManifest, item.manifest_id)
    if manifest.status != "ACCEPTED":
        raise HarnessError("MANIFEST_NOT_ACCEPTED", "generate only after the selection manifest is accepted")
    if item.decision != "GENERATE":
        raise HarnessError("NOT_SELECTED", f"{item.artifact_type} was not selected", status=409)
    version = current_requirement(db, manifest.task_id)
    if version is None or version.requirement_version_id != manifest.requirement_version_id:
        raise HarnessError("STALE", "requirement changed since manifest acceptance; propose a new manifest")
    live = db.scalar(select(GeneratedArtifact).where(GeneratedArtifact.task_id == manifest.task_id,
                                                     GeneratedArtifact.artifact_type == item.artifact_type,
                                                     GeneratedArtifact.status.in_(("DRAFT", "ACCEPTED"))))
    if live is not None and supersedes is None:
        if live.source_fingerprint == _hash(_source_inputs(db, item.artifact_type, version)[0]):
            live.reuse_count += 1  # no duplicate current artifact: reuse it
            db.flush()
            return live
        raise HarnessError("STALE_ARTIFACT", "a live artifact is stale; regenerate it explicitly")
    inputs, refs = _source_inputs(db, item.artifact_type, version)
    snapshot = current_pre_snapshot(db, manifest.task_id)
    requirement = db.get_one(Requirement, version.requirement_id)
    unresolved_findings = [f.description for f in db.scalars(select(RequirementFinding).where(
        RequirementFinding.requirement_version_id == version.requirement_version_id,
        RequirementFinding.resolved.is_(False))).all()]
    lines = [f"# {item.artifact_type.replace('_', ' ').title()} — {requirement.title}", "",
             f"Based on approved requirement v1.{version.version_no - 1}"
             + (f"; PRE snapshot `{snapshot.snapshot_hash}`" if snapshot else "; PRE snapshot not yet approved"),
             f"Template {TEMPLATE_VERSION}; generator deterministic-template; selection reason {item.reason_code}.", ""]
    unresolved = []
    for section in item.sections:
        body = _section_body(item.artifact_type, section, inputs, db, version)
        if body is None:
            unresolved.append(section)
            body = "UNRESOLVED — not stated in the approved requirement contract; decide before relying on this section."
        lines += [f"## {section}", "", body, ""]
    lines += ["## Assumptions", "", "\n".join(f"- {a}" for a in _as_list(version.assumptions_json)) or "- None recorded",
              "", "## Open questions", "", "\n".join(f"- {q}" for q in unresolved_findings) or "- None recorded", ""]
    content = "\n".join(lines)
    number = (db.scalar(select(func.max(GeneratedArtifact.version_no)).where(
        GeneratedArtifact.task_id == manifest.task_id, GeneratedArtifact.artifact_type == item.artifact_type)) or 0) + 1
    if supersedes is not None:
        supersedes.status = "SUPERSEDED"
        db.flush()
    row = GeneratedArtifact(project_id=manifest.project_id, task_id=manifest.task_id, item_id=item.item_id,
                            artifact_type=item.artifact_type, version_no=number, title=lines[0][2:][:255],
                            requirement_version_id=version.requirement_version_id,
                            requirement_hash=version.requirement_hash,
                            snapshot_id=snapshot.project_snapshot_id if snapshot else None,
                            snapshot_hash=snapshot.snapshot_hash if snapshot else None,
                            template_version=TEMPLATE_VERSION, generator="deterministic-template", source_refs=refs,
                            source_fingerprint=_hash(inputs), unresolved=unresolved + unresolved_findings,
                            content_markdown=content, content_hash=hashlib.sha256(content.encode()).hexdigest(),
                            supersedes_artifact_id=supersedes.artifact_id if supersedes else None,
                            change_reason=change_reason, created_by_user_id=user_id)
    db.add(row)
    db.flush()
    validate_artifact(db, row, item)
    return row


def validate_artifact(db: Session, artifact: GeneratedArtifact, item: ArtifactDecisionItem) -> None:
    """Structure + traceability: every required section heading present; every AC reference exists."""
    missing = [s for s in item.sections if f"## {s}\n" not in artifact.content_markdown]
    known = {c.criterion_code for c in db.scalars(select(AcceptanceCriterion).where(
        AcceptanceCriterion.requirement_version_id == artifact.requirement_version_id)).all()}
    unknown = [ref for ref in artifact.source_refs if ref not in known]
    if missing or unknown:
        raise HarnessError("ARTIFACT_INVALID", f"missing sections {missing}, unknown refs {unknown}", status=422)


def accept_artifact(db: Session, artifact: GeneratedArtifact, *, user_id: str, role: str, content_hash: str) -> GeneratedArtifact:
    if role not in ("OWNER", "ADMIN", "REVIEWER", "MEMBER"):
        raise HarnessError("FORBIDDEN", "viewers cannot accept artifacts", status=403)
    if artifact.status != "DRAFT":
        raise HarnessError("INVALID_STATE", f"artifact is {artifact.status}")
    if content_hash != artifact.content_hash:
        raise HarnessError("HASH_MISMATCH", "acceptance must name the exact content hash")
    if artifact.artifact_type in ("SECURITY_DECISION", "DATA_CONTRACT", "ADR") and role not in ("OWNER", "ADMIN"):
        raise HarnessError("FORBIDDEN", "architecture/data/security contracts need OWNER/ADMIN approval", status=403)
    if is_stale(db, artifact):
        artifact.status = "STALE"
        db.flush()
        raise HarnessError("STALE", "the artifact's source changed; regenerate it")
    artifact.status, artifact.accepted_by_user_id, artifact.accepted_at = "ACCEPTED", user_id, utcnow()
    db.flush()
    return artifact


def is_stale(db: Session, artifact: GeneratedArtifact) -> bool:
    version = current_requirement(db, artifact.task_id)
    if version is None:
        return True
    return _hash(_source_inputs(db, artifact.artifact_type, version)[0]) != artifact.source_fingerprint


def refresh_staleness(db: Session, task_id: str) -> list[str]:
    """Scoped: only artifacts whose own source inputs changed become STALE (an AC edit leaves the ADR alone)."""
    changed = []
    for artifact in db.scalars(select(GeneratedArtifact).where(GeneratedArtifact.task_id == task_id,
                                                               GeneratedArtifact.status.in_(("DRAFT", "ACCEPTED")))).all():
        if is_stale(db, artifact):
            artifact.status = "STALE"
            changed.append(artifact.artifact_type)
    db.flush()
    return sorted(changed)


def regenerate(db: Session, artifact: GeneratedArtifact, *, user_id: str, reason: str) -> GeneratedArtifact:
    """New version under the current accepted manifest; the old one is SUPERSEDED, never overwritten."""
    if artifact.status not in ("STALE", "REJECTED"):
        raise HarnessError("INVALID_STATE", "only stale or rejected artifacts are regenerated")
    manifest = db.scalar(select(ArtifactDecisionManifest).where(ArtifactDecisionManifest.task_id == artifact.task_id,
                                                                ArtifactDecisionManifest.status == "ACCEPTED")
                         .order_by(ArtifactDecisionManifest.accepted_at.desc()).limit(1))
    version = current_requirement(db, artifact.task_id)
    if manifest is None or version is None or manifest.requirement_version_id != version.requirement_version_id:
        raise HarnessError("MANIFEST_NOT_ACCEPTED", "accept a manifest for the current requirement first")
    item = db.scalar(select(ArtifactDecisionItem).where(ArtifactDecisionItem.manifest_id == manifest.manifest_id,
                                                        ArtifactDecisionItem.artifact_type == artifact.artifact_type))
    if item is None or item.decision != "GENERATE":
        artifact.status = "SUPERSEDED"
        db.flush()
        raise HarnessError("NOT_SELECTED", "the current manifest no longer selects this artifact", status=409)
    return generate_artifact(db, item, user_id=user_id, change_reason=reason[:255], supersedes=artifact)


def handoff_problems(db: Session, task_id: str, requirement_version_id: str) -> list[str]:
    """Harness handoff requires an accepted manifest for this requirement and every selected artifact accepted
    and current."""
    manifest = db.scalar(select(ArtifactDecisionManifest).where(
        ArtifactDecisionManifest.task_id == task_id, ArtifactDecisionManifest.status == "ACCEPTED",
        ArtifactDecisionManifest.requirement_version_id == requirement_version_id))
    if manifest is None:
        return ["ARTIFACT_MANIFEST_NOT_ACCEPTED"]
    problems = []
    for item in _manifest_view_items(db, manifest):
        if item.decision != "GENERATE":
            continue
        accepted = db.scalar(select(GeneratedArtifact).where(GeneratedArtifact.task_id == task_id,
                                                             GeneratedArtifact.artifact_type == item.artifact_type,
                                                             GeneratedArtifact.status == "ACCEPTED"))
        if accepted is None or is_stale(db, accepted):
            problems.append(f"{item.artifact_type}_NOT_ACCEPTED")
    return problems


def manifest_view(db: Session, manifest: ArtifactDecisionManifest) -> dict:
    return {"manifest_id": manifest.manifest_id, "task_id": manifest.task_id, "status": manifest.status,
            "requirement_version_id": manifest.requirement_version_id, "requirement_hash": manifest.requirement_hash,
            "classifier_version": manifest.classifier_version, "features": manifest.features,
            "manifest_hash": manifest.manifest_hash or _manifest_hash(db, manifest),
            "accepted_by_user_id": manifest.accepted_by_user_id,
            "items": [{"item_id": i.item_id, "artifact_type": i.artifact_type, "decision": i.decision,
                       "reason_code": i.reason_code, "rationale": i.rationale, "required": i.required,
                       "mandatory": i.mandatory, "sections": i.sections, "audience": i.audience, "source": i.source,
                       "template_version": i.template_version, "estimated_tokens": i.estimated_tokens,
                       "waived_by_user_id": i.waived_by_user_id, "waive_reason": i.waive_reason}
                      for i in _manifest_view_items(db, manifest)]}


def artifact_view(a: GeneratedArtifact, *, with_content: bool = False) -> dict:
    view = {"artifact_id": a.artifact_id, "artifact_type": a.artifact_type, "version_no": a.version_no,
            "status": a.status, "title": a.title, "requirement_version_id": a.requirement_version_id,
            "requirement_hash": a.requirement_hash, "snapshot_id": a.snapshot_id, "snapshot_hash": a.snapshot_hash,
            "template_version": a.template_version, "generator": a.generator, "source_refs": a.source_refs,
            "unresolved": a.unresolved, "content_hash": a.content_hash, "central_tokens": a.central_tokens,
            "local_tokens": a.local_tokens, "reuse_count": a.reuse_count,
            "supersedes_artifact_id": a.supersedes_artifact_id, "change_reason": a.change_reason,
            "accepted_by_user_id": a.accepted_by_user_id, "created_at": a.created_at.isoformat()}
    if with_content:
        view["content_markdown"] = a.content_markdown
    return view
