"""Operator-configured model providers and the order the gateway tries them in.

Each central provider is usable only when its API key is set. ``ST_LLM_PROVIDER`` picks the first provider tried
(default ``local``, the Ollama model) and ``ST_LLM_FALLBACKS`` lists the providers tried next, in order, when the
previous one is unavailable (missing key, outage, rate limit). Central models are registered for the PUBLIC and
PROJECT_SHARED data classes only, so routing never sends TASK_RESTRICTED or SENSITIVE data off the machine.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

LOCAL = "local"
CENTRAL_DATA_CLASSES = ["PUBLIC", "PROJECT_SHARED"]


@dataclass(frozen=True)
class CentralProvider:
    name: str
    key_envs: tuple[str, ...]
    model_env: str
    default_model: str
    context_window: int
    max_output_tokens: int

    def configured(self) -> bool:
        return any(os.getenv(env) for env in self.key_envs)

    def model_key(self) -> str:
        return os.getenv(self.model_env) or self.default_model


CENTRAL_PROVIDERS: dict[str, CentralProvider] = {
    "anthropic": CentralProvider("anthropic", ("ANTHROPIC_API_KEY",), "ANTHROPIC_MODEL", "claude-opus-5-5",
                                 1_000_000, 128_000),
    "openai": CentralProvider("openai", ("OPENAI_API_KEY",), "OPENAI_MODEL", "gpt-5", 400_000, 128_000),
    "mistral": CentralProvider("mistral", ("MISTRAL_AI_API_KEY", "MISTRAL_API_KEY"), "MISTRAL_MODEL",
                               "mistral-medium-latest", 128_000, 32_000),
    "gemini": CentralProvider("gemini", ("GEMINI_API_KEY",), "GEMINI_MODEL", "gemini-flash-latest", 1_000_000, 65_536),
    "deepseek": CentralProvider("deepseek", ("DEEPSEEK_API_KEY",), "DEEPSEEK_MODEL", "deepseek-flash", 128_000, 8_192),
    # Free tiers (rate-limited; a 429 makes the gateway move on to the next provider). Model ids checked against
    # each provider's model list in December 2026; override with the *_MODEL variable when they change.
    "groq": CentralProvider("groq", ("GROQ_API_KEY",), "GROQ_MODEL", "openai/gpt-oss-120b", 131_072, 32_768),
    "cerebras": CentralProvider("cerebras", ("CEREBRAS_API_KEY",), "CEREBRAS_MODEL", "gpt-oss-120b", 131_072, 32_768),
    "openrouter": CentralProvider("openrouter", ("OPENROUTER_API_KEY",), "OPENROUTER_MODEL", "openrouter/free",
                                  200_000, 16_384),
    "github": CentralProvider("github", ("GITHUB_MODELS_TOKEN",), "GITHUB_MODELS_MODEL",
                              "openai/gpt-4.1", 128_000, 16_384),
    "huggingface": CentralProvider("huggingface", ("HF_TOKEN",), "HF_MODEL", "Qwen/Qwen4-35B-A3B", 131_072, 16_384),
}
FREE_TIER = ("groq", "cerebras", "openrouter", "github", "huggingface")


def provider_chain() -> list[str]:
    """Providers to try, in order, without duplicates. Unknown names are ignored."""
    first = (os.getenv("ST_LLM_PROVIDER") or LOCAL).strip().lower()
    rest = [p.strip().lower() for p in (os.getenv("ST_LLM_FALLBACKS") or "").split(",") if p.strip()]
    chain: list[str] = []
    for name in [first, *rest]:
        if (name == LOCAL or name in CENTRAL_PROVIDERS) and name not in chain:
            chain.append(name)
    return chain or [LOCAL]


def status() -> list[dict]:
    """What each provider resolves to, for operators (never includes credentials)."""
    chain = provider_chain()
    rows = [{"provider": LOCAL, "model": os.getenv("QWEN_MODEL", "qwen3:4b"), "configured": True}]
    rows += [{"provider": p.name, "model": p.model_key(), "configured": p.configured()}
             for p in CENTRAL_PROVIDERS.values()]
    for row in rows:
        row["order"] = chain.index(row["provider"]) + 1 if row["provider"] in chain else None
    return rows
