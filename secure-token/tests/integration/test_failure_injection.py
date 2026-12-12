"""Failure injection: the API degrades to clear, retryable errors instead of crashing."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import OperationalError
from sqlalchemy.exc import TimeoutError as PoolTimeoutError

from src.st_app import authz
from src.st_app.main import app
from tests.support import user_client


def _raise(exc):
    def boom(*_a, **_k):
        raise exc
    return boom


@pytest.mark.parametrize("exc", [
    OperationalError("SELECT 1", {}, Exception("server closed the connection unexpectedly")),
    PoolTimeoutError("QueuePool limit of size 10 overflow 20 reached"),
])
def test_database_outage_is_a_retryable_503(monkeypatch, exc):
    client = user_client(app, "Outage User")
    monkeypatch.setattr(authz, "resolve_session", _raise(exc))
    response = client.get("/api/v1/projects")
    assert response.status_code == 503
    assert response.json()["code"] == "DATABASE_UNAVAILABLE"
    assert response.headers["retry-after"] == "5"
    assert "SELECT" not in response.text and "QueuePool" not in response.text  # no internals leaked


def test_readiness_reports_database_state(monkeypatch):
    with TestClient(app) as anon:
        assert anon.get("/api/health/ready").json() == {"status": "ready", "database": "ok"}
        from src.st_app import database

        monkeypatch.setattr(database.engine, "connect", _raise(OperationalError("x", {}, Exception("down"))))
        down = anon.get("/api/health/ready")
        assert down.status_code == 503 and down.json()["database"] == "down"
        assert anon.get("/api/health").status_code == 200  # liveness does not depend on the database


def test_malformed_bodies_never_500():
    client = user_client(app, "Fuzz User")
    payloads = [b"{", b"null", b"[]", b'{"name": 123}', b'{"name": "' + b"x" * 100_000 + b'"}', "\u0000".encode(),
                b'{"name": "a\\u0000b", "repository_path": "x"}',
                b'{"project_id": "a\\u0000", "user_id": "u", "raw_request": "r"}',
                b'{"raw_request": "\\ud800"}']
    for raw in payloads:
        for url in ("/api/v1/projects", "/api/tasks"):
            response = client.post(url, content=raw, headers={"content-type": "application/json"})
            assert response.status_code < 500, (url, raw[:20], response.status_code, response.text[:200])


def test_unknown_ids_and_garbage_paths_are_404_not_500():
    client = user_client(app, "Garbage User")
    for url in ("/api/tasks/not-a-uuid/snapshots", "/api/v1/projects/' OR 1=1 --/escalations",
                "/api/tasks/%00/documents", "/api/v1/notifications/../../etc/passwd/read"):
        response = client.get(url) if "read" not in url else client.post(url)
        assert response.status_code < 500, (url, response.status_code, response.text[:200])
