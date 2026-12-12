"""Email: misconfiguration is explained, demo addresses never hit SMTP, and a changed email is confirmed first."""
from uuid import uuid4

from src.st_app import identity, mailer
from src.st_app.main import app
from tests.support import TEST_PASSWORD, user_client


def test_missing_credentials_are_reported_and_sender_falls_back(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.gmail.com")
    monkeypatch.delenv("SMTP_USERNAME", raising=False)
    monkeypatch.delenv("SMTP_PASSWORD", raising=False)
    monkeypatch.setenv("SMTP_FROM", "Secure Token <no-reply@localhost>")
    problems = mailer.config_problems()
    assert any("SMTP_USERNAME" in p for p in problems) and any("SMTP_FROM" in p for p in problems)
    monkeypatch.setenv("SMTP_USERNAME", "sender@gmail.com")
    monkeypatch.setenv("SMTP_PASSWORD", "app-password")
    assert mailer.sender_address() == "Secure Token <sender@gmail.com>"


def test_demo_addresses_go_to_the_outbox_even_with_smtp(monkeypatch, tmp_path):
    monkeypatch.setenv("SMTP_HOST", "smtp.invalid")
    monkeypatch.setenv("ST_MAIL_OUTBOX", str(tmp_path))

    def boom(*_a, **_k):
        raise AssertionError("SMTP must not be contacted for a demo address")

    monkeypatch.setattr(mailer.smtplib, "SMTP", boom)
    result = mailer.send("owner@demo.securetoken.local", "hi", "body")
    assert result.status == "OUTBOX" and list(tmp_path.iterdir())


def test_email_change_needs_password_and_the_link_from_the_new_inbox(monkeypatch):
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(mailer, "send", lambda to, subject, text: (sent.append((to, text)), mailer.MailResult("SENT"))[1])
    person = user_client(app, "Mail Person", f"mail-{uuid4().hex[:8]}@core.test")
    new = f"new-{uuid4().hex[:8]}@company.example.org"
    wrong = person.post("/api/v1/me/email", json={"new_email": new, "password": "not the password"})
    assert wrong.status_code == 403
    ok = person.post("/api/v1/me/email", json={"new_email": new, "password": TEST_PASSWORD})
    assert ok.status_code == 202, ok.text
    assert person.get("/api/v1/me").json()["account"]["email"] != new  # unchanged until confirmed
    to, text = sent[-1]
    assert to == new
    token = text.split("confirm-email=", 1)[1].split()[0]
    confirmed = person.post("/api/v1/auth/email-change/confirm", json={"token": token})
    assert confirmed.status_code == 200 and confirmed.json()["email"] == new
    assert person.get("/api/v1/me").json()["account"]["email"] == new
    again = person.post("/api/v1/auth/email-change/confirm", json={"token": token})
    assert again.status_code == 400  # single use
    assert identity.EMAIL_CHANGE_TTL_SECONDS == 24 * 3600
