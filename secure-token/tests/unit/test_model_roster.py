"""Specialist roster: priors, ranking per task class, judge independence, and free-tier quota handling."""
from __future__ import annotations

import json

import pytest

from src.st_app import core_llm, model_quota, model_roster
from src.st_app.telemetry_models import TASK_CLASSES

PROVIDER_KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MISTRAL_AI_API_KEY", "MISTRAL_API_KEY", "GEMINI_API_KEY",
                 "DEEPSEEK_API_KEY", "GROQ_API_KEY", "CEREBRAS_API_KEY", "OPENROUTER_API_KEY", "GITHUB_MODELS_TOKEN",
                 "GITHUB_TOKEN", "HF_TOKEN", "ST_LLM_PROVIDER", "ST_LLM_FALLBACKS", "ST_MODEL_ROSTER",
                 "ST_ROSTER_DISABLE", "ST_SPECIALIST_ROUTING", "GEMINI_MODEL", "GROQ_MODEL", "OPENROUTER_MODEL",
                 "MISTRAL_MODEL")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in PROVIDER_KEYS:
        monkeypatch.delenv(key, raising=False)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    c = Clock()
    model_quota.set_clock(c)
    yield c
    import time
    model_quota.set_clock(time.monotonic)


def test_built_in_roster_is_valid():
    rows = model_roster.entries()
    assert rows, "roster must not be empty"
    keys = [(e.provider, e.model_key) for e in rows]
    assert len(keys) == len(set(keys)), "duplicate roster entries"
    for entry in rows:
        assert set(entry.priors) <= set(TASK_CLASSES)
        assert all(0 <= v <= 1 for v in entry.priors.values())
        assert entry.family and entry.context_window > 0 and entry.max_output_tokens > 0


def test_every_task_class_has_a_free_specialist():
    free_providers = {e.provider for e in model_roster.entries() if e.free}
    for cls in TASK_CLASSES:
        assert model_roster.ranked(cls, configured=free_providers), f"no free model for {cls}"


def test_specialists_lead_their_own_task_class():
    every = {e.provider for e in model_roster.entries()}
    assert model_roster.ranked("DESIGN", configured=every)[0].provider == "gemini"
    assert model_roster.ranked("DIAGNOSE", configured=every)[0].family == "moonshot"
    assert model_roster.ranked("CODE", configured=every)[0].model_key == "qwen/qwen3-coder:free"


def test_ranking_only_uses_configured_providers():
    rows = model_roster.ranked("CODE", configured={"mistral"})
    assert rows and {e.provider for e in rows} == {"mistral"}
    assert model_roster.ranked("CODE", configured=set()) == []


def test_judge_never_shares_the_authors_family():
    every = {e.provider for e in model_roster.entries()}
    author = "qwen/qwen3-coder:free"
    judges = model_roster.ranked("EVALUATE", configured=every, author_family=model_roster.family_of(author))
    assert judges and all(j.family != "qwen" for j in judges)
    # outside judge classes the author's family is irrelevant
    coders = model_roster.ranked("CODE", configured=every, author_family="qwen")
    assert any(c.family == "qwen" for c in coders)


def test_roster_file_override_and_disable(monkeypatch, tmp_path):
    path = tmp_path / "roster.json"
    path.write_text(json.dumps([{"provider": "groq", "model_key": "x/one", "family": "x", "context_window": 8000,
                                 "max_output_tokens": 1000, "priors": {"CODE": 0.9}},
                                {"provider": "groq", "model_key": "x/two", "family": "x", "context_window": 8000,
                                 "max_output_tokens": 1000, "priors": {"CODE": 0.8}}]), encoding="utf-8")
    monkeypatch.setenv("ST_MODEL_ROSTER", str(path))
    assert [e.model_key for e in model_roster.ranked("CODE", configured={"groq"})] == ["x/one", "x/two"]
    monkeypatch.setenv("ST_ROSTER_DISABLE", "x/one")
    assert [e.model_key for e in model_roster.ranked("CODE", configured={"groq"})] == ["x/two"]


