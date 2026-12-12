"""Live capability runs: can the built product debug a repository and build a new product with a real local model?

    .venv/Scripts/python.exe scripts/capability_run.py [--scenario debug|build|all] [--model qwen3:4b]
                                                       [--use-model-proposal] [--minutes 25]

Each scenario runs the real pipeline on an isolated, throwaway schema: approved requirement and PRE snapshot,
accepted artifacts, auto-planner, agent grants (LOCAL models only), the real worker with the real Ollama model,
sandboxed verification, independent review and merge. Nothing is scripted except the human reviewer, who approves a
task only after its verification evidence passed (the harness never offers anything else for review).
Results, good or bad, are appended to docs/CAPABILITY_RESULTS.md exactly as measured.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
RESULTS = ROOT / "docs" / "CAPABILITY_RESULTS.md"
VERIFY = "python -m unittest discover -s tests -t ."
TERMINAL = ("SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED", "SUPERSEDED")

SCENARIOS = {
    "debug": {
        "fixture": "bugfix-repo",
        "request": "The failing test shows an off-by-one: page_count drops the partial last page. Debug and fix it.",
        "spec": {"task_category": "BUGFIX", "verification_command": VERIFY},
        "criteria": [("AC-1", "all pager tests pass")],
        "agents": ["CONTEXT_CURATOR", "IMPLEMENTER", "TESTER"],
    },
    "build": {
        "fixture": "greenfield",
        "request": ("Build a command-line todo app in a `todo` package: `add <title>`, `list` and `done <id>` "
                    "commands, items persisted to a JSON file, with unittest tests under tests/."),
        "spec": {"task_category": "NEW_PRODUCT", "modules": ["todo"], "verification_command": VERIFY},
        "criteria": [("AC-1", "add/list/done work"), ("AC-2", "automated tests pass")],
        "agents": ["CONTEXT_CURATOR", "PLANNER", "IMPLEMENTER", "TESTER"],
    },
}
TOOLS = {
    "CONTEXT_CURATOR": ["read_file", "list_directory", "search_code"],
    "PLANNER": ["read_file", "list_directory", "search_code"],
    "IMPLEMENTER": ["read_file", "list_directory", "search_code", "create_file", "modify_file", "apply_patch"],
    "TESTER": ["read_file", "list_directory", "search_code", "run_tests"],
}


def unittest_status(repo: Path) -> dict:
    if not (repo / "tests").is_dir():
        return {"exit_code": None, "summary": "no tests directory"}
    run = subprocess.run([sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."], cwd=repo,
                         capture_output=True, text=True, timeout=300, check=False)
    tail = (run.stderr or run.stdout).strip().splitlines()
    return {"exit_code": run.returncode, "summary": " / ".join(tail[-2:])[:200]}


def run_scenario(name: str, *, minutes: float, use_proposal: bool) -> dict:
    from sqlalchemy import func, select

    from src.st_app import core_llm
    from src.st_app.context_service import index_repository
    from src.st_app.database import SessionLocal
    from src.st_app.harness import activate_plan, review_and_merge
    from src.st_app.harness_models import AgentHandoff, PlanTask
    from src.st_app.identity import add_owner_membership, create_account
    from src.st_app.identity_models import AgentGrant, AgentIdentity, ProjectMembership
    from src.st_app.models import (
        AcceptanceCriterion,
        ModelCall,
        Project,
        ProjectSnapshot,
        Requirement,
        RequirementVersion,
        Task,
        TokenUsageSnapshot,
        utcnow,
    )
    from src.st_app.planner import auto_plan, model_proposer
    from src.st_app.services import snapshot_directory
    from src.st_app.snapshots import manifest_hash
    from src.st_app.worker import run_once
    from tests.integration.test_context_retrieval import accept_selected_artifacts

    scenario = SCENARIOS[name]
    workdir = Path(tempfile.mkdtemp(prefix=f"st_capability_{name}_"))
    repo = workdir / "repo"
    shutil.copytree(ROOT / "tests" / "fixtures" / scenario["fixture"], repo)
    before = unittest_status(repo)
    started = time.monotonic()
    tag = uuid4().hex[:6]
    with SessionLocal() as db:
        owner = create_account(db, f"owner.{tag}@example.test", "Capability Owner", uuid4().hex + "Aa1!")
        reviewer = create_account(db, f"reviewer.{tag}@example.test", "Capability Reviewer", uuid4().hex + "Aa1!")
        project = Project(owner_user_id=owner.user_id, name=f"capability-{name}", repository_path=str(repo),
                          is_authorized=True)
        db.add(project)
        db.flush()
        add_owner_membership(db, project, owner.user_id)
        db.add(ProjectMembership(project_id=project.project_id, user_id=reviewer.user_id, role="MEMBER",
                                 invited_by_user_id=owner.user_id))
        task = Task(project_id=project.project_id, user_id=owner.user_id, raw_request=scenario["request"],
                    state="CREATED")
        db.add(task)
        db.flush()
        requirement = Requirement(task_id=task.task_id, stable_identifier="REQ-1", title=name)
        db.add(requirement)
        db.flush()
        version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state="R2",
                                     approval_state="APPROVED", description=scenario["request"],
                                     formal_spec_json=scenario["spec"], requirement_hash=uuid4().hex * 2,
                                     approved_at=utcnow(), approved_by_user_id=owner.user_id)
        db.add(version)
        db.flush()
        for code, text_ in scenario["criteria"]:
            db.add(AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code=code,
                                       description=text_, criticality="MANDATORY"))
        root, items = snapshot_directory(repo, project.project_id)
        manifest = {"items": items, "requirement_document": {"requirement_version_id": version.requirement_version_id}}
        db.add(ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash=root, manifest_json=manifest,
                               manifest_hash=manifest_hash(manifest), status="APPROVED",
                               approved_by_user_id=owner.user_id, approved_at=utcnow()))
        db.commit()
        accept_selected_artifacts(db, task.task_id, owner.user_id)
        for role in scenario["agents"]:
            agent = AgentIdentity(project_id=project.project_id, agent_name=role.lower(), agent_type=role,
                                  created_by_user_id=owner.user_id)
            db.add(agent)
            db.flush()
            db.add(AgentGrant(agent_id=agent.agent_id, project_id=project.project_id, task_id=task.task_id,
                              scopes=["TASK"], allowed_tools=TOOLS[role], allowed_paths=[], model_classes=["LOCAL"],
                              expires_at=utcnow() + timedelta(hours=2),
                              created_by_user_id=owner.user_id))
        index_repository(db, project.project_id, actor_type="USER", actor_id=owner.user_id)
        db.commit()
        proposer = model_proposer(project.project_id, task.task_id) if use_proposal else None
        result = auto_plan(db, task.task_id, user_id=owner.user_id, actor_role="OWNER", proposer=proposer)
        plan_id, mode, source, rejected = result.plan.plan_id, result.mode, result.source, result.rejected_proposal
        activate_plan(db, plan_id, actor_id=owner.user_id)
        db.commit()
        ids = {"project_id": project.project_id, "task_id": task.task_id, "reviewer": reviewer.user_id}

    deadline = started + minutes * 60
    reviews = 0
    while time.monotonic() < deadline:
        step = run_once(f"capability-{name}", ids["project_id"])
        with SessionLocal() as db:
            rows = db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id)).all()
            for row in rows:
                if row.state == "REVIEW_REQUIRED":  # only reachable after verification evidence passed
                    review_and_merge(db, row, reviewer_type="USER", reviewer_id=ids["reviewer"], approve=True,
                                     notes="capability run: verification evidence passed", reviewer_role="MEMBER")
                    reviews += 1
            db.commit()
            states = {r.task_key: r.state for r in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id))}
        print(json.dumps({"scenario": name, "claimed": step.get("claimed"), "states": states}), flush=True)
        if all(s in TERMINAL for s in states.values()):
            break
        live = {"READY", "CLAIMED", "RUNNING", "VERIFYING", "REVIEW_REQUIRED", "RETRY_WAIT"}
        if step.get("claimed") is None and not live & set(states.values()):
            break  # nothing can move: the rest waits on a blocked or failed dependency
        if step.get("claimed") is None and not any(s == "REVIEW_REQUIRED" for s in states.values()):
            time.sleep(1)
    wall = time.monotonic() - started

    with SessionLocal() as db:
        rows = db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id).order_by(PlanTask.created_at)).all()
        tasks = [{"key": r.task_key, "type": r.task_type, "state": r.state, "attempts": r.attempt_no,
                  "failure": r.failure_code, "blocker": r.blocker_type, "write_paths": r.write_paths,
                  "local_tokens": r.local_tokens_used, "model_calls": r.model_calls_used,
                  "tool_calls": r.tool_calls_used} for r in rows]
        calls = db.execute(select(ModelCall.status, func.count(), func.sum(TokenUsageSnapshot.input_tokens),
                                  func.sum(TokenUsageSnapshot.output_tokens))
                           .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
                           .where(ModelCall.task_id == ids["task_id"]).group_by(ModelCall.status)).all()
        handoffs = db.execute(select(AgentHandoff.status, func.count()).where(AgentHandoff.plan_id == plan_id)
                              .group_by(AgentHandoff.status)).all()
    after = unittest_status(repo)
    created = sorted(p.relative_to(repo).as_posix() for p in repo.rglob("*") if p.is_file()
                     and "__pycache__" not in p.parts and not (ROOT / "tests" / "fixtures" / scenario["fixture"]
                                                                / p.relative_to(repo)).exists())
    shutil.rmtree(workdir, ignore_errors=True)
    return {
        "scenario": name, "model": core_llm.local_model_key(), "mode": mode, "plan_source": source,
        "rejected_proposal": rejected, "success": all(t["state"] == "SUCCEEDED" for t in tasks) and after["exit_code"] == 0,
        "tests_before": before, "tests_after": after, "tasks": tasks, "reviews": reviews,
        "model_calls": {status: {"calls": n, "input_tokens": i, "output_tokens": o} for status, n, i, o in calls},
        "handoffs": dict(handoffs), "files_created": created, "wall_seconds": round(wall, 1),
    }


def render(results: list[dict], args: argparse.Namespace) -> str:
    when = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"## Run {when} — model `{args.model}`{' with model plan proposal' if args.use_model_proposal else ''}",
             ""]
    for r in results:
        verdict = "PASS" if r["success"] else "FAIL"
        tokens_in = sum((v["input_tokens"] or 0) for v in r["model_calls"].values())
        tokens_out = sum((v["output_tokens"] or 0) for v in r["model_calls"].values())
        calls = sum(v["calls"] for v in r["model_calls"].values())
        by_status = ", ".join(f"{k}: {v['calls']}" for k, v in r["model_calls"].items()) or "none"
        lines += [
            f"### {r['scenario'].upper()} — **{verdict}** ({r['mode']} plan from {r['plan_source']})",
            "",
            f"- Tests before: exit {r['tests_before']['exit_code']} ({r['tests_before']['summary']})",
            f"- Tests after: exit {r['tests_after']['exit_code']} ({r['tests_after']['summary']})",
            (f"- Wall time: {r['wall_seconds']} s · model calls: {calls} ({by_status}) · "
             f"local tokens in/out: {tokens_in}/{tokens_out}"),
            f"- Handoffs: {r['handoffs'] or 'none'} · human reviews: {r['reviews']}",
            f"- Files created: {', '.join(r['files_created']) or 'none'}",
        ]
        if r["rejected_proposal"]:
            lines.append(f"- Model plan proposal rejected: {', '.join(r['rejected_proposal'])}")
        lines += ["", "| Task | Type | State | Attempts | Failure / blocker | Model calls | Tool calls | Local tokens |",
                  "|---|---|---|---|---|---|---|---|"]
        for t in r["tasks"]:
            lines.append(f"| {t['key']} | {t['type']} | {t['state']} | {t['attempts']} | "
                         f"{t['failure'] or t['blocker'] or '—'} | {t['model_calls']} | {t['tool_calls']} | "
                         f"{t['local_tokens']} |")
        lines.append("")
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scenario", choices=["debug", "build", "all"], default="all")
    parser.add_argument("--model", default=os.getenv("QWEN_MODEL", "qwen3:4b"))
    parser.add_argument("--minutes", type=float, default=25.0, help="wall-clock cap per scenario")
    parser.add_argument("--use-model-proposal", action="store_true")
    parser.add_argument("--json", help="also write raw results here")
    args = parser.parse_args()
    os.environ["QWEN_MODEL"] = args.model
    os.environ["ST_AGENT_MODEL"] = args.model
    os.environ.setdefault("ST_AGENT_TIMEOUT_SECONDS", "600")
    # throwaway schema, dropped at exit
    from src.st_app.dev_db import isolated_database

    isolated_database("st_cap_")
    from src.st_app.core_llm import ensure_local_model_registered
    from src.st_app.database import initialize_database

    initialize_database()
    ensure_local_model_registered()
    names = ["debug", "build"] if args.scenario == "all" else [args.scenario]
    results = [run_scenario(n, minutes=args.minutes, use_proposal=args.use_model_proposal) for n in names]
    if args.json:
        Path(args.json).write_text(json.dumps(results, indent=2, default=str))
    header = "" if RESULTS.exists() else (
        "# Capability results (live local model)\n\n"
        "Produced by `scripts/capability_run.py`. Each run is appended as measured; failures are kept.\n"
        "Pipeline: approved requirement + PRE snapshot -> accepted artifacts -> auto-planner -> agents with LOCAL-only "
        "grants -> worker + Ollama -> sandboxed verification -> independent review -> merge.\n\n")
    with RESULTS.open("a", encoding="utf-8") as out:
        out.write(header + render(results, args))
    print(render(results, args))


if __name__ == "__main__":
    main()
