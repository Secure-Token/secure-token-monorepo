"""Deterministic synthetic fixtures for the simulated Pool (child 16 "Provider test tenant").

Everything here is synthetic and marked SIMULATED. No real provider, price or person is modelled:
the rate card uses round demo numbers, and names are fictional.
"""
from __future__ import annotations

import copy
from datetime import UTC, datetime

from .rules import SCHEMA_VERSION

SYNTHETIC_RATE_CARD = {
    "version": "demo-rate-card-2026-12",
    "currency": "SIMCUR",
    "source": "SYNTHETIC_FIXTURE",
    "rates": [
        {"provider": "central-demo", "model": "demo-large", "category": "input", "rate_per_million": "2.50",
         "billable": True, "effective_from": "2026-01-01T00:00:00Z", "effective_to": None},
        {"provider": "central-demo", "model": "demo-large", "category": "output", "rate_per_million": "10.00",
         "billable": True, "effective_from": "2026-01-01T00:00:00Z", "effective_to": None},
        {"provider": "central-demo", "model": "demo-large", "category": "cached_read",
         "rate_per_million": "0.25", "billable": False, "effective_from": "2026-01-01T00:00:00Z",
         "effective_to": None},
    ],
}


def eligible_payload(*, export_id: str = "00000000-0000-4000-8000-000000000001", audience: str = "provider-a",
                     issuer: str = "st-core-demo", terminal_at: datetime | None = None,
                     input_tokens: int = 40_000, output_tokens: int = 8_000) -> dict:
    """A complete, fully verified, covered failure: the auto-approval path."""
    terminal = (terminal_at or datetime(2026, 12, 1, 12, 0, tzinfo=UTC)).isoformat().replace("+00:00", "Z")
    return {
        "schema_version": SCHEMA_VERSION,
        "export_id": export_id,
        "issuer": issuer,
        "audience": audience,
        "project_ref": "proj-ref-synthetic",
        "task_ref": "task-ref-synthetic",
        "claimant_ref": "claimant-ref-synthetic",
        "issued_at": terminal,
        "expires_at": "2099-01-01T00:00:00Z",
        "nonce": "nonce-" + export_id,
        "simulated": True,
        "consent": {"owner_consent_hash": "a" * 64, "claimant_consent_hash": "b" * 64,
                    "purpose": "CLAIM_ADJUDICATION", "categories": ["TASK_OUTCOME", "USAGE", "AC_RESULTS"],
                    "version": "consent-v1"},
        "task": {"terminal_status": "FAILED", "reached_running": True, "terminal_at": terminal,
                 "cancelled_by_user": False, "requirement_modified_after_r2": False},
        "requirement": {"approved": True, "readiness": "R2", "requirement_hash": "c" * 64},
        "snapshots": {"pre": {"hash": "d" * 64, "valid": True, "defect_attribution": "NONE"},
                      "post": {"hash": "e" * 64, "present": True}},
        "acceptance": [
            {"criterion_ref": "AC-1", "criticality": "MANDATORY", "outcome": "FAIL", "evidence_hash": "f" * 64},
            {"criterion_ref": "AC-2", "criticality": "OPTIONAL", "outcome": "PASS", "evidence_hash": "1" * 64},
        ],
        "failure": {"category": "OUTPUT_SCHEMA_INVALID", "attribution_certainty": "CERTAIN",
                    "causal_event_refs": ["evt-schema-failure"]},
        "model_calls": [
            {"call_ref": "call-1", "execution_ref": "exec-1", "provider": "central-demo", "model": "demo-large",
             "model_version": "2026-11", "execution_class": "CENTRAL", "started_at": terminal,
             "usage_status": "VERIFIED", "usage_payload_hash": "2" * 64,
             "token_categories": {"input": input_tokens, "output": output_tokens, "cached_read": 1_000},
             "causally_linked": True, "linked_failure_event_ref": "evt-schema-failure"},
            {"call_ref": "call-local", "execution_ref": "exec-1", "provider": "ollama", "model": "qwen3:4b",
             "model_version": "local", "execution_class": "LOCAL", "started_at": terminal,
             "usage_status": "VERIFIED", "usage_payload_hash": "3" * 64,
             "token_categories": {"input": 9_999, "output": 999},
             "causally_linked": True, "linked_failure_event_ref": "evt-schema-failure"},
        ],
        "changed_files": [{"path_hash": "4" * 64, "sha256": "5" * 64}],
        "evaluation_refs": [{"ref": "eval-1", "hash": "6" * 64}],
        "flags": {"duplicate_suspected": False},
    }


def variant(payload: dict, **changes) -> dict:
    """Deep-copied payload with dotted-path overrides, e.g. variant(p, **{"failure.category": "X"})."""
    result = copy.deepcopy(payload)
    for dotted, value in changes.items():
        target = result
        parts = dotted.split(".")
        for part in parts[:-1]:
            target = target[int(part)] if part.isdigit() else target[part]
        last = parts[-1]
        if last.isdigit():
            target[int(last)] = value
        else:
            target[last] = value
    return result
