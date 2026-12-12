# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Many workers at once: claims never duplicate, the per-project parallelism cap holds under a real race."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from src.st_app import harness as h
from src.st_app.database import SessionLocal
from tests.integration.test_context_retrieval import ctx  # noqa: F401
from tests.integration.test_harness import make_plan, spec, tasks

WORKERS = 10


def _race(project_id: str, n: int) -> list[str | None]:
    barrier = threading.Barrier(n)

    def claim(i: int) -> str | None:
        with SessionLocal() as db:
            barrier.wait(timeout=30)
            task = h.claim_next(db, f"w{i}", project_id=project_id)
            db.commit()
            return task.plan_task_id if task else None

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(claim, range(n)))


def test_simultaneous_claims_are_unique_and_capped(ctx):
    plan_id = make_plan(ctx, [spec(f"t{i}", owner=ctx["owner"]) for i in range(WORKERS)])
    claimed = [c for c in _race(ctx["project_id"], WORKERS) if c]
    assert len(claimed) == len(set(claimed)), "a task was claimed twice"
    assert 1 <= len(claimed) <= 3, f"parallelism cap broken: {len(claimed)} claimed at once"
    leased = [t for t in tasks(plan_id).values() if t.lease_owner]
    assert len(leased) == len(claimed)


def test_repeated_races_drain_every_task_exactly_once(ctx):
    """Workers keep racing; each round, claimed tasks finish (fail terminally) and free their slot."""
    plan_id = make_plan(ctx, [spec(f"t{i}", owner=ctx["owner"]) for i in range(9)])
    seen: list[str] = []
    for _ in range(10):
        won = [c for c in _race(ctx["project_id"], WORKERS) if c]
        if not won:
            break
        assert len(won) <= 3
        seen += won
        with SessionLocal() as db:
            for task_id in won:
                task = db.get(h.PlanTask, task_id)
                h.transition(db, task, "CANCELLED", actor_type="SYSTEM", actor_id="test", reason="done")
            db.commit()
    assert len(seen) == len(set(seen)) == 9
    assert all(t.state == "CANCELLED" for t in tasks(plan_id).values())


def test_provider_error_closes_agent_runs_and_reports_the_real_cause(ctx, monkeypatch):
    """Regression (live benchmark, 402 Payment Required): a failed model call left its agent run RUNNING, so the
    retries filled the project's agent slots and the task failed as AGENT_CONCURRENCY_CAP, hiding the real error
    and blocking other tasks in the project for a lease period."""
    from sqlalchemy import select

    from src.st_app import core_llm
    from src.st_app.context_service import index_repository
    from src.st_app.gateway import GatewayError
    from src.st_app.harness_models import AgentRun, TaskEvent
    from src.st_app.worker import run_once
    from tests.integration.test_harness import _agent

    class PaymentRequired:
        def call(self, *_a, **_k):
            raise GatewayError("PROVIDER_ERROR", "402 Payment Required")

    monkeypatch.setattr(core_llm, "GATEWAY", PaymentRequired())
    with SessionLocal() as db:
        agent, _grant = _agent(db, ctx, "IMPLEMENTER", ["read_file", "apply_patch", "run_tests"])
        index_repository(db, ctx["project_id"], actor_type="USER", actor_id=ctx["owner"])
        db.commit()
        agent_id = agent.agent_id
    plan_id = make_plan(ctx, [spec("impl", owner=agent_id, owner_type="AGENT", task_type="IMPLEMENTATION",
                                   role="IMPLEMENTER", write_paths=("src/auth.py",),
                                   allowed_tools=("read_file", "apply_patch", "run_tests"),
                                   verification={"command": "python -c pass"}, acceptance_criteria=("AC-1",))])
    task_id = tasks(plan_id)["impl"].plan_task_id
    for _ in range(6):  # first attempt plus every retry the policy allows (run_once re-queues RETRY_WAIT)
        run_once("w-402", ctx["project_id"])
    with SessionLocal() as db:
        open_runs = db.scalars(select(AgentRun).where(AgentRun.plan_task_id == task_id,
                                                      AgentRun.status.in_(("RUNNING", "WAITING")))).all()
        codes = [e.reason or "" for e in db.scalars(select(TaskEvent).where(TaskEvent.plan_task_id == task_id))]
        runs = db.scalars(select(AgentRun).where(AgentRun.plan_task_id == task_id)).all()
    assert open_runs == [], "an agent run was left RUNNING after the provider error"
    assert runs, "the step never started an agent run"
    assert all("PROVIDER_ERROR" in (r.status_reason or "") for r in runs if r.status == "FAILED")
    assert not any("AGENT_CONCURRENCY_CAP" in c for c in codes), codes
    assert any("402" in c or "PROVIDER_ERROR" in c for c in codes), codes
