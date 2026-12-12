# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Child 08/09 acceptance: DAG validation, transitions, SKIP LOCKED claims, leases, budgets, locks, merge, agents."""
from __future__ import annotations

from datetime import timedelta

import pytest
from sqlalchemy import select, text, update
from sqlalchemy.exc import DBAPIError

from src.st_app import harness as h
from src.st_app.agents import (
    accept_handoff,
    create_handoff,
    preflight_agent,
    reassign,
    start_agent_run,
    time_out_expired_runs,
)
from src.st_app.database import SessionLocal
from src.st_app.gateway import BudgetExceeded
from src.st_app.harness_models import AgentRun, MergeRecord, PlanTask, TaskEvent
from src.st_app.identity_models import AgentGrant, AgentIdentity
from src.st_app.models import utcnow
from tests.integration.test_context_retrieval import ctx  # noqa: F401  (fixture: project, approved R2, PRE snapshot)


def spec(key, **kw):
    base = {"task_key": key, "title": key, "task_type": "DISCOVERY", "role": "CONTEXT_CURATOR",
            "objective": f"do {key}", "owner_id": kw.pop("owner")}
    base.update(kw)
    return h.TaskSpec(**base)


def impl(key, owner, path, **kw):
    return spec(key, owner=owner, task_type="IMPLEMENTATION", role="IMPLEMENTER", write_paths=(path,),
                allowed_tools=("read_file", "modify_file", "apply_patch", "create_file"),
                verification={"command": "pytest"}, acceptance_criteria=("AC-1",), **kw)


def make_plan(ctx, specs, activate=True):
    with SessionLocal() as db:
        db.execute(text("UPDATE requirement_version SET readiness_state = 'R2'"))
        plan = h.create_plan(db, ctx["task_id"], specs, created_by_user_id=ctx["owner"], actor_role="OWNER")
        if activate:
            h.activate_plan(db, plan.plan_id, actor_id=ctx["owner"])
        db.commit()
        return plan.plan_id


def tasks(plan_id):
    with SessionLocal() as db:
        rows = db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id)).all()
        for r in rows:
            db.expunge(r)
        return {r.task_key: r for r in rows}


def run_to_running(db, worker="w1", project_id=None):
    task = h.claim_next(db, worker, project_id=project_id)
    h.transition(db, task, "RUNNING", actor_type="WORKER", actor_id=worker)
    return task


# ------------------------------------------------------------------ planning
def test_dag_validation_rejects_cycles_overlaps_dangling_unbounded_and_overspend(ctx):
    o = ctx["owner"]
    errors = h.validate_dag([spec("a", owner=o, depends_on=("b",)), spec("b", owner=o, depends_on=("a",))],
                            {k: v * 10 for k, v in h.DEFAULT_TASK_BUDGET.items()})
    assert "CYCLE_DETECTED" in errors
    errors = h.validate_dag([impl("x", o, "src"), impl("y", o, "src/auth.py"), spec("z", owner=o, depends_on=("q",)),
                             spec("w", owner=None), spec("v", owner=o, allowed_tools=("rm_rf",)),
                             spec("u", owner=o, allowed_tools=("modify_file",))],
                            {k: v * 100 for k, v in h.DEFAULT_TASK_BUDGET.items()})
    joined = " ".join(errors)
    for code in ("OVERLAPPING_WRITE_PATHS:x:y", "DANGLING_DEPENDENCY:z->q", "MISSING_OWNER:w", "UNREGISTERED_TOOL:v",
                 "UNBOUNDED_WRITE:u"):
        assert code in joined
    assert any(e.startswith("CHILD_BUDGET_OVERSPEND") for e in h.validate_dag(
        [spec("a", owner=o)], dict(h.DEFAULT_TASK_BUDGET)))  # 20% reserve leaves less than one default task
    with pytest.raises(h.HarnessError):
        h.normalize_scope_path("../etc/passwd")
    for bad in ("/abs", "src/*.py", "C:/x", ".git/config"):
        with pytest.raises(h.HarnessError):
            h.normalize_scope_path(bad)


