"""Check every model provider key in .env, and which task classes have a working free specialist.

    python scripts/check_providers.py            # list each provider's live model ids, compare with the roster
    python scripts/check_providers.py --ping     # also send one tiny prompt to each roster model (uses quota)

Never prints a key. Exit code 0 when every task class has at least one reachable model, 1 otherwise.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.st_app import dotenv, model_roster
from src.st_app.provider_catalog import CENTRAL_PROVIDERS
from src.st_app.providers import ADAPTERS
from src.st_app.telemetry_models import TASK_CLASSES
from src.st_app.usage import response_text

SIGNUP = {
    "gemini": "https://aistudio.google.com/apikey",
    "groq": "https://console.groq.com/keys",
    "openrouter": "https://openrouter.ai/settings/keys",
    "mistral": "https://console.mistral.ai/api-keys",
    "cerebras": "https://cloud.cerebras.ai",
    "github": "https://github.com/settings/tokens (fine-grained, 'Models: read')",
    "huggingface": "https://huggingface.co/settings/tokens",
    "deepseek": "https://platform.deepseek.com/api_keys (paid)",
}
MODEL_LISTS = {
    "groq": ("https://api.groq.com/openai/v1/models", "GROQ_BASE_URL"),
    "cerebras": ("https://api.cerebras.ai/v1/models", "CEREBRAS_BASE_URL"),
    "openrouter": ("https://openrouter.ai/api/v1/models", "OPENROUTER_BASE_URL"),
    "mistral": ("https://api.mistral.ai/v1/models", "MISTRAL_AI_BASE_URL"),
    "deepseek": ("https://api.deepseek.com/v1/models", "DEEPSEEK_BASE_URL"),
    "huggingface": ("https://router.huggingface.co/v1/models", "HF_BASE_URL"),
}


def _key(provider: str) -> str | None:
    return next((os.getenv(env) for env in CENTRAL_PROVIDERS[provider].key_envs if os.getenv(env)), None)


def live_models(provider: str) -> tuple[set[str] | None, str]:
    """The provider's model ids, or (None, reason)."""
    key = _key(provider)
    try:
        if provider == "gemini":
            resp = httpx.get("https://generativelanguage.googleapis.com/v1beta/models",
                             headers={"x-goog-api-key": key or ""}, params={"pageSize": 1000}, timeout=20)
            resp.raise_for_status()
            return {m["name"].removeprefix("models/") for m in resp.json().get("models", [])}, "ok"
        if provider not in MODEL_LISTS:
            return None, "no model list endpoint (use --ping)"
        default, base_env = MODEL_LISTS[provider]
        url = (os.getenv(base_env).rstrip("/") + "/models") if os.getenv(base_env) else default
        resp = httpx.get(url, headers={"Authorization": f"Bearer {key}"}, timeout=20)
        resp.raise_for_status()
        return {m["id"] for m in resp.json().get("data", [])}, "ok"
    except httpx.HTTPStatusError as exc:
        return None, f"HTTP {exc.response.status_code}"
    except httpx.HTTPError as exc:
        return None, exc.__class__.__name__


def ping(provider: str, model: str) -> str:
    try:
        payload = ADAPTERS[provider]().infer(prompt="Reply with the single word: ok", model=model,
                                              timeout_seconds=30.0, max_output_tokens=16)
        return "ok" if response_text(provider, payload).strip() else "empty reply"
    except httpx.HTTPStatusError as exc:
        return f"HTTP {exc.response.status_code}"
    except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:  # report, never crash the check
        return exc.__class__.__name__


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--ping", action="store_true", help="send one tiny prompt to each roster model")
    args = parser.parse_args()
    dotenv.load()

    working: dict[str, list[str]] = {cls: [] for cls in TASK_CLASSES}
    print("Provider keys")
    for name in sorted({e.provider for e in model_roster.entries()} | set(SIGNUP)):
        if name not in CENTRAL_PROVIDERS:
            continue
        if not _key(name):
            print(f"  {name:<12} no key      get one: {SIGNUP.get(name, '-')}")
            continue
        ids, reason = live_models(name)
        print(f"  {name:<12} key set     model list: {reason}" + (f" ({len(ids)} models)" if ids else ""))
        for entry in (e for e in model_roster.entries() if e.provider == name):
            listed = None if ids is None else entry.model_key in ids
            state = "listed" if listed else ("NOT LISTED" if listed is False else "unknown")
            if args.ping:
                state += f", ping {ping(name, entry.model_key)}"
            ok = (listed is not False) and (not args.ping or state.endswith("ping ok"))
            print(f"      {'+' if ok else '-'} {entry.model_key:<34} {state}")
            if ok:
                for cls in entry.priors:
                    working[cls].append(entry.model_key)

    print("\nBest available model per task class")
    missing = []
    for cls in TASK_CLASSES:
        ranked = sorted(working[cls], key=lambda k: -(model_roster.by_key(k).prior(cls) or 0))  # type: ignore[union-attr]
        print(f"  {cls:<22} {', '.join(ranked[:3]) if ranked else 'NONE (local model only)'}")
        if not ranked:
            missing.append(cls)
    if missing:
        print(f"\n{len(missing)} task class(es) fall back to the local model. Add a key above to cover them.")
    return 1 if missing else 0


if __name__ == "__main__":
    raise SystemExit(main())
