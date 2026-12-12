import httpx
import pytest

from src.st_app import core_llm, provider_catalog, providers
from src.st_app.usage import response_text

KEYS = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "MISTRAL_AI_API_KEY", "MISTRAL_API_KEY", "ST_LLM_PROVIDER",
        "ST_LLM_FALLBACKS", "MISTRAL_MODEL", "GROQ_API_KEY", "CEREBRAS_API_KEY", "OPENROUTER_API_KEY",
        "GITHUB_MODELS_TOKEN", "GITHUB_TOKEN", "HF_TOKEN", "GROQ_MODEL", "OPENROUTER_MODEL")


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for key in KEYS:
        monkeypatch.delenv(key, raising=False)


def test_default_chain_is_local_only():
    assert provider_catalog.provider_chain() == ["local"]
    assert core_llm.model_chain() == [core_llm.local_model_key()]


def test_chain_skips_providers_without_keys(monkeypatch):
    monkeypatch.setenv("ST_LLM_PROVIDER", "mistral")
    monkeypatch.setenv("ST_LLM_FALLBACKS", "anthropic, openai,local,bogus,mistral")
    monkeypatch.setenv("MISTRAL_AI_API_KEY", "k")
    monkeypatch.setenv("OPENAI_API_KEY", "k")
    monkeypatch.setenv("MISTRAL_MODEL", "mistral-small-latest")
    assert provider_catalog.provider_chain() == ["mistral", "anthropic", "openai", "local"]
    assert core_llm.model_chain() == ["mistral-small-latest", "gpt-5", core_llm.local_model_key()]


def test_status_never_exposes_keys(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "secret-value")
    rows = provider_catalog.status()
    assert {r["provider"] for r in rows} == {"local", *provider_catalog.CENTRAL_PROVIDERS}
    assert "secret-value" not in repr(rows)


def test_mistral_adapter_posts_openai_shaped_request(monkeypatch):
    seen = {}

    def fake_post(url, json, timeout, headers):
        seen.update(url=url, body=json, headers=headers)
        return httpx.Response(200, json={"choices": [{"message": {"content": "{}"}}],
                                         "usage": {"prompt_tokens": 3, "completion_tokens": 1}},
                              request=httpx.Request("POST", url))

    monkeypatch.setenv("MISTRAL_AI_API_KEY", "k")
    monkeypatch.setattr(providers.httpx, "post", fake_post)
    payload = providers.ADAPTERS["mistral"]().infer("hi", "mistral-medium-latest", max_output_tokens=50,
                                                    response_schema={"type": "object"}, temperature=0.0)
    assert seen["url"] == "https://api.mistral.ai/v1/chat/completions"
    assert seen["headers"]["Authorization"] == "Bearer k"
    assert seen["body"]["response_format"] == {"type": "json_object"}
    assert response_text("mistral", payload) == "{}"


def test_mistral_adapter_requires_key():
    with pytest.raises(RuntimeError, match="MISTRAL_AI_API_KEY"):
        providers.ADAPTERS["mistral"]().infer("hi", "m")


@pytest.mark.parametrize(("name", "key_env", "adapter", "url"), [
    ("groq", "GROQ_API_KEY", providers.GroqAdapter, "https://api.groq.com/openai/v1/chat/completions"),
    ("cerebras", "CEREBRAS_API_KEY", providers.CerebrasAdapter, "https://api.cerebras.ai/v1/chat/completions"),
    ("openrouter", "OPENROUTER_API_KEY", providers.OpenRouterAdapter, "https://openrouter.ai/api/v1/chat/completions"),
    ("github", "GITHUB_MODELS_TOKEN", providers.GitHubModelsAdapter,
     "https://models.github.ai/inference/chat/completions"),
    ("huggingface", "HF_TOKEN", providers.HuggingFaceAdapter, "https://router.huggingface.co/v1/chat/completions"),
])
def test_free_tier_providers(monkeypatch, name, key_env, adapter, url):
    entry = provider_catalog.CENTRAL_PROVIDERS[name]
    assert not entry.configured()
    with pytest.raises(RuntimeError):
        adapter().infer("hi", entry.model_key())
    monkeypatch.setenv(key_env, "free-key")
    assert entry.configured() and providers.ADAPTERS[name] is adapter
    seen = {}

    def fake_post(target, json, timeout, headers):
        seen.update(url=target, body=json, auth=headers.get("Authorization"))
        return httpx.Response(200, json={"choices": [{"message": {"content": "ok"}}]},
                              request=httpx.Request("POST", target))

    monkeypatch.setattr(providers.httpx, "post", fake_post)
    adapter().infer("hi", entry.model_key(), max_output_tokens=10)
    assert seen["url"] == url and seen["auth"] == "Bearer free-key" and seen["body"]["model"] == entry.model_key()


def test_free_tier_chain_and_git_token_never_enables_github(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "a-git-token")
    assert not provider_catalog.CENTRAL_PROVIDERS["github"].configured()
    monkeypatch.setenv("ST_LLM_PROVIDER", "groq")
    monkeypatch.setenv("ST_LLM_FALLBACKS", "openrouter,local")
    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    assert core_llm.model_chain() == ["openrouter/free", core_llm.local_model_key()]