def test_plan_requires_approved_r2_and_member_cannot_raise_budget(ctx):
    with SessionLocal() as db:
        db.execute(text("UPDATE requirement_version SET approval_state = 'PENDING'"))
        with pytest.raises(h.HarnessError) as exc:
            h.create_plan(db, ctx["task_id"], [spec("a", owner=ctx["owner"])], created_by_user_id=ctx["owner"],
                          actor_role="OWNER")
        assert exc.value.code == "REQUIREMENT_NOT_APPROVED"
        db.rollback()
        db.execute(text("UPDATE requirement_version SET readiness_state = 'R2'"))
        with pytest.raises(h.HarnessError) as exc:
            h.create_plan(db, ctx["task_id"], [spec("a", owner=ctx["owner"], budget={"central_token_budget": 99999})],
                          created_by_user_id=ctx["owner"], actor_role="MEMBER")
        assert exc.value.code == "BUDGET_INCREASE_REQUIRES_OWNER"
        db.rollback()


# ------------------------------------------------------------------ transitions & claims
def test_transitions_are_validated_versioned_and_terminal_never_reopens(ctx):
    plan_id = make_plan(ctx, [spec("a", owner=ctx["owner"]), spec("b", owner=ctx["owner"], depends_on=("a",))])
    t = tasks(plan_id)
    assert (t["a"].state, t["b"].state) == ("READY", "WAITING_DEPENDENCY")
    with SessionLocal() as db:
        a = db.get(PlanTask, t["a"].plan_task_id)
        with pytest.raises(h.HarnessError, match="not allowed"):
            h.transition(db, a, "SUCCEEDED", actor_type="USER", actor_id="x")
        with pytest.raises(h.HarnessError) as exc:
            h.transition(db, a, "CLAIMED", actor_type="USER", actor_id="x", expected_row_version=1)
        assert exc.value.code == "CONFLICT"
        with pytest.raises(h.HarnessError, match="blocker"):
            h.transition(db, a, "BLOCKED", actor_type="USER", actor_id="x")
        h.transition(db, a, "CANCELLED", actor_type="USER", actor_id="x")
        assert db.get(PlanTask, t["b"].plan_task_id).state == "BLOCKED"  # failed dependency blocks descendants
        with pytest.raises(h.HarnessError):
            h.transition(db, a, "READY", actor_type="USER", actor_id="x")
        db.commit()
    with SessionLocal() as db, pytest.raises(DBAPIError, match="append-only"):
        db.execute(text("DELETE FROM task_event WHERE plan_task_id = :i"), {"i": t["a"].plan_task_id})


def test_two_workers_never_claim_the_same_task_and_priority_orders(ctx):
    plan_id = make_plan(ctx, [spec("low", owner=ctx["owner"], priority=1), spec("high", owner=ctx["owner"], priority=9)])
    high_id = tasks(plan_id)["high"].plan_task_id
    with SessionLocal() as holder, SessionLocal() as worker:
        holder.execute(text("SELECT 1 FROM plan_task WHERE plan_task_id = :i FOR UPDATE"), {"i": high_id})
        skipped = h.claim_next(worker, "w2", project_id=ctx["project_id"])  # locked row skipped, not waited on
        assert skipped.task_key == "low"
        worker.commit()
        holder.rollback()
    with SessionLocal() as worker:
        assert h.claim_next(worker, "w1", project_id=ctx["project_id"]).task_key == "high"
        assert h.claim_next(worker, "w3", project_id=ctx["project_id"]) is None  # nothing left to double-claim
        worker.commit()
    assert {t.lease_owner for t in tasks(plan_id).values()} == {"w1", "w2"}


