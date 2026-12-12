"""Synthetic provider tenants for Pool tests: Provider A/B with every role, policy, integration, reserve."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from src.st_app.crypto_primitives import (
    canonical_hash,
    canonical_json,
    generate_ed25519,
    sha256_hex,
    sign_detached,
    store_private_key,
    utcnow,
)
from src.st_app.pool import service
from src.st_app.pool.auth import (
    ProviderActor,
    active_roles,
    bootstrap_organization,
    create_user,
)
from src.st_app.pool.db import tenant_scope
from src.st_app.pool.fixtures import SYNTHETIC_RATE_CARD, eligible_payload
from src.st_app.pool.rules import default_policy_config
from src.st_app.pool.service import MANIFEST_VERSION
from tests.support import TEST_PASSWORD

# Two human roles: the people who used to hold operating roles are owners now (distinct people, same role).
OWNER = ["PROVIDER_ORG_OWNER"]
ROLE_SET = {
    "admin": OWNER, "author": OWNER, "approver": OWNER, "reviewer1": OWNER, "reviewer2": OWNER, "senior1": OWNER,
    "senior2": OWNER, "auditor": OWNER, "claimant": ["CLAIMANT"],
    "claimant2": ["CLAIMANT"], "integration": ["INTEGRATION_SERVICE"], "ledger": ["SYSTEM_LEDGER"],
}


@dataclass
class Tenant:
    org_id: str
    actors: dict[str, ProviderActor]
    issuer: str
    core_key_id: str
    integration_id: str
    client_ref: str
    project_ref: str
    reserve_id: str | None = None
    service_tokens: dict[str, str] = field(default_factory=dict)
    claim_tokens: dict[str, str] = field(default_factory=dict)

    def actor(self, name: str) -> ProviderActor:
        return self.actors[name]

    def run(self, fn, name: str, *args, **kwargs):
        with tenant_scope(self.org_id) as db:
            return fn(db, self.actor(name), *args, **kwargs)

    def export(self, payload: dict | None = None, *, claim_token: str | None = None, **manifest_overrides) -> tuple[dict, str]:
        """Build an envelope signed by this tenant's Core key. Returns (envelope, claim_token)."""
        export_id = str(uuid4())
        terminal = utcnow() - timedelta(hours=1)
        body = payload or eligible_payload(export_id=export_id, audience=self.org_id, issuer=self.issuer,
                                           terminal_at=terminal)
        body = {**body, "export_id": export_id, "nonce": f"n-{export_id}", "audience": body.get("audience", self.org_id),
                "issuer": body.get("issuer", self.issuer), "project_ref": self.project_ref,
                "task_ref": f"task-{export_id}"}
        token = claim_token or "ct_" + uuid4().hex
        manifest = {"version": MANIFEST_VERSION, "alg": "Ed25519", "key_id": self.core_key_id,
                    "issuer": body["issuer"], "audience": body["audience"], "export_id": export_id,
                    "nonce": body["nonce"], "issued_at": body["issued_at"], "expires_at": body["expires_at"],
                    "schema_version": body["schema_version"], "payload_hash": canonical_hash(body),
                    "claimant_binding_hash": sha256_hex(token)}
        manifest.update(manifest_overrides)
        signature = sign_detached(self.core_key_id, canonical_json(manifest))
        return {"manifest": manifest, "payload": body, "signature": signature}, token


def make_tenant(label: str = "A", *, monthly_limit: Decimal = Decimal(1000), funding: Decimal | None = None,
                with_policy: bool = True, with_reserve: bool = True, rate_card: dict | None = None) -> Tenant:
    suffix = uuid4().hex[:8]
    org_id, owner_id = bootstrap_organization(f"Provider {label} (synthetic)", f"owner-{suffix}@provider.test",
                                              f"Owner {label}", TEST_PASSWORD)
    actors: dict[str, ProviderActor] = {}
    with tenant_scope(org_id) as db:
        owner = ProviderActor(org_id, owner_id, "HUMAN", active_roles(db, org_id, owner_id))
    actors["owner"] = owner
    tokens: dict[str, str] = {}
    for name, roles in ROLE_SET.items():
        with tenant_scope(org_id) as db:
            created = create_user(db, owner, f"{name}-{suffix}@provider.test", f"{name} {label}", roles,
                                  password=None if roles[0] in ("INTEGRATION_SERVICE", "SYSTEM_LEDGER") else TEST_PASSWORD)
        kind = created["kind"]
        with tenant_scope(org_id) as db:  # the roles the server resolves (owners hold every pool duty)
            held = active_roles(db, org_id, created["provider_user_id"]) if kind == "HUMAN" else set(roles)
        actors[name] = ProviderActor(org_id, created["provider_user_id"], kind, held)
        if created["service_token"]:
            tokens[name] = created["service_token"]
    issuer = f"st-core-{suffix}"
    core_key_id = f"core-{suffix}"
    pem, public = generate_ed25519()
    store_private_key(core_key_id, pem)
    project_ref = f"proj-{suffix}"
    client_ref = f"client-{suffix}"
    tenant = Tenant(org_id, actors, issuer, core_key_id, "", client_ref, project_ref, service_tokens=tokens)
    registered = tenant.run(service.register_integration, "admin", core_issuer=issuer, client_ref=client_ref,
                            allowed_project_refs=[project_ref], callback_url="http://core.test/core/v1/pool-callbacks/claim-status",
                            core_key_id=core_key_id, core_public_key=public)
    tenant.integration_id = registered["integration_id"]
    tenant.run(service.confirm_integration, "integration", tenant.integration_id)
    if with_policy:
        activate_policy(tenant, rate_card or SYNTHETIC_RATE_CARD)
    if with_reserve:
        now = utcnow()
        reserve = tenant.run(service.open_reserve_cycle, "ledger", client_ref=client_ref, currency="SIMCUR",
                             monthly_limit=monthly_limit, funding=monthly_limit if funding is None else funding,
                             cycle_start=now - timedelta(days=1), cycle_end=now + timedelta(days=29))
        tenant.reserve_id = reserve["reserve_id"]
    return tenant


def activate_policy(tenant: Tenant, rate_card: dict) -> str:
    draft = tenant.run(service.create_policy_draft, "author", "Default coverage", default_policy_config(rate_card))
    vid = draft["policy_version_id"]
    submitted = tenant.run(service.submit_policy, "author", vid, draft["state_version"])
    approved = tenant.run(service.approve_policy, "approver", vid, submitted["state_version"])
    tenant.run(service.activate_policy, "admin", vid, approved["state_version"])
    return vid


def file_claim(tenant: Tenant, payload: dict | None = None, claimant: str = "claimant") -> dict:
    envelope, token = tenant.export(payload)
    tenant.run(service.verify_export, "integration", envelope)
    return tenant.run(service.submit_claim, claimant, export_id=envelope["manifest"]["export_id"], claim_token=token,
                      idempotency_key=f"claim-{uuid4().hex}")


def payload_for(tenant: Tenant, **changes) -> dict:
    from src.st_app.pool.fixtures import variant
    base = eligible_payload(audience=tenant.org_id, issuer=tenant.issuer, terminal_at=utcnow() - timedelta(hours=1))
    return variant(base, **changes) if changes else base
