"""Provider usage normalization (child 03 'Token accounting contract', child 10, child 13 enums).

Rules enforced here, and nowhere else:
- input/output are *inclusive*: cached input is a subset of input, reasoning a subset of output.
  Subsets are never added on top (no double counting).
- A value the provider did not report is ``None`` (unknown). Zero appears only when the provider
  reported a real zero for both input and output (status ``ZERO``).
- Provider ``total`` is kept only as a reconciliation field; the canonical consumed total is
  ``input + output``.
- Estimates live in separate fields and never become ``REPORTED``.
"""
from __future__ import annotations

from typing import Any

NORMALIZATION_VERSION = "norm-v2.0"
ESTIMATOR_ID = "utf8-bytes-div4"


def _int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    raise ValueError(f"non-integer usage value {value!r}")


def estimate_tokens(text: str) -> int:
    """Deterministic local estimate. It is labelled ESTIMATED and never reported as actual usage."""
    return (len(text.encode("utf-8")) + 3) // 4


# Every provider speaking the OpenAI chat-completions schema (the free-tier hosts included). Before this list
# existed, groq/cerebras/openrouter/github/huggingface replies were read as empty text and never succeeded.
OPENAI_SHAPED = frozenset({"openai", "mistral", "deepseek", "vllm", "openai_compatible", "groq", "cerebras",
                           "openrouter", "github", "huggingface"})
_OTHER_SCHEMAS = frozenset({"anthropic", "gemini", "ollama"})


def _openai_shaped(provider: str, payload: dict | None) -> bool:
    """Known OpenAI-compatible provider, or any other unknown provider whose reply has ``choices``."""
    provider = provider.lower()
    return provider in OPENAI_SHAPED or (provider not in _OTHER_SCHEMAS and isinstance(payload, dict)
                                         and "choices" in payload)


def _extract(provider: str, payload: dict | None) -> tuple[dict | None, dict]:
    """Return (raw usage block, fields) for the provider's documented response schema."""
    payload = payload or {}
    if _openai_shaped(provider, payload):
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return None, {}
        details_in = usage.get("prompt_tokens_details") or {}
        details_out = usage.get("completion_tokens_details") or {}
        return usage, {
            "schema": "openai.chat.completions.usage",
            "input": usage.get("prompt_tokens"),            # inclusive of cached prompt tokens
            "output": usage.get("completion_tokens"),       # inclusive of reasoning tokens
            # DeepSeek reports its automatic prefix cache as prompt_cache_hit_tokens (a subset of prompt_tokens)
            "cached": details_in.get("cached_tokens") if details_in.get("cached_tokens") is not None
            else usage.get("prompt_cache_hit_tokens"),
            "reasoning": details_out.get("reasoning_tokens"),
            "total": usage.get("total_tokens"),
            "request_id": payload.get("id"),
        }
    if provider == "anthropic":
        usage = payload.get("usage")
        if not isinstance(usage, dict):
            return None, {}
        parts = [usage.get("input_tokens"), usage.get("cache_read_input_tokens"), usage.get("cache_creation_input_tokens")]
        # Anthropic reports uncached input separately from cache reads/writes; inclusive input is their sum.
        inclusive = None if usage.get("input_tokens") is None else sum(_int(p) or 0 for p in parts)
        return usage, {
            "schema": "anthropic.messages.usage",
            "input": inclusive,
            "output": usage.get("output_tokens"),
            "cached": usage.get("cache_read_input_tokens"),
            "reasoning": None,
            "total": None,
            "request_id": payload.get("id"),
        }
    if provider == "gemini":
        usage = payload.get("usageMetadata")
        if not isinstance(usage, dict):
            return None, {}
        candidates, thoughts = usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount")
        # Gemini reports thinking tokens outside candidatesTokenCount; inclusive output adds them.
        candidate_tokens = _int(candidates)
        output = None if candidate_tokens is None else candidate_tokens + (_int(thoughts) or 0)
        return usage, {
            "schema": "gemini.generateContent.usageMetadata",
            "input": usage.get("promptTokenCount"),
            "output": output,
            "cached": usage.get("cachedContentTokenCount"),
            "reasoning": thoughts,
            "total": usage.get("totalTokenCount"),
            "request_id": payload.get("responseId"),
        }
    if provider == "ollama":
        if "prompt_eval_count" not in payload and "eval_count" not in payload:
            return None, {}
        raw = {k: payload.get(k) for k in ("prompt_eval_count", "eval_count", "total_duration", "eval_duration")}
        return raw, {
            "schema": "ollama.generate",
            "input": payload.get("prompt_eval_count"),
            "output": payload.get("eval_count"),
            "cached": None, "reasoning": None, "total": None, "request_id": None,
        }
    return None, {}


