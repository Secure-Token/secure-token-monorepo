"""Stop buttons (in-flight model calls, task agents), and Save & Reevaluate rewriting the spec from the edits."""
from __future__ import annotations

import threading
import time
from uuid import uuid4

import pytest

from src.st_app import cancellation
from src.st_app.database import SessionLocal
from src.st_app.gateway import GatewayError
from src.st_app.main import app
from src.st_app.models import ModelCall
from src.st_app.providers import OllamaAdapter
from tests.integration.test_context_retrieval import ctx  # noqa: F401 - pytest fixture
from tests.integration.test_gateway import gateway, request, world  # noqa: F401 - pytest fixture
from tests.support import ActorClient, fake_infer, user_client


class SlowAdapter:
    """Answers after `delay` seconds, like a local model working on a long prompt."""

    def __init__(self, delay: float):
        self.delay, self.finished = delay, threading.Event()

    def infer(self, prompt, model, timeout_seconds=30.0, max_output_tokens=None, response_schema=None,
              temperature=None):
        time.sleep(self.delay)
        self.finished.set()
        return {"choices": [{"message": {"content": "late"}}], "usage": {"prompt_tokens": 1, "completion_tokens": 1}}


def test_stop_abandons_the_in_flight_call_at_once_and_records_it_cancelled(world):  # noqa: F811
    stop_at = time.monotonic() + 0.4
    started = time.monotonic()
    with pytest.raises(GatewayError) as stopped:
        gateway(SlowAdapter(5.0)).call(request(world, cancel_check=lambda: time.monotonic() >= stop_at))
    assert stopped.value.error_class == "CANCELLED"
    assert time.monotonic() - started < 2.0  # did not wait for the 5 s provider call
    with SessionLocal() as db:
        call = db.get(ModelCall, stopped.value.model_call_id)
        assert call is not None and call.status == "CANCELLED" and call.error_class == "CANCELLED"


def test_a_run_stopped_before_it_starts_makes_no_call(world):  # noqa: F811
    adapter = SlowAdapter(0.0)
    with pytest.raises(GatewayError) as stopped:
        gateway(adapter).call(request(world, cancel_check=lambda: True))
    assert stopped.value.error_class == "CANCELLED" and stopped.value.model_call_id is None
    assert not adapter.finished.is_set()


def test_only_the_user_who_started_a_run_can_stop_it():
    owner, other = user_client(app, "Run owner"), user_client(app, "Someone else")
    run_id = str(uuid4())
    cancellation.begin(run_id)
    cancellation.claim(run_id, owner.user_id)
    assert other.post(f"/api/v1/runs/{run_id}/cancel").status_code == 403
    assert not cancellation.is_cancelled(run_id)
    response = owner.post(f"/api/v1/runs/{run_id}/cancel")
    assert response.status_code == 200 and response.json()["stopped"] is True
    assert cancellation.is_cancelled(run_id)
    cancellation.end(run_id)


def test_the_run_header_makes_the_request_stoppable(monkeypatch):
    """A chat request carrying X-ST-Run-Id is stopped mid-call and answers 409 STOPPED, saving nothing."""
    client = user_client(app, "Chatter")
    user_id = client.user_id
    project = client.post("/api/v1/projects", json={"name": f"stop-{uuid4().hex[:6]}"}).json()
    run_id = str(uuid4())

    def slow(self, prompt, model, timeout_seconds=30.0, **_kwargs):
        for _ in range(100):  # up to 10 s, but the stop below arrives after ~0.5 s
            time.sleep(0.1)
        return fake_infer(self, prompt, model)

    monkeypatch.setattr(OllamaAdapter, "infer", slow)
    threading.Timer(0.5, lambda: cancellation.cancel(run_id, user_id)).start()
    started = time.monotonic()
    response = client.post(f"/api/v1/projects/{project['project_id']}/conversation",
                           json={"message": "how does checkout work?"}, headers={"X-ST-Run-Id": run_id})
    assert time.monotonic() - started < 5.0
    assert response.status_code == 409 and response.json()["detail"].startswith("STOPPED")


SPEC = """## Problem
Cart totals ignore discounts.

## Expected Behaviour
Totals apply the discount.

## Acceptance Criteria
- AC-01: discounted totals are correct.
"""


