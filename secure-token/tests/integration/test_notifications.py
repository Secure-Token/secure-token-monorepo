"""Outbox + notifications: atomic with the change, delivered at least once, never duplicated, private per user."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from src.st_app import outbox
from src.st_app.database import SessionLocal
from src.st_app.notification_models import Notification, OutboxEvent
from tests.integration.test_identity_rbac import team  # noqa: F401  (fixture)


def _drain() -> None:
    with SessionLocal() as db:
        for _ in range(20):
            if outbox.dispatch_once(db, batch=200)["dispatched"] == 0:
                return


def _events(event_type: str, project_id: str) -> list[OutboxEvent]:
    with SessionLocal() as db:
        return list(db.scalars(select(OutboxEvent).where(OutboxEvent.event_type == event_type,
                                                         OutboxEvent.project_id == project_id)))


def test_event_rolls_back_with_its_change(team):  # noqa: F811
    with SessionLocal() as db:
        event = outbox.emit(db, "test.rollback", project_id=team["project_id"], payload={})
        db.flush()
        event_id = event.event_id
        db.rollback()
    with SessionLocal() as db:
        assert db.get(OutboxEvent, event_id) is None


def test_escalation_notifies_admins_then_the_raiser(team):  # noqa: F811
    project_id, member, admin = team["project_id"], team["member"], team["admin"]
    raised = member.post(f"/api/v1/projects/{project_id}/escalations",
                         json={"kind": "REPORT", "subject": "Build is broken", "body": "CI fails on main"})
    assert raised.status_code == 201, raised.text
    escalation_id = raised.json()["escalation_id"]
    _drain()

    inbox = admin.get("/api/v1/notifications").json()
    assert inbox["unread"] >= 1
    item = next(n for n in inbox["items"] if "Build is broken" in n["title"])
    assert item["kind"] == "escalation.raised"
    assert not any("Build is broken" in n["title"] for n in member.get("/api/v1/notifications").json()["items"]), \
        "the raiser must not be notified of their own escalation"

    acted = admin.post(f"/api/v1/projects/{project_id}/escalations/{escalation_id}/actions",
                       json={"action": "RESOLVE", "note": "fixed in #12"})
    assert acted.status_code == 200, acted.text
    _drain()
    mine = member.get("/api/v1/notifications", params={"unread_only": True}).json()
    assert any(n["kind"] == "escalation.changed" and "resolved" in n["title"] for n in mine["items"])

    # mark read; another user cannot read or mark it
    target = next(n for n in mine["items"] if n["kind"] == "escalation.changed")
    assert team["viewer"].post(f"/api/v1/notifications/{target['notification_id']}/read").status_code == 404
    read = member.post(f"/api/v1/notifications/{target['notification_id']}/read")
    assert read.status_code == 200 and read.json()["read_at"]
    assert member.post("/api/v1/notifications/read-all").status_code == 200
    assert member.get("/api/v1/notifications").json()["unread"] == 0


def test_redelivery_never_duplicates(team):  # noqa: F811
    project_id = team["project_id"]
    with SessionLocal() as db:
        event = outbox.emit(db, "escalation.raised", project_id=project_id,
                            payload={"tier": "ADMIN", "raised_by": team["member"].user_id, "subject": "dup check"})
        db.commit()
        event_id = event.event_id
    _drain()
    with SessionLocal() as db:  # simulate a crash after the handler ran but before the event was marked
        row = db.get(OutboxEvent, event_id)
        row.dispatched_at = None
        db.commit()
    _drain()
    with SessionLocal() as db:
        count = db.scalar(select(func.count()).select_from(Notification).where(Notification.event_id == event_id))
    assert count == 1


def test_failing_handler_retries_with_backoff_then_dies(team):  # noqa: F811
    calls = []

    @outbox.handler("test.always_fails")
    def boom(_db, _event):
        calls.append(1)
        raise RuntimeError("handler bug")

    try:
        with SessionLocal() as db:
            event = outbox.emit(db, "test.always_fails", project_id=team["project_id"], payload={})
            db.commit()
            event_id = event.event_id
        for _ in range(outbox.MAX_ATTEMPTS):
            with SessionLocal() as db:  # make it due again without waiting for the backoff
                row = db.get(OutboxEvent, event_id)
                row.available_at = row.created_at
                db.commit()
                outbox.dispatch_once(db)
        with SessionLocal() as db:
            row = db.get(OutboxEvent, event_id)
            assert row.dead_at is not None and row.dispatched_at is None
            assert row.attempts == outbox.MAX_ATTEMPTS and "handler bug" in row.last_error
        assert len(calls) == outbox.MAX_ATTEMPTS
    finally:
        outbox._handlers.pop("test.always_fails", None)


def test_parallel_dispatchers_deliver_each_event_once(team):  # noqa: F811
    project_id = team["project_id"]
    with SessionLocal() as db:
        ids = [outbox.emit(db, "escalation.raised", project_id=project_id,
                           payload={"tier": "ADMIN", "raised_by": team["member"].user_id,
                                    "subject": f"parallel {i}"}).event_id for i in range(40)]
        db.commit()
    barrier = threading.Barrier(6)

    def dispatcher(_):
        barrier.wait(timeout=30)
        with SessionLocal() as db:
            total = 0
            for _ in range(10):
                total += outbox.dispatch_once(db, batch=10)["dispatched"]
            return total

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(dispatcher, range(6)))
    with SessionLocal() as db:
        delivered = db.scalar(select(func.count()).select_from(OutboxEvent).where(
            OutboxEvent.event_id.in_(ids), OutboxEvent.dispatched_at.is_not(None)))
        per_event = db.execute(select(Notification.event_id, func.count()).where(
            Notification.event_id.in_(ids)).group_by(Notification.event_id)).all()
    assert delivered == 40
    assert all(n == 1 for _, n in per_event)  # one ADMIN in the team: exactly one row per event


def test_notifications_require_sign_in():
    from fastapi.testclient import TestClient

    from src.st_app.main import app

    with TestClient(app) as anon:
        assert anon.get("/api/v1/notifications").status_code == 401
