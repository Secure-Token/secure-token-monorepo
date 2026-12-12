# ruff: noqa: F811  (the shared ctx fixture is imported, so test parameters shadow it by design)
"""Child 06 acceptance: hash-bound decisions, optimistic concurrency, no self-approval, unwaivable gates,
diff-to-task/AC mapping, usage by stage and append-only history."""
from __future__ import annotations

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError

from src.st_app import harness as h
from src.st_app import review as r
from src.st_app.database import SessionLocal
from src.st_app.models import ProjectSnapshot
from src.st_app.review_models import ReviewDecision
from tests.integration.test_context_retrieval import ctx  # noqa: F401
from tests.integration.test_harness import impl, make_plan, run_to_running
from tests.support import provision_user


def _ready_for_review(ctx):
    make_plan(ctx, [impl("auth", ctx["owner"], "src/auth.py")])
    with SessionLocal() as db:
        task = run_to_running(db, "w1", ctx["project_id"])
        lock = h.acquire_lock(db, task, "src/auth.py")
        h.run_tool(db, task, worker_id="w1", tool_name="apply_patch", fencing_token=lock.fencing_token,
                   arguments={"path": "src/auth.py", "hunks": [{"before": "candidate == stored",
                                                                "after": "hmac.compare_digest(candidate, stored)"}]})
        h.submit_for_verification(db, task, worker_id="w1", summary="patched")
        h.record_verification(db, task, worker_id="w1", passed=True, evidence={"command": "pytest", "exit_code": 0})
        db.commit()
        return task.plan_task_id


def test_packet_maps_diffs_and_accept_binds_exact_hash_then_merges(ctx):
    plan_task_id = _ready_for_review(ctx)
    reviewer, _ = provision_user("Independent reviewer")
    with SessionLocal() as db:
        task = db.get(h.PlanTask, plan_task_id)
        packet = r.plan_task_review_packet(db, task)
        change = packet["changes"][0]
        assert change["path"] == "src/auth.py" and change["category"] == "SOURCE"
        assert "+" in change["diff"] and change["mapping"]["acceptance_criteria"] == ["AC-1"]
        assert packet["review_status"] == "READY_FOR_REVIEW" and isinstance(packet["usage"], list)
        common = {"task_id": ctx["task_id"], "object_type": "PLAN_TASK", "object_id": plan_task_id,
                  "reason": "verified"}
        with pytest.raises(h.HarnessError) as exc:  # the task owner authored it
            r.decide(db, **common, object_hash=packet["object_hash"], decision="ACCEPT", expected_sequence=0,
                     actor_user_id=ctx["owner"], actor_role="OWNER")
        assert exc.value.code == "SELF_REVIEW_FORBIDDEN"
        with pytest.raises(h.HarnessError) as exc:
            r.decide(db, **common, object_hash="0" * 64, decision="ACCEPT", expected_sequence=0,
                     actor_user_id=reviewer, actor_role="MEMBER")
        assert exc.value.code == "HASH_MISMATCH"
        row = r.decide(db, **common, object_hash=packet["object_hash"], decision="ACCEPT", expected_sequence=0,
                       actor_user_id=reviewer, actor_role="MEMBER")
        assert row.outcome["status"] == "SUCCEEDED"
        db.commit()
        assert "compare_digest" in (ctx["root"] / "src" / "auth.py").read_text()


