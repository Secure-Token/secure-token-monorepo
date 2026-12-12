"""Two handlers acting on one escalation at the same instant: exactly one action applies."""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select

from src.st_app.database import SessionLocal
from src.st_app.escalation_models import EscalationEvent
from src.st_app.identity_models import ProjectMembership
from tests.integration.test_identity_rbac import team  # noqa: F401  (fixture)


def test_resolve_and_reject_race_applies_exactly_one(team):  # noqa: F811
    project_id, viewer = team["project_id"], team["viewer"]
    for attempt in range(5):  # repeat: a race that is lost only sometimes must still be caught
        raised = viewer.post(f"/api/v1/projects/{project_id}/escalations", json={
            "kind": "ACCESS_REQUEST", "subject": f"need member access {attempt}", "body": "to fix bugs",
            "requested_role": "MEMBER"})
        assert raised.status_code == 201, raised.text
        escalation_id = raised.json()["escalation_id"]
        url = f"/api/v1/projects/{project_id}/escalations/{escalation_id}/actions"
        barrier = threading.Barrier(2)

        def act(args, barrier=barrier, url=url):
            client, body = args
            barrier.wait(timeout=30)
            return client.post(url, json=body).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            codes = list(pool.map(act, [(team["admin"], {"action": "REJECT", "note": "no"}),
                                        (team["owner"], {"action": "RESOLVE", "note": "yes"})]))
        assert sorted(codes) == [200, 409], codes
        with SessionLocal() as db:
            events = db.scalars(select(EscalationEvent).where(
                EscalationEvent.escalation_id == escalation_id,
                EscalationEvent.action.in_(("RESOLVE", "REJECT")))).all()
            role = db.scalar(select(ProjectMembership.role).where(ProjectMembership.project_id == project_id,
                                                                  ProjectMembership.user_id == viewer.user_id))
        assert len(events) == 1, [e.action for e in events]
        granted = role == "MEMBER"
        assert granted == (events[0].action == "RESOLVE"), "role change disagrees with the recorded decision"
        if granted:
            return  # viewer is now a member; further ACCESS_REQUEST rounds would not apply
