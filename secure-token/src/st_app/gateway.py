"""ProviderGateway: the only route from Core to a central or local model (child 14 §14.1/§14.3).

Per attempt, in order:
  1. preflight checks (grant/cancellation/stale baseline) and budget reservation -> refuse before any call;
  2. INSERT model_call (IN_PROGRESS) and COMMIT in its own transaction, *before* the network call;
  3. call the adapter; 4. finalize the row once (status, hashes, latency) and insert its usage row;
  5. settle the budget with actual usage (unknown usage keeps the full reservation; never zero).
Retries (child 10 'Retry v1'): transient provider errors at most 2 retries after the first attempt,
backoff 1s then 4s with ±20% jitter, honouring Retry-After; invalid structured output gets exactly one
repair attempt; then one fallback route per stage on timeout/provider error. Every retry or fallback
is a new model_call row linked to its parent. Prompts are hashed, never stored or logged.
"""
from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import partial
from typing import Any, Protocol

import httpx
from sqlalchemy.orm import Session

from . import model_quota
from .cancellation import RunCancelled, current_check
from .database import SessionLocal
from .models import ModelCall, TokenUsageSnapshot, utcnow
from .providers import ADAPTERS, ProviderAdapter
from .routing import RouteRequest, RoutingError, route
from .telemetry_models import ModelRegistry, RouteDecision
from .usage import estimate_tokens, normalize, response_text

MAX_TRANSIENT_RETRIES = 2
BACKOFF_SECONDS = (1.0, 4.0)
JITTER = 0.20
MAX_SCHEMA_REPAIRS = 1
REPAIR_SUFFIX = ("\n\nYour previous answer did not match the required output schema. "
                 "Return only output that satisfies the schema.")


class GatewayError(RuntimeError):
    """A model stage stopped. ``error_class`` uses the child 10 failure taxonomy."""

    def __init__(self, error_class: str, message: str, *, model_call_id: str | None = None,
                 route_decision_id: str | None = None):
        super().__init__(f"{error_class}: {message}")
        self.error_class = error_class
        self.model_call_id = model_call_id
        self.route_decision_id = route_decision_id


class BudgetExceeded(GatewayError):
    def __init__(self, message: str):
        super().__init__("BUDGET_EXCEEDED", message)


class Budget(Protocol):
    """Reserve before a call, settle after it (child 08 'Budget allocation')."""

    def reserve(self, locality: str, tokens: int) -> Any: ...
    def settle(self, reservation: Any, actual_tokens: int | None) -> None: ...


@dataclass
class CallRequest:
    project_id: str
    stage: str
    task_class: str
    prompt: str
    task_id: str | None = None
    execution_id: str | None = None
    agent_run_id: str | None = None
    call_role: str | None = None
    risk_class: str = "STANDARD"
    data_class: str = "PROJECT_SHARED"
    capabilities: list[str] = field(default_factory=list)
    max_output_tokens: int = 1024
    timeout_seconds: float = 120.0
    context_packet_id: str | None = None
    prompt_template_version: str | None = None
    idempotency_key: str | None = None
    pinned_model_key: str | None = None
    preferred_model_keys: list[str] = field(default_factory=list)
    # Retry policy: models that already failed this step's evaluation; routing picks the next best other model.
    excluded_model_keys: list[str] = field(default_factory=list)
    response_schema: dict | None = None
    temperature: float | None = None
    validator: Callable[[str], bool] | None = None
    # each hook receives the routed locality (CENTRAL/LOCAL) so grants can enforce allowed model classes
    preflight: list[Callable[[str], None]] = field(default_factory=list)
    budget: Budget | None = None
    # Stop button: polled while the provider call is in flight; None means the current API run's check, if any.
    cancel_check: Callable[[], bool] | None = None


@dataclass
class CallResult:
    text: str
    payload: dict
    model_call_id: str
    route_decision_id: str
    model_key: str
    locality: str
    usage: dict
    attempts: list[str]


def _sha(value: str | bytes) -> str:
    return hashlib.sha256(value if isinstance(value, bytes) else value.encode("utf-8")).hexdigest()


