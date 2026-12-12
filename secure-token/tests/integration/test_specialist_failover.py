"""Free-tier failover through the real gateway and router: a 429 hands the task to the next specialist at once,
a 402 takes the whole provider out of routing, and every decision is recorded."""
from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from sqlalchemy import select, text

from src.st_app import core_llm, model_quota
from src.st_app.core_llm import ModelContext
from src.st_app.database import SessionLocal
from src.st_app.gateway import ProviderGateway, register_model
from src.st_app.models import ModelCall, Project, Task
from src.st_app.telemetry_models import ModelRegistry, RouteDecision
from tests.integration.test_gateway import ScriptedAdapter, http_error, openai_ok
from tests.support import provision_user


@pytest.fixture
def pair(monkeypatch):
    """Two central models on two throwaway providers; A has the better prior for CODE."""
    user_id, _ = provision_user("Failover owner")
    tag = uuid4().hex[:8]
    prov_a, prov_b = f"pa{tag}", f"pb{tag}"
    with SessionLocal() as db:
        project = Project(owner_user_id=user_id, name=f"fo-{tag}", repository_path=".", is_authorized=True)
        db.add(project)
        db.flush()
        task = Task(project_id=project.project_id, user_id=user_id, raw_request="x", state="CREATED")
        db.add(task)
        db.flush()
        for prov, key, q in ((prov_a, f"a-{tag}", 0.9), (prov_b, f"b-{tag}", 0.7)):
            register_model(db, provider=prov, model_key=key, version=key, locality="CENTRAL",
                           context_window=64000, max_output_tokens=4096, data_classes=["PUBLIC", "PROJECT_SHARED"],
                           capabilities=["text", "structured_output"], structured_output=True,
                           benchmark_profile={"CODE": {"mandatory_pass_rate": q, "semantic_score": q,
                                                       "quality_gate_passed": True}})
        db.commit()
        project_id, task_id = project.project_id, task.task_id
    monkeypatch.setattr(core_llm, "ensure_local_model_registered", lambda: None)
    monkeypatch.setattr(core_llm, "ensure_central_models_registered", lambda: None)
    monkeypatch.setattr(core_llm, "model_chain", lambda *_a, **_k: [k for k in (f"a-{tag}", f"b-{tag}")
                                                                    if model_quota.available(k)])
    yield {"project_id": project_id, "task_id": task_id, "a": f"a-{tag}", "b": f"b-{tag}",
           "prov_a": prov_a, "prov_b": prov_b}
    with SessionLocal() as db:
        db.execute(text("UPDATE model_registry SET enabled = FALSE WHERE model_key LIKE :t"), {"t": f"%-{tag}"})
        db.commit()


def run(pair, adapters, sleeps):
    core_llm.GATEWAY = ProviderGateway(adapters={pair["prov_a"]: adapters[0], pair["prov_b"]: adapters[1]},
                                       sleep=sleeps.append, jitter=lambda: 0.5)
    return asyncio.run(core_llm.generate(ModelContext(project_id=pair["project_id"], task_id=pair["task_id"]),
                                         stage="IMPLEMENTATION", task_class="CODE", prompt="write it",
                                         call_role="IMPLEMENTER", template_version="t/v1"))


@pytest.fixture(autouse=True)
def restore_gateway():
    original = core_llm.GATEWAY
    yield
    core_llm.GATEWAY = original


def test_best_specialist_is_used_first(pair):
    a, b = ScriptedAdapter([openai_ok(text_out="from a")]), ScriptedAdapter([])
    result = run(pair, (a, b), [])
    assert result.model_key == pair["a"] and result.text == "from a" and not b.calls


def test_rate_limit_hands_over_immediately_without_sleeping(pair):
    sleeps: list[float] = []
    a = ScriptedAdapter([http_error(429, retry_after=120)])
    b = ScriptedAdapter([openai_ok(text_out="from b")])
    result = run(pair, (a, b), sleeps)
    assert result.model_key == pair["b"] and result.text == "from b"
    assert sleeps == [], "must not wait on a rate-limited model while another can serve"
    assert len(a.calls) == 1
    assert 119 <= model_quota.cooling(pair["a"]) <= 120
    # the next task skips A entirely while it cools down
    b.script.append(openai_ok(text_out="again b"))
    assert run(pair, (a, b), sleeps).model_key == pair["b"] and len(a.calls) == 1


def test_payment_required_disables_the_provider(pair):
    a = ScriptedAdapter([http_error(402)])
    b = ScriptedAdapter([openai_ok(text_out="from b")])
    assert run(pair, (a, b), []).model_key == pair["b"]
    with SessionLocal() as db:
        state = db.scalar(select(ModelRegistry.availability_state).where(ModelRegistry.model_key == pair["a"]))
        assert state == "UNAVAILABLE"
    # later tasks never try A again until an operator re-enables it
    b.script.append(openai_ok())
    run(pair, (a, b), [])
    assert len(a.calls) == 1


def test_lone_model_still_retries_a_rate_limit(pair, monkeypatch):
    monkeypatch.setattr(core_llm, "model_chain", lambda *_a, **_k: [pair["a"]])
    sleeps: list[float] = []
    a = ScriptedAdapter([http_error(429, retry_after=2), openai_ok(text_out="late a")])
    assert run(pair, (a, ScriptedAdapter([])), sleeps).text == "late a"
    assert sleeps and sleeps[0] >= 2


def test_every_hop_is_recorded(pair):
    a = ScriptedAdapter([http_error(429)])
    b = ScriptedAdapter([openai_ok()])
    run(pair, (a, b), [])
    with SessionLocal() as db:
        calls = db.scalars(select(ModelCall).where(ModelCall.task_id == pair["task_id"])
                           .order_by(ModelCall.started_at)).all()
        assert [c.model_id for c in calls] == [pair["a"], pair["b"]]
        decisions = db.scalars(select(RouteDecision).where(RouteDecision.task_id == pair["task_id"])).all()
        assert len(decisions) >= 2 and all(d.rationale for d in decisions)


def test_all_specialists_limited_gives_a_clear_error(pair):
    a, b = ScriptedAdapter([http_error(429)]), ScriptedAdapter([http_error(429)])
    with pytest.raises(ValueError) as err:
        run(pair, (a, b), [])
    assert pair["a"] in str(err.value) or "RATE_LIMIT" in str(err.value)


def test_parallel_tasks_spread_when_one_model_is_limited(pair):
    """Many tasks at once while A is rate limited: every task still finishes, on B, none waits on A."""
    a = ScriptedAdapter([http_error(429)] + [openai_ok()] * 0)
    b = ScriptedAdapter([openai_ok()] * 40)
    sleeps: list[float] = []
    core_llm.GATEWAY = ProviderGateway(adapters={pair["prov_a"]: a, pair["prov_b"]: b},
                                       sleep=sleeps.append, jitter=lambda: 0.5)

    def one(_i):
        return asyncio.run(core_llm.generate(ModelContext(project_id=pair["project_id"], task_id=pair["task_id"]),
                                             stage="IMPLEMENTATION", task_class="CODE", prompt="p",
                                             call_role="IMPLEMENTER", template_version="t/v1")).model_key

    model_quota.cool_down(pair["a"], 300)
    with ThreadPoolExecutor(8) as pool:
        used = list(pool.map(one, range(30)))
    assert used == [pair["b"]] * 30 and not a.calls and not sleeps
