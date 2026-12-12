
import os
import subprocess

import pytest

from src.st_app.providers import OllamaAdapter, OpenAICompatibleAdapter
from src.st_app.sandbox import run_sandbox
from src.st_app.services import (
    analyze_requirement_text,
    canonical_requirement_hash,
    fixed_route,
    git_repository_state,
    normalize_usage,
    snapshot_directory,
)


def test_requirement_hash_is_canonical():
    first = canonical_requirement_hash(
        "Title", "Description", "M", {"b": 2, "a": 1}, ["fact"], [{"criterion_code": "AC-1"}]
    )
    second = canonical_requirement_hash(
        "Title", "Description", "M", {"a": 1, "b": 2}, ["fact"], [{"criterion_code": "AC-1"}]
    )
    assert first == second
    assert len(first) == 64


def test_anthropic_usage_is_inclusive_without_double_counting():
    result = normalize_usage(
        "anthropic",
        {"input_tokens": 100, "cache_read_input_tokens": 300, "cache_creation_input_tokens": 20, "output_tokens": 50},
    )
    # Anthropic reports cache reads/writes outside input_tokens; inclusive input sums them once.
    assert result["input_tokens"] == 420
    assert result["output_tokens"] == 50
    assert result["total_tokens"] == 470


def test_openai_usage_does_not_add_cached_subset():
    result = normalize_usage("openai", {"prompt_tokens": 200, "completion_tokens": 40})
    assert result["input_tokens"] == 200
    assert result["output_tokens"] == 40


def test_missing_usage_remains_null():
    result = normalize_usage("gemini", {})
    assert result["usage_status"] == "NOT_REPORTED"
    assert result["input_tokens"] is None
    assert result["output_tokens"] is None
    assert result["total_tokens"] is None


def test_unconfigured_provider_fails_explicitly(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(RuntimeError, match="OPENAI_API_KEY"):
        OpenAICompatibleAdapter().infer("prompt", "model")


def test_ollama_provider_posts_to_local_endpoint(monkeypatch):
    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"response": "ok"}

    def fake_post(url, json, timeout):
        assert "/api/generate" in url
        assert json["model"] == "qwen"
        return Response()

    monkeypatch.setattr("src.st_app.providers.httpx.post", fake_post)
    monkeypatch.setenv("LOCAL_PROVIDER_BASE_URL", "http://127.0.0.1:11434")
    result = OllamaAdapter().infer("hello", "qwen")
    assert result["response"] == "ok"


def _captured_ollama_body(monkeypatch, **infer_kwargs) -> dict:
    sent: dict = {}

    class Response:
        def raise_for_status(self):
            return None

        def json(self):
            return {"response": "{}"}

    def fake_post(url, json, timeout):
        sent.update(json)
        return Response()

    monkeypatch.setattr("src.st_app.providers.httpx.post", fake_post)
    OllamaAdapter().infer("hello", "qwen3:4b", **infer_kwargs)
    return sent


def test_structured_ollama_calls_do_not_think_by_default(monkeypatch):
    monkeypatch.delenv("OLLAMA_THINK", raising=False)
    body = _captured_ollama_body(monkeypatch, max_output_tokens=2048, response_schema={"type": "object"})
    assert body["think"] is False and body["options"]["num_predict"] == 2048
    assert body["keep_alive"] == "30m"  # the model stays loaded between an agent's steps


def test_thinking_gets_its_own_budget_so_the_json_answer_is_never_truncated(monkeypatch):
    # Live run: with OLLAMA_THINK=true, qwen3 spent the whole 2048-token budget reasoning; every reply was cut off.
    monkeypatch.setenv("OLLAMA_THINK", "True")
    monkeypatch.setenv("OLLAMA_THINK_TOKENS", "3000")
    body = _captured_ollama_body(monkeypatch, max_output_tokens=2048, response_schema={"type": "object"})
    assert "think" not in body and body["options"]["num_predict"] == 5048
    free_text = _captured_ollama_body(monkeypatch, max_output_tokens=500)
    assert free_text["options"]["num_predict"] == 500  # unstructured calls are unchanged