def test_concurrent_decisions_conflict_and_gates_cannot_be_waived(ctx):
    plan_task_id = _ready_for_review(ctx)
    admin, _ = provision_user("Admin reviewer")
    with SessionLocal() as db:
        current = r.plan_task_hash(db, db.get(h.PlanTask, plan_task_id))
        common = {"task_id": ctx["task_id"], "object_type": "PLAN_TASK", "object_id": plan_task_id,
                  "object_hash": current, "actor_user_id": admin}
        r.decide(db, **common, decision="DEFER", expected_sequence=0, actor_role="MEMBER", reason="need logs")
        with pytest.raises(h.HarnessError) as exc:  # second member acted on the state they saw (sequence 0)
            r.decide(db, **common, decision="REQUEST_CHANGE", expected_sequence=0, actor_role="MEMBER", reason="x")
        assert exc.value.code == "STALE_REVIEW_STATE"
        with pytest.raises(h.HarnessError) as exc:  # AC-1 is MANDATORY in the fixture
            r.decide(db, **common, decision="WAIVE", expected_sequence=1, actor_role="ADMIN", reason="x",
                     item_code="AC-1", waiver_scope="this task", waiver_days=7)
        assert exc.value.code == "WAIVE_FORBIDDEN"
        with pytest.raises(h.HarnessError) as exc:
            r.decide(db, **common, decision="WAIVE", expected_sequence=1, actor_role="ADMIN", reason="x",
                     item_code="LINT-1", item_class="SECRET_HANDLING", waiver_scope="this task", waiver_days=7)
        assert exc.value.code == "WAIVE_FORBIDDEN"
        with pytest.raises(h.HarnessError) as exc:
            r.decide(db, **common, decision="WAIVE", expected_sequence=1, actor_role="MEMBER", reason="x",
                     item_code="LINT-1", item_class="STYLE", waiver_scope="this task", waiver_days=7)
        assert exc.value.code == "FORBIDDEN"
        waiver = r.decide(db, **common, decision="WAIVE", expected_sequence=1, actor_role="ADMIN", reason="cosmetic",
                          item_code="LINT-1", item_class="STYLE", waiver_scope="this task", waiver_days=7)
        assert waiver.waiver_expires_at is not None
        db.commit()
        with pytest.raises(DBAPIError, match="append-only"):
            db.execute(text("UPDATE review_decision SET reason = 'edited' WHERE decision_id = :i"),
                       {"i": waiver.decision_id})
        db.rollback()


def test_snapshot_accept_is_superseded_when_hash_changes(ctx):
    reviewer, _ = provision_user("Snapshot reviewer")
    with SessionLocal() as db:
        snap = db.scalar(select(ProjectSnapshot).where(ProjectSnapshot.task_id == ctx["task_id"]))
        r.decide(db, task_id=ctx["task_id"], object_type="SNAPSHOT", object_id=snap.project_snapshot_id,
                 object_hash=snap.snapshot_hash, decision="ACCEPT", expected_sequence=0, actor_user_id=reviewer,
                 actor_role="MEMBER", reason="baseline ok")
        db.commit()
        assert r.is_approved(db, "SNAPSHOT", snap.project_snapshot_id, snap.snapshot_hash)
        assert not r.is_approved(db, "SNAPSHOT", snap.project_snapshot_id, "f" * 64)
        assert r.review_status(db, "SNAPSHOT", snap.project_snapshot_id, "f" * 64) == "SUPERSEDED"
        assert db.scalar(select(ReviewDecision.sequence_no)) == 1


def test_two_reviewers_deciding_at_the_same_instant(ctx):
    """Real race (separate sessions, released together): exactly one decision lands, the other is a clean
    STALE_REVIEW_STATE, never a duplicate sequence number or a database error."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    plan_task_id = _ready_for_review(ctx)
    reviewers = [provision_user(f"Racer {i}")[0] for i in range(4)]
    with SessionLocal() as db:
        current = r.plan_task_hash(db, db.get(h.PlanTask, plan_task_id))
    barrier = threading.Barrier(len(reviewers))

    def decide(user_id):
        with SessionLocal() as db:
            barrier.wait(timeout=30)
            try:
                r.decide(db, task_id=ctx["task_id"], object_type="PLAN_TASK", object_id=plan_task_id,
                         object_hash=current, decision="DEFER", expected_sequence=0, actor_user_id=user_id,
                         actor_role="MEMBER", reason="race")
                db.commit()
                return "OK"
            except h.HarnessError as error:
                db.rollback()
                return error.code

    with ThreadPoolExecutor(max_workers=len(reviewers)) as pool:
        outcomes = list(pool.map(decide, reviewers))
    assert outcomes.count("OK") == 1, outcomes
    assert set(outcomes) - {"OK"} <= {"STALE_REVIEW_STATE"}, outcomes
    with SessionLocal() as db:
        rows = db.scalars(select(ReviewDecision).where(ReviewDecision.object_id == plan_task_id)).all()
    assert len(rows) == 1 and rows[0].sequence_no == 1