def test_concurrency_cap_of_three(ctx):
    make_plan(ctx, [spec(f"t{i}", owner=ctx["owner"]) for i in range(4)])
    with SessionLocal() as db:
        claimed = [h.claim_next(db, f"w{i}", project_id=ctx["project_id"]) for i in range(4)]
        db.commit()
    assert sum(c is not None for c in claimed) == 3 and claimed[3] is None


def test_expired_lease_goes_to_recovery_and_resumes_as_new_attempt(ctx):
    plan_id = make_plan(ctx, [spec("a", owner=ctx["owner"])])
    with SessionLocal() as db:
        task = run_to_running(db, project_id=ctx["project_id"])
        db.execute(update(PlanTask).where(PlanTask.plan_task_id == task.plan_task_id)
                   .values(lease_expires_at=utcnow() - timedelta(seconds=1)))
        with pytest.raises(h.LeaseLost):
            h.heartbeat(db, task, "w1")
        assert task.plan_task_id in h.recover_expired_leases(db)
        db.refresh(task)
        assert task.state == "RECOVERY_REQUIRED"
        h.reconcile_recovery(db, task, actor_type="USER", actor_id=ctx["owner"], decision="RESUME", reason="safe")
        again = h.claim_next(db, "w2", project_id=ctx["project_id"])
        assert again.attempt_no == 2 and again.lease_owner == "w2"
        db.commit()
    events = [e.to_state for e in _events(plan_id)]
    assert events[-4:] == ["RUNNING", "RECOVERY_REQUIRED", "READY", "CLAIMED"]


def _events(plan_id):
    with SessionLocal() as db:
        return db.scalars(select(TaskEvent).where(TaskEvent.plan_id == plan_id, TaskEvent.to_state.is_not(None))
                          .order_by(TaskEvent.occurred_at)).all()


def test_cancel_is_cooperative_at_checkpoint(ctx):
    make_plan(ctx, [spec("a", owner=ctx["owner"])])
    with SessionLocal() as db:
        task = run_to_running(db, project_id=ctx["project_id"])
        h.request_cancel(db, task, actor_type="USER", actor_id=ctx["owner"], reason="stop")
        assert task.state == "RUNNING"
        with pytest.raises(h.Cancelled):
            h.checkpoint(db, task, "w1")
        h.finish_cancel(db, task, "w1", {"done": 1})
        assert task.state == "CANCELLED"
        db.commit()


def test_stale_baseline_blocks_claim(ctx):
    plan_id = make_plan(ctx, [spec("a", owner=ctx["owner"])])
    with SessionLocal() as db:
        db.execute(text("UPDATE project_snapshot SET status = 'STALE', status_reason = :h WHERE task_id = :t"),
                   {"h": "c" * 64, "t": ctx["task_id"]})
        assert h.claim_next(db, "w1", project_id=ctx["project_id"]) is None
        db.commit()
    assert tasks(plan_id)["a"].blocker_type == "STALE_BASELINE_SNAPSHOT"


