"""Child 16 end to end over HTTP: Core consent -> signed export -> provider claim -> settlement ->
signed callback -> Core status projection. Core outcomes and usage must be untouched throughout."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from src.st_app import core_pool
from src.st_app.crypto_primitives import sha256_hex, utcnow
from src.st_app.database import SessionLocal
from src.st_app.main import app
from src.st_app.models import (
    AcceptanceCriterion,
    CriterionEvaluation,
    EvaluationRun,
    FailureCause,
    FailureInvestigation,
    ModelCall,
    ProjectSnapshot,
    Requirement,
    RequirementVersion,
    Task,
    TokenUsageSnapshot,
    WorkflowExecution,
)
from src.st_app.pool import service, workers
from src.st_app.pool.routes import limiter
from tests.pool_support import make_tenant
from tests.support import TEST_PASSWORD, user_client

PROVIDER = "http://pool.test"
CORE = "http://core.test"


class InProcess:
    """HTTP transport for both directions, routed into the same ASGI app (no network in tests)."""

    def __init__(self):
        self.client = TestClient(app)
        self.calls: list[tuple[str, str]] = []

    def core_sender(self, method, url, body, headers):
        path = url.removeprefix(PROVIDER)
        self.calls.append((method, path))
        response = self.client.request(method, path, json=body, headers=headers)
        return response.status_code, response.json()

    def provider_sender(self, url, body):
        response = self.client.post(url.removeprefix(CORE), json=body)
        return response.status_code, None


def _core_task(project_id: str, user_id: str) -> dict:
    """A synthetic, fully evidenced failed task (child 16 eligible fixture, built from Core rows)."""
    now = utcnow()
    with SessionLocal() as db:
        task = Task(project_id=project_id, user_id=user_id, raw_request="synthetic request", state="COMPLETED",
                    final_outcome="FAIL")
        db.add(task)
        db.flush()
        requirement = Requirement(task_id=task.task_id, stable_identifier="REQ-1", title="Synthetic requirement")
        db.add(requirement)
        db.flush()
        version = RequirementVersion(requirement_id=requirement.requirement_id, version_no=1, readiness_state="R2",
                                     approval_state="APPROVED", description="d", requirement_hash="c" * 64,
                                     approved_at=now - timedelta(hours=3), approved_by_user_id=user_id)
        db.add(version)
        db.flush()
        criterion = AcceptanceCriterion(requirement_version_id=version.requirement_version_id, criterion_code="AC-1",
                                        description="Output matches schema", criticality="MANDATORY")
        pre = ProjectSnapshot(task_id=task.task_id, snapshot_kind="PRE", snapshot_hash="d" * 64)
        db.add_all([criterion, pre])
        db.flush()
        execution = WorkflowExecution(task_id=task.task_id, requirement_version_id=version.requirement_version_id,
                                      pre_snapshot_id=pre.project_snapshot_id, state="EVALUATED",
                                      started_at=now - timedelta(hours=2), completed_at=now - timedelta(hours=1))
        db.add(execution)
        db.flush()
        db.add(ProjectSnapshot(task_id=task.task_id, snapshot_kind="POST", snapshot_hash="e" * 64))
        run = EvaluationRun(execution_id=execution.execution_id, status="FAIL")
        db.add(run)
        db.flush()
        db.add(CriterionEvaluation(evaluation_run_id=run.evaluation_run_id, criterion_id=criterion.criterion_id,
                                   result_status="FAIL", evidence_json={"deterministic": True, "check": "schema"}))
        central = ModelCall(project_id=task.project_id, task_id=task.task_id, stage="IMPLEMENTATION",
                            status="SUCCEEDED", execution_id=execution.execution_id, provider_id="central-demo", model_id="demo-large",
                            execution_class="CENTRAL", request_hash="1" * 64, raw_usage_json={"input": 40000},
                            started_at=now - timedelta(hours=2))
        local = ModelCall(project_id=task.project_id, task_id=task.task_id, stage="IMPLEMENTATION",
                          status="SUCCEEDED", execution_id=execution.execution_id, provider_id="ollama", model_id="qwen3:4b",
                          execution_class="LOCAL", request_hash="2" * 64, started_at=now - timedelta(hours=2))
        db.add_all([central, local])
        db.flush()
        db.add_all([
            TokenUsageSnapshot(model_call_id=central.model_call_id, usage_status="REPORTED",
                               usage_provenance="PROVIDER_REPORTED", input_tokens=40_000, output_tokens=8_000,
                               total_tokens=48_000),
            TokenUsageSnapshot(model_call_id=local.model_call_id, usage_status="REPORTED",
                               usage_provenance="PROVIDER_REPORTED", input_tokens=999, output_tokens=99,
                               total_tokens=1_098),
        ])
        investigation = FailureInvestigation(execution_id=execution.execution_id, status="CLOSED", summary="schema")
        db.add(investigation)
        db.flush()
        db.add(FailureCause(investigation_id=investigation.investigation_id, attribution_status="CONFIRMED",
                            cause_category="OUTPUT_SCHEMA_INVALID", cause_role="PRIMARY", confidence=Decimal("0.95"),
                            evidence_json={"model_call_ids": [central.model_call_id]}))
        db.commit()
        return {"task_id": task.task_id, "central_call": central.model_call_id}


@pytest.fixture
def world(monkeypatch):
    transport = InProcess()
    monkeypatch.setitem(core_pool.SENDER, "send", transport.core_sender)
    limiter.reset()
    tenant = make_tenant("E2E")
    owner = user_client(app, "Core Owner", f"owner-{uuid4().hex[:8]}@core.test")
    project_id = owner.post("/api/v1/projects", json={"name": "Pool E2E", "repository_path": ""}).json()["project_id"]
    key = owner.get("/api/v1/pool/core-signing-key").json()
    registered = tenant.run(service.register_integration, "admin", core_issuer=key["issuer"],
                            client_ref=tenant.client_ref, allowed_project_refs=[project_id],
                            callback_url=f"{CORE}/core/v1/pool-callbacks/claim-status",
                            core_key_id=key["key_id"], core_public_key=key["public_key"])
    enabled = owner.post(f"/api/v1/projects/{project_id}/pool-integrations", json={
        "provider_org_id": tenant.org_id, "provider_integration_id": registered["integration_id"],
        "provider_name": "Provider E2E (synthetic)", "provider_base_url": PROVIDER, "client_ref": tenant.client_ref,
        "callback_key_id": registered["callback_key_id"], "callback_public_key": registered["callback_public_key"],
        "service_token": tenant.service_tokens["integration"], "simulation_acknowledged": True})
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["status"] == "ACTIVE"
    task = _core_task(project_id, owner.user_id)
    return {"tenant": tenant, "owner": owner, "project_id": project_id, "integration": enabled.json(),
            "transport": transport, **task}


def _provider_login(tenant, name: str) -> tuple[TestClient, str]:
    with SessionLocal():
        pass
    from src.st_app.pool.db import tenant_scope
    from src.st_app.pool.models import ProviderUser
    with tenant_scope(tenant.org_id) as db:
        email = db.get(ProviderUser, tenant.actor(name).user_id).email
    client = TestClient(app)
    response = client.post("/api/provider/v1/auth/login", json={"email": email, "password": TEST_PASSWORD})
    assert response.status_code == 200, response.text
    return client, response.json()["csrf_token"]


def _export(world) -> dict:
    owner, pid, tid = world["owner"], world["project_id"], world["task_id"]
    iid = world["integration"]["integration_id"]
    # Filing is the consent: the owner/admin confirms the shown payload when filing.
    response = owner.post(f"/api/v1/projects/{pid}/tasks/{tid}/pool-exports",
                          json={"integration_id": iid, "reason": "The agent run failed verification"})
    assert response.status_code == 200, response.text
    return response.json()


def test_full_round_trip_never_changes_core_outcomes(world):
    tenant, owner, pid = world["tenant"], world["owner"], world["project_id"]
    with SessionLocal() as db:
        before = (db.get(Task, world["task_id"]).final_outcome, db.get(Task, world["task_id"]).state,
                  db.scalar(select(TokenUsageSnapshot.input_tokens).where(
                      TokenUsageSnapshot.model_call_id == world["central_call"])))
    exported = _export(world)
    assert exported["status"] == "DELIVERED" and exported["claim_token"].startswith("ct_")
    claimant, csrf = _provider_login(tenant, "claimant")
    claim = claimant.post("/api/provider/v1/claims", json={"export_id": exported["export_id"],
                                                          "claim_token": exported["claim_token"]},
                          headers={"X-CSRF-Token": csrf, "Idempotency-Key": "e2e-claim-1"})
    assert claim.status_code == 200, claim.text
    assert claim.json()["status"] == "SETTLEMENT_PENDING", claim.json()
    ledger = TestClient(app)
    settled = ledger.post(f"/api/provider/v1/claims/{claim.json()['claim_id']}/settle",
                          headers={"Authorization": f"Bearer {tenant.service_tokens['ledger']}",
                                   "Idempotency-Key": "settle-1"})
    assert settled.status_code == 200 and settled.json()["status"] == "SETTLED"
    assert settled.json()["credit_quantity"] == 48_000  # local tokens excluded
    stats = workers.deliver_outbox(world["transport"].provider_sender, org_ids=[tenant.org_id])
    assert stats["failed"] == 0 and stats["delivered"] >= 1
    projected = owner.get(f"/api/v1/projects/{pid}/pool-claims").json()
    assert [(p["claim_ref"], p["status"]) for p in projected] == [(claim.json()["claim_id"], "SETTLED")]
    with SessionLocal() as db:
        after = (db.get(Task, world["task_id"]).final_outcome, db.get(Task, world["task_id"]).state,
                 db.scalar(select(TokenUsageSnapshot.input_tokens).where(
                     TokenUsageSnapshot.model_call_id == world["central_call"])))
    assert after == before  # Pool decisions never alter Core outcomes, state or usage


def test_export_requires_both_consents_and_withdrawal_revokes(world):
    owner, pid, tid = world["owner"], world["project_id"], world["task_id"]
    iid = world["integration"]["integration_id"]
    missing = owner.post(f"/api/v1/projects/{pid}/tasks/{tid}/pool-exports", json={"integration_id": iid})
    assert missing.status_code == 422 and missing.json()["code"] == "REASON_REQUIRED"
    exported = _export(world)
    with SessionLocal() as db:
        from src.st_app.core_pool_models import ExportConsent
        given = db.scalars(select(ExportConsent).where(ExportConsent.task_id == tid,
                                                       ExportConsent.consenter_capacity == "CLAIMANT")).all()
    assert len(given) == 1  # filing recorded the consent
    result = owner.post(f"/api/v1/projects/{pid}/pool-consents/{given[0].consent_id}/withdraw").json()
    assert exported["export_id"] in result["revoked_exports"]
    claimant, csrf = _provider_login(world["tenant"], "claimant")
    response = claimant.post("/api/provider/v1/claims", json={"export_id": exported["export_id"],
                                                             "claim_token": exported["claim_token"]},
                             headers={"X-CSRF-Token": csrf, "Idempotency-Key": "revoked-claim"})
    assert response.status_code == 409 and response.json()["code"] == "CONSENT_REVOKED"


def test_callback_signature_and_dedupe(world):
    exported = _export(world)
    tenant = world["tenant"]
    claimant, csrf = _provider_login(tenant, "claimant")
    claimant.post("/api/provider/v1/claims", json={"export_id": exported["export_id"],
                                                   "claim_token": exported["claim_token"]},
                  headers={"X-CSRF-Token": csrf, "Idempotency-Key": "cb-claim"})
    captured = []
    workers.deliver_outbox(lambda url, body: (captured.append(body), (200, None))[1])
    assert captured
    client = TestClient(app)
    tampered = {**captured[-1], "payload": {**captured[-1]["payload"], "status": "SETTLED"}}
    assert client.post("/core/v1/pool-callbacks/claim-status", json=tampered).status_code == 401
    first = client.post("/core/v1/pool-callbacks/claim-status", json=captured[-1]).json()
    again = client.post("/core/v1/pool-callbacks/claim-status", json=captured[-1]).json()
    assert first["result"] == "APPLIED" and again["result"] == "DUPLICATE"
    assert len(captured) >= 2  # AUTO_APPROVED then SETTLEMENT_PENDING
    stale = client.post("/core/v1/pool-callbacks/claim-status", json=captured[0]).json()
    assert stale["result"] == "STALE_IGNORED"  # older state_version arriving late never regresses status
    projected = world["owner"].get(f"/api/v1/projects/{world['project_id']}/pool-claims").json()
    assert projected[0]["state_version"] == captured[-1]["payload"]["state_version"]


def test_provider_api_audience_csrf_idempotency_and_rate_limits(world):
    owner = world["owner"]
    assert owner.get("/api/provider/v1/me").status_code == 401  # a Core session is not a provider session
    claimant, csrf = _provider_login(world["tenant"], "claimant")
    no_csrf = claimant.post("/api/provider/v1/claims", json={"export_id": "x", "claim_token": "y"},
                            headers={"Idempotency-Key": "k"})
    assert no_csrf.status_code == 403 and no_csrf.json()["code"] == "CSRF_INVALID"
    no_key = claimant.post("/api/provider/v1/claims", json={"export_id": "x", "claim_token": "y"},
                           headers={"X-CSRF-Token": csrf})
    assert no_key.status_code == 400 and no_key.json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    limiter.reset()
    codes = [claimant.post("/api/provider/v1/claims", json={"export_id": str(uuid4()), "claim_token": "ct_x"},
                           headers={"X-CSRF-Token": csrf, "Idempotency-Key": f"rl-{i}"}) for i in range(11)]
    assert [r.status_code for r in codes[:10]] == [404] * 10
    assert codes[10].status_code == 429 and int(codes[10].headers["retry-after"]) >= 1
    admin, admin_csrf = _provider_login(world["tenant"], "admin")
    ledger_write = admin.post("/api/provider/v1/claims/whatever/settle",
                              headers={"X-CSRF-Token": admin_csrf, "Idempotency-Key": "s"})
    assert ledger_write.status_code == 403  # no human role may write the ledger


def test_callback_outbox_retries_transient_and_stops_on_client_error(world):
    exported = _export(world)
    claimant, csrf = _provider_login(world["tenant"], "claimant")
    claimant.post("/api/provider/v1/claims", json={"export_id": exported["export_id"],
                                                   "claim_token": exported["claim_token"]},
                  headers={"X-CSRF-Token": csrf, "Idempotency-Key": "retry-claim"})
    now = utcnow()
    first = workers.deliver_outbox(lambda url, body: (503, None), now=now, jitter=lambda: 0.5)
    assert first["retry"] >= 1 and first["delivered"] == 0
    honoured = workers.deliver_outbox(lambda url, body: (429, 30.0), now=now + timedelta(minutes=10))
    assert honoured["retry"] >= 1
    final = workers.deliver_outbox(lambda url, body: (400, None), now=now + timedelta(minutes=20))
    assert final["failed"] >= 1
    assert workers.deliver_outbox(lambda url, body: (200, None), now=now + timedelta(hours=2))["delivered"] == 0


def test_claim_token_binding_is_hashed_never_stored_raw(world):
    exported = _export(world)
    with SessionLocal() as db:
        from src.st_app.core_pool_models import CoreEvidenceExport
        row = db.get(CoreEvidenceExport, exported["export_id"])
        assert row.claimant_binding_hash == sha256_hex(exported["claim_token"])
        assert exported["claim_token"] not in str(row.payload_json)
        assert "raw_request" not in str(row.payload_json) and "synthetic request" not in str(row.payload_json)


def _member(world, role: str):
    from tests.integration.test_identity_rbac import enroll_totp_and_reauth
    owner, pid = world["owner"], world["project_id"]
    enroll_totp_and_reauth(owner)
    person = user_client(app, f"Core {role.title()}", f"{role.lower()}-{uuid4().hex[:8]}@core.test")
    email = person.get("/api/v1/me").json()["account"]["email"]
    added = owner.post(f"/api/v1/projects/{pid}/members", json={"email": email, "role": role})
    assert added.status_code == 201, added.text
    return person


def test_only_owner_and_admin_file_claims(world):
    pid, tid, iid = world["project_id"], world["task_id"], world["integration"]["integration_id"]
    body = {"integration_id": iid, "reason": "Verification failed"}
    member = _member(world, "MEMBER")
    denied = member.post(f"/api/v1/projects/{pid}/tasks/{tid}/pool-exports", json=body)
    assert denied.status_code == 403
    preview = member.get(f"/api/v1/projects/{pid}/tasks/{tid}/pool-claim-preview").json()
    assert preview["eligible"] is False and any("owners and admins" in p for p in preview["problems"])
    admin = _member(world, "ADMIN")
    filed = admin.post(f"/api/v1/projects/{pid}/tasks/{tid}/pool-exports", json=body)
    assert filed.status_code == 200, filed.text


def test_draft_is_exactly_what_gets_signed_and_honours_options(world):
    owner, pid, tid = world["owner"], world["project_id"], world["task_id"]
    iid = world["integration"]["integration_id"]
    options = {"integration_id": iid, "reason": "Tests failed after the change", "claim_type": "TOOL_FAILURE",
               "categories": ["AC_RESULTS", "USAGE"], "model_calls": "LINKED", "note": "See AC-02"}
    draft = owner.post(f"/api/v1/projects/{pid}/tasks/{tid}/pool-claim-draft", json=options)
    assert draft.status_code == 200, draft.text
    sent = draft.json()
    assert sent["claim_context"]["claim_type"] == "TOOL_FAILURE" and sent["claim_context"]["reason"].startswith("Tests")
    assert sent["claim_context"]["note_to_reviewer"] == "See AC-02"
    assert sent["failure"]["category"] is None  # FAILURE_ATTRIBUTION not chosen
    assert all(call["causally_linked"] for call in sent["model_calls"])
    assert sent["consent"]["categories"] == ["TASK_OUTCOME", "REQUIREMENT_HASH", "SNAPSHOT_HASHES", "AC_RESULTS",
                                             "USAGE"]
    exported = owner.post(f"/api/v1/projects/{pid}/tasks/{tid}/pool-exports", json=options).json()
    with SessionLocal() as db:
        from src.st_app.core_pool_models import CoreEvidenceExport
        signed = db.get(CoreEvidenceExport, exported["export_id"]).payload_json["payload"]
    volatile = ("export_id", "nonce", "issued_at", "expires_at", "consent")
    assert {k: v for k, v in signed.items() if k not in volatile} == \
        {k: v for k, v in sent.items() if k not in volatile}


def test_callback_carries_amounts_and_core_shows_claim_detail(world):
    tenant, owner, pid = world["tenant"], world["owner"], world["project_id"]
    exported = _export(world)
    claimant, csrf = _provider_login(tenant, "claimant")
    claim = claimant.post("/api/provider/v1/claims", json={"export_id": exported["export_id"],
                                                          "claim_token": exported["claim_token"]},
                          headers={"X-CSRF-Token": csrf, "Idempotency-Key": "amount-claim"}).json()
    TestClient(app).post(f"/api/provider/v1/claims/{claim['claim_id']}/settle",
                         headers={"Authorization": f"Bearer {tenant.service_tokens['ledger']}",
                                  "Idempotency-Key": "amount-settle"})
    workers.deliver_outbox(world["transport"].provider_sender, org_ids=[tenant.org_id])
    rows = owner.get(f"/api/v1/projects/{pid}/pool-claims").json()
    assert rows[0]["settled_credits"] == "48000" and rows[0]["reason"] == "The agent run failed verification"
    detail = owner.get(f"/api/v1/projects/{pid}/pool-claims/{claim['claim_id']}")
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["status"] == "SETTLED" and body["sent_payload"]["task_ref"] == world["task_id"]
    assert [h["status"] for h in body["history"]][-1] == "SETTLED"
