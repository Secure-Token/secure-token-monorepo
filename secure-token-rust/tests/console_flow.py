"""Console administration, access rules and accounting. Uses disposable services only.

Set ST_TEST_DATABASE_URL, ST_TEST_REDIS_URL and ST_TEST_QDRANT_URL to an empty test stack.
"""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import threading
import time
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from uuid import uuid4

from e2e import Model, free_port, ready

COMMIT = "a" * 40


class Upstream(Model):
    """The e2e model fixture plus the read-only metadata an Ollama host reports."""
    broken_embeddings = False
    gate = None

    def do_GET(self):
        body = {"/v1/models": {"data": [{"id": "fixture"}]},
                "/api/ps": {"models": [{"model": "fixture", "context_length": 4096}]}}.get(self.path)
        self.reply(200 if body else 404, body or {})

    def do_POST(self):
        if self.path == "/api/show":
            self.rfile.read(int(self.headers["Content-Length"]))
            return self.reply(200, {"model_info": {"qwen2.context_length": 32768}, "parameters": "num_ctx 4096"})
        if self.path == "/api/embed" and Upstream.broken_embeddings:
            self.rfile.read(int(self.headers["Content-Length"]))
            return self.reply(500, {})
        if Upstream.gate and self.path.endswith("/chat/completions"):
            Upstream.gate.wait(20)
        return super().do_POST()

    def reply(self, status, body):
        raw = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


class Client:
    """A caller with a bearer key, or with a signed-in browser session."""

    def __init__(self, base, key=None):
        self.base, self.key, self.cookie, self.csrf = base, key, None, None

    def send(self, method, path, body=None, headers=None):
        headers = {"Content-Type": "application/json", **(headers or {})}
        if self.cookie:
            headers.setdefault("Cookie", self.cookie)
            headers.setdefault("X-CSRF-Token", self.csrf)
        elif self.key:
            headers.setdefault("Authorization", "Bearer " + self.key)
        data = None if body is None else json.dumps(body).encode()
        try:
            with urlopen(Request(self.base + path, data, headers, method=method), timeout=30) as reply:
                raw, status, sent = reply.read(), reply.status, reply.headers
        except HTTPError as error:
            raw, status, sent = error.read(), error.code, error.headers
        try:
            return status, json.loads(raw) if raw else None, sent
        except ValueError:
            return status, raw.decode(), sent

    def ok(self, method, path, body=None, headers=None):
        status, value, _ = self.send(method, path, body, headers)
        assert status < 300, (method, path, status, value)
        return value

    def refused(self, expected, method, path, body=None, headers=None):
        status, value, _ = self.send(method, path, body, headers)
        assert status == expected, (method, path, "expected", expected, "got", status, value)
        return value

    def sign_in(self):
        status, value, headers = Client(self.base).send("POST", "/api/session", {"key": self.key})
        assert status == 200, (status, value, dict(headers))
        browser = Client(self.base, self.key)
        browser.cookie, browser.csrf = headers["Set-Cookie"].split(";")[0], value["csrf"]
        browser.attributes = headers["Set-Cookie"]
        return browser


def sessions(base, owner_key):
    client = Client(base, owner_key)
    owner = client.sign_in()
    assert "HttpOnly" in owner.attributes and "SameSite=Strict" in owner.attributes
    assert "Secure" not in owner.attributes
    _, _, headers = Client(base).send("POST", "/api/session", {"key": owner_key}, {"X-Forwarded-Proto": "https"})
    assert "; Secure" in headers["Set-Cookie"]
    Client(base).refused(401, "POST", "/api/session", {"key": "sk-st-" + "0" * 64})
    Client(base).refused(401, "GET", "/api/session")
    owner.refused(409, "POST", "/api/teams", {"name": "No token"}, {"X-CSRF-Token": "wrong"})
    owner.refused(401, "POST", "/v1/chat/completions", {"model": "fixture", "messages": []})
    owner.refused(401, "GET", "/v1/models")
    other = client.sign_in()
    other.ok("DELETE", "/api/session")
    other.refused(401, "GET", "/api/session")
    status, page, headers = Client(base).send("GET", "/")
    assert status == 200 and "script-src 'self'" in headers["Content-Security-Policy"] and "sk-st-" not in page
    assert Client(base).send("GET", "/assets/main.js")[0] == 200
    assert Client(base).send("GET", "/assets/../Cargo.toml")[0] == 404
    assert 'id="runAgent"' in Client(base).send("GET", "/classic")[1]
    print("PASS browser session, cookie policy, CSRF, sign-out and key-only model routes")
    return owner


