"""Test helpers for authenticated API calls.

ActorClient keeps legacy workflow tests meaningful under real authentication: every user a test
creates is provisioned through the identity service and logged in through /api/v1/auth/login.
Each request then carries the session + CSRF token of the user named by the request's actor
field (user_id, actor_user_id, ...), or of the most recently created user. Production code has
no bypass; this only decides which real session a test request uses.
"""
from __future__ import annotations

import json as jsonlib
from uuid import uuid4

import httpx
from fastapi.testclient import TestClient

from src.st_app.authz import ACTOR_KEYS
from src.st_app.database import SessionLocal
from src.st_app.identity import create_account

TEST_PASSWORD = "correct horse battery staple"


def provision_user(display_name: str, email: str | None = None, password: str = TEST_PASSWORD,
                   session_factory=None) -> tuple[str, str]:
    email = email or f"{uuid4().hex[:12]}@example.test"
    with (session_factory or SessionLocal)() as db:
        user = create_account(db, email, display_name, password)
        db.commit()
        return user.user_id, email


def login(app, email: str, password: str = TEST_PASSWORD, totp: str | None = None) -> tuple[str, str]:
    with TestClient(app) as raw:
        response = raw.post("/api/v1/auth/login", json={"email": email, "password": password, "totp": totp})
        assert response.status_code == 200, response.text
        return response.cookies["st_session"], response.json()["csrf_token"]


class SessionClient(TestClient):
    """A TestClient bound to one logged-in user's session."""

    def __init__(self, app, session_token: str, csrf_token: str, user_id: str | None = None):
        super().__init__(app)
        self.session_token = session_token
        self.csrf_token = csrf_token
        self.user_id = user_id

    def request(self, method, url, **kwargs):  # type: ignore[override]
        headers = dict(kwargs.pop("headers", None) or {})
        headers.setdefault("cookie", f"st_session={self.session_token}")
        headers.setdefault("x-csrf-token", self.csrf_token)
        return super().request(method, url, headers=headers, **kwargs)


def user_client(app, display_name: str = "Test User", email: str | None = None) -> SessionClient:
    user_id, email = provision_user(display_name, email)
    token, csrf = login(app, email)
    return SessionClient(app, token, csrf, user_id)


class ActorClient(TestClient):
    def __init__(self, app, session_factory=None):
        super().__init__(app)
        self._app = app
        self._session_factory = session_factory
        self.sessions: dict[str, tuple[str, str]] = {}
        self.default_user: str | None = None
        self.resource_owner: dict[str, str] = {}  # resource id -> user who created/used it

    def create_user(self, display_name: str) -> str:
        user_id, email = provision_user(display_name, session_factory=self._session_factory)
        self.sessions[user_id] = login(self._app, email)
        self.default_user = user_id
        return user_id

    def _actor(self, url, kwargs) -> str | None:
        sources = [kwargs.get("params") or {}, kwargs.get("json") or {}]
        for source in sources:
            if isinstance(source, dict):
                for key in ACTOR_KEYS:
                    value = source.get(key)
                    if isinstance(value, str) and value in self.sessions:
                        return value
        candidates = [segment for segment in httpx.URL(str(url)).path.split("/") if segment]
        body = kwargs.get("json")
        if isinstance(body, dict):
            candidates += [value for value in body.values() if isinstance(value, str)]
        for candidate in reversed(candidates):
            if candidate in self.resource_owner:
                return self.resource_owner[candidate]
        return self.default_user

    def _remember(self, actor: str | None, response) -> None:
        if not actor:
            return
        try:
            payload = response.json()
        except ValueError:
            return
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if isinstance(item, dict):
                for key, value in item.items():
                    if key.endswith("_id") and key not in ACTOR_KEYS and isinstance(value, str):
                        self.resource_owner.setdefault(value, actor)

    def request(self, method, url, **kwargs):  # type: ignore[override]
        path = httpx.URL(str(url)).path
        if method.upper() == "POST" and path == "/api/users":
            display_name = (kwargs.get("params") or {}).get("display_name") or "Test User"
            user_id = self.create_user(display_name)
            body = {"user_id": user_id, "display_name": display_name, "role": "USER"}
            return httpx.Response(201, content=jsonlib.dumps(body).encode(),
                                  headers={"content-type": "application/json"},
                                  request=httpx.Request(method, str(url)))
        actor = self._actor(url, kwargs)
        headers = dict(kwargs.pop("headers", None) or {})
        if actor and actor in self.sessions and "cookie" not in {k.lower() for k in headers}:
            token, csrf = self.sessions[actor]
            headers["cookie"] = f"st_session={token}"
            headers["x-csrf-token"] = csrf
        response = super().request(method, url, headers=headers, **kwargs)
        if response.status_code < 400:
            self._remember(actor, response)
        return response


def fake_spec_reply(prompt: str) -> str:
    """A model stand-in for intake: answers the intent classifier, and writes every section the spec prompt
    asks for ("- ## Name" lines), so tests exercise the real spec_service pipeline without a model."""
    import re as _re

    if "Reply with the word only" in prompt:
        return "BUILD"
    sections = _re.findall(r"^- ## (.+)$", prompt, _re.MULTILINE)
    return "\n\n".join(f"## {name}\n- Stub content for {name.lower()}." for name in sections) or "## Review\n- ok"


def fake_infer(self, prompt: str, model: str, timeout_seconds: float = 30.0, **_kwargs) -> dict:
    return {"response": fake_spec_reply(prompt)}