# ------------------------------------------------------------------ budgets
def test_budget_reserve_and_exhaustion(ctx):
    make_plan(ctx, [spec("a", owner=ctx["owner"], budget={"central_token_budget": 1000, "model_call_budget": 2,
                                                           "tool_call_budget": 1})])
    with SessionLocal() as db:
        task = run_to_running(db, project_id=ctx["project_id"])
        db.commit()
        impl_budget = h.TaskBudget(SessionLocal, task.plan_task_id, "IMPLEMENTATION")
        with pytest.raises(BudgetExceeded):
            impl_budget.reserve("CENTRAL", 900)  # 20% reserved for evaluation
        r = impl_budget.reserve("CENTRAL", 800)
        impl_budget.settle(r, None)  # unknown usage keeps the full reservation
        eval_budget = h.TaskBudget(SessionLocal, task.plan_task_id, "EVALUATION")
        with pytest.raises(BudgetExceeded):
            eval_budget.reserve("CENTRAL", 300)
        r = eval_budget.reserve("CENTRAL", 200)
        eval_budget.settle(r, 50)
        with pytest.raises(BudgetExceeded, match="model call"):
            eval_budget.reserve("CENTRAL", 1)
        db.refresh(task)
        assert (task.central_tokens_used, task.unknown_usage_calls, task.model_calls_used) == (850, 1, 2)
        h.charge_tool_call(db, task)
        with pytest.raises(BudgetExceeded):
            h.charge_tool_call(db, task)
        h.exhaust_budget(db, task, "w1", "caps reached")
        successor = h.create_successor(db, task, actor_id=ctx["owner"], actor_role="OWNER",
                                       budget={"model_call_budget": 5})
        assert task.state == "SUPERSEDED" and successor.state == "READY" and successor.model_call_budget == 5
        with pytest.raises(h.HarnessError):
            h.create_successor(db, successor, actor_id=ctx["owner"], actor_role="MEMBER", budget={})
        db.commit()


# ------------------------------------------------------------------ locks, workspace, review, merge
def test_one_writer_per_path_review_independence_and_serialized_merge(ctx):
    o = ctx["owner"]
    plan_id = make_plan(ctx, [impl("auth", o, "src/auth.py", priority=2), impl("billing", o, "src/billing.py", priority=1)])
    root = ctx["root"]
    with SessionLocal() as db:
        a = run_to_running(db, "w1", ctx["project_id"])
        b = run_to_running(db, "w2", ctx["project_id"])
        db.commit()
        lock = h.acquire_lock(db, a, a.write_paths[0])
        with pytest.raises(h.HarnessError) as exc:
            h.acquire_lock(db, a, "src/billing.py")  # outside its write scope
        assert exc.value.code == "PATH_NOT_GRANTED"
        with pytest.raises(h.HarnessError) as exc:
            h.run_tool(db, a, worker_id="w1", tool_name="modify_file",
                       arguments={"path": "src/auth.py", "content": "x"}, fencing_token=lock.fencing_token + 99)
        assert exc.value.code == "STALE_FENCING_TOKEN"
        out = h.run_tool(db, a, worker_id="w1", tool_name="apply_patch", fencing_token=lock.fencing_token,
                         arguments={"path": "src/auth.py", "hunks": [{"before": "candidate == stored",
                                                                      "after": "hmac.compare_digest(candidate, stored)"}]})
        assert out["status"] == "SUCCESS"
        assert "compare_digest" not in (root / "src" / "auth.py").read_text()  # isolated workspace, not the repo
        with pytest.raises(h.HarnessError) as exc:
            h.run_tool(db, a, worker_id="w1", tool_name="run_command", arguments={"executable": "git"})
        assert exc.value.code == "TOOL_NOT_ALLOWED"
        h.submit_for_verification(db, a, worker_id="w1", summary="patched")
        h.record_verification(db, a, worker_id="w1", passed=True, evidence={"command": "pytest", "exit_code": 0})
        with pytest.raises(h.HarnessError) as exc:
            h.review_and_merge(db, a, reviewer_type="USER", reviewer_id=o, approve=True, notes="lgtm",
                               reviewer_role="OWNER")
        assert exc.value.code == "SELF_REVIEW_FORBIDDEN"
        result = h.review_and_merge(db, a, reviewer_type="USER", reviewer_id="independent-reviewer", approve=True,
                                    notes="lgtm", reviewer_role="MEMBER")
        assert result["status"] == "SUCCEEDED" and result["merged_files"] == ["src/auth.py"]
        assert "compare_digest" in (root / "src" / "auth.py").read_text()

        # b edits billing, but someone changes billing in the repo meanwhile -> conflict, no overwrite
        lock_b = h.acquire_lock(db, b, "src/billing.py")
        h.run_tool(db, b, worker_id="w2", tool_name="modify_file", fencing_token=lock_b.fencing_token,
                   arguments={"path": "src/billing.py", "content": "def charge(a):\n    return a\n"})
        (root / "src" / "billing.py").write_text("# human edit\n")
        h.submit_for_verification(db, b, worker_id="w2", summary="x")
        h.record_verification(db, b, worker_id="w2", passed=True, evidence={"exit_code": 0})
        result = h.review_and_merge(db, b, reviewer_type="USER", reviewer_id="independent-reviewer", approve=True,
                                    notes="ok", reviewer_role="MEMBER")
        assert result["status"] == "CONFLICT" and result["conflicts"][0]["reason"] == "BASE_CHANGED"
        assert (root / "src" / "billing.py").read_text() == "# human edit\n"
        db.refresh(b)
        assert b.state == "BLOCKED" and b.blocker_type == "MERGE_CONFLICT"
        db.commit()
        merges = db.scalars(select(MergeRecord).where(MergeRecord.plan_id == plan_id)
                            .order_by(MergeRecord.sequence_no)).all()
    assert [m.status for m in merges] == ["MERGED", "CONFLICT"]