def invite(owner, name, role, team, project, wallet):
    return owner.ok("POST", "/api/admin/invitations", {"display_name": name, "role": role, "team_id": team,
                                                      "project_id": project, "initial_wallet": wallet})


def join(base, invitation, name=None):
    public = Client(base)
    seen = public.ok("POST", "/api/invitations/preview", {"token": invitation["token"]})
    joined = public.ok("POST", "/api/invitations/accept", {"token": invitation["token"], "display_name": name})
    client = Client(base, joined["key"])
    client.id = joined["user_id"]
    client.seen = seen
    return client


def exercise(base, owner_key, stranger_key, upstream, sql):
    owner = sessions(base, owner_key)
    public = Client(base)
    me = owner.ok("GET", "/api/session")
    owner_id = me["user"]["id"]
    owner.ok("PUT", f"/api/members/{owner_id}", {"display_name": "Test owner"})
    owner.ok("PUT", "/api/admin/policy", {"rpm": 5000, "reason": "Test run"})

    team = owner.ok("POST", "/api/teams", {"name": "Payments"})["id"]
    project = owner.ok("POST", "/api/projects", {"team_id": team, "name": "Checkout", "commit": COMMIT})["id"]
    second = owner.ok("POST", "/api/projects", {"team_id": team, "name": "Refunds", "commit": COMMIT})["id"]
    owner.ok("PUT", f"/api/projects/{project}", {"repository_url": "https://github.com/acme/checkout", "default_branch": "main"})
    owner.refused(400, "PUT", f"/api/projects/{project}", {"repository_url": "https://a:b@github.com/acme"})
    server = owner.ok("POST", "/api/admin/models", {"alias": "coder", "name": "Fixture host", "upstream_model": "fixture",
                      "base_url": upstream + "/v1", "quality": 0.9, "priority": 1, "cost_per_million": 5})["id"]

    # Invitations
    owner.refused(400, "POST", "/api/admin/invitations", {"display_name": "Root", "role": "org_admin", "team_id": team})
    other_team = owner.ok("POST", "/api/teams", {"name": "Other"})["id"]
    owner.refused(400, "POST", "/api/admin/invitations",
                  {"display_name": "Mismatch", "role": "developer", "team_id": other_team, "project_id": project})
    first = invite(owner, "Asha", "developer", team, project, 60_000)
    assert first["email_sent"] is False
    asha = join(base, first, "Asha R")
    assert asha.seen["project"] == "Checkout" and asha.seen["role"] == "developer"
    public.refused(404, "POST", "/api/invitations/accept", {"token": first["token"]})
    reviewer = join(base, invite(owner, "Ravi", "reviewer", team, project, 0))
    ben = join(base, invite(owner, "Ben", "developer", team, project, 50_000))
    outsider = join(base, invite(owner, "Omar", "developer", other_team, None, 1_000))
    expired = invite(owner, "Late", "developer", team, project, 0)
    sql(f"UPDATE invitations SET expires_at=now() WHERE id='{expired['id']}'")
    public.refused(404, "POST", "/api/invitations/accept", {"token": expired["token"]})
    replaced = owner.ok("POST", f"/api/admin/invitations/{expired['id']}/reissue")
    public.refused(404, "POST", "/api/invitations/preview", {"token": expired["token"]})
    public.ok("POST", "/api/invitations/preview", {"token": replaced["token"]})
    owner.ok("DELETE", f"/api/admin/invitations/{expired['id']}")
    public.refused(404, "POST", "/api/invitations/accept", {"token": replaced["token"]})
    race = invite(owner, "Race", "developer", team, project, 0)
    with ThreadPoolExecutor(6) as pool:
        codes = list(pool.map(lambda _: public.send("POST", "/api/invitations/accept", {"token": race["token"]})[0], range(6)))
    assert sorted(codes) == [200] + [404] * 5, codes
    states = {row["display_name"]: row["state"] for row in owner.ok("GET", "/api/admin/invitations")}
    assert states["Asha"] == "accepted" and states["Late"] == "cancelled"
    assert "token" not in json.dumps(owner.ok("GET", "/api/admin/invitations"))
    assert sql(f"SELECT count(*) FROM invitations WHERE token_hash='{first['token']}'") == "0"
    print("PASS invitation expiry, single use, replacement, cancellation, race and role limits")

    # An inviter who loses the administrator role takes unaccepted invitations with them.
    deputy = join(base, invite(owner, "Dee", "developer", team, project, 0))
    owner.ok("PUT", f"/api/members/{deputy.id}", {"role": "org_admin"})
    orphan = invite(deputy, "Orphan", "developer", team, project, 0)
    owner.ok("PUT", f"/api/members/{deputy.id}", {"role": "developer"})
    public.refused(404, "POST", "/api/invitations/accept", {"token": orphan["token"]})

    # Only administrators administer.
    asha_web, ben_web, omar_web, ravi_web = (c.sign_in() for c in (asha, ben, outsider, reviewer))
    for method, path, body in [
        ("POST", "/api/teams", {"name": "X"}), ("PUT", f"/api/teams/{team}", {"name": "X"}),
        ("PUT", f"/api/teams/{team}/members/{asha.id}", {"role": "lead"}),
        ("DELETE", f"/api/teams/{team}/members/{ben.id}", None),
        ("PUT", f"/api/members/{asha.id}", {"role": "org_admin"}), ("PUT", f"/api/members/{ben.id}", {"display_name": "X"}),
        ("PUT", f"/api/projects/{project}", {"name": "X"}), ("DELETE", f"/api/projects/{project}/members/{ben.id}", None),
        ("POST", f"/api/projects/{project}/groups", {"name": "X"}), ("GET", "/api/admin/invitations", None),
        ("POST", "/api/admin/invitations", {"display_name": "X", "role": "developer", "team_id": team}),
        ("PUT", "/api/admin/policy", {"rpm": 1, "reason": "x"}), ("GET", "/api/admin/treasury", None),
        ("GET", "/api/admin/audit", None), ("GET", "/api/keys?all=true", None), ("GET", "/api/ledger?all=true", None),
        ("POST", "/api/admin/funding", {"target": "wallet", "user_id": asha.id, "amount": 5, "reason": "x", "idempotency_key": str(uuid4())}),
        ("PUT", f"/api/admin/models/{server}/coder", {"enabled": False}),
    ]:
        for person in (asha_web, ravi_web):
            person.refused(403, method, path, body)
    owner.refused(409, "PUT", f"/api/members/{owner_id}", {"role": "developer"})
    owner.refused(409, "PUT", f"/api/members/{owner_id}", {"active": False})
    owner.refused(409, "DELETE", f"/api/projects/{project}/members/{owner_id}")
    assert "contact" not in json.dumps([m for m in asha_web.ok("GET", "/api/members") if m["contact"]])
    assert {m["name"] for m in omar_web.ok("GET", "/api/members")} == {"Omar"}
    print("PASS role matrix, last-administrator protection and directory visibility")

    # Cross-project, cross-team and cross-organization access
    stranger = Client(base, stranger_key).sign_in()
    for path in (f"/api/projects/{project}", f"/api/projects/{project}/memory", f"/api/projects/{project}/contracts",
                 f"/api/limits?project={project}", f"/api/projects/{project}/decision-notes"):
        omar_web.refused(404, "GET", path)
        stranger.refused(404, "GET", path)
    stranger.refused(404, "PUT", f"/api/members/{asha.id}", {"display_name": "X"})
    stranger.refused(404, "PUT", f"/api/teams/{team}", {"name": "X"})
    stranger.refused(404, "POST", "/api/admin/funding", {"target": "wallet", "user_id": asha.id, "amount": 5,
                                                         "reason": "x", "idempotency_key": str(uuid4())})
    assert not stranger.ok("GET", "/api/projects") and not omar_web.ok("GET", "/api/projects")
    asha_web.refused(404, "GET", f"/api/projects/{second}")

    # Keys
    issued = asha_web.ok("POST", "/api/keys", {"label": "Laptop"})
    extra = asha_web.ok("POST", "/api/keys", {"label": "Throwaway"})
    listing = json.dumps(asha_web.ok("GET", "/api/keys"))
    assert "Laptop" in listing and issued["key"] not in listing and "hash" not in listing
    assert issued["key"] not in sql("SELECT string_agg(key_hash,',') FROM api_keys")
    throwaway = Client(base, extra["key"])
    tab = throwaway.sign_in()
    asha_web.ok("DELETE", f"/api/keys/{extra['id']}")
    throwaway.refused(401, "GET", "/v1/models")
    tab.refused(401, "GET", "/api/session")
    asha_web.refused(403, "PUT", f"/api/keys/{issued['id']}", {"rpm": 9999})
    ben_web.refused(404, "DELETE", f"/api/keys/{issued['id']}")
    owner.ok("PUT", f"/api/keys/{issued['id']}", {"rpm": 1000})
    print("PASS key listing without secrets, immediate revocation of the key and its browser sessions")

    # IDE scope checks and model metadata
    ide = Client(base, issued["key"])
    scope = {"x-team-id": team, "x-project-id": project}
    assert ide.ok("GET", "/api/scope", headers=scope)["project_id"] == project
    swapped = ide.refused(400, "GET", "/api/scope", headers={"x-team-id": project, "x-project-id": team})
    assert "swapped" in swapped["error"]["message"]
    ide.refused(403, "GET", "/api/scope", headers={"x-team-id": other_team, "x-project-id": project})
    ide.refused(404, "GET", "/api/scope", headers={"x-team-id": team, "x-project-id": second})
    ide.refused(400, "GET", "/api/scope", headers={"x-team-id": team})
    probe = asha_web.ok("POST", f"/api/models/{server}/coder/probe")
    assert probe["reachable"] and probe["context"] == {"loaded": 4096, "configured": 4096, "trained_maximum": 32768}
    assert [m["base_url"] for m in asha_web.ok("GET", "/api/models")] == [None]

    # Usage reconciles across views
    chat = {"model": "coder", "max_tokens": 64, "messages": [{"role": "user", "content": "hello"}]}
    for _ in range(3):
        ide.ok("POST", "/v1/chat/completions", chat, scope)
    ide.ok("POST", "/v1/chat/completions", chat)
    ide.ok("POST", "/v1/chat/completions", {**chat, "stream": True}, scope)
    ben.ok("POST", "/v1/chat/completions", chat, scope)
    mine = asha_web.ok("GET", "/api/reports/usage?group_by=project")
    assert mine["total"]["requests"] == 5 and mine["total"]["reported_tokens"] == 50 and mine["access"] == "own"
    assert {row["label"]: row["requests"] for row in mine["rows"]} == {"Checkout": 4, None: 1}
    assert asha_web.ok("GET", f"/api/reports/usage?scope=permitted&member={ben.id}")["total"]["requests"] == 0
    everyone = owner.ok("GET", "/api/reports/usage?scope=permitted&group_by=member")
    assert {r["label"]: r["input_tokens"] + r["output_tokens"] for r in everyone["rows"]} == {"Asha R": 50, "Ben": 10}
    for dimension in ("day", "team", "project", "member", "key", "model", "task", "contract"):
        report = owner.ok("GET", f"/api/reports/usage?scope=permitted&group_by={dimension}")
        for field in ("requests", "attempts", "input_tokens", "output_tokens", "debited"):
            assert sum(row[field] for row in report["rows"]) == report["total"][field] == everyone["total"][field], dimension
    assert everyone["total"]["debited"] == 60
    owner.ok("PUT", f"/api/teams/{team}/members/{ben.id}", {"role": "lead"})
    lead = ben_web.ok("GET", "/api/reports/usage?scope=permitted&group_by=member")
    assert lead["access"] == "led_teams" and lead["total"]["requests"] == 5  # the unscoped request stays private
    assert owner.ok("GET", "/api/reports/usage?group_by=member")["total"]["requests"] == 0
    assert stranger.ok("GET", "/api/reports/usage?scope=permitted")["total"]["requests"] == 0
    page = owner.ok("GET", "/api/requests?scope=permitted&limit=4")
    rest = owner.ok("GET", f"/api/requests?scope=permitted&limit=4&before={page['next']}")
    assert len({r["id"] for r in page["rows"] + rest["rows"]}) == 6 and rest["next"] is None
    asha_request = next(r["id"] for r in page["rows"] + rest["rows"] if r["user_id"] == asha.id and r["project_id"] is None)
    ben_web.refused(404, "GET", f"/api/requests/{asha_request}")
    stranger.refused(404, "GET", f"/api/requests/{asha_request}")
    detail = asha_web.ok("GET", f"/api/requests/{asha_request}")
    assert [c["ok"] for c in detail["eligibility"]] == [True, False, True, True, True, True]
    print("PASS usage totals reconcile in eight groupings without leaking or double counting")

    # Limits, reservations and funding
    fund = {"target": "wallet", "user_id": asha.id, "amount": 500, "reason": "Top up", "idempotency_key": str(uuid4())}
    before = asha_web.ok("GET", "/api/limits")["wallet"]
    with ThreadPoolExecutor(5) as pool:
        replies = list(pool.map(lambda _: owner.ok("POST", "/api/admin/funding", fund), range(5)))
    assert sum(not r["replayed"] for r in replies) == 1 and asha_web.ok("GET", "/api/limits")["wallet"] == before + 500
    # What one of the requests below will reserve: twice its input, prepared context included, plus its output limit.
    scoped = next(r for r in asha_web.ok("GET", "/api/requests")["rows"] if r["project_id"])
    each = scoped["reserved"] - 64 + 200
    owner.refused(409, "POST", "/api/admin/funding", {**fund, "amount": 900})
    owner.refused(409, "POST", "/api/admin/funding", {**fund, "amount": -10**9, "idempotency_key": str(uuid4())})
    owner.ok("POST", "/api/admin/funding", {**fund, "amount": 2 * each + 50 - before - 500, "idempotency_key": str(uuid4())})
    small = asha_web.ok("GET", f"/api/limits?amount={each}")
    assert small["available"] == 2 * each + 50 and small["checks"][0]["fits"]
    Upstream.gate = threading.Event()
    with ThreadPoolExecutor(8) as pool:
        jobs = [pool.submit(ide.send, "POST", "/v1/chat/completions", {**chat, "max_tokens": 200}, scope) for _ in range(8)]
        for _ in range(100):
            if sum(job.done() for job in jobs) >= 6:
                break
            time.sleep(0.1)
        held = asha_web.ok("GET", f"/api/limits?amount={each}")
        assert held["pending"] > 0 and held["available"] == held["wallet"] - held["pending"]
        assert not held["checks"][0]["fits"] and held["checks"][0]["status"] == 402
        Upstream.gate.set()
        codes = [job.result()[0] for job in jobs]
    Upstream.gate = None
    assert codes.count(200) == 2 and codes.count(402) == 6, codes
    owner.ok("POST", "/api/admin/funding", {**fund, "amount": 50_000, "idempotency_key": str(uuid4())})
    owner.ok("PUT", f"/api/projects/{project}", {"daily_budget": 100})
    ide.refused(429, "POST", "/v1/chat/completions", chat, scope)
    blocked = {c["id"]: c["fits"] for c in asha_web.ok("GET", f"/api/limits?amount=100&project={project}")["checks"]}
    assert blocked == {"wallet": True, "user_daily": True, "organization_daily": True, "project_daily": False}
    ide.ok("POST", "/v1/chat/completions", chat)
    owner.ok("PUT", f"/api/projects/{project}", {"clear_daily_budget": True})
    ide.ok("POST", "/v1/chat/completions", chat, scope)
    organization = next(c for c in asha_web.ok("GET", "/api/limits")["checks"] if c["id"] == "organization_daily")
    assert organization["used"] is None and organization["limit"] is None
    print("PASS idempotent funding, pending reservations, eight concurrent requests and project budget")

    # Memory: provenance, health, retirement and an embedding outage
    path = f"/api/projects/{project}/memory"
    added = asha_web.ok("POST", path, {"collection": "context", "path": "docs/tax.md", "text": "regional_tax_rule applies first"})["ids"][0]
    seen = ben_web.ok("GET", f"{path}/{added}")
    assert seen["author"] == "Asha R" and seen["embedding_model"] == "fixture" and all(c["ok"] for c in seen["retrieval"])
    find = {"collection": "context", "query": "regional_tax_rule"}
    assert ben_web.ok("POST", path + "/search", find)["matches"][0]["id"] == added
    Upstream.broken_embeddings = True
    assert owner.ok("GET", "/api/services")["memory"]["embedding"]["reachable"] is False
    public.ok("GET", "/health/ready")
    ben_web.refused(502, "POST", path, {"collection": "context", "text": "orphan_projection_note"})
    Upstream.broken_embeddings = False
    pending = next(r for r in ben_web.ok("GET", path)["rows"] if "orphan" in r["excerpt"])
    assert pending["embedded_at"] is None
    assert [c["ok"] for c in ben_web.ok("GET", f"{path}/{pending['id']}")["retrieval"]] == [True, True, True, False]
    ben_web.refused(403, "DELETE", f"{path}/{added}")
    assert owner.ok("DELETE", f"{path}/{added}") == {"retired": True, "vector_removed": True}
    assert not ben_web.ok("POST", path + "/search", find)["matches"]
    ravi_web.ok("GET", path)
    owner.ok("DELETE", f"/api/projects/{project}/members/{reviewer.id}")
    for method, target, body in (("GET", path, None), ("GET", f"{path}/{pending['id']}", None), ("POST", path + "/search", find)):
        ravi_web.refused(404, method, target, body)
    owner.ok("PUT", f"/api/projects/{project}/members/{reviewer.id}", {})
    print("PASS memory provenance, retirement, revoked reader and honest embedding outage")

    # Notes stay inside their audience, including from administrators
    draft = asha_web.ok("POST", "/api/contracts", {"project_id": project, "requirements": "Round totals", "criteria": ["Totals round once"]})
    assert not [c for c in ben_web.ok("GET", f"/api/projects/{project}/contracts") if c["id"] == draft["id"]]
    asha_web.ok("POST", f"/api/contracts/{draft['id']}/1/approve", {"hash": draft["body_hash"]})
    task = asha_web.ok("POST", "/api/tasks", {"project_id": project, "contract_id": draft["id"], "contract_version": 1,
                                              "token_limit": 9000, "max_attempts": 3})
    run = asha_web.ok("POST", f"/api/tasks/{task['id']}/run", {"version": 0, "model": "coder", "agent": "engineer", "max_tokens": 64, "memory_bytes": 1024})
    assert run["state"] == "verify"
    assert [t["id"] for t in ravi_web.ok("GET", "/api/tasks")] == [task["id"]]
    assert not owner.ok("GET", "/api/tasks") and not ben_web.ok("GET", "/api/tasks")
    owner.refused(403, "GET", f"/api/tasks/{task['id']}")
    verdict = {"version": 1, "artifact_hash": run["artifact_hash"], "checks": [True], "evidence": "Checked by hand"}
    asha_web.refused(403, "POST", f"/api/tasks/{task['id']}/verify", verdict)
    ravi_web.ok("POST", f"/api/tasks/{task['id']}/verify", verdict)
    asha_web.ok("POST", f"/api/tasks/{task['id']}/decide", {"version": 1, "artifact_hash": run["artifact_hash"], "decision": "accept", "reason": "Good"})
    group = owner.ok("POST", f"/api/projects/{project}/groups", {"name": "Tax squad"})["id"]
    grant = lambda user, active: owner.ok("POST", f"/api/projects/{project}/feature-members", {"group_id": group, "user_id": user, "active": active})
    grant(asha.id, True), grant(ben.id, True)
    note = lambda scope, body, **extra: asha_web.ok("POST", f"/api/tasks/{task['id']}/decision-notes",
                                                    {"scope": scope, "body": body, "artifact_hash": run["artifact_hash"], **extra})
    note("individual", "only_for_asha"), note("group", "for_the_squad", group_id=group), note("team", "for_the_team")
    feed = f"/api/projects/{project}/decision-notes"
    read = lambda who: sorted(n["body"] for n in who.ok("GET", feed)["notes"])
    assert read(asha_web) == ["for_the_squad", "for_the_team", "only_for_asha"]
    assert read(ben_web) == ["for_the_squad", "for_the_team"]
    assert read(owner) == read(ravi_web) == ["for_the_team"]
    assert not ravi_web.ok("GET", f"/api/projects/{project}")["groups"]
    grant(ben.id, False)
    assert read(ben_web) == ["for_the_team"]
    for client in (owner, ravi_web, ben_web):
        text = json.dumps([client.ok("GET", p) for p in (path + "?history=true", "/api/requests?scope=permitted",
                          "/api/reports/usage?scope=permitted&group_by=task", "/api/claims", f"/api/projects/{project}")])
        assert "only_for_asha" not in text and "for_the_squad" not in text
    assert "only_for_asha" not in json.dumps(owner.ok("GET", "/api/admin/audit")) and "for_the_squad" not in json.dumps(Upstream.received)
    ben_web.refused(404, "DELETE", f"/api/tasks/{task['id']}/decision-notes?scope=team")
    asha_web.ok("DELETE", f"/api/tasks/{task['id']}/decision-notes?scope=team")
    assert not read(ben_web)
    print("PASS note audiences, administrator exclusion, group removal and withdrawal")

    # Insurance
    ordinary = ide.send("POST", "/v1/chat/completions", chat, scope)[2]["x-request-id"]
    asha_web.refused(404, "POST", "/api/claims", {"request_id": ordinary, "statement": "I did not like it"})
    covered = ide.send("POST", "/v1/chat/completions", chat,
                       {**scope, "x-contract-id": draft["id"], "x-contract-version": "1", "x-session-id": "case"})[2]["x-request-id"]
    assert all(c["ok"] for c in asha_web.ok("GET", f"/api/requests/{covered}")["eligibility"])
    shot = {"schema_version": 1, "commit_sha": COMMIT, "environment_hash": "env", "workload_hash": "w", "captured_at": "2026-01-01T12:00:00Z",
            "build_passed": True, "tests_passed": 2, "tests_total": 2, "log_signatures": [], "changed_paths": [], "artifact_hash": "pre"}
    asha_web.ok("PUT", f"/api/requests/{covered}/snapshots/pre", shot)
    asha_web.ok("PUT", f"/api/requests/{covered}/snapshots/post", {**shot, "tests_passed": 0, "build_passed": False, "artifact_hash": "post"})
    claim = asha_web.ok("POST", "/api/claims", {"request_id": covered, "statement": "The build broke"})["id"]
    for _ in range(60):
        case = ravi_web.ok("GET", f"/api/claims/{claim}/detail")
        if case["state"] == "review":
            break
        time.sleep(0.2)
    assert case["can_review"] and case["eligible_debit"] == 10 and {e["origin"] for e in case["evidence"]} == {"developer_submitted", "computed"}
    owner.refused(404, "GET", f"/api/claims/{claim}/detail")
    ben_web.refused(404, "GET", f"/api/claims/{claim}/detail")
    finding = {"signals": {"tests": 0, "semantic": 0, "static_analysis": 0, "delta": 0, "confidence": 0.9, "build_failed": True, "critical_finding": False},
               "fault": "model", "rationale": "Passes before and fails after."}
    asha_web.refused(403, "POST", f"/api/claims/{claim}/review", finding)
    owner.ok("PUT", "/api/admin/policy", {"projected_payout": 10**9, "reason": "Force a solvency block"})
    assert ravi_web.ok("POST", f"/api/claims/{claim}/review", finding)["state"] == "settlement_blocked"
    assert ravi_web.ok("GET", f"/api/claims/{claim}/detail")["ledger_event"] is None
    owner.ok("PUT", "/api/admin/policy", {"projected_payout": 0, "reason": "Restore"})
    with ThreadPoolExecutor(5) as pool:
        codes = [r[0] for r in pool.map(lambda _: ravi_web.send("POST", f"/api/claims/{claim}/review", finding), range(5))]
    assert sorted(codes) == [200] + [409] * 4, codes
    settled = asha_web.ok("GET", f"/api/claims/{claim}/detail")
    assert settled["credited"] == 10 and settled["ledger_event"]["amount"] == 10
    books = owner.ok("GET", "/api/admin/treasury")
    assert books["mismatched_accounts"] == 0 and books["signed_sum"] == 0 and books["credited_this_month"] == 10
    assert owner.ok("GET", "/api/admin/audit/verify")["verified"]
    print("PASS claim eligibility, blocked reserve, single settlement under a race and balanced ledger")

    # Services report what was observed
    for _ in range(20):
        services = asha_web.ok("GET", "/api/services")
        if services["jobs"]["worker"]:
            break
        time.sleep(0.5)
    assert services["jobs"]["worker"]["runner_mode"] == "manual" and services["jobs"]["migration"] == 7
    assert all(c["matches"] for c in services["memory"]["collections"])
    assert upstream not in json.dumps(services)

    # Removal ends access everywhere at once
    owner.ok("DELETE", f"/api/teams/{team}/members/{ben.id}")
    ben_web.refused(404, "GET", f"/api/projects/{project}")
    ben.refused(404, "POST", "/v1/chat/completions", chat, scope)
    owner.ok("PUT", f"/api/members/{asha.id}", {"active": False})
    asha_web.refused(401, "GET", "/api/session")
    ide.refused(401, "GET", "/v1/models")
    owner.refused(404, "POST", "/api/keys", {"user_id": asha.id})
    after = owner.ok("GET", "/api/reports/usage?scope=permitted&group_by=member")
    assert any(row["label"] == "Asha R" for row in after["rows"])
    assert owner.ok("GET", "/api/admin/audit/verify")["verified"]
    print("PASS service health, immediate loss of access and kept usage history")


