"""Transactional outbox: record an event with the change, deliver it later, at least once.

``emit`` adds a row to the caller's transaction (no commit): if the change rolls back, so does the event.
``dispatch_once`` claims pending events with ``FOR UPDATE SKIP LOCKED`` (many dispatchers never deliver the same
row at the same time), runs every handler registered for the event type, and marks the event dispatched. A failing
handler leaves the event pending with exponential backoff; after ``MAX_ATTEMPTS`` it is marked dead and kept for
inspection. Handlers must be idempotent: a crash after a handler ran but before the commit redelivers the event.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from .models import utcnow, uuid_string
from .notification_models import OutboxEvent

log = logging.getLogger("st.outbox")

MAX_ATTEMPTS = 10
Handler = Callable[[Session, OutboxEvent], None]
_handlers: dict[str, list[Handler]] = {}


def handler(event_type: str) -> Callable[[Handler], Handler]:
    def register(fn: Handler) -> Handler:
        _handlers.setdefault(event_type, []).append(fn)
        return fn
    return register


def emit(db: Session, event_type: str, *, project_id: str | None, payload: dict) -> OutboxEvent:
    event = OutboxEvent(event_id=uuid_string(), event_type=event_type, project_id=project_id, payload=payload)
    db.add(event)
    return event


def dispatch_once(db: Session, batch: int = 50) -> dict:
    """Deliver up to ``batch`` due events. Commits per event, so one bad event never blocks the others."""
    from . import notifications  # noqa: F401  (registers the notification handlers)

    now = utcnow()
    ids = list(db.scalars(select(OutboxEvent.event_id).where(
        OutboxEvent.dispatched_at.is_(None), OutboxEvent.dead_at.is_(None), OutboxEvent.available_at <= now)
        .order_by(OutboxEvent.available_at, OutboxEvent.event_id).limit(batch)))
    db.rollback()
    result = {"dispatched": 0, "failed": 0, "dead": 0}
    for event_id in ids:
        event = db.scalar(select(OutboxEvent).where(OutboxEvent.event_id == event_id,
                                                    OutboxEvent.dispatched_at.is_(None),
                                                    OutboxEvent.dead_at.is_(None))
                          .with_for_update(skip_locked=True))
        if event is None:  # another dispatcher has it, or it was delivered meanwhile
            db.rollback()
            continue
        try:
            with db.begin_nested():
                for fn in _handlers.get(event.event_type, []):
                    fn(db, event)
            event.dispatched_at = utcnow()
            result["dispatched"] += 1
        except Exception as exc:  # a handler bug must not stop delivery of the other events
            event.attempts += 1
            event.last_error = f"{type(exc).__name__}: {exc}"[:2000]
            if event.attempts >= MAX_ATTEMPTS:
                event.dead_at = utcnow()
                result["dead"] += 1
                log.exception("outbox event %s (%s) is dead after %d attempts", event.event_id,
                              event.event_type, event.attempts)
            else:
                event.available_at = utcnow() + timedelta(seconds=min(3600, 2 ** event.attempts))
                result["failed"] += 1
                log.warning("outbox event %s (%s) failed; retry %d", event.event_id, event.event_type,
                            event.attempts, exc_info=True)
        db.commit()
    return result
