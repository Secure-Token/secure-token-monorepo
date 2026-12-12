import os
from abc import ABC, abstractmethod
from typing import Any

import httpx


class ProviderAdapter(ABC):
    @abstractmethod
    def infer(self, prompt: str, model: str, timeout_seconds: float = 600.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        raise NotImplementedError


def _chat_completions(base_url: str, api_key: str | None, prompt: str, model: str, timeout_seconds: float,
                      max_output_tokens: int | None, response_schema: dict | None,
                      temperature: float | None) -> dict[str, Any]:
    """POST an OpenAI-style /chat/completions request (OpenAI, Mistral and vLLM share this wire format)."""
    body: dict[str, Any] = {"model": model, "messages": [{"role": "user", "content": prompt}]}
    if max_output_tokens:
        body["max_tokens"] = max_output_tokens
    if temperature is not None:
        body["temperature"] = temperature
    if response_schema:
        body["response_format"] = {"type": "json_object"}  # the gateway still validates against the schema
    response = httpx.post(f"{base_url.rstrip('/')}/chat/completions", json=body, timeout=timeout_seconds,
                          headers={"Authorization": f"Bearer {api_key}"} if api_key else {})
    response.raise_for_status()
    return response.json()


class OpenAICompatibleAdapter(ProviderAdapter):
    def infer(self, prompt: str, model: str, timeout_seconds: float = 30.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        api_key = os.getenv("OPENAI_API_KEY")
        if not api_key:
            raise RuntimeError("OPENAI_API_KEY is not configured")
        return _chat_completions(os.getenv("OPENAI_API_BASE_URL", "https://api.openai.com/v1"), api_key, prompt,
                                 model, timeout_seconds, max_output_tokens, response_schema, None)


class MistralAdapter(ProviderAdapter):
    """Mistral La Plateforme: OpenAI-compatible chat completions with JSON mode."""

    def infer(self, prompt: str, model: str, timeout_seconds: float = 30.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        api_key = os.getenv("MISTRAL_AI_API_KEY") or os.getenv("MISTRAL_API_KEY")
        if not api_key:
            raise RuntimeError("MISTRAL_AI_API_KEY is not configured")
        base_url = os.getenv("MISTRAL_AI_BASE_URL") or "https://api.mistral.ai/v1"
        return _chat_completions(base_url, api_key, prompt, model, timeout_seconds, max_output_tokens,
                                 response_schema, temperature)


class DeepSeekAdapter(ProviderAdapter):
    """DeepSeek: OpenAI-compatible chat completions with JSON mode."""

    def infer(self, prompt: str, model: str, timeout_seconds: float = 30.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        api_key = os.getenv("DEEPSEEK_API_KEY")
        if not api_key:
            raise RuntimeError("DEEPSEEK_API_KEY is not configured")
        base_url = os.getenv("DEEPSEEK_BASE_URL") or "https://api.deepseek.com/v1"
        return _chat_completions(base_url, api_key, prompt, model, timeout_seconds, max_output_tokens,
                                 response_schema, temperature)


class AnthropicAdapter(ProviderAdapter):
    def infer(self, prompt: str, model: str, timeout_seconds: float = 30.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        api_key = os.getenv("ANTHROPIC_API_KEY")
        if not api_key:
            raise RuntimeError("ANTHROPIC_API_KEY is not configured")
        base_url = os.getenv("ANTHROPIC_API_BASE_URL", "https://api.anthropic.com")
        # No temperature: current Claude models reject sampling parameters. JSON shape is enforced by the gateway
        # validator (with one repair attempt) rather than a prefill, which current models also reject.
        response = httpx.post(
            f"{base_url.rstrip('/')}/v1/messages",
            headers={"x-api-key": api_key, "anthropic-version": "2023-06-01"},
            json={"model": model, "max_tokens": max_output_tokens or 16000,
                  "messages": [{"role": "user", "content": prompt}]},
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        return response.json()


class GeminiAdapter(ProviderAdapter):
    def infer(self, prompt: str, model: str, timeout_seconds: float = 30.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        api_key = os.getenv("GEMINI_API_KEY")
        if not api_key:
            raise RuntimeError("GEMINI_API_KEY is not configured")
        base_url = os.getenv(
            "GEMINI_API_BASE_URL",
            "https://generativelanguage.googleapis.com",
        )
        response = httpx.post(
            f"{base_url.rstrip('/')}/v1beta/models/{model}:generateContent",
            headers={"x-goog-api-key": api_key},  # header, so the key never appears in logged URLs
            json={"contents": [{"parts": [{"text": prompt}]}],
                  "generationConfig": {k: v for k, v in (
                      ("maxOutputTokens", max_output_tokens), ("temperature", temperature),
                      ("responseMimeType", "application/json" if response_schema else None)) if v is not None}},
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        return response.json()


class OllamaAdapter(ProviderAdapter):
    def infer(self, prompt: str, model: str, timeout_seconds: float = 600.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        base_url = os.getenv("OLLAMA_BASE_URL", os.getenv("LOCAL_PROVIDER_BASE_URL", "http://127.0.0.1:11434"))
        # Structured calls discard hidden reasoning anyway, and on thinking models (qwen3) it can consume the whole
        # output budget and truncate the JSON. Opt back in with OLLAMA_THINK=true; the reasoning then gets its own
        # OLLAMA_THINK_TOKENS on top of the answer's budget, so the answer is never cut off.
        thinking = bool(response_schema) and os.getenv("OLLAMA_THINK", "").strip().lower() == "true"
        num_predict = max_output_tokens
        if thinking and max_output_tokens:
            num_predict = max_output_tokens + int(os.getenv("OLLAMA_THINK_TOKENS", "4096"))
        response = httpx.post(
            f"{base_url.rstrip('/')}/api/generate",
            json={"model": model, "prompt": prompt, "stream": False,
                  **({"format": response_schema} if response_schema else {}),
                  **({"think": False} if response_schema and not thinking else {}),
                  # Keep the model loaded between an agent's steps, so its prompt prefix stays in the KV cache.
                  "keep_alive": os.getenv("OLLAMA_KEEP_ALIVE", "30m"),
                  "options": {k: v for k, v in (("num_predict", num_predict), ("temperature", temperature))
                              if v is not None}},
            timeout=timeout_seconds,
        )
        response.raise_for_status()
        return response.json()


class VLLMAdapter(ProviderAdapter):
    def infer(self, prompt: str, model: str, timeout_seconds: float = 600.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        return _chat_completions(os.getenv("VLLM_API_BASE_URL", "http://127.0.0.1:8000/v1"), None, prompt, model,
                                 timeout_seconds, max_output_tokens, None, None)


class _HostedOpenAICompatible(ProviderAdapter):
    """A hosted OpenAI-compatible endpoint with a free tier. Subclasses name the key and the base URL."""

    key_envs: tuple[str, ...] = ()
    base_env = ""
    default_base = ""
    json_mode = True

    def infer(self, prompt: str, model: str, timeout_seconds: float = 30.0,
              max_output_tokens: int | None = None, response_schema: dict | None = None,
              temperature: float | None = None) -> dict[str, Any]:
        api_key = next((os.getenv(env) for env in self.key_envs if os.getenv(env)), None)
        if not api_key:
            raise RuntimeError(f"{self.key_envs[0]} is not configured")
        base_url = os.getenv(self.base_env) or self.default_base
        return _chat_completions(base_url, api_key, prompt, model, timeout_seconds, max_output_tokens,
                                 response_schema if self.json_mode else None, temperature)


class GroqAdapter(_HostedOpenAICompatible):
    key_envs, base_env, default_base = ("GROQ_API_KEY",), "GROQ_BASE_URL", "https://api.groq.com/openai/v1"


class CerebrasAdapter(_HostedOpenAICompatible):
    key_envs, base_env, default_base = ("CEREBRAS_API_KEY",), "CEREBRAS_BASE_URL", "https://api.cerebras.ai/v1"


class OpenRouterAdapter(_HostedOpenAICompatible):
    key_envs, base_env, default_base = ("OPENROUTER_API_KEY",), "OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1"
    json_mode = False  # free models differ in JSON-mode support; the gateway validates the output anyway


class GitHubModelsAdapter(_HostedOpenAICompatible):
    key_envs = ("GITHUB_MODELS_TOKEN",)  # never GITHUB_TOKEN: a git token must not switch on a model provider
    base_env, default_base = "GITHUB_MODELS_BASE_URL", "https://models.github.ai/inference"


class HuggingFaceAdapter(_HostedOpenAICompatible):
    key_envs, base_env, default_base = ("HF_TOKEN",), "HF_BASE_URL", "https://router.huggingface.co/v1"
    json_mode = False


ADAPTERS: dict[str, type[ProviderAdapter]] = {
    "groq": GroqAdapter,
    "cerebras": CerebrasAdapter,
    "openrouter": OpenRouterAdapter,
    "github": GitHubModelsAdapter,
    "huggingface": HuggingFaceAdapter,
    "openai": OpenAICompatibleAdapter,
    "anthropic": AnthropicAdapter,
    "mistral": MistralAdapter,
    "deepseek": DeepSeekAdapter,
    "gemini": GeminiAdapter,
    "ollama": OllamaAdapter,
    "vllm": VLLMAdapter,
}