def test_succeeded_requires_evidence_and_verification_failure_retries_then_fails(ctx):
    make_plan(ctx, [impl("a", ctx["owner"], "src/auth.py", retry_cap=1)])
    with SessionLocal() as db:
        a = run_to_running(db, project_id=ctx["project_id"])
        h.submit_for_verification(db, a, worker_id="w1", summary="x")
        assert h.record_verification(db, a, worker_id="w1", passed=False, evidence={"exit_code": 1}).state == "RETRY_WAIT"
        h.retry_from_wait(db, a, actor_id="coordinator")
        a = run_to_running(db, project_id=ctx["project_id"])
        h.submit_for_verification(db, a, worker_id="w1", summary="x")
        assert h.record_verification(db, a, worker_id="w1", passed=False, evidence={"exit_code": 1}).state == "FAILED"
        db.commit()


# ------------------------------------------------------------------ agents
def _agent(db, ctx, agent_type, tools, **grant_kw):
    agent = AgentIdentity(project_id=ctx["project_id"], agent_name=agent_type.lower(), agent_type=agent_type,
                          created_by_user_id=ctx["owner"])
    db.add(agent)
    db.flush()
    grant = AgentGrant(agent_id=agent.agent_id, project_id=ctx["project_id"], task_id=ctx["task_id"], scopes=["TASK"],
                       allowed_tools=tools, allowed_paths=[], model_classes=["LOCAL", "CENTRAL"],
                       expires_at=utcnow() + timedelta(hours=2), created_by_user_id=ctx["owner"], **grant_kw)
    db.add(grant)
    db.flush()
    return agent, grant