def run(journey=exercise):
    """Start the binaries on a disposable stack, bootstrap two organizations and run one journey."""
    database, redis = os.environ["ST_TEST_DATABASE_URL"], os.environ["ST_TEST_REDIS_URL"]
    binaries = Path(os.environ.get("ST_TEST_BIN", "target/debug"))
    binary = lambda name: str((binaries / (f"st-{name}" + (".exe" if os.name == "nt" else ""))).resolve())

    def sql(query):
        return subprocess.check_output(["psql", "-X", "-At", database, "-c", query], text=True).strip()

    with ThreadingHTTPServer(("127.0.0.1", 0), Upstream) as model:
        threading.Thread(target=model.serve_forever, daemon=True).start()
        upstream, port = f"http://127.0.0.1:{model.server_port}", free_port()
        env = {**os.environ, "DATABASE_URL": database, "REDIS_URL": redis, "ST_BIND": f"127.0.0.1:{port}",
               "ST_MODEL_ORIGINS": json.dumps({upstream: None}), "ST_QDRANT_URL": os.environ["ST_TEST_QDRANT_URL"],
               "ST_EMBED_URL": upstream + "/api/embed", "ST_EMBED_MODEL": "fixture", "ST_EMBED_DIMENSIONS": "3",
               "ST_EMBED_MODE": "local", "ST_SANDBOX_URL": "", "ST_SANDBOX_ENABLED": "false"}
        keys = []
        for name in ("Console test", "Another organization"):
            output = subprocess.run([binary("cli"), "bootstrap", "--organization", name, "--wallet", "100000", "--reserve", "10000"],
                                    env=env, check=True, text=True, capture_output=True).stdout
            keys.append(next(line.rsplit(" ", 1)[-1] for line in output.splitlines() if "shown once" in line))
        with subprocess.Popen([binary("api")], env=env) as api, subprocess.Popen([binary("worker")], env=env) as worker:
            try:
                base = f"http://127.0.0.1:{port}"
                ready(base)
                journey(base, *keys, upstream, sql)
            finally:
                worker.terminate()
                api.terminate()
                model.shutdown()


if __name__ == "__main__":
    run()