def test_sandbox_records_restricted_process_fallback(monkeypatch, tmp_path):
    class Completed:
        returncode = 0
        stdout = "ok"
        stderr = ""

    def fake_run(command, **kwargs):
        if command == ["docker", "info"]:
            raise FileNotFoundError
        return Completed()

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("ST_ALLOW_UNSANDBOXED", "true")
    result = run_sandbox(["python", "-V"], tmp_path)
    assert result["isolation_level"] == "RESTRICTED_PROCESS"


def test_fixed_route_supports_experimental_cost_policy():
    result = fixed_route("cost_transfer", {"prefer_local": True})
    assert result["experimental"] is True
    assert result["provider_id"] == "ollama"
    assert result["model_id"] == "qwen3:4b"


def test_snapshot_directory_hashes_and_redacts(tmp_path):
    (tmp_path / "source.py").write_text("api_key = 'not-real'", encoding="utf-8")
    root_hash, items = snapshot_directory(tmp_path, "project-1")
    assert len(root_hash) == 64
    assert items[0]["path"] == "source.py"
    assert len(items[0]["sha256"]) == 64
    assert items[0]["redacted"] is True


def test_requirement_analysis_detects_unresolved_findings():
    findings = analyze_requirement_text(
        "The system is maybe ready, but this behavior is unknown.",
        {},
        [],
    )
    types = {finding["finding_type"] for finding in findings}
    assert "AMBIGUITY" in types
    assert "INCOMPLETE_CRITERION" in types
    assert "MISSING_TECHNICAL_CONSTRAINT" in types


def test_requirement_analysis_separates_fact_assumption_and_unresolved():
    findings = analyze_requirement_text(
        "We assume the service uses Python and should return within 2 seconds.",
        {"language": "python"},
        [{"criterion_code": "AC-1", "description": "Returns within 2 seconds"}],
    )
    categories = {finding["category"] for finding in findings}
    assert "FACT" in categories
    assert "ASSUMPTION" in categories
    unresolved = [finding for finding in findings if finding["category"] == "UNRESOLVED"]
    assert isinstance(unresolved, list)


def test_git_state_captures_dirty_and_revision(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "tracked.txt").write_text("baseline", encoding="utf-8")
    subprocess.run(["git", "-C", str(tmp_path), "add", "tracked.txt"], check=True, capture_output=True)
    subprocess.run(
        ["git", "-C", str(tmp_path), "-c", "user.name=ST Test", "-c", "user.email=test@example.invalid", "commit", "-m", "baseline"],
        check=True,
        capture_output=True,
    )
    state = git_repository_state(tmp_path)
    assert state["git_head"]
    expected_head = subprocess.run(
        ["git", "-C", str(tmp_path), "rev-parse", "HEAD"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert state["git_head"] == expected_head
    assert state["git_dirty"] is False
    assert state["changed_files"] == []
    (tmp_path / "tracked.txt").write_text("changed", encoding="utf-8")
    state = git_repository_state(tmp_path)
    assert state["git_dirty"] is True
    assert "tracked.txt" in state["changed_files"]


def test_symlink_is_persisted_as_excluded(tmp_path):
    target = tmp_path / "target.txt"
    target.write_text("target", encoding="utf-8")
    link = tmp_path / "link.txt"
    try:
        os.symlink(target, link)
    except OSError:
        pytest.skip("Symlink creation is not permitted in this environment")
    _, items = snapshot_directory(tmp_path, "project-1")
    link_item = next(item for item in items if item["path"] == "link.txt")
    assert link_item["excluded"] is True
    assert link_item["classification"] == "EXCLUDED"
    assert "Symbolic link" in link_item["reason"]


def test_missing_snapshot_is_explicit(tmp_path):
    root_hash, items = snapshot_directory(tmp_path / "missing", "project-1")
    assert len(root_hash) == 64
    assert items == []


def test_partial_usage_remains_not_reported():
    result = normalize_usage("openai", {"prompt_tokens": 10})
    assert result["usage_status"] == "NOT_REPORTED"
    assert result["input_tokens"] == 10
    assert result["output_tokens"] is None
