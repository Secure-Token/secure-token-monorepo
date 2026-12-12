"""Stored chat threads: nothing typed vanishes, work requests become task cards, tasks get their own thread, and
clarifying questions are answered in the chat."""
from __future__ import annotations

import time
from uuid import uuid4

from src.st_app.database import SessionLocal
from src.st_app.identity_models import ProjectMembership
from src.st_app.main import app
from src.st_app.models import (
    ClarificationQuestion,
    Requirement,
    RequirementVersion,
    Task,
)
from src.st_app.providers import OllamaAdapter
from src.st_app.threads import split_requests
from tests.support import fake_infer, user_client


def _project(client, tmp_path) -> str:
    (tmp_path / "app.py").write_text("def login(user):\n    return user\n", encoding="utf-8")
    return client.post("/api/v1/projects", json={"name": f"threads-{uuid4().hex[:6]}",
                                                  "repository_path": str(tmp_path)}).json()["project_id"]


def _wait(predicate, seconds: float = 20.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = predicate()
        if value:
            return value
        time.sleep(0.2)
    raise AssertionError("condition not reached in time")


def test_every_message_stays_in_the_thread_and_work_becomes_task_cards(monkeypatch, tmp_path):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    client = user_client(app, "Thread owner")
    project_id = _project(client, tmp_path)

    first = client.post(f"/api/v1/projects/{project_id}/messages", json={"text": "hi there"})
    assert first.status_code == 202, first.text
    # the chat reply arrives in the background; the send itself never waits for the model
    _wait(lambda: any(m["role"] == "assistant" for m in
                      client.get(f"/api/v1/projects/{project_id}/messages").json()["messages"]))
    second = client.post(f"/api/v1/projects/{project_id}/messages",
                         json={"text": "build an authentication module with login and logout"}).json()
    third = client.post(f"/api/v1/projects/{project_id}/messages",
                        json={"text": "create unit tests for the login function in app.py"}).json()

    roles = [(m["role"], m["text"][:20]) for m in third["messages"]]
    user_texts = [m["text"] for m in third["messages"] if m["role"] == "user"]
    assert user_texts == ["hi there", "build an authentication module with login and logout",
                          "create unit tests for the login function in app.py"], roles
    cards = [m for m in third["messages"] if m.get("card")]
    assert len(cards) == 2 and cards[0]["task_id"] != cards[1]["task_id"]  # two tasks running side by side
    assert second["messages"][-1]["card"]["percent"] >= 5

    # each task has its own thread, holding its request and (after background intake) its spec
    task_id = cards[0]["task_id"]
    spec = _wait(lambda: next((m for m in client.get(f"/api/v1/tasks/{task_id}/messages").json()["messages"]
                               if m["meta"].get("kind") in ("spec", "answer", "error")), None))
    assert spec["meta"]["kind"] in ("spec", "answer"), spec["text"]
    assert "hash" not in spec["text"].lower()
    # the parent thread was told
    parent = client.get(f"/api/v1/projects/{project_id}/messages").json()
    assert any(m["role"] == "event" and m["task_id"] == task_id and m["meta"].get("notify") for m in parent["messages"])


def test_a_numbered_list_starts_one_task_per_item():
    items = split_requests("a: build authentication\nb: create test cases for it\nc: implement rbac for admins")
    assert items == ["build authentication", "create test cases for it", "implement rbac for admins"]
    assert split_requests("hello") == ["hello"]


def test_open_questions_are_answered_in_the_task_thread(monkeypatch, tmp_path):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    client = user_client(app, "Answerer")
    project_id = _project(client, tmp_path)
    card = next(m for m in client.post(f"/api/v1/projects/{project_id}/messages",
                                       json={"text": "fix the login function so it validates the password"})
                .json()["messages"] if m.get("card"))
    task_id = card["task_id"]
    _wait(lambda: any(m["meta"].get("kind") in ("spec", "answer", "error") for m in
                      client.get(f"/api/v1/tasks/{task_id}/messages").json()["messages"]))
    with SessionLocal() as db:
        version = db.query(RequirementVersion).join(Requirement).filter(Requirement.task_id == task_id).one()
        version_id = version.requirement_version_id
        for text in ("Which hashing algorithm?", "Lock the account after how many failures?"):
            db.add(ClarificationQuestion(requirement_version_id=version.requirement_version_id, question=text,
                                         status="OPEN"))
        db.commit()
    reply = client.post(f"/api/v1/tasks/{task_id}/messages", json={"text": "1. argon2\n2. five"}).json()
    assert reply["messages"][-1]["role"] == "assistant" and "answers everything" in reply["messages"][-1]["text"]
    with SessionLocal() as db:
        left = db.query(ClarificationQuestion).filter(
            ClarificationQuestion.requirement_version_id == version_id,
            ClarificationQuestion.status == "OPEN").count()
    assert left == 0


def test_threads_are_private_to_the_project_and_viewers_cannot_start_work(monkeypatch, tmp_path):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    owner, outsider, viewer = (user_client(app, n) for n in ("Owner", "Outsider", "Viewer"))
    project_id = _project(owner, tmp_path)
    assert outsider.get(f"/api/v1/projects/{project_id}/messages").status_code in (403, 404)
    with SessionLocal() as db:
        db.add(ProjectMembership(project_id=project_id, user_id=viewer.user_id, role="VIEWER",
                                 membership_status="ACTIVE"))
        db.commit()
    before = _task_count(project_id)
    answer = viewer.post(f"/api/v1/projects/{project_id}/messages", json={"text": "build a payment module"}).json()
    assert "not start work" in answer["messages"][-1]["text"] and _task_count(project_id) == before
    # one person's workspace thread is not another's
    assert {m.get("author_id") for m in answer["messages"]} <= {viewer.user_id, None}
    assert not any(m["text"] == "build a payment module"
                   for m in owner.get(f"/api/v1/projects/{project_id}/messages").json()["messages"])


def _task_count(project_id: str) -> int:
    with SessionLocal() as db:
        return db.query(Task).filter(Task.project_id == project_id).count()


def test_a_reviewer_can_approve_but_not_start_work_or_manage_people(tmp_path):
    owner, reviewer = user_client(app, "Owner R"), user_client(app, "Reviewer R")
    project_id = _project(owner, tmp_path)
    with SessionLocal() as db:
        db.add(ProjectMembership(project_id=project_id, user_id=reviewer.user_id, role="REVIEWER",
                                 membership_status="ACTIVE"))
        db.commit()
    me = reviewer.get("/api/v1/me").json()
    entry = next(p for p in me["projects"] if p["project_id"] == project_id)
    assert entry["role"] == "REVIEWER"
    assert reviewer.post("/api/tasks", json={"project_id": project_id, "user_id": reviewer.user_id,
                                             "raw_request": "x"}).status_code == 403
    assert reviewer.post(f"/api/v1/projects/{project_id}/invitations",
                         json={"email": "a@example.test", "role": "MEMBER"}).status_code == 403
    assert reviewer.get(f"/api/v1/projects/{project_id}/agents").status_code == 200


def test_a_reviewer_comment_reaches_the_task_owner_without_calling_the_model(monkeypatch, tmp_path):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    owner, reviewer = user_client(app, "Owner C"), user_client(app, "Reviewer C")
    project_id = _project(owner, tmp_path)
    with SessionLocal() as db:
        db.add(ProjectMembership(project_id=project_id, user_id=reviewer.user_id, role="REVIEWER",
                                 membership_status="ACTIVE"))
        db.commit()
    card = next(m for m in owner.post(f"/api/v1/projects/{project_id}/messages",
                                      json={"text": "add input validation to the login function"}).json()["messages"]
                if m.get("card"))
    task_id = card["task_id"]
    _wait(lambda: any(m["meta"].get("kind") in ("spec", "answer", "error") for m in
                      owner.get(f"/api/v1/tasks/{task_id}/messages").json()["messages"]))
    with SessionLocal() as db:  # no open questions: the reviewer's message is a comment
        for q in db.query(ClarificationQuestion).join(RequirementVersion).join(Requirement).filter(
                Requirement.task_id == task_id):
            q.status = "ANSWERED"
        db.commit()
    sent = reviewer.post(f"/api/v1/tasks/{task_id}/messages", json={"text": "please also reject empty passwords"})
    assert sent.status_code == 202, sent.text
    messages = sent.json()["messages"]
    comment = next(m for m in messages if m["text"] == "please also reject empty passwords")
    assert comment["meta"]["kind"] == "review_comment" and "Comment sent" in messages[-1]["text"]
    parent = owner.get(f"/api/v1/projects/{project_id}/messages").json()["messages"]
    assert any(m["role"] == "event" and m["task_id"] == task_id and "review comment" in m["text"] for m in parent)


def test_two_threads_work_at_the_same_time(monkeypatch, tmp_path):
    monkeypatch.setattr(OllamaAdapter, "infer", fake_infer)
    client = user_client(app, "Parallel")
    project_id = _project(client, tmp_path)
    cards = [m for text in ("build a password reset flow for users", "write integration tests for the login")
             for m in client.post(f"/api/v1/projects/{project_id}/messages", json={"text": text}).json()["messages"]
             if m.get("card")]
    first, second = cards[0]["task_id"], cards[-1]["task_id"]
    assert first != second
    # a question in one task's thread while the other is still being analysed: both threads answer
    asked = client.post(f"/api/v1/tasks/{first}/messages", json={"text": "what's the progress?"})
    assert asked.status_code == 202
    for task_id in (first, second):
        _wait(lambda t=task_id: any(m["role"] == "assistant" and m["meta"].get("kind") != "status" for m in
                                    client.get(f"/api/v1/tasks/{t}/messages").json()["messages"]), 40)