def test_agent_grant_role_revocation_handoff_and_reassignment(ctx):
    o = ctx["owner"]
    make_plan(ctx, [impl("impl", o, "src/auth.py", priority=9),
                    spec("rev", owner=o, task_type="REVIEW", role="REVIEWER", allowed_tools=("read_file",), priority=8),
                    spec("ctx1", owner=o), spec("ctx2", owner=o)])
    with SessionLocal() as db:
        implementer, igrant = _agent(db, ctx, "IMPLEMENTER", ["read_file", "apply_patch"])
        reviewer, rgrant = _agent(db, ctx, "REVIEWER", ["read_file"])
        implementer2, igrant2 = _agent(db, ctx, "IMPLEMENTER", ["read_file", "apply_patch"])
        claimed = {}
        for worker in ("w1", "w2"):
            t = run_to_running(db, worker, ctx["project_id"])
            claimed[t.task_key] = t
        db.commit()
        # claims are by priority/created_at; make sure both impl and rev are among the running tasks
        running = {t.task_key: t for t in db.scalars(select(PlanTask).where(PlanTask.state == "RUNNING",
                                                                             PlanTask.project_id == ctx["project_id"]))}
        impl_task = running.get("impl") or db.scalar(select(PlanTask).where(PlanTask.task_key == "impl",
                                                                           PlanTask.project_id == ctx["project_id"]))
        assert impl_task.state == "RUNNING" and running["rev"].state == "RUNNING"
        with pytest.raises(h.HarnessError) as exc:  # reviewer agent cannot run an implementer task
            start_agent_run(db, impl_task, agent_id=reviewer.agent_id, grant_id=rgrant.grant_id,
                            assigned_by_type="SYSTEM", assigned_by_id="coordinator")
        assert exc.value.code == "ROLE_MISMATCH"
        run = start_agent_run(db, impl_task, agent_id=implementer.agent_id, grant_id=igrant.grant_id,
                              assigned_by_type="SYSTEM", assigned_by_id="coordinator")
        preflight_agent(db, run.agent_run_id, impl_task, tool_name="apply_patch")
        with pytest.raises(h.HarnessError):  # granted tool list does not include create_file
            preflight_agent(db, run.agent_run_id, impl_task, tool_name="create_file")
        db.commit()

        handoff = create_handoff(db, run, receiver_role="REVIEWER", idempotency_key=f"h-{run.agent_run_id}", payload={
            "status": "COMPLETED", "objective": "patch", "completed_steps": ["patched"], "decisions": [],
            "unresolved_questions": [], "evidence_refs": [], "next_action": "review", "risks": []})
        assert create_handoff(db, run, receiver_role="REVIEWER", idempotency_key=f"h-{run.agent_run_id}",
                              payload={}).handoff_id == handoff.handoff_id  # idempotent
        with pytest.raises(h.HarnessError) as exc:
            create_handoff(db, run, receiver_role="REVIEWER", idempotency_key="h-bad", payload={
                "status": "COMPLETED", "objective": "x", "completed_steps": [], "decisions": [],
                "unresolved_questions": [], "evidence_refs": [], "next_action": "x", "risks": [],
                "transcript": ["full chat"]})
        assert exc.value.code in ("HANDOFF_TRANSCRIPT_FORBIDDEN", "AGENT_RUN_NOT_RUNNING")
        db.commit()

        # baseline changes -> receiver sees the handoff as stale
        rev_task = db.scalar(select(PlanTask).where(PlanTask.task_key == "rev", PlanTask.project_id == ctx["project_id"]))
        receiver = start_agent_run(db, rev_task, agent_id=reviewer.agent_id, grant_id=rgrant.grant_id,
                                   assigned_by_type="SYSTEM", assigned_by_id="coordinator")
        db.commit()
        db.execute(text("UPDATE project_snapshot SET status = 'STALE', status_reason = :h WHERE task_id = :t"),
                   {"h": "d" * 64, "t": ctx["task_id"]})
        assert accept_handoff(db, handoff, receiver)["status"] == "HANDOFF_STALE"
        db.rollback()
        assert accept_handoff(db, db.get(type(handoff), handoff.handoff_id), receiver)["status"] == "ACCEPTED"
        db.commit()

        # revocation blocks the next call
        db.execute(update(AgentGrant).where(AgentGrant.grant_id == igrant.grant_id).values(revoked_at=utcnow()))
        db.commit()
        run = db.get(AgentRun, run.agent_run_id)
        run.status = "RUNNING"
        db.commit()
        with pytest.raises(h.HarnessError) as exc:
            preflight_agent(db, run.agent_run_id, impl_task, tool_name="read_file")
        assert exc.value.code == "PERMISSION_DENIED"
        assert db.get(AgentRun, run.agent_run_id).status == "REVOKED"
        second = reassign(db, db.get(AgentRun, run.agent_run_id), agent_id=implementer2.agent_id,
                          grant_id=igrant2.grant_id, assigned_by_type="USER", assigned_by_id=o)
        assert second.attempt_no == 2 and second.prior_agent_run_id == run.agent_run_id
        second.lease_expires_at = utcnow() - timedelta(seconds=1)
        db.flush()
        assert second.agent_run_id in time_out_expired_runs(db)
        db.commit()


