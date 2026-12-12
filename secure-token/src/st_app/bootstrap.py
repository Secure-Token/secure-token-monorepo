"""Operator bootstrap CLI. Registration is invite-only, so the first account is created here.

    python -m src.st_app.bootstrap create-user --email owner@example.test --name "Owner"
    python -m src.st_app.bootstrap seed-pool-demo

Passwords come from a prompt or ST_BOOTSTRAP_PASSWORD and are never logged. The Pool demo seeds
two fully synthetic provider tenants (Provider A and Provider B) with every role, an active policy
(author != approver), an integration-service identity and a funded simulated reserve. Generated
credentials are printed once to the operator's terminal and stored only as hashes.
"""
from __future__ import annotations

import argparse
import getpass
import os
import sys
from datetime import timedelta
from decimal import Decimal

from .crypto_primitives import new_token, password_policy_violation, utcnow
from .database import SessionLocal

# Two human roles: a second owner ("admin") and two claimants, plus the two service identities.
DEMO_ROLES = {
    "admin": ["PROVIDER_ORG_OWNER"], "claimant": ["CLAIMANT"], "claimant2": ["CLAIMANT"],
    "integration": ["INTEGRATION_SERVICE"], "ledger": ["SYSTEM_LEDGER"],
}


def _password(prompt: str) -> str:
    password = os.getenv("ST_BOOTSTRAP_PASSWORD") or getpass.getpass(prompt)
    violation = password_policy_violation(password)
    if violation:
        sys.exit(f"Password rejected: {violation}")
    return password


def create_user(email: str, name: str) -> None:
    from .identity import create_account
    with SessionLocal() as db:
        user = create_account(db, email, name, _password("Password: "))
        db.commit()
        print(f"Created Core account {user.email} ({user.user_id}). Sign in, then create a project.")


def seed_pool_demo(domain: str = "provider.example.test") -> dict:
    from .pool import service
    from .pool.auth import ProviderActor, active_roles, bootstrap_organization
    from .pool.auth import create_user as create_provider_user
    from .pool.db import tenant_scope
    from .pool.fixtures import SYNTHETIC_RATE_CARD
    from .pool.rules import default_policy_config

    password = os.getenv("ST_BOOTSTRAP_PASSWORD") or ("Sim-" + new_token(12))
    if password_policy_violation(password):
        sys.exit("ST_BOOTSTRAP_PASSWORD does not satisfy the password policy")
    summary: dict = {"password": password, "providers": {}}
    for label in ("a", "b"):
        suffix = new_token(4).lower().replace("-", "x").replace("_", "y")
        org_id, owner_id = bootstrap_organization(f"Provider {label.upper()} (synthetic)",
                                                  f"owner.{label}.{suffix}@{domain}",
                                                  f"Provider {label.upper()} Owner", password)
        with tenant_scope(org_id) as db:
            owner = ProviderActor(org_id, owner_id, "HUMAN", active_roles(db, org_id, owner_id))
        accounts = {"owner": f"owner.{label}.{suffix}@{domain}"}
        actors = {"owner": owner}
        tokens = {}
        for name, roles in DEMO_ROLES.items():
            email = f"{name}.{label}.{suffix}@{domain}"
            service_role = roles[0] in ("INTEGRATION_SERVICE", "SYSTEM_LEDGER")
            with tenant_scope(org_id) as db:
                created = create_provider_user(db, owner, email, f"{name.title()} {label.upper()}", roles,
                                               password=None if service_role else password)
            with tenant_scope(org_id) as db:
                held = set(roles) if service_role else active_roles(db, org_id, created["provider_user_id"])
            actors[name] = ProviderActor(org_id, created["provider_user_id"], created["kind"], held)
            if service_role:
                tokens[name] = created["service_token"]
            else:
                accounts[name] = email

        def run(fn, who, *args, _org=org_id, _actors=actors, **kwargs):
            with tenant_scope(_org) as db:
                return fn(db, _actors[who], *args, **kwargs)

        draft = run(service.create_policy_draft, "admin", "Default simulated coverage",
                    default_policy_config(SYNTHETIC_RATE_CARD))
        vid = draft["policy_version_id"]
        submitted = run(service.submit_policy, "admin", vid, draft["state_version"])
        approved = run(service.approve_policy, "owner", vid, submitted["state_version"])
        run(service.activate_policy, "admin", vid, approved["state_version"])
        client_ref = f"client-{label}-{suffix}"
        now = utcnow()
        run(service.open_reserve_cycle, "ledger", client_ref=client_ref, currency=SYNTHETIC_RATE_CARD["currency"],
            monthly_limit=Decimal(1000), funding=Decimal(1000), cycle_start=now - timedelta(days=1),
            cycle_end=now + timedelta(days=30))
        summary["providers"][label.upper()] = {"provider_org_id": org_id, "client_ref": client_ref,
                                               "accounts": accounts, "service_tokens": tokens}
    return summary


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Secure Token operator bootstrap")
    sub = parser.add_subparsers(dest="command", required=True)
    user = sub.add_parser("create-user")
    user.add_argument("--email", required=True)
    user.add_argument("--name", required=True)
    sub.add_parser("seed-pool-demo")
    args = parser.parse_args(argv)
    if args.command == "create-user":
        create_user(args.email, args.name)
        return
    summary = seed_pool_demo()
    print("SIMULATION ONLY - synthetic provider tenants; no real money, insurance or personal data.")
    print(f"Shared demo password (shown once): {summary['password']}")
    for label, provider in summary["providers"].items():
        print(f"\nProvider {label}: org={provider['provider_org_id']} client_ref={provider['client_ref']}")
        for role, email in provider["accounts"].items():
            print(f"  {role:<10} {email}")
        for role, token in provider["service_tokens"].items():
            print(f"  {role:<10} service token (shown once): {token}")


if __name__ == "__main__":
    main()
