"""The agent roster: what each role may do, and how the harness (never the user) picks an agent for a task.

Every project gets one ACTIVE agent per role (``ensure_project_roster``). When a plan is created the harness
assigns each plan task to an agent of the task's role (``select_agent``) and issues that agent a task-scoped,
least-privilege grant (``issue_task_grant``): tools are the plan task's tools within the role ceiling, paths are
its write paths, and spec 09's default budgets apply. Grants last at most two hours; the worker renews an
expired grant for the same task when it claims work (``active_grant``), and a revoked grant is never renewed.

Authorization comes from the human who approved the plan (``created_by_user_id``); the audit log records every
harness-issued grant.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .harness_models import ACTIVE_AGENT_RUN_STATES, AGENT_ROLES, AgentRun
from .identity import AGENT_GRANT_MAX, audit
from .identity_models import AgentGrant, AgentIdentity
from .models import utcnow
from .tool_names import WRITE_TOOLS

READ = ("read_file", "list_directory", "search_code", "inspect_diff", "find_symbol", "find_references",
        "index_search", "recall")
WRITE = WRITE_TOOLS


@dataclass(frozen=True)
class AgentRole:
    role: str
    name: str
    purpose: str
    capabilities: tuple[str, ...]
    tools: frozenset[str]
    memory_kinds: tuple[str, ...]  # what the agent may write to shared project memory via ``remember``
    task_types: tuple[str, ...]
    model_classes: tuple[str, ...] = ("LOCAL", "CENTRAL")
    max_model_calls: int = 20
    max_tool_calls: int = 100
    central_token_cap: int = 30_000
    local_token_cap: int = 15_000


CATALOG: dict[str, AgentRole] = {r.role: r for r in (
    AgentRole("COORDINATOR", "Coordinator", "Owns a plan run: sequencing, escalation and handoffs between agents.",
              ("track plan progress", "route handoffs", "escalate blockers to the project owner"),
              frozenset((*READ, "remember")), ("DECISION", "SUMMARY"), ("REVIEW",)),
    AgentRole("REQUIREMENT_ANALYST", "Requirement analyst",
              "Classifies intake, asks ranked clarifications and writes the fix, change or requirements spec.",
              ("classify intent", "locate affected code", "write specs with acceptance criteria"),
              frozenset((*READ, "remember")), ("PROJECT_FACT", "DECISION"), ("DISCOVERY",)),
    AgentRole("CONTEXT_CURATOR", "Context curator",
              "Reads the code index and research, reproduces defects and records project facts for other agents.",
              ("query the code index", "reproduce defects", "summarise findings into shared memory"),
              frozenset((*READ, "remember")), ("PROJECT_FACT", "SEMANTIC", "EPISODIC"), ("DISCOVERY",)),
    AgentRole("PLANNER", "Planner", "Splits approved work into modules, interfaces and a test plan.",
              ("propose modules", "define interfaces", "plan tests"),
              frozenset((*READ, "remember")), ("DECISION", "PROCEDURAL"), ("INTERFACE",)),
    AgentRole("IMPLEMENTER", "Implementer", "The only role that changes code, inside its granted paths.",
              ("edit files in granted paths", "write tests", "run tests"),
              frozenset((*READ, *WRITE, "run_tests", "remember")), ("EPISODIC", "PROCEDURAL"),
              ("IMPLEMENTATION", "CONFLICT_RESOLUTION")),
    AgentRole("TESTER", "Tester", "Runs the verification commands and reports evidence per acceptance criterion.",
              ("run tests and allowed commands", "report evidence"),
              frozenset((*READ, "run_tests", "run_command", "remember")), ("EPISODIC",), ("TEST",)),
    AgentRole("REVIEWER", "Reviewer", "Reviews merged changes against the spec before a human decides.",
              ("inspect diffs", "check acceptance criteria", "flag unmapped changes"),
              frozenset((*READ, "remember")), ("DECISION", "EPISODIC"), ("REVIEW",)),
    AgentRole("DOC_GENERATOR", "Documentation writer", "Writes the documents the artifact manifest selects.",
              ("write selected documents", "keep documents bound to the approved version"),
              frozenset((*READ, "remember")), ("SUMMARY",), ("DOCS",)),
)}
assert set(CATALOG) == set(AGENT_ROLES), "every harness role needs a catalog entry"


def role_tools(role: str) -> frozenset[str]:
    return CATALOG[role].tools if role in CATALOG else frozenset(READ)


def describe() -> list[dict]:
    return [{"role": r.role, "name": r.name, "purpose": r.purpose, "capabilities": list(r.capabilities),
             "tools": sorted(r.tools), "memory_kinds": list(r.memory_kinds), "task_types": list(r.task_types),
             "limits": {"model_calls": r.max_model_calls, "tool_calls": r.max_tool_calls,
                        "central_tokens": r.central_token_cap, "local_tokens": r.local_token_cap}}
            for r in CATALOG.values()]


def ensure_project_roster(db: Session, project_id: str, created_by_user_id: str) -> dict[str, str]:
    """One ACTIVE agent per role (existing agents are kept). Returns role -> agent_id of the first active agent."""
    existing = db.execute(select(AgentIdentity.agent_type, AgentIdentity.agent_id).where(
        AgentIdentity.project_id == project_id, AgentIdentity.status == "ACTIVE")
        .order_by(AgentIdentity.created_at)).all()
    roster: dict[str, str] = {}
    for role, agent_id in existing:
        roster.setdefault(role, agent_id)
    for role, spec in CATALOG.items():
        if role in roster:
            continue
        agent = AgentIdentity(project_id=project_id, agent_name=spec.name, agent_type=role,
                              created_by_user_id=created_by_user_id)
        db.add(agent)
        db.flush()
        audit(db, "AGENT_CREATED", "agent_identity", agent.agent_id, actor_id=created_by_user_id,
              project_id=project_id, metadata={"agent_type": role, "source": "HARNESS_ROSTER"})
        roster[role] = agent.agent_id
    return roster


def select_agent(db: Session, project_id: str, role: str, created_by_user_id: str) -> str:
    """The least-busy ACTIVE agent of ``role`` (oldest first on ties); the roster is created on demand."""
    ensure_project_roster(db, project_id, created_by_user_id)
    busy = (select(AgentRun.agent_id, func.count().label("runs")).where(
        AgentRun.project_id == project_id, AgentRun.status.in_(ACTIVE_AGENT_RUN_STATES))
        .group_by(AgentRun.agent_id).subquery())
    row = db.execute(select(AgentIdentity.agent_id).outerjoin(busy, busy.c.agent_id == AgentIdentity.agent_id)
                     .where(AgentIdentity.project_id == project_id, AgentIdentity.agent_type == role,
                            AgentIdentity.status == "ACTIVE")
                     # custom agents (with owner instructions) are preferred for their role, then the least busy
                     .order_by(AgentIdentity.instructions_md.is_(None), func.coalesce(busy.c.runs, 0),
                               AgentIdentity.created_at).limit(1)).first()
    assert row is not None  # ensure_project_roster guarantees one
    return row[0]


def issue_task_grant(db: Session, *, agent_id: str, project_id: str, task_id: str, role: str, tools: set[str],
                     paths: list[str], created_by_user_id: str) -> AgentGrant:
    spec = CATALOG[role]
    allowed = sorted((set(tools) | {"remember", "recall"}) & spec.tools)
    grant = AgentGrant(agent_id=agent_id, project_id=project_id, task_id=task_id, scopes=["TASK"],
                       allowed_tools=allowed, allowed_paths=sorted(set(paths)), model_classes=list(spec.model_classes),
                       central_token_cap=spec.central_token_cap, local_token_cap=spec.local_token_cap,
                       max_calls=spec.max_model_calls, max_tool_calls=spec.max_tool_calls,
                       network_policy="NONE", expires_at=utcnow() + AGENT_GRANT_MAX,
                       created_by_user_id=created_by_user_id)
    db.add(grant)
    db.flush()
    audit(db, "AGENT_GRANT_ISSUED", "agent_grant", grant.grant_id, actor_id=created_by_user_id,
          project_id=project_id, metadata={"agent_id": agent_id, "role": role, "task_id": task_id,
                                           "tools": allowed, "source": "HARNESS"})
    return grant


def active_grant(db: Session, *, agent_id: str, project_id: str, task_id: str) -> AgentGrant | None:
    """A live grant for this agent and task. An expired (never revoked) harness grant is renewed with the same
    scope, because the plan the human approved is still in force; a revoked grant stays revoked."""
    grants = db.scalars(select(AgentGrant).where(
        AgentGrant.agent_id == agent_id, AgentGrant.project_id == project_id,
        (AgentGrant.task_id == task_id) | AgentGrant.task_id.is_(None)).order_by(AgentGrant.created_at.desc())).all()
    if not grants:
        return None
    latest = grants[0]
    if latest.revoked_at is not None:
        return None
    if latest.expires_at > utcnow():
        return latest
    if latest.task_id != task_id or (utcnow() - latest.expires_at) > timedelta(days=7):
        return None
    agent = db.get(AgentIdentity, agent_id)
    if agent is None or agent.status != "ACTIVE":
        return None
    return issue_task_grant(db, agent_id=agent_id, project_id=project_id, task_id=task_id, role=agent.agent_type,
                            tools=set(latest.allowed_tools), paths=list(latest.allowed_paths),
                            created_by_user_id=latest.created_by_user_id)
