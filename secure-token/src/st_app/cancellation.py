"""Stop buttons for model work.

Two kinds of work call a model:

* **API requests** (chat replies, spec analysis, re-evaluation) run inside one HTTP request. The browser sends an
  ``X-ST-Run-Id`` header; :class:`RunIdMiddleware` makes that id current for the request, and
  ``POST /api/v1/runs/{run_id}/cancel`` marks it stopped. The gateway polls :func:`current_check` while the
  provider call is in flight and abandons it, recording the call as ``CANCELLED``.
* **Agent steps** run in the worker process. Stopping them sets ``plan_task.cancel_requested_at`` (see
  ``harness.request_cancel``); the worker's own check reads that flag, so an in-flight call stops too.

The registry is in-process: it covers the API process the request is running in, which is the deployment this
project ships (one API process, separate workers).
"""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable
from contextvars import ContextVar

RUN_HEADER = b"x-st-run-id"
_VALID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
_current: ContextVar[str | None] = ContextVar("st_run_id", default=None)
_lock = threading.Lock()
_runs: dict[str, dict] = {}
_KEEP_SECONDS = 600  # a stop that arrives just before its request does still applies


class RunCancelled(Exception):
    """The user stopped this run."""


def _prune(now: float) -> None:
    for run_id in [r for r, row in _runs.items() if row["ended"] and now - row["ended"] > _KEEP_SECONDS]:
        del _runs[run_id]


def begin(run_id: str) -> None:
    with _lock:
        now = time.monotonic()
        _prune(now)
        row = _runs.setdefault(run_id, {"user_id": None, "task_id": None, "cancelled": False, "ended": None})
        row["ended"] = None


def claim(run_id: str | None, user_id: str) -> None:
    """Bind the current run to the signed-in user, so only they can stop it."""
    if not run_id:
        return
    with _lock:
        row = _runs.get(run_id)
        if row is not None and row["user_id"] is None:
            row["user_id"] = user_id


def attach_task(task_id: str) -> None:
    run_id = _current.get()
    if run_id:
        with _lock:
            if run_id in _runs:
                _runs[run_id]["task_id"] = task_id


def end(run_id: str) -> None:
    with _lock:
        if run_id in _runs:
            _runs[run_id]["ended"] = time.monotonic()


def cancel(run_id: str, user_id: str) -> bool:
    """Stop one run. Unknown ids are remembered briefly (the stop may beat the request); others' runs refuse."""
    with _lock:
        row = _runs.get(run_id)
        if row is None:
            _runs[run_id] = {"user_id": user_id, "task_id": None, "cancelled": True, "ended": time.monotonic()}
            return True
        if row["user_id"] not in (None, user_id):
            return False
        row["cancelled"] = True
        return True


def cancel_task_runs(task_id: str) -> int:
    with _lock:
        rows = [row for row in _runs.values() if row["task_id"] == task_id and not row["ended"]]
        for row in rows:
            row["cancelled"] = True
        return len(rows)


def is_cancelled(run_id: str | None) -> bool:
    if not run_id:
        return False
    with _lock:
        row = _runs.get(run_id)
        return bool(row and row["cancelled"])


def current_run_id() -> str | None:
    return _current.get()


def current_check() -> Callable[[], bool] | None:
    run_id = _current.get()
    return (lambda: is_cancelled(run_id)) if run_id else None


def raise_if_cancelled() -> None:
    if is_cancelled(_current.get()):
        raise RunCancelled("stopped by the user")


class RunIdMiddleware:
    """Pure ASGI middleware: makes the request's run id current for everything the request does."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        raw = dict(scope.get("headers") or []).get(RUN_HEADER, b"").decode("latin-1")
        run_id = raw if _VALID.match(raw) else None
        if run_id is None:
            await self.app(scope, receive, send)
            return
        begin(run_id)
        token = _current.set(run_id)
        try:
            await self.app(scope, receive, send)
        finally:
            _current.reset(token)
            end(run_id)


def cancel_user_runs(user_id: str) -> int:
    """Sign-out: stop every in-flight API request this user started (in this process)."""
    with _lock:
        count = 0
        for row in _runs.values():
            if row["user_id"] == user_id and not row["ended"] and not row["cancelled"]:
                row["cancelled"] = True
                count += 1
        return count
