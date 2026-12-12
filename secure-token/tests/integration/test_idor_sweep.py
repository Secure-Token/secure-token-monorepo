"""Cross-project access sweep (IDOR): every route that names a project, task or escalation is called by a signed-in
user who is not a member, using another team's real ids. Nothing may succeed and nothing may crash.

The route list is generated from the app, so a new route is covered the day it is added.
"""
from __future__ import annotations

import re

import pytest
from fastapi.routing import APIRoute

from src.st_app.main import app
from tests.integration.test_identity_rbac import team  # noqa: F401  (fixture)
from tests.support import user_client

ID_PARAMS = ("project_id", "task_id", "escalation_id")
REFUSED = {401, 403, 404, 405, 409, 410, 422}
# Routes that take a project or task id but are public by design (none today); add with a reason.
EXEMPT: set[tuple[str, str]] = set()


def _walk(routes):
    """FastAPI keeps included routers as nested objects; flatten them."""
    for route in routes:
        if isinstance(route, APIRoute):
            yield route
        elif hasattr(route, "original_router"):
            yield from _walk(route.original_router.routes)


def _routes() -> list[tuple[str, str]]:
    found = []
    for route in _walk(app.routes):
        if not re.search(r"{\w+(?::\w+)?}", route.path):
            continue  # no id in the path: not an object-level route
        for method in sorted(route.methods - {"HEAD", "OPTIONS"}):
            if (method, route.path) not in EXEMPT:
                found.append((method, route.path))
    return found


ROUTES = _routes()


def test_sweep_covers_a_meaningful_number_of_routes():
    assert len(ROUTES) >= 100, f"only {len(ROUTES)} id-bearing routes found; the sweep may be broken"


@pytest.fixture
def victim(team, tmp_path):  # noqa: F811
    owner = team["owner"]
    project_id = team["project_id"]
    task = owner.post("/api/tasks", json={"project_id": project_id, "user_id": owner.user_id,
                                          "raw_request": "Secret change in the victim project"})
    assert task.status_code == 201, task.text
    escalation = team["member"].post(f"/api/v1/projects/{project_id}/escalations",
                                     json={"kind": "REPORT", "subject": "victim report", "body": "private"})
    assert escalation.status_code == 201, escalation.text
    return {"project_id": project_id, "task_id": task.json()["task_id"],
            "escalation_id": escalation.json()["escalation_id"]}


def _fill(path: str, ids: dict) -> str:
    def value(match):
        name = match.group(1)
        return ids.get(name, "00000000-0000-0000-0000-000000000000")
    return re.sub(r"{(\w+)(?::\w+)?}", value, path)


def test_outsider_cannot_reach_another_projects_data(victim):
    outsider = user_client(app, "IDOR Outsider")
    failures = []
    for method, path in ROUTES:
        url = _fill(path, victim)
        body = {"project_id": victim["project_id"], "task_id": victim["task_id"], "user_id": outsider.user_id}
        response = outsider.request(method, url, json=body if method in ("POST", "PUT", "PATCH") else None,
                                    headers={"idempotency-key": f"idor-{len(failures)}-{method}-{path}"[:120]})
        if response.status_code >= 500:
            failures.append(f"{method} {path}: server error {response.status_code}")
        elif response.status_code not in REFUSED:
            failures.append(f"{method} {path}: {response.status_code} {response.text[:120]}")
        elif "Secret change in the victim project" in response.text or "victim report" in response.text:
            failures.append(f"{method} {path}: refused but leaked victim data")
    assert failures == [], "\n".join(failures)


def test_anonymous_requests_are_refused_everywhere(victim):
    from fastapi.testclient import TestClient

    failures = []
    with TestClient(app) as anon:
        for method, path in ROUTES:
            response = anon.request(method, _fill(path, victim), headers={"idempotency-key": f"anon-{method}-{path}"[:120]})
            if response.status_code >= 500 or response.status_code in (200, 201, 204):
                failures.append(f"{method} {path}: {response.status_code}")
    assert failures == [], "\n".join(failures)


def test_wallet_is_private_to_its_owner(team):  # noqa: F811
    """Regression: GET /api/insurance/wallet/{user_id} returned any user's wallet to any signed-in user."""
    member, owner = team["member"], team["owner"]
    assert member.get(f"/api/insurance/wallet/{owner.user_id}").status_code == 403
    assert member.get(f"/api/insurance/wallet/{member.user_id}").status_code == 200
