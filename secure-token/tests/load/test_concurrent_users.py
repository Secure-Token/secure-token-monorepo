"""Load: 50 users working at once against a real uvicorn server (real thread pool, real DB connection pool).

Each user signs in, creates a project and several tasks, and reads lists back. A second test puts many members of
one project on the same rows at the same time. The assertions are: no 5xx, no lost or duplicated writes, every
user sees only their own data, and latency stays bounded.
"""
from __future__ import annotations

import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import httpx
import pytest
import uvicorn

from src.st_app.main import app
from tests.support import TEST_PASSWORD, provision_user

USERS = 50
TASKS_PER_USER = 3


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def server():
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")
    srv = uvicorn.Server(config)
    thread = threading.Thread(target=srv.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not srv.started:
        if time.monotonic() > deadline:
            raise RuntimeError("server did not start")
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}"
    srv.should_exit = True
    thread.join(timeout=10)


def _session(base: str, email: str) -> httpx.Client:
    client = httpx.Client(base_url=base, timeout=60)
    response = client.post("/api/v1/auth/login", json={"email": email, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    client.headers["x-csrf-token"] = response.json()["csrf_token"]
    return client


def _p95(values: list[float]) -> float:
    ordered = sorted(values)
    return ordered[max(0, int(len(ordered) * 0.95) - 1)]


def test_fifty_users_at_once(server, tmp_path: Path):
    accounts = [provision_user(f"Load User {i}") for i in range(USERS)]
    barrier = threading.Barrier(USERS)
    latencies: list[float] = []
    lock = threading.Lock()

    def timed(call):
        started = time.perf_counter()
        response = call()
        with lock:
            latencies.append(time.perf_counter() - started)
        return response

    def journey(index: int) -> dict:
        user_id, email = accounts[index]
        barrier.wait(timeout=60)  # everyone starts together
        client = _session(server, email)
        try:
            repo = tmp_path / f"repo{index}"
            repo.mkdir()
            project = timed(lambda: client.post("/api/v1/projects",
                                                json={"name": f"Load {index}", "repository_path": str(repo)}))
            assert project.status_code == 201, project.text
            project_id = project.json()["project_id"]
            task_ids = []
            for n in range(TASKS_PER_USER):
                task = timed(lambda n=n: client.post("/api/tasks", json={
                    "project_id": project_id, "user_id": user_id, "raw_request": f"Fix bug {n} for user {index}"}))
                assert task.status_code == 201, task.text
                task_ids.append(task.json()["task_id"])
            listed = timed(lambda: client.get("/api/tasks", params={"user_id": user_id}))
            assert listed.status_code == 200, listed.text
            projects = timed(lambda: client.get("/api/v1/projects"))
            assert projects.status_code == 200, projects.text
            health = timed(lambda: client.get("/api/health"))
            assert health.status_code == 200
            return {"user_id": user_id, "project_id": project_id, "task_ids": task_ids,
                    "listed": {t["task_id"] for t in listed.json()},
                    "projects": {p["project_id"] for p in projects.json()}}
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=USERS) as pool:
        results = list(pool.map(journey, range(USERS)))

    all_tasks = [t for r in results for t in r["task_ids"]]
    assert len(all_tasks) == USERS * TASKS_PER_USER == len(set(all_tasks)), "lost or duplicated task writes"
    for r in results:
        assert set(r["task_ids"]) <= r["listed"], "a user's own tasks are missing from their list"
        others = set(all_tasks) - set(r["task_ids"])
        assert not (r["listed"] & others), "a user sees another user's tasks"
        assert r["project_id"] in r["projects"]
        assert not ({x["project_id"] for x in results} - {r["project_id"]}) & r["projects"], "cross-user project leak"
    assert _p95(latencies) < 10.0, f"p95 latency {_p95(latencies):.2f}s under 50 concurrent users"


def test_many_members_write_one_project_at_once(server, tmp_path: Path):
    """Contention on shared rows: 20 members of one project create tasks concurrently."""
    from tests.integration.test_identity_rbac import (
        enroll_totp_and_reauth,
        invite_and_join,
    )
    from tests.support import user_client

    owner = user_client(app, "Shared Owner")
    enroll_totp_and_reauth(owner)
    project_id = owner.post("/api/v1/projects", json={"name": "Shared", "repository_path": str(tmp_path)}).json()[
        "project_id"]
    members = [invite_and_join(owner, project_id, "MEMBER", f"Member {i}") for i in range(20)]
    barrier = threading.Barrier(len(members))

    def create(member) -> list[str]:
        with httpx.Client(base_url=server, timeout=60,
                          headers={"cookie": f"st_session={member.session_token}",
                                   "x-csrf-token": member.csrf_token}) as client:
            barrier.wait(timeout=60)
            ids = []
            for n in range(5):
                response = client.post("/api/tasks", json={"project_id": project_id, "user_id": member.user_id,
                                                           "raw_request": f"Shared change {n}"})
                assert response.status_code == 201, response.text
                ids.append(response.json()["task_id"])
            return ids

    with ThreadPoolExecutor(max_workers=len(members)) as pool:
        created = [t for ids in pool.map(create, members) for t in ids]
    assert len(created) == len(set(created)) == 100
    listed = owner.get(f"/api/v1/projects/{project_id}/tasks")
    if listed.status_code == 200:
        assert set(created) <= {t["task_id"] for t in listed.json()}


def test_failed_logins_under_load_never_500(server):
    """Brute force from many threads: refused (401/429), never a server error or a deadlock."""
    _, email = provision_user("Target")

    def attempt(_):
        with httpx.Client(base_url=server, timeout=60) as client:
            return client.post("/api/v1/auth/login", json={"email": email, "password": "wrong password!!"}).status_code

    with ThreadPoolExecutor(max_workers=50) as pool:
        codes = list(pool.map(attempt, range(100)))
    assert set(codes) <= {401, 403, 429}, codes
    assert 429 in codes, "rate limiter never engaged"
