"""Usage normalization: inclusive totals, subsets never double counted, NULL never zero (child 03/10/13)."""
import pytest

from src.st_app.usage import estimate_tokens, normalize, response_text


def test_openai_subsets_are_not_added_to_inclusive_totals():
    u = normalize("openai", {"usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150,
                                       "prompt_tokens_details": {"cached_tokens": 60},
                                       "completion_tokens_details": {"reasoning_tokens": 20}}})
    assert (u["input_tokens"], u["output_tokens"], u["total_tokens"]) == (100, 50, 150)
    assert (u["cached_input_tokens"], u["reasoning_tokens"]) == (60, 20)
    assert u["usage_status"] == "REPORTED" and u["reconciliation_status"] == "MATCHED"


def test_deepseek_prefix_cache_hits_are_reported_as_cached_input():
    u = normalize("deepseek", {"usage": {"prompt_tokens": 1000, "completion_tokens": 40, "total_tokens": 1040,
                                         "prompt_cache_hit_tokens": 900, "prompt_cache_miss_tokens": 100}})
    assert (u["input_tokens"], u["cached_input_tokens"], u["total_tokens"]) == (1000, 900, 1040)


def test_anthropic_inclusive_input_sums_uncached_and_cache_reads_and_writes():
    u = normalize("anthropic", {"usage": {"input_tokens": 10, "cache_read_input_tokens": 70,
                                          "cache_creation_input_tokens": 20, "output_tokens": 5}})
    assert (u["input_tokens"], u["cached_input_tokens"], u["output_tokens"], u["total_tokens"]) == (100, 70, 5, 105)


def test_gemini_thinking_tokens_are_inside_inclusive_output():
    u = normalize("gemini", {"usageMetadata": {"promptTokenCount": 30, "candidatesTokenCount": 10,
                                               "thoughtsTokenCount": 15, "totalTokenCount": 55}})
    assert (u["output_tokens"], u["reasoning_tokens"], u["total_tokens"]) == (25, 15, 55)
    assert u["reconciliation_status"] == "MATCHED"


def test_ollama_runtime_counts_are_reported():
    u = normalize("ollama", {"response": "x", "prompt_eval_count": 12, "eval_count": 4})
    assert (u["usage_status"], u["input_tokens"], u["output_tokens"]) == ("REPORTED", 12, 4)


@pytest.mark.parametrize("payload", [None, {}, {"choices": []}])
def test_missing_usage_is_null_never_zero(payload):
    u = normalize("openai", payload)
    assert u["usage_status"] == "NOT_REPORTED" and u["usage_provenance"] == "MISSING"
    assert u["input_tokens"] is None and u["output_tokens"] is None and u["total_tokens"] is None


def test_partial_usage_keeps_reported_value_and_never_fills_zero():
    u = normalize("openai", {"usage": {"prompt_tokens": 40}})
    assert u["usage_status"] == "NOT_REPORTED" and u["input_tokens"] == 40 and u["output_tokens"] is None
    assert u["total_tokens"] is None and u["billable_tokens"] is None


def test_true_zero_is_distinct_from_missing():
    u = normalize("openai", {"usage": {"prompt_tokens": 0, "completion_tokens": 0}})
    assert u["usage_status"] == "ZERO" and u["total_tokens"] == 0


@pytest.mark.parametrize("usage", [{"prompt_tokens": -1, "completion_tokens": 3},
                                   {"prompt_tokens": 5, "completion_tokens": 3, "prompt_tokens_details": {"cached_tokens": 9}},
                                   {"prompt_tokens": "lots", "completion_tokens": 3}])
def test_invalid_usage_is_flagged_not_trusted(usage):
    u = normalize("openai", {"usage": usage})
    assert u["usage_status"] == "INVALID" and u["input_tokens"] is None


def test_provider_total_mismatch_is_recorded_for_reconciliation():
    u = normalize("openai", {"usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 99}})
    assert u["total_tokens"] == 15 and u["total_reported_tokens"] == 99
    assert u["reconciliation_status"] == "PROVIDER_TOTAL_DIFFERS"


def test_estimates_are_separate_and_labelled():
    u = normalize("openai", None, estimated_input=50, estimated_output=10)
    assert u["estimated_input_tokens"] == 50 and u["input_tokens"] is None and u["tokenizer_id"] == "utf8-bytes-div4"
    assert estimate_tokens("abcd") == 1 and estimate_tokens("") == 0


def test_response_text_per_provider():
    assert response_text("anthropic", {"content": [{"type": "text", "text": "a"}, {"type": "tool_use"}]}) == "a"
    assert response_text("gemini", {"candidates": [{"content": {"parts": [{"text": "b"}]}}]}) == "b"
    assert response_text("openai", {"choices": []}) == ""


import pytest as _pytest


@_pytest.mark.parametrize("provider", ["groq", "cerebras", "openrouter", "github", "huggingface", "some-new-host"])
def test_openai_compatible_free_hosts_are_read(provider):
    """Regression: replies from the free-tier hosts were read as empty text, so they could never succeed."""
    from src.st_app.usage import normalize, response_text
    payload = {"choices": [{"message": {"content": "hello"}}],
               "usage": {"prompt_tokens": 10, "completion_tokens": 2, "total_tokens": 12}}
    assert response_text(provider, payload) == "hello"
    usage = normalize(provider, payload)
    assert usage["input_tokens"] == 10 and usage["output_tokens"] == 2
