"""Knowledge tools: the shared project memory and the code index, as agent tools.

``remember`` writes a versioned PROJECT_SHARED memory through ``context_service.create_memory`` (secret scan,
conflict detection on ``subject_key``, cache invalidation); every later context packet for this project, for any
agent, includes it. A role may only write the memory kinds its catalog entry lists. ``recall`` searches active
project memory; ``find_symbol``, ``find_references`` and ``index_search`` query the code index. All of them are
project-scoped, metered as tool calls and recorded as TOOL_CALL events by ``harness.run_tool``.
"""
from __future__ import annotations

import hashlib
import json
import re
import uuid
from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from . import code_index
from .agent_catalog import CATALOG
from .context_service import MEMORY_KINDS_SHARED, ContextError, create_memory
from .harness_models import AgentRun, PlanTask
from .models import MemoryEntry
from .tools import (
    IndexSearchArgs,
    RecallArgs,
    RememberArgs,
    SymbolArgs,
    ToolArguments,
    ToolError,
)

KNOWLEDGE_ARGUMENTS: dict[str, type[ToolArguments]] = {"remember": RememberArgs, "recall": RecallArgs, "find_symbol": SymbolArgs,
                       "find_references": SymbolArgs, "index_search": IndexSearchArgs}
KNOWLEDGE_TOOLS = frozenset(KNOWLEDGE_ARGUMENTS)


def recall(db: Session, project_id: str, query: str, limit: int = 8) -> list[dict]:
    terms = [t for t in re.findall(r"[A-Za-z0-9_]{3,}", query.lower())][:8]
    if not terms:
        return []
    rows = db.scalars(select(MemoryEntry).where(
        MemoryEntry.project_id == project_id, MemoryEntry.scope == "PROJECT",
        MemoryEntry.selection_status == "ACTIVE", MemoryEntry.memory_kind.in_(MEMORY_KINDS_SHARED),
        or_(*[MemoryEntry.content.ilike(f"%{t}%") for t in terms])).order_by(MemoryEntry.created_at.desc())
        .limit(limit * 3)).all()
    ranked = sorted(rows, key=lambda m: -sum(m.content.lower().count(t) for t in terms))[:limit]
    return [{"memory_id": m.memory_id, "kind": m.memory_kind, "subject": m.subject_key, "text": m.content[:800]}
            for m in ranked]


def run(db: Session, task: PlanTask, *, agent_run_id: str | None, tool_name: str, arguments: dict) -> dict:
    model = KNOWLEDGE_ARGUMENTS[tool_name]
    try:
        args: Any = model.model_validate(arguments)
    except Exception as error:
        raise ToolError("invalid knowledge-tool arguments") from error
    project_id = task.project_id
    output: dict
    if tool_name == "remember":
        role = db.get_one(AgentRun, agent_run_id).role if agent_run_id else task.role
        allowed = CATALOG[role].memory_kinds if role in CATALOG else ()
        kind = args.kind.upper()
        if kind not in allowed:
            output = {"stored": False, "reason": f"{role} may write {', '.join(allowed) or 'no'} memory"}
        else:
            try:
                entry = create_memory(db, actor_type="AGENT", actor_id=agent_run_id or task.plan_task_id,
                                      content=args.text, memory_kind=kind, project_id=project_id,
                                      subject_key=args.subject, change_reason=f"recorded by {role}",
                                      source_refs=[{"ref": r[:300]} for r in args.source_refs]
                                      + [{"plan_task_id": task.plan_task_id}])
                output = {"stored": True, "memory_id": entry.memory_id, "status": entry.selection_status}
            except ContextError as error:
                output = {"stored": False, "reason": error.code}
    elif tool_name == "recall":
        output = {"memories": recall(db, project_id, args.query, args.limit)}
    elif tool_name == "find_symbol":
        output = {"definitions": code_index.find_symbol(db, project_id, args.name)}
    elif tool_name == "find_references":
        output = {"references": code_index.find_references(db, project_id, args.name)}
    else:
        output = {"chunks": code_index.search_chunks(db, project_id, args.query, args.limit)}
    encoded = json.dumps(output, sort_keys=True, default=str)
    return {"operation_id": str(uuid.uuid4()), "status": "SUCCESS", "output": output,
            "audit": {"input_hash": hashlib.sha256(json.dumps(arguments, sort_keys=True).encode()).hexdigest(),
                      "output_hash": hashlib.sha256(encoded.encode()).hexdigest(), "isolation_level": "DATABASE"}}