# ------------------------------------------------------------------ worker end-to-end (fake provider)
def test_worker_runs_agent_loop_verifies_and_waits_for_independent_review(ctx, monkeypatch):
    import json as jsonlib
    from uuid import uuid4

    from src.st_app import core_llm
    from src.st_app.context_service import index_repository
    from src.st_app.gateway import ProviderGateway, register_model
    from src.st_app.worker import run_once
    from tests.integration.test_gateway import ScriptedAdapter, openai_ok

    tag = uuid4().hex[:8]
    with SessionLocal() as db:
        register_model(db, provider="openai", model_key=f"code-{tag}", version="1", locality="CENTRAL",
                       context_window=128000, max_output_tokens=8192, data_classes=["PROJECT_SHARED"],
                       capabilities=["structured_output"], structured_output=True,
                       benchmark_profile={"CODE": {"quality_gate_passed": True, "critical_recall": 1.0,
                                                   "mandatory_pass_rate": 0.99, "semantic_score": 0.9,
                                                   "expected_central_tokens": 1, "latency_p90_ms": 1,
                                                   "availability": 1.0}})
        agent, _grant = _agent(db, ctx, "IMPLEMENTER", ["read_file", "apply_patch", "run_tests"])
        index_repository(db, ctx["project_id"], actor_type="USER", actor_id=ctx["owner"])
        db.commit()
        agent_id = agent.agent_id
    action = {"actions": [{"tool": "apply_patch", "arguments": {"path": "src/auth.py", "hunks": [
        {"before": "candidate == stored", "after": "hmac.compare_digest(candidate, stored)"}]}},
        {"tool": "run_command", "arguments": {"executable": "git"}}], "summary": "constant-time compare", "done": True}
    adapter = ScriptedAdapter([openai_ok(text_out=jsonlib.dumps(action))])
    monkeypatch.setattr(core_llm, "GATEWAY", ProviderGateway(adapters={"openai": adapter}, sleep=lambda _s: None,
                                                             jitter=lambda: 0.5))
    plan_id = make_plan(ctx, [spec("impl", owner=agent_id, owner_type="AGENT", task_type="IMPLEMENTATION",
                                   role="IMPLEMENTER", write_paths=("src/auth.py",),
                                   allowed_tools=("read_file", "apply_patch", "run_tests"),
                                   verification={"command": "python -c pass"}, acceptance_criteria=("AC-1",))])
    try:
        result = run_once("w-e2e", ctx["project_id"])
        assert result["state"] == "REVIEW_REQUIRED", result
        with SessionLocal() as db:
            task = db.get(PlanTask, tasks(plan_id)["impl"].plan_task_id)
            assert task.central_tokens_used == 120 and task.model_calls_used == 1 and task.tool_calls_used == 2
            steps = db.scalars(select(TaskEvent).where(TaskEvent.plan_task_id == task.plan_task_id,
                                                       TaskEvent.event_type == "AGENT_STEP")).all()
            assert steps[0].evidence["observations"][1] == {"tool": "run_command", "refused": "TOOL_NOT_ALLOWED"}
            # readable trace for the live feed: summary, tool + target, status
            shown = steps[0].evidence["actions"]
            assert steps[0].evidence["summary"] == "constant-time compare"
            assert shown[0]["tool"] == "apply_patch" and shown[0]["target"] == "src/auth.py"
            assert shown[1]["status"] == "TOOL_NOT_ALLOWED"
            from src.st_app.harness_routes import agent_feed

            plan_row = db.get(h.ExecutionPlan, plan_id)
            feed = agent_feed(db, plan_row.task_id)
            step_items = [i for i in feed["items"] if i["type"] == "AGENT_STEP"]
            assert step_items and step_items[0]["summary"] == "constant-time compare"
            assert step_items[0]["tokens"] is not None and feed["steps_total"] >= 1
            assert agent_feed(db, plan_row.task_id, feed["cursor"])["items"] == []
            with pytest.raises(h.HarnessError):  # the authoring agent cannot approve itself
                h.review_and_merge(db, task, reviewer_type="AGENT", reviewer_id=agent_id, approve=True, notes="")
            out = h.review_and_merge(db, task, reviewer_type="USER", reviewer_id="human-reviewer", approve=True,
                                     notes="ok", reviewer_role="MEMBER")
            db.commit()
        assert out["status"] == "SUCCEEDED" and "compare_digest" in (ctx["root"] / "src" / "auth.py").read_text()
    finally:
        with SessionLocal() as db:
            db.execute(text("UPDATE model_registry SET enabled = FALSE WHERE model_key = :k"), {"k": f"code-{tag}"})
            db.commit()