def classify_exception(exc: Exception) -> tuple[str, str, bool, float | None]:
    """Return (call status, error_class, transient?, retry_after_seconds)."""
    if isinstance(exc, httpx.TimeoutException):
        return "TIMEOUT", "MODEL_TIMEOUT", True, None
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        retry_after = None
        header = exc.response.headers.get("retry-after")
        if header:
            try:
                retry_after = max(0.0, float(header))
            except ValueError:
                retry_after = None
        if code == 429:
            return "FAILED", "MODEL_RATE_LIMIT", True, retry_after
        if code == 408 or code >= 500:
            return "FAILED", "MODEL_UNAVAILABLE", True, retry_after
        return "FAILED", "PROVIDER_FAILURE", False, None
    if isinstance(exc, httpx.TransportError):
        return "FAILED", "MODEL_UNAVAILABLE", True, None
    if isinstance(exc, RuntimeError) and "not configured" in str(exc):
        return "FAILED", "MODEL_UNAVAILABLE", False, None  # missing credentials are not transient
    return "FAILED", "INTERNAL_ERROR", False, None


class ProviderGateway:
    def __init__(self, *, session_factory: Callable[[], Session] = SessionLocal,
                 adapters: dict[str, ProviderAdapter] | None = None,
                 sleep: Callable[[float], None] = time.sleep, jitter: Callable[[], float] = random.random):
        self._session_factory = session_factory
        self._adapters = adapters
        self._sleep = sleep
        self._jitter = jitter

    def _check_project_budget(self, project_id: str) -> None:
        """Monthly central-token cap set by the project OWNER/ADMIN: alert at the threshold, refuse at 100%."""
        from .role_ops import RoleOpsError, check_budget
        with self._session_factory() as db:
            try:
                check_budget(db, project_id)
                db.commit()
            except RoleOpsError as exc:
                db.commit()
                raise BudgetExceeded(exc.message) from exc

    def _adapter(self, provider: str) -> ProviderAdapter:
        if self._adapters is not None and provider in self._adapters:
            return self._adapters[provider]
        if provider not in ADAPTERS:
            raise GatewayError("MODEL_UNAVAILABLE", f"no adapter for provider {provider}")
        return ADAPTERS[provider]()

    def _delay(self, retry_index: int, retry_after: float | None) -> float:
        base = BACKOFF_SECONDS[min(retry_index, len(BACKOFF_SECONDS) - 1)]
        delay = base * (1 - JITTER + 2 * JITTER * self._jitter())
        return max(delay, retry_after) if retry_after is not None else delay

    def _note_quota(self, model: ModelRegistry, exc: Exception, retry_after: float | None,
                    req: CallRequest) -> bool:
        """Record a 429 (cool the model down) or 402 (provider out of credit). True: hand over without waiting."""
        if not isinstance(exc, httpx.HTTPStatusError):
            return False
        code = exc.response.status_code
        if code == 402:
            with self._session_factory() as db:
                model_quota.out_of_credit(db, model.provider)
                db.commit()
            return False
        if code == 429:
            model_quota.cool_down(model.model_key, retry_after)
            others = [k for k in req.preferred_model_keys if k != model.model_key]
            return bool(others) and any(model_quota.available(k) for k in others)
        return False

    # ------------------------------------------------------------------ persistence
    def _route(self, req: CallRequest, est_in: int, fallback_from: RouteDecision | None = None,
               fallback_reason: str | None = None) -> tuple[RouteDecision, ModelRegistry]:
        with self._session_factory() as db:
            try:
                decision = route(db, RouteRequest(
                    project_id=req.project_id, stage=req.stage, task_class=req.task_class,
                    risk_class=req.risk_class, data_class=req.data_class, capabilities=req.capabilities,
                    required_context_tokens=est_in, max_output_tokens=req.max_output_tokens,
                    task_id=req.task_id, execution_id=req.execution_id, pinned_model_key=req.pinned_model_key,
                    preferred_model_keys=list(req.preferred_model_keys),
                    excluded_model_keys=list(req.excluded_model_keys)),
                    fallback_from=db.get(RouteDecision, fallback_from.route_decision_id) if fallback_from else None,
                    fallback_reason=fallback_reason)
            except RoutingError as exc:
                db.commit()  # refusals are recorded too
                raise GatewayError(exc.decision.decision_status, exc.decision.rationale,
                                   route_decision_id=exc.decision.route_decision_id) from None
            db.commit()
            model = db.get_one(ModelRegistry, decision.selected_model_registry_id)
            db.expunge(decision)
            db.expunge(model)
            return decision, model

    def _start(self, req: CallRequest, decision: RouteDecision, model: ModelRegistry, prompt: str,
               attempt_no: int, parent_call_id: str | None, idempotency_key: str | None) -> str:
        prompt_hash = _sha(prompt)
        request_hash = _sha(json.dumps({"provider": model.provider, "model": model.model_key,
                                        "version": model.immutable_model_version, "prompt_sha256": prompt_hash,
                                        "max_output_tokens": req.max_output_tokens}, sort_keys=True))
        with self._session_factory() as db:
            call = ModelCall(project_id=req.project_id, task_id=req.task_id, execution_id=req.execution_id,
                             agent_run_id=req.agent_run_id, stage=req.stage, call_role=req.call_role,
                             route_decision_id=decision.route_decision_id, provider_id=model.provider,
                             model_id=model.model_key, model_version=model.immutable_model_version,
                             execution_class=model.locality, prompt_hash=prompt_hash,
                             prompt_template_version=req.prompt_template_version,
                             context_packet_id=req.context_packet_id, attempt_no=attempt_no,
                             parent_call_id=parent_call_id, idempotency_key=idempotency_key,
                             request_hash=request_hash, status="IN_PROGRESS")
            db.add(call)
            db.commit()
            return call.model_call_id

    def _finish(self, call_id: str, *, status: str, error_class: str | None, payload: dict | None,
                provider: str, est_in: int, max_out: int, started: float) -> dict:
        usage = normalize(provider, payload, estimated_input=est_in, estimated_output=max_out)
        with self._session_factory() as db:
            call = db.get_one(ModelCall, call_id)
            call.status = status
            call.error_class = error_class
            call.completed_at = utcnow()
            call.latency_ms = int((time.monotonic() - started) * 1000)
            call.raw_usage_json = usage["breakdown_json"] or None
            call.provider_request_id = usage.pop("provider_request_id")
            if payload is not None:
                call.response_hash = _sha(json.dumps(payload, sort_keys=True, default=str))
            db.add(TokenUsageSnapshot(model_call_id=call_id, **usage))
            db.commit()
        return usage

    # ------------------------------------------------------------------ public API
    @staticmethod
    def _infer_stoppable(infer: Callable[[], dict], cancel_check: Callable[[], bool] | None) -> dict:
        """Run the provider call; if the user stops the run, stop waiting at once and abandon the call."""
        if cancel_check is None:
            return infer()
        box: dict = {}

        def run() -> None:
            try:
                box["value"] = infer()
            except BaseException as exc:  # noqa: BLE001 - re-raised in the caller's thread below
                box["error"] = exc

        worker = threading.Thread(target=run, name="st-model-call", daemon=True)
        worker.start()
        while worker.is_alive():
            worker.join(0.25)
            if worker.is_alive() and cancel_check():
                raise RunCancelled("stopped by the user")
        if "error" in box:
            raise box["error"]
        return box["value"]

    def call(self, req: CallRequest) -> CallResult:
        cancel_check = req.cancel_check or current_check()
        if cancel_check is not None and cancel_check():
            raise GatewayError("CANCELLED", "stopped by the user")
        est_in = estimate_tokens(req.prompt)
        decision, model = self._route(req, est_in)
        prompt = req.prompt
        attempts: list[str] = []
        attempt_no, transient_retries, repairs, parent = 0, 0, 0, None
        while True:
            for check in req.preflight:  # grant revocation, cancellation, stale baseline: before EVERY call
                check(model.locality)
            if model.locality == "CENTRAL":
                self._check_project_budget(req.project_id)
            reservation = None
            if req.budget is not None:
                reservation = req.budget.reserve(model.locality, est_in + req.max_output_tokens)
            attempt_no += 1
            key = f"{req.idempotency_key}:a{attempt_no}" if req.idempotency_key else None
            call_id = self._start(req, decision, model, prompt, attempt_no, parent, key)
            attempts.append(call_id)
            started = time.monotonic()
            model_quota.admit(model.model_key)  # counts against the free-tier RPM/RPD window
            try:
                payload = self._infer_stoppable(
                    partial(self._adapter(model.provider).infer, prompt=prompt, model=model.model_key,
                            timeout_seconds=req.timeout_seconds, max_output_tokens=req.max_output_tokens,
                            response_schema=req.response_schema, temperature=req.temperature),
                    cancel_check)
            except RunCancelled as stopped:
                usage = self._finish(call_id, status="CANCELLED", error_class="CANCELLED", payload=None,
                                     provider=model.provider, est_in=est_in, max_out=req.max_output_tokens,
                                     started=started)
                if req.budget is not None:
                    req.budget.settle(reservation, usage["total_tokens"])
                raise GatewayError("CANCELLED", "stopped by the user", model_call_id=call_id,
                                   route_decision_id=decision.route_decision_id) from stopped
            except Exception as exc:
                status, error_class, transient, retry_after = classify_exception(exc)
                skip_wait = self._note_quota(model, exc, retry_after, req)
                if skip_wait:
                    transient = False  # another model can take this task class now: do not sleep on this one
                usage = self._finish(call_id, status=status, error_class=error_class, payload=None,
                                     provider=model.provider, est_in=est_in, max_out=req.max_output_tokens,
                                     started=started)
                if req.budget is not None:
                    req.budget.settle(reservation, usage["total_tokens"])
                parent = call_id
                if transient and transient_retries < MAX_TRANSIENT_RETRIES:
                    self._sleep(self._delay(transient_retries, retry_after))
                    transient_retries += 1
                    continue
                if (transient or error_class == "MODEL_UNAVAILABLE") and not req.pinned_model_key:
                    # A pinned call is one model on purpose: its caller moves to the next model itself, so a
                    # gateway fallback here would only fail with "already attempted" and muddy the error.
                    reason = "TIMEOUT" if status == "TIMEOUT" else "PROVIDER_ERROR"
                    try:
                        decision, model = self._route(req, est_in, fallback_from=decision, fallback_reason=reason)
                    except GatewayError as refused:
                        raise GatewayError(error_class, f"{exc.__class__.__name__}; fallback refused: {refused}",
                                           model_call_id=call_id, route_decision_id=decision.route_decision_id) from exc
                    transient_retries = 0
                    continue
                raise GatewayError(error_class, exc.__class__.__name__, model_call_id=call_id,
                                   route_decision_id=decision.route_decision_id) from exc
            text = response_text(model.provider, payload)
            valid = bool(text.strip()) and (req.validator is None or req.validator(text))
            usage = self._finish(call_id, status="SUCCEEDED" if valid else "INVALID_RESPONSE",
                                 error_class=None if valid else "OUTPUT_SCHEMA_INVALID", payload=payload,
                                 provider=model.provider, est_in=est_in, max_out=req.max_output_tokens, started=started)
            if req.budget is not None:
                req.budget.settle(reservation, usage["total_tokens"])
            if valid:
                return CallResult(text=text, payload=payload, model_call_id=call_id,
                                  route_decision_id=decision.route_decision_id, model_key=model.model_key,
                                  locality=model.locality, usage=usage, attempts=attempts)
            parent = call_id
            if repairs < MAX_SCHEMA_REPAIRS:
                repairs += 1
                prompt = req.prompt + REPAIR_SUFFIX
                continue
            raise GatewayError("OUTPUT_SCHEMA_INVALID", "model output failed validation after one repair attempt",
                               model_call_id=call_id, route_decision_id=decision.route_decision_id)


def register_model(db: Session, *, provider: str, model_key: str, version: str, locality: str, context_window: int,
                   max_output_tokens: int, data_classes: list[str], capabilities: list[str] | None = None,
                   structured_output: bool = False, tool_call_support: bool = False,
                   benchmark_profile: dict | None = None, tokenizer_id: str | None = None) -> ModelRegistry:
    """Idempotent registration of one immutable model version."""
    from sqlalchemy import select
    row = db.scalar(select(ModelRegistry).where(ModelRegistry.provider == provider, ModelRegistry.model_key == model_key,
                                                ModelRegistry.immutable_model_version == version))
    if row is None:
        row = ModelRegistry(provider=provider, model_key=model_key, immutable_model_version=version,
                            locality=locality, context_window=context_window, max_output_tokens=max_output_tokens,
                            data_class_allowlist=data_classes, capabilities=capabilities or [],
                            structured_output=structured_output, tool_call_support=tool_call_support,
                            benchmark_profile=benchmark_profile or {}, tokenizer_id=tokenizer_id)
        db.add(row)
        db.flush()
    elif benchmark_profile and not row.benchmark_profile:
        row.benchmark_profile = benchmark_profile  # seed priors once; a learned profile is never overwritten
        db.flush()
    return row
