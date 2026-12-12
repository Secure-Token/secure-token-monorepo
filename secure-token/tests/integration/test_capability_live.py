"""Live capability run against a local Ollama model (`pytest -m live`). Excluded from the default suite.

Asserts the pipeline produces measured, internally consistent results with a real model. It does NOT assert the
model succeeds: a 4B local model may fail, and that outcome is reported, never hidden (docs/CAPABILITY_RESULTS.md).
"""
import json
import os
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]


def _ollama_has(model: str) -> bool:
    try:
        tags = httpx.get(os.getenv("OLLAMA_BASE_URL", "http://127.0.0.1:11434") + "/api/tags", timeout=3).json()
    except (httpx.HTTPError, ValueError):
        return False
    return any(m.get("name") == model for m in tags.get("models", []))


@pytest.mark.live
@pytest.mark.parametrize("scenario", ["debug", "build"])
def test_live_capability_run_reports_measured_outcomes(scenario, tmp_path):
    model = os.getenv("QWEN_MODEL", "qwen3:4b")
    if not _ollama_has(model):
        pytest.skip(f"Ollama with {model} is not available")
    out = tmp_path / "result.json"
    subprocess.run([sys.executable, str(ROOT / "scripts" / "capability_run.py"), "--scenario", scenario,
                    "--model", model, "--minutes", os.getenv("ST_LIVE_MINUTES", "20"), "--json", str(out)],
                   cwd=ROOT, check=True, timeout=60 * 60)
    (result,) = json.loads(out.read_text())
    assert result["tests_before"]["exit_code"] != 0 or scenario == "build"
    if result["success"]:  # success is only claimed with passing tests and every task SUCCEEDED
        assert result["tests_after"]["exit_code"] == 0
        assert all(t["state"] == "SUCCEEDED" for t in result["tasks"])
    assert sum(v["calls"] for v in result["model_calls"].values()) > 0  # a real model was actually called
