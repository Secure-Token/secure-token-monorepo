"""Token benchmark: Secure Token pipeline vs a naive single agent, on the same tasks and the same model.

    .venv/Scripts/python.exe scripts/benchmark.py --model ollama:qwen3:4b --model deepseek:deepseek-flash
                                                  [--cases id,id | --limit N] [--mode both|baseline|st]

Baseline ("naive single agent"): one agent, the whole repository pasted into every prompt, the full conversation
history resent each step, tools read_file / write_file / edit_file / run_tests, at most 8 steps, the same output cap
(3000 chars per tool result) and the same model as ST.
ST: the real product on an isolated schema: approved requirement and PRE snapshot, accepted artifacts, auto-planner,
agent grants, the real worker and gateway, sandboxed verification, review and merge (capability_run's pipeline).

Pass = the whole fixture test suite exits 0 afterwards. Tokens = provider-reported input + output (inclusive of
cached input), normalized by the product's own usage.normalize for both modes; cached input is reported separately.
Every run is appended to docs/TOKEN_BENCHMARK.md exactly as measured, including failures.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from scripts.bench.cases import CASES, VERIFY, Case, materialize, run_tests

RESULTS = ROOT / "docs" / "TOKEN_BENCHMARK.md"
BASELINE_STEPS = 8
EXCERPT_CHARS = 3000
TERMINAL = ("SUCCEEDED", "FAILED", "BLOCKED", "CANCELLED", "SUPERSEDED")
ACTION_SCHEMA = {"type": "object", "required": ["actions", "summary", "done"],
                 "properties": {"actions": {"type": "array", "items": {
                     "type": "object", "required": ["tool", "arguments"],
                     "properties": {"tool": {"type": "string"}, "arguments": {"type": "object"}}}},
                     "summary": {"type": "string"}, "done": {"type": "boolean"}}}


# ===================================================================== naive single-agent baseline
def _repo_dump(repo: Path) -> str:
    parts = []
    for path in sorted(p for p in repo.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
        rel = path.relative_to(repo).as_posix()
        parts.append(f"## {rel}\n```\n{path.read_text(encoding='utf-8', errors='replace')}\n```")
    return "\n\n".join(parts)


def _inside(repo: Path, rel: str) -> Path:
    target = (repo / rel).resolve()
    if repo.resolve() not in target.parents:
        raise ValueError("path escapes the repository")
    return target


def _baseline_tool(repo: Path, tool: str, args: dict) -> str:
    try:
        if tool == "read_file":
            return _inside(repo, args["path"]).read_text(encoding="utf-8")
        if tool == "write_file":
            target = _inside(repo, args["path"])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(args["content"], encoding="utf-8")
            return f"wrote {args['path']}"
        if tool == "edit_file":
            target = _inside(repo, args["path"])
            text = target.read_text(encoding="utf-8")
            if text.count(args["old_text"]) != 1:
                return f"error: old_text occurs {text.count(args['old_text'])} times"
            target.write_text(text.replace(args["old_text"], args["new_text"]), encoding="utf-8")
            return f"edited {args['path']}"
        if tool == "run_tests":
            code, tail = run_tests(repo)
            return f"exit_code={code}\n{tail}"
        return f"error: unknown tool {tool}"
    except (KeyError, ValueError, OSError) as error:
        return f"error: {type(error).__name__}: {error}"


def _infer_with_retries(adapter, prompt: str, model: str, attempts: int = 4) -> dict:
    """Transient provider errors (429, 5xx) are retried with backoff, as the product gateway does for ST."""
    import httpx

    for attempt in range(attempts):
        try:
            return adapter.infer(prompt, model, timeout_seconds=600, max_output_tokens=2048,
                                 response_schema=ACTION_SCHEMA)
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if attempt == attempts - 1 or not (status == 429 or status >= 500):
                raise
            time.sleep(min(60, 5 * 2 ** attempt))
    raise RuntimeError("unreachable")


def run_baseline(case: Case, provider: str, model: str, workdir: Path) -> dict:
    from src.st_app.core_llm import _strip_reasoning
    from src.st_app.providers import ADAPTERS
    from src.st_app.usage import normalize, response_text

    repo = materialize(case, workdir / f"base-{case.case_id}")
    adapter = ADAPTERS[provider]()
    header = ("You are a coding agent working in a Python repository. Complete the task so the whole test suite "
              f"passes (`{VERIFY}`).\nTools:\n- read_file(path)\n- write_file(path, content)  create or overwrite\n"
              "- edit_file(path, old_text, new_text)  exact replacement; old_text must occur once\n"
              "- run_tests()  runs the test suite\n"
              'Reply with JSON {"actions": [{"tool": str, "arguments": {}}], "summary": str, "done": bool}. '
              "Set done to true once the task is complete and the tests pass.\n\n"
              f"# Repository (every file)\n{_repo_dump(repo)}\n\n# Task\n{case.request}\n")
    history: list[str] = []
    calls, tokens_in, tokens_out, cached = 0, 0, 0, 0
    started = time.monotonic()
    error = None
    for step in range(BASELINE_STEPS):
        prompt = header + ("\n# Conversation so far\n" + "\n".join(history) if history else "")
        try:
            payload = _infer_with_retries(adapter, prompt, model)
        except Exception as exc:  # noqa: BLE001 - recorded, the case fails
            error = f"{type(exc).__name__}: {str(exc)[:200]}"
            break
        usage = normalize(provider, payload)
        calls += 1
        tokens_in += usage["input_tokens"] or 0
        tokens_out += usage["output_tokens"] or 0
        cached += usage["cached_input_tokens"] or 0
        text = _strip_reasoning(response_text(provider, payload))
        try:
            decision = json.loads(text)
            actions = decision.get("actions") or []
        except (ValueError, AttributeError):
            history.append(f"Step {step + 1} reply was not valid JSON; reply with the JSON object only.")
            continue
        results = []
        for action in actions[:10]:
            if not isinstance(action, dict):
                continue
            out = _baseline_tool(repo, str(action.get("tool")), action.get("arguments") or {})
            results.append(f"[{action.get('tool')}] " + (out if len(out) <= EXCERPT_CHARS
                                                         else out[:EXCERPT_CHARS] + "\n[TRUNCATED]"))
        history.append(f"Step {step + 1} reply: {text}\nStep {step + 1} results:\n" + ("\n".join(results) or "none"))
        if decision.get("done"):
            break
    code, _ = run_tests(repo)
    shutil.rmtree(repo, ignore_errors=True)
    return {"mode": "baseline", "case": case.case_id, "domain": case.domain, "passed": code == 0, "calls": calls,
            "input_tokens": tokens_in, "output_tokens": tokens_out, "cached_tokens": cached,
            "tokens": tokens_in + tokens_out, "wall_seconds": round(time.monotonic() - started, 1), "error": error,
            "breakdown": {}}


# ===================================================================== Secure Token pipeline
def run_st(case: Case, model_key: str, workdir: Path, minutes: float) -> dict:
    from sqlalchemy import func, select

    from src.st_app.context_service import index_repository
    from src.st_app.database import SessionLocal
    from src.st_app.harness import activate_plan, review_and_merge
    from src.st_app.harness_models import AgentRun, PlanTask
    from src.st_app.identity import add_owner_membership, create_account
    from src.st_app.identity_models import ProjectMembership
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
    from src.st_app.planner import auto_plan
    from src.st_app.services import snapshot_directory
    from src.st_app.snapshots import manifest_hash
    from src.st_app.worker import run_once
    from tests.integration.test_context_retrieval import accept_selected_artifacts

    repo = materialize(case, workdir / f"st-{case.case_id}")
    started = time.monotonic()
    tag = uuid4().hex[:6]
    error = None
    with SessionLocal() as db:
        owner = create_account(db, f"owner.{tag}@example.test", "Bench Owner", uuid4().hex + "Aa1!")
        reviewer = create_account(db, f"reviewer.{tag}@example.test", "Bench Reviewer", uuid4().hex + "Aa1!")
        project = Project(owner_user_id=owner.user_id, name=f"bench-{case.case_id}", repository_path=str(repo),
                          is_authorized=True)
        db.add(project)
        db.flush()
        add_owner_membership(db, project, owner.user_id)
        db.add(ProjectMembership(project_id=project.project_id, user_id=reviewer.user_id, role="MEMBER",
                                 invited_by_user_id=owner.user_id))
        task = Task(project_id=project.project_id, user_id=owner.user_id, raw_request=case.request, state="CREATED")
        db.add(task)
        db.flush()
        requirement = Requirement(task_id=task.task_id, stable_identifier="REQ-1", title=case.case_id)
        db.add(requirement)
        db.flush()
        version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state="R2",
                                     approval_state="APPROVED", description=case.request,
                                     formal_spec_json={"task_category": case.category, "verification_command": VERIFY},
                                     requirement_hash=uuid4().hex * 2, approved_at=utcnow(),
                                     approved_by_user_id=owner.user_id)
        db.add(version)
        db.flush()
        db.add(AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code="AC-1",
                                   description="the whole test suite passes", criticality="MANDATORY"))
        root, items = snapshot_directory(repo, project.project_id)
        manifest = {"items": items, "requirement_document": {"requirement_version_id": version.requirement_version_id}}
        db.add(ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash=root, manifest_json=manifest,
                               manifest_hash=manifest_hash(manifest), status="APPROVED",
                               approved_by_user_id=owner.user_id, approved_at=utcnow()))
        db.commit()
        accept_selected_artifacts(db, task.task_id, owner.user_id)
        index_repository(db, project.project_id, actor_type="USER", actor_id=owner.user_id)
        db.commit()
        planned = auto_plan(db, task.task_id, user_id=owner.user_id, actor_role="OWNER")
        plan_id = planned.plan.plan_id
        activate_plan(db, plan_id, actor_id=owner.user_id)
        db.commit()
        ids = {"project_id": project.project_id, "task_id": task.task_id, "reviewer": reviewer.user_id}

    deadline = started + minutes * 60
    live = {"READY", "CLAIMED", "RUNNING", "VERIFYING", "REVIEW_REQUIRED", "RETRY_WAIT"}
    try:
        while time.monotonic() < deadline:
            step = run_once(f"bench-{tag}", ids["project_id"])
            with SessionLocal() as db:
                for row in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id)).all():
                    if row.state == "REVIEW_REQUIRED":  # reachable only after verification evidence passed
                        review_and_merge(db, row, reviewer_type="USER", reviewer_id=ids["reviewer"], approve=True,
                                         notes="benchmark: verification evidence passed", reviewer_role="MEMBER")
                db.commit()
                states = {r.task_key: r.state for r in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id))}
            if all(s in TERMINAL for s in states.values()):
                break
            if step.get("claimed") is None and not live & set(states.values()):
                break
            if step.get("claimed") is None and "REVIEW_REQUIRED" not in states.values():
                time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001 - recorded, the case fails
        error = f"{type(exc).__name__}: {str(exc)[:200]}"
    wall = time.monotonic() - started
    with SessionLocal() as db:
        rows = db.execute(
            select(func.coalesce(PlanTask.task_key, ModelCall.stage), func.count(ModelCall.model_call_id),
                   func.coalesce(func.sum(TokenUsageSnapshot.input_tokens), 0),
                   func.coalesce(func.sum(TokenUsageSnapshot.output_tokens), 0),
                   func.coalesce(func.sum(TokenUsageSnapshot.cached_input_tokens), 0))
            .select_from(ModelCall)
            .outerjoin(TokenUsageSnapshot, TokenUsageSnapshot.model_call_id == ModelCall.model_call_id)
            .outerjoin(AgentRun, AgentRun.agent_run_id == ModelCall.agent_run_id)
            .outerjoin(PlanTask, PlanTask.plan_task_id == AgentRun.plan_task_id)
            .where(ModelCall.task_id == ids["task_id"])
            .group_by(func.coalesce(PlanTask.task_key, ModelCall.stage))).all()
        states = {r.task_key: (r.state, r.failure_code or r.blocker_type)
                  for r in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id))}
    breakdown = {key: {"calls": int(n), "input": int(i), "output": int(o), "cached": int(c)} for key, n, i, o, c in rows}
    code, _ = run_tests(repo)
    shutil.rmtree(repo, ignore_errors=True)
    tokens_in = sum(v["input"] for v in breakdown.values())
    tokens_out = sum(v["output"] for v in breakdown.values())
    return {"mode": "st", "case": case.case_id, "domain": case.domain,
            "passed": code == 0 and all(s == "SUCCEEDED" for s, _ in states.values()),
            "calls": sum(v["calls"] for v in breakdown.values()), "input_tokens": tokens_in,
            "output_tokens": tokens_out, "cached_tokens": sum(v["cached"] for v in breakdown.values()),
            "tokens": tokens_in + tokens_out, "wall_seconds": round(wall, 1), "error": error,
            "states": {k: v[0] for k, v in states.items()},
            "blockers": {k: v[1] for k, v in states.items() if v[1]}, "breakdown": breakdown}


# ===================================================================== report
def summarize(results: list[dict]) -> dict:
    by_mode: dict[str, dict] = {}
    for mode in ("baseline", "st"):
        rows = [r for r in results if r["mode"] == mode]
        if not rows:
            continue
        passed = [r for r in rows if r["passed"]]
        by_mode[mode] = {"cases": len(rows), "passed": len(passed), "tokens": sum(r["tokens"] for r in rows),
                         "cached": sum(r["cached_tokens"] for r in rows), "calls": sum(r["calls"] for r in rows),
                         "tokens_per_pass": round(sum(r["tokens"] for r in rows) / len(passed)) if passed else None,
                         "wall_seconds": round(sum(r["wall_seconds"] for r in rows), 1)}
    out: dict = {"modes": by_mode}
    if "baseline" in by_mode and "st" in by_mode and by_mode["baseline"]["tokens"]:
        out["reduction_total"] = round(1 - by_mode["st"]["tokens"] / by_mode["baseline"]["tokens"], 4)
        b, s = by_mode["baseline"]["tokens_per_pass"], by_mode["st"]["tokens_per_pass"]
        out["reduction_per_pass"] = round(1 - s / b, 4) if b and s else None
        out["goal_met"] = bool(out["reduction_per_pass"] is not None and out["reduction_per_pass"] >= 0.30
                               and by_mode["st"]["passed"] >= by_mode["baseline"]["passed"])
    return out


def render(model: str, results: list[dict], label: str) -> str:
    summary = summarize(results)
    when = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"## {when} — `{model}`{f' — {label}' if label else ''}", ""]
    for mode, m in summary["modes"].items():
        lines.append(f"- **{mode}**: {m['passed']}/{m['cases']} passed · {m['tokens']:,} tokens "
                     f"({m['cached']:,} cached) · {m['calls']} calls · {m['tokens_per_pass'] or '—'} tokens per pass "
                     f"· {m['wall_seconds']} s")
    if "reduction_total" in summary:
        lines.append(f"- **Reduction**: {summary['reduction_total']:.1%} total tokens; "
                     f"{(summary['reduction_per_pass'] or 0):.1%} tokens per passing case; "
                     f"goal (≥30% at a pass rate ≥ baseline) **{'MET' if summary['goal_met'] else 'NOT MET'}**")
    lines += ["", "| Case | Domain | Baseline | Baseline tokens | ST | ST tokens | ST breakdown (step: calls/tokens) |",
              "|---|---|---|---|---|---|---|"]
    for case_id in dict.fromkeys(r["case"] for r in results):
        b = next((r for r in results if r["case"] == case_id and r["mode"] == "baseline"), None)
        s = next((r for r in results if r["case"] == case_id and r["mode"] == "st"), None)
        domain = (b or s)["domain"]
        detail = ", ".join(f"{k}: {v['calls']}/{v['input'] + v['output']}" for k, v in (s or {}).get("breakdown", {}).items())
        if s and s.get("blockers"):
            detail += f" · {s['blockers']}"
        if s and s.get("error"):
            detail += f" · error {s['error'][:80]}"
        lines.append(f"| {case_id} | {domain} | {'PASS' if b and b['passed'] else 'FAIL' if b else '—'} | "
                     f"{b['tokens'] if b else '—'} | {'PASS' if s and s['passed'] else 'FAIL' if s else '—'} | "
                     f"{s['tokens'] if s else '—'} | {detail or '—'} |")
    return "\n".join(lines) + "\n\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", action="append", required=True, help="provider:model, e.g. ollama:qwen3:4b")
    parser.add_argument("--mode", choices=["both", "baseline", "st"], default="both")
    parser.add_argument("--cases", help="comma-separated case ids")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--minutes", type=float, default=20.0, help="wall-clock cap per ST case")
    parser.add_argument("--label", default="")
    parser.add_argument("--json", help="also write raw results here")
    args = parser.parse_args()
    cases = [c for c in CASES if not args.cases or c.case_id in args.cases.split(",")][: args.limit or None]

    from src.st_app.dev_db import isolated_database

    isolated_database("st_bench_")
    from src.st_app.core_llm import (
        ensure_central_models_registered,
        ensure_local_model_registered,
    )
    from src.st_app.database import initialize_database

    initialize_database()
    everything: dict[str, list[dict]] = {}
    for spec in args.model:
        provider, model = spec.split(":", 1)
        # Everything in ST uses the model under test: agents (pinned), planner and evaluator chains.
        if provider == "ollama":
            os.environ["QWEN_MODEL"] = model
            os.environ["ST_LLM_PROVIDER"] = "ollama"
            ensure_local_model_registered()
        else:
            os.environ[f"{provider.upper()}_MODEL"] = model
            os.environ["ST_LLM_PROVIDER"] = provider
            ensure_central_models_registered()
        os.environ["ST_AGENT_MODEL"] = model
        os.environ["ST_LLM_FALLBACKS"] = ""
        results: list[dict] = []
        work = Path(tempfile.mkdtemp(prefix="st_bench_"))
        for case in cases:
            if args.mode in ("both", "baseline"):
                results.append(run_baseline(case, provider, model, work))
                print(json.dumps({k: results[-1].get(k) for k in ("mode", "case", "passed", "tokens", "calls", "states", "blockers", "error")}), flush=True)
            if args.mode in ("both", "st"):
                results.append(run_st(case, model, work, args.minutes))
                print(json.dumps({k: results[-1].get(k) for k in ("mode", "case", "passed", "tokens", "calls", "states", "blockers", "error")}), flush=True)
        shutil.rmtree(work, ignore_errors=True)
        everything[spec] = results
        header = "" if RESULTS.exists() else (
            "# Token benchmark: Secure Token vs a naive single agent\n\n"
            "Produced by `scripts/benchmark.py` on the 30 frozen shopkit cases (`scripts/bench/cases.py`). "
            "Tokens are provider-reported input + output. Every run is appended as measured; failures are kept.\n\n")
        with RESULTS.open("a", encoding="utf-8") as out:
            out.write(header + render(spec, results, args.label))
        print(render(spec, results, args.label))
        print(json.dumps(summarize(results)))
    if args.json:
        Path(args.json).write_text(json.dumps(everything, indent=2, default=str))


if __name__ == "__main__":
    main()
