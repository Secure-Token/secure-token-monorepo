"""User validation: emails, usernames and password strength."""
from __future__ import annotations

import re

EMAIL = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$")
USERNAME = re.compile(r"^[a-z][a-z0-9_]{2,19}$")
COMMON_PASSWORDS = {"password", "123456", "qwerty", "letmein", "admin", "welcome"}


def normalize_email(email: str) -> str:
    """Trim and lowercase the domain; the local part keeps its case."""
    local, _, domain = email.strip().partition("@")
    return f"{local}@{domain.lower()}"


def is_valid_email(email: str) -> bool:
    return bool(EMAIL.match(email.strip()))


def is_valid_username(name: str) -> bool:
    return bool(USERNAME.match(name))


def password_problems(password: str) -> list[str]:
    """Empty list means acceptable. At least 12 chars, mixed case, a digit, not a common password."""
    problems = []
    if len(password) < 12:
        problems.append("too short")
    if password.lower() in COMMON_PASSWORDS:
        problems.append("too common")
    if not re.search(r"[a-z]", password) or not re.search(r"[A-Z]", password):
        problems.append("needs mixed case")
    if not re.search(r"\d", password):
        problems.append("needs a digit")
    return problems