@pytest.mark.parametrize("bad", [{"priors": {"NOT_A_CLASS": 0.5}}, {"priors": {"CODE": 1.5}}])
def test_roster_file_is_validated(monkeypatch, tmp_path, bad):
    entry = {"provider": "groq", "model_key": "x/bad", "family": "x", "context_window": 8000,
             "max_output_tokens": 1000, **bad}
    path = tmp_path / "roster.json"
    path.write_text(json.dumps([entry]), encoding="utf-8")
    monkeypatch.setenv("ST_MODEL_ROSTER", str(path))
    with pytest.raises(ValueError):
        model_roster.entries()


def test_benchmark_profile_seeds_router_quality():
    entry = model_roster.by_key("gemini-flash-latest")
    profile = model_roster.benchmark_profile(entry)
    assert profile["DESIGN"]["mandatory_pass_rate"] == entry.priors["DESIGN"]
    assert profile["DESIGN"]["quality_gate_passed"] is True


# ------------------------------------------------------------------ chain built per task class
def test_chain_without_task_class_is_unchanged(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    assert core_llm.model_chain() == [core_llm.local_model_key()]


def test_chain_puts_specialists_first_then_operator_chain(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    design = core_llm.model_chain("DESIGN")
    assert design[0] == "gemini-flash-latest"
    assert design[-1] == core_llm.local_model_key()
    diagnose = core_llm.model_chain("DIAGNOSE")
    assert diagnose[0] == "moonshotai/kimi-k2-instruct"
    assert len(diagnose) == len(set(diagnose))


def test_specialist_routing_can_be_switched_off(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("ST_SPECIALIST_ROUTING", "false")
    assert core_llm.model_chain("CODE") == [core_llm.local_model_key()]


def test_chain_for_judging_skips_the_authors_family(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    chain = core_llm.model_chain("EVALUATE", author_model_key="openai/gpt-oss-120b")
    assert "openai/gpt-oss-120b" not in chain and "openai/gpt-oss-20b" not in chain
    assert chain[0] == "deepseek/deepseek-r1:free"


def test_cooling_model_drops_out_of_the_chain_and_comes_back(monkeypatch, clock):
    monkeypatch.setenv("GEMINI_API_KEY", "k")
    assert core_llm.model_chain("DESIGN")[0] == "gemini-flash-latest"
    assert model_quota.cool_down("gemini-flash-latest", 30) == 30
    assert "gemini-flash-latest" not in core_llm.model_chain("DESIGN")
    clock.now += 31
    assert core_llm.model_chain("DESIGN")[0] == "gemini-flash-latest"


# ------------------------------------------------------------------ quota
def test_rpm_limit_blocks_then_frees_after_a_minute(clock):
    entry = model_roster.by_key("gemini-flash-latest")
    for _ in range(entry.rpm):
        assert model_quota.admit(entry.model_key)
    assert not model_quota.admit(entry.model_key)
    assert not model_quota.available(entry.model_key)
    clock.now += 61
    assert model_quota.available(entry.model_key) and model_quota.admit(entry.model_key)


def test_daily_limit_holds_across_minutes(clock):
    entry = model_roster.by_key("qwen/qwen3-coder:free")
    for i in range(entry.rpd):
        if i and i % entry.rpm == 0:
            clock.now += 61
        assert model_quota.admit(entry.model_key)
    clock.now += 61
    assert not model_quota.admit(entry.model_key)
    clock.now += 86_400
    assert model_quota.admit(entry.model_key)


def test_cooldown_defaults_and_caps(clock):
    assert model_quota.cool_down("m", None) == model_quota.DEFAULT_COOLDOWN_SECONDS
    assert model_quota.cool_down("m", 10_000) == model_quota.MAX_COOLDOWN_SECONDS
    assert model_quota.cooling("m") == pytest.approx(model_quota.MAX_COOLDOWN_SECONDS)


def test_unknown_models_are_never_throttled(clock):
    for _ in range(1000):
        assert model_quota.admit("not-in-roster")


def test_quota_counting_is_thread_safe(clock):
    from concurrent.futures import ThreadPoolExecutor
    entry = model_roster.by_key("gemini-flash-latest")
    with ThreadPoolExecutor(16) as pool:
        admitted = sum(pool.map(lambda _i: model_quota.admit(entry.model_key), range(200)))
    assert admitted == entry.rpm