def test_harness_api_scopes_plans_to_the_task(ctx, tmp_path):
    from src.st_app.main import app
    from tests.integration.test_identity_rbac import (
        enroll_totp_and_reauth,
        invite_and_join,
    )
    from tests.support import SessionClient, login

    with SessionLocal() as db:
        from src.st_app.models import UserAccount
        email = db.get(UserAccount, ctx["owner"]).email
        db.execute(text("UPDATE requirement_version SET readiness_state = 'R2'"))
        db.commit()
    owner = SessionClient(app, *login(app, email), ctx["owner"])
    enroll_totp_and_reauth(owner)
    viewer = invite_and_join(owner, ctx["project_id"], "VIEWER", "Plan viewer")
    member = invite_and_join(owner, ctx["project_id"], "MEMBER", "Plan member")
    body = {"tasks": [{"task_key": "a", "title": "A", "task_type": "DISCOVERY", "role": "CONTEXT_CURATOR",
                       "objective": "look"}]}
    assert viewer.post(f"/api/v1/tasks/{ctx['task_id']}/plans", json=body).status_code == 403
    bad = member.post(f"/api/v1/tasks/{ctx['task_id']}/plans", json={"tasks": [
        {**body["tasks"][0], "budget": {"central_token_budget": 10 ** 6}}]})
    assert bad.status_code == 403 and "BUDGET_INCREASE_REQUIRES_OWNER" in bad.json()["detail"]
    cyclic = owner.post(f"/api/v1/tasks/{ctx['task_id']}/plans", json={"tasks": [
        {**body["tasks"][0], "depends_on": ["b"]}, {**body["tasks"][0], "task_key": "b", "depends_on": ["a"]}]})
    assert cyclic.status_code == 422 and "CYCLE_DETECTED" in cyclic.json()["detail"]
    plan = owner.post(f"/api/v1/tasks/{ctx['task_id']}/plans", json=body).json()
    assert member.post(f"/api/v1/tasks/{ctx['task_id']}/plans/{plan['plan_id']}/activate").status_code == 403
    active = owner.post(f"/api/v1/tasks/{ctx['task_id']}/plans/{plan['plan_id']}/activate").json()
    assert active["status"] == "ACTIVE" and active["tasks"][0]["state"] == "READY"
    plan_task_id = active["tasks"][0]["plan_task_id"]
    assert viewer.post(f"/api/v1/tasks/{ctx['task_id']}/plan-tasks/{plan_task_id}/cancel").status_code == 403
    assert owner.post(f"/api/v1/tasks/{ctx['task_id']}/plan-tasks/{plan_task_id}/cancel").json()["state"] == "CANCELLED"
    assert [e["to"] for e in viewer.get(
        f"/api/v1/tasks/{ctx['task_id']}/plan-tasks/{plan_task_id}/events").json() if e["to"]] == ["READY", "CANCELLED"]
