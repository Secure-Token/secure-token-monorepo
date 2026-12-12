"""Lease renewal during a model call: bounded in time, and survives transient database errors."""
from __future__ import annotations

import time

from sqlalchemy.exc import OperationalError

from src.st_app import worker


class _FakeSession:
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_one(self, _model, key):
        return key

    def commit(self):
        pass


def _patch(monkeypatch, beats: list, fail_first: int = 0):
    monkeypatch.setattr(worker, "SessionLocal", _FakeSession)
    state = {"n": 0}

    def heartbeat(_session, task, _worker):
        state["n"] += 1
        if state["n"] <= fail_first:
            raise OperationalError("SELECT 1", {}, Exception("connection reset"))
        beats.append(time.monotonic())

    monkeypatch.setattr(worker, "heartbeat", heartbeat)
    monkeypatch.setattr(worker, "agent_heartbeat", lambda _s, _r: None)


def test_renewal_stops_after_the_call_limit(monkeypatch):
    beats: list[float] = []
    _patch(monkeypatch, beats)
    with worker._keep_alive("task-1", "run-1", "w1", every=0.02, max_seconds=0.15):
        time.sleep(0.5)  # the "model call" hangs past the limit
    started = beats[0] if beats else 0
    assert beats, "lease was never renewed"
    assert beats[-1] - started < 0.25, "renewal kept going after the limit, so a hung call would hold the task"


def test_transient_database_error_does_not_kill_renewal(monkeypatch):
    beats: list[float] = []
    _patch(monkeypatch, beats, fail_first=2)
    with worker._keep_alive("task-1", "run-1", "w1", every=0.02, max_seconds=5):
        time.sleep(0.3)
    assert len(beats) >= 3, "renewal thread died on a database error"


def test_lease_lost_stops_renewal(monkeypatch):
    from src.st_app.harness import LeaseLost

    calls = []
    monkeypatch.setattr(worker, "SessionLocal", _FakeSession)

    def lost(*_a):
        calls.append(1)
        raise LeaseLost()

    monkeypatch.setattr(worker, "heartbeat", lost)
    with worker._keep_alive("task-1", "run-1", "w1", every=0.02, max_seconds=5):
        time.sleep(0.2)
    assert len(calls) == 1, "a lost lease must never be renewed again"