def test_reevaluate_rereads_the_repository_and_rewrites_the_spec(monkeypatch, tmp_path):
    (tmp_path / "cart.py").write_text("def total(items):\n    return sum(items)\n", encoding="utf-8")
    prompts: list[str] = []

    def capturing(self, prompt, model, timeout_seconds=30.0, **_kwargs):
        prompts.append(prompt)
        return fake_infer(self, prompt, model)

    monkeypatch.setattr(OllamaAdapter, "infer", capturing)
    client = ActorClient(app)
    user = client.post("/api/users", params={"display_name": "Reviewer"}).json()
    project = client.post("/api/projects", json={"owner_user_id": user["user_id"], "name": "Rewrite",
                                                 "repository_path": str(tmp_path), "is_authorized": True}).json()
    task = client.post("/api/tasks", json={"project_id": project["project_id"], "user_id": user["user_id"],
                                           "raw_request": "Fix the cart total bug in cart.py"}).json()
    first = client.post(f"/api/tasks/{task['task_id']}/analyze-review")
    assert first.status_code == 200, first.text
    before = len(prompts)

    edited = first.json()["markdown"] + "\n\nReviewer edit: discounts are percentages, never negative.\n"
    second = client.post(f"/api/tasks/{task['task_id']}/review/reevaluate",
                         json={"markdown": edited, "actor_user_id": user["user_id"]})
    assert second.status_code == 200, second.text
    body = second.json()
    assert body["version_no"] == 2 and body["approval_state"] == "PENDING"
    # The model was asked again, with the repository excerpts and the reviewer's edits ...
    revise = [p for p in prompts[before:] if "RE-EVALUATION" in p]
    assert revise, "re-evaluation must call the model again"
    assert "discounts are percentages" in revise[-1] and "cart.py" in revise[-1]
    # ... and the stored version is the model's rewrite, not the reviewer's draft pasted back.
    assert body["description"] != edited
    assert body["formal_spec_json"]["task_kind"] == first.json()["kind"]
    assert body["formal_spec_json"]["revised_from"] == first.json()["requirement_version_id"]


def test_stop_task_stops_every_unfinished_step_and_only_writers_may(ctx):  # noqa: F811
    from sqlalchemy import select

    from src.st_app import harness as h
    from src.st_app.harness_models import PlanTask
    from src.st_app.models import UserAccount
    from tests.integration.test_harness import make_plan, run_to_running, spec
    from tests.integration.test_identity_rbac import invite_and_join
    from tests.support import SessionClient, login

    plan_id = make_plan(ctx, [spec("a", owner=ctx["owner"]), spec("b", owner=ctx["owner"])])
    with SessionLocal() as db:
        running = run_to_running(db, project_id=ctx["project_id"])  # one step running, the other still READY
        db.commit()
        running_id = running.plan_task_id
        email = db.get(UserAccount, ctx["owner"]).email
    owner = SessionClient(app, *login(app, email), ctx["owner"])
    from tests.integration.test_identity_rbac import enroll_totp_and_reauth

    enroll_totp_and_reauth(owner)
    viewer = invite_and_join(owner, ctx["project_id"], "VIEWER", "Stop viewer")
    assert viewer.post(f"/api/v1/tasks/{ctx['task_id']}/stop").status_code == 403

    stopped = owner.post(f"/api/v1/tasks/{ctx['task_id']}/stop")
    assert stopped.status_code == 200, stopped.text
    assert len(stopped.json()["stopped_steps"]) == 2
    with SessionLocal() as db:
        rows = {r.plan_task_id: r for r in db.scalars(select(PlanTask).where(PlanTask.plan_id == plan_id))}
        # the running step stops at its next checkpoint (or mid-call); the waiting one is cancelled at once
        assert rows[running_id].cancel_requested_at is not None
        assert all(r.state == "CANCELLED" for k, r in rows.items() if k != running_id)
        assert h.TERMINAL_STATES  # sanity: the import the route uses
    # pressing Stop again finds nothing new to stop
    assert owner.post(f"/api/v1/tasks/{ctx['task_id']}/stop").json()["stopped_steps"] == []


def test_file_search_starts_indexing_a_connected_project_without_an_index(tmp_path):
    (tmp_path / "shop").mkdir()
    (tmp_path / "shop" / "cart.py").write_text("def total(items):\n    return sum(items)\n", encoding="utf-8")
    client = user_client(app, "Tagger")
    project = client.post("/api/v1/projects", json={"name": f"tag-{uuid4().hex[:6]}",
                                                    "repository_path": str(tmp_path)})
    assert project.status_code in (200, 201), project.text
    pid = project.json()["project_id"]
    first = client.get(f"/api/v1/projects/{pid}/files", params={"q": "cart"})
    assert first.status_code == 200 and first.json()["indexing"] is True  # started in the background
    second = client.get(f"/api/v1/projects/{pid}/files", params={"q": "cart"}).json()
    assert "shop/cart.py" in second["files"] and second["indexing"] is False


def test_gemini_and_deepseek_are_routed_providers(monkeypatch):
    from src.st_app.core_llm import model_chain
    from src.st_app.provider_catalog import CENTRAL_PROVIDERS
    from src.st_app.providers import ADAPTERS
    from src.st_app.usage import normalize, response_text

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "test-key")
    monkeypatch.setenv("ST_LLM_PROVIDER", "local")
    monkeypatch.setenv("ST_LLM_FALLBACKS", "gemini,deepseek")
    assert {"gemini", "deepseek"} <= set(CENTRAL_PROVIDERS) and {"gemini", "deepseek"} <= set(ADAPTERS)
    chain = model_chain()
    assert chain[1:] == [CENTRAL_PROVIDERS["gemini"].model_key(), CENTRAL_PROVIDERS["deepseek"].model_key()]
    deepseek = {"choices": [{"message": {"content": "hi"}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15}}
    usage = normalize("deepseek", deepseek)
    assert response_text("deepseek", deepseek) == "hi" and (usage["input_tokens"], usage["output_tokens"]) == (12, 3)