def normalize(provider: str, payload: dict | None, *, estimated_input: int | None = None,
              estimated_output: int | None = None) -> dict:
    """Normalize one response into ``token_usage_snapshot`` fields."""
    provider = provider.lower()
    base = {
        "estimated_input_tokens": estimated_input,
        "estimated_output_tokens": estimated_output,
        "tokenizer_id": ESTIMATOR_ID if estimated_input is not None else None,
        "normalization_version": NORMALIZATION_VERSION,
    }
    try:
        raw, fields = _extract(provider, payload)
        values = {k: _int(fields.get(k)) for k in ("input", "output", "cached", "reasoning", "total")}
    except (ValueError, TypeError):
        return {**base, "usage_status": "INVALID", "usage_provenance": "UNKNOWN", "provider_schema_version": None,
                "input_tokens": None, "output_tokens": None, "total_tokens": None, "cached_input_tokens": None,
                "reasoning_tokens": None, "total_reported_tokens": None, "billable_tokens": None,
                "reconciliation_status": "INVALID", "breakdown_json": {}, "provider_request_id": None}
    if raw is None:
        return {**base, "usage_status": "NOT_REPORTED", "usage_provenance": "MISSING", "provider_schema_version": None,
                "input_tokens": None, "output_tokens": None, "total_tokens": None, "cached_input_tokens": None,
                "reasoning_tokens": None, "total_reported_tokens": None, "billable_tokens": None,
                "reconciliation_status": None, "breakdown_json": {}, "provider_request_id": None}
    inp, out = values["input"], values["output"]
    invalid = any(v is not None and v < 0 for v in values.values()) \
        or (values["cached"] is not None and inp is not None and values["cached"] > inp) \
        or (values["reasoning"] is not None and out is not None and values["reasoning"] > out)
    if invalid:
        status, provenance = "INVALID", "UNKNOWN"
        inp = out = None
    elif inp is None or out is None:
        status, provenance = "NOT_REPORTED", "MISSING"  # partial: keep what was reported, never fill with 0
    elif inp == 0 and out == 0:
        status, provenance = "ZERO", "PROVIDER_REPORTED"
    else:
        status, provenance = "REPORTED", "PROVIDER_REPORTED"
    consumed = inp + out if inp is not None and out is not None else None
    reported_total = values["total"]
    if consumed is None or reported_total is None:
        reconciliation = None
    else:
        reconciliation = "MATCHED" if reported_total == consumed else "PROVIDER_TOTAL_DIFFERS"
    return {**base, "usage_status": status, "usage_provenance": provenance,
            "provider_schema_version": (fields.get("schema") or None) and str(fields.get("schema"))[:128],
            "input_tokens": inp, "output_tokens": out, "total_tokens": consumed,
            "cached_input_tokens": None if invalid else values["cached"],
            "reasoning_tokens": None if invalid else values["reasoning"],
            "total_reported_tokens": reported_total, "billable_tokens": consumed,
            "reconciliation_status": reconciliation, "breakdown_json": raw,
            "provider_request_id": fields.get("request_id")}


def response_text(provider: str, payload: dict) -> str:
    """Extract the generated text for each provider's response schema (empty string if absent)."""
    provider = provider.lower()
    if _openai_shaped(provider, payload):
        choices = payload.get("choices") or []
        return ((choices[0].get("message") or {}).get("content") or "") if choices else ""
    if provider == "anthropic":
        return "".join(block.get("text", "") for block in payload.get("content") or [] if block.get("type") == "text")
    if provider == "gemini":
        candidates = payload.get("candidates") or []
        parts = ((candidates[0].get("content") or {}).get("parts") or []) if candidates else []
        return "".join(part.get("text", "") for part in parts)
    if provider == "ollama":
        return payload.get("response") or ""
    return ""
