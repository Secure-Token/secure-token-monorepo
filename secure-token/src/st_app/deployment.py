"""Deployment guard: refuse to start a production instance with development-only settings.

``ST_ENV`` is ``development`` unless set. With ``ST_ENV=production`` the API refuses to start when:
- commands may run without a sandbox (``ST_ALLOW_UNSANDBOXED=true``);
- at-rest secrets would use a generated local key file (``ST_DATA_ENCRYPTION_KEY`` unset);
- session cookies would be sent over plain HTTP (``ST_COOKIE_SECURE`` not ``true``);
- a seeded demo account (published password) is still active;
- project services may run as plain host processes (``ST_ALLOW_LOCAL_SERVICES=true``).
"""
from __future__ import annotations

import os

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .sandbox import UNSANDBOXED_OPT_IN

DEMO_EMAIL_DOMAINS = ("demo.securetoken.local", "provider.example.test")


class DeploymentError(RuntimeError):
    pass


def environment() -> str:
    return (os.getenv("ST_ENV") or "development").strip().lower()


def is_production() -> bool:
    return environment() == "production"


def configuration_problems() -> list[str]:
    """Settings that are unsafe in production (empty outside production)."""
    if not is_production():
        return []
    problems = []
    if os.getenv(UNSANDBOXED_OPT_IN, "").strip().lower() == "true":
        problems.append(f"{UNSANDBOXED_OPT_IN}=true lets agent commands run with the server's file access")
    if not (os.getenv("ST_DATA_ENCRYPTION_KEY") or "").strip():
        problems.append("ST_DATA_ENCRYPTION_KEY is not set")
    if os.getenv("ST_ALLOW_LOCAL_SERVICES", "").strip().lower() == "true":
        problems.append("ST_ALLOW_LOCAL_SERVICES=true runs project services on the host without isolation")
    if os.getenv("ST_COOKIE_SECURE", "").strip().lower() != "true":
        problems.append("ST_COOKIE_SECURE must be true (HTTPS only)")
    return problems


def demo_account_problems(db: Session) -> list[str]:
    if not is_production():
        return []
    from .models import UserAccount

    problems = []
    for domain in DEMO_EMAIL_DOMAINS:
        count = db.scalar(select(func.count()).select_from(UserAccount)
                          .where(UserAccount.email.ilike(f"%@{domain}"))) or 0
        if count:
            problems.append(f"{count} demo account(s) @{domain} exist; their passwords are public")
    return problems


def verify_deployment(db: Session | None = None) -> None:
    problems = configuration_problems()
    if db is not None:
        problems += demo_account_problems(db)
    if problems:
        raise DeploymentError("Refusing to start in production: " + "; ".join(problems))
