"""Specialist model roster: which free (or cheap) model is best at which kind of work.

Each entry is one model on one provider, with a quality *prior* per task class taken from public leaderboards
(see docs/MODEL_SELECTION.md for sources and dates). The router uses the prior as its quality score Q until ST has
its own pass/fail record for that model (``routing.record_outcome`` blends real outcomes in; the prior counts as
``BENCHMARK_PRIOR_SAMPLES`` observations), so day one routes on public benchmarks and ST's own results take over.

Model ids on free tiers change often. ``scripts/check_providers.py`` checks every entry against the provider's live
``/models`` list. ``ST_MODEL_ROSTER`` may point to a JSON file (a list of entries in the same shape) that replaces
the built-in roster, and ``ST_ROSTER_DISABLE`` (comma-separated model ids) turns entries off without editing code.
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from .telemetry_models import TASK_CLASSES

# Task classes where the model judges someone else's work: never let a model grade its own family.
JUDGE_CLASSES = frozenset({"EVALUATE", "REVIEW"})


@dataclass(frozen=True)
class RosterEntry:
    provider: str
    model_key: str
    family: str                       # vendor/model family, for judge independence
    context_window: int
    max_output_tokens: int
    priors: dict[str, float] = field(default_factory=dict)  # task class -> 0..1 quality prior
    rpm: int | None = None            # free-tier requests per minute (None: unknown / not enforced)
    rpd: int | None = None            # free-tier requests per day
    free: bool = True
    note: str = ""

    def prior(self, task_class: str) -> float | None:
        return self.priors.get(task_class)


def _p(**scores: float) -> dict[str, float]:
    return dict(scores)


# Priors are 0..1, provisional (December 2026 leaderboards, see docs/MODEL_SELECTION.md). Only relative order
# matters to the router; ST's own outcomes replace them over time.
BUILT_IN: tuple[RosterEntry, ...] = (
    # --- Google AI Studio (free tier): strongest free option for UI, design and creative work; long context.
    RosterEntry("gemini", "gemini-flash-latest", "google", 1_000_000, 65_536,
                _p(DESIGN=0.90, SUMMARIZE=0.85, REQUIREMENT_ANALYSIS=0.82, PLAN=0.80, CODE=0.78, EXTRACT=0.85,
                   CLASSIFY=0.84, REVIEW=0.78, EVALUATE=0.78, DIAGNOSE=0.74),
                rpm=10, rpd=250, note="creative / UI first choice"),
    RosterEntry("gemini", "gemini-flash-lite-latest", "google", 1_000_000, 65_536,
                _p(CLASSIFY=0.82, EXTRACT=0.82, SUMMARIZE=0.80, DESIGN=0.75),
                rpm=15, rpd=1000, note="cheap, fast fallback"),
    # --- Groq (free tier, very fast): reasoning and agent work.
    RosterEntry("groq", "openai/gpt-oss-120b", "openai-oss", 131_072, 32_768,
                _p(PLAN=0.86, REQUIREMENT_ANALYSIS=0.86, CODE=0.80, DIAGNOSE=0.80, REVIEW=0.82, EVALUATE=0.84,
                   CLASSIFY=0.85, EXTRACT=0.84, SUMMARIZE=0.82, DESIGN=0.70),
                rpm=30, rpd=1000, note="brainstorming / planning first choice"),
    RosterEntry("groq", "moonshotai/kimi-k2-instruct", "moonshot", 131_072, 16_384,
                _p(DIAGNOSE=0.88, CODE=0.86, PLAN=0.82, REVIEW=0.80, DESIGN=0.78),
                rpm=30, rpd=1000, note="agent / tool-use first choice"),
    RosterEntry("groq", "qwen/qwen3-32b", "qwen", 131_072, 16_384,
                _p(CLASSIFY=0.84, EXTRACT=0.84, SUMMARIZE=0.80, CODE=0.74, EVALUATE=0.78),
                rpm=60, rpd=1000, note="fast extraction"),
    RosterEntry("groq", "openai/gpt-oss-20b", "openai-oss", 131_072, 32_768,
                _p(CLASSIFY=0.82, EXTRACT=0.80, SUMMARIZE=0.78),
                rpm=30, rpd=1000),
    # --- OpenRouter ':free' models (about 20 rpm; daily cap depends on account credit). Ids rotate.
    RosterEntry("openrouter", "qwen/qwen3-coder:free", "qwen", 262_144, 16_384,
                _p(CODE=0.87, DIAGNOSE=0.80, REVIEW=0.78),
                rpm=20, rpd=50, note="coding first choice"),
    RosterEntry("openrouter", "moonshotai/kimi-k2:free", "moonshot", 131_072, 16_384,
                _p(DIAGNOSE=0.86, CODE=0.85, PLAN=0.80),
                rpm=20, rpd=50),
    RosterEntry("openrouter", "deepseek/deepseek-r1:free", "deepseek", 163_840, 16_384,
                _p(PLAN=0.84, REQUIREMENT_ANALYSIS=0.84, EVALUATE=0.85, REVIEW=0.83, DIAGNOSE=0.78),
                rpm=20, rpd=50, note="impartial judge (different family from most writers)"),
    RosterEntry("openrouter", "z-ai/glm-4.5-air:free", "zhipu", 131_072, 16_384,
                _p(CODE=0.80, DIAGNOSE=0.82, DESIGN=0.76),
                rpm=20, rpd=50),
    RosterEntry("openrouter", "openrouter/free", "openrouter-auto", 200_000, 16_384,
                _p(SUMMARIZE=0.70, CLASSIFY=0.70, EXTRACT=0.70),
                rpm=20, rpd=50, note="whatever free model OpenRouter picks; last resort"),
    # --- Mistral La Plateforme: returned 402 Payment Required on 2026-12-10 for a free account, so marked paid.
    RosterEntry("mistral", "codestral-latest", "mistral", 256_000, 32_000,
                _p(CODE=0.80, REVIEW=0.74),
                rpm=60, rpd=None, free=False),
    RosterEntry("mistral", "mistral-medium-latest", "mistral", 128_000, 32_000,
                _p(SUMMARIZE=0.80, EXTRACT=0.80, CLASSIFY=0.80, EVALUATE=0.80, REVIEW=0.78, PLAN=0.76,
                   REQUIREMENT_ANALYSIS=0.78, DESIGN=0.72),
                rpm=60, rpd=None, free=False, note="neutral second judge"),
    # --- Cerebras (trial / paid in late 2026; kept so a key holder can use it).
    RosterEntry("cerebras", "gpt-oss-120b", "openai-oss", 131_072, 32_768,
                _p(PLAN=0.85, CODE=0.79, CLASSIFY=0.84, EXTRACT=0.84),
                rpm=30, rpd=None, free=False),
)


def _from_json(path: str) -> tuple[RosterEntry, ...]:
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    if not isinstance(raw, list):
        raise ValueError("ST_MODEL_ROSTER must be a JSON list of entries")
    return tuple(RosterEntry(**item) for item in raw)


def entries() -> tuple[RosterEntry, ...]:
    path = os.getenv("ST_MODEL_ROSTER")
    roster = _from_json(path) if path else BUILT_IN
    disabled = {k.strip() for k in (os.getenv("ST_ROSTER_DISABLE") or "").split(",") if k.strip()}
    for entry in roster:
        unknown = set(entry.priors) - set(TASK_CLASSES)
        if unknown:
            raise ValueError(f"roster entry {entry.model_key} has unknown task classes {sorted(unknown)}")
        if not all(0.0 <= v <= 1.0 for v in entry.priors.values()):
            raise ValueError(f"roster entry {entry.model_key} has a prior outside 0..1")
    return tuple(e for e in roster if e.model_key not in disabled)


def by_key(model_key: str) -> RosterEntry | None:
    return next((e for e in entries() if e.model_key == model_key), None)


def family_of(model_key: str) -> str | None:
    entry = by_key(model_key)
    return entry.family if entry else None


def ranked(task_class: str, *, configured: set[str], author_family: str | None = None) -> list[RosterEntry]:
    """Roster entries for this task class on configured providers, best prior first.

    For judge classes the author's family is left out, so a model never grades its own family's work.
    """
    rows = [e for e in entries() if e.provider in configured and e.prior(task_class) is not None]
    if task_class in JUDGE_CLASSES and author_family:
        rows = [e for e in rows if e.family != author_family]
    return sorted(rows, key=lambda e: (-(e.prior(task_class) or 0.0), e.model_key))


def benchmark_profile(entry: RosterEntry) -> dict:
    """The ModelRegistry.benchmark_profile seeded from the public-benchmark priors."""
    return {cls: {"mandatory_pass_rate": score, "semantic_score": score, "quality_gate_passed": True,
                  "source": "public-benchmark-prior"} for cls, score in entry.priors.items()}
