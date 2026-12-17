"""Real SMTP sending, tested against a local mail server (no internet, no real account)."""
import uuid

import pytest
from aiosmtpd.controller import Controller
from aiosmtpd.handlers import Message

from company_api import mailer
from test_signup import SVC, start, verify


class Box(Message):
    def __init__(self):
        super().__init__()
        self.got = []

    def handle_message(self, message):
        self.got.append(message)


@pytest.fixture
def smtp(monkeypatch):
    box = Box()
    import socket
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ctl = Controller(box, hostname="127.0.0.1", port=port)
    ctl.start()
    monkeypatch.setenv("MAIL_MODE", "smtp")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", str(port))
    monkeypatch.setenv("SMTP_TLS", "none")                 # allowed only because the host is local
    monkeypatch.setenv("MAIL_FROM", "accounts@company.example")
    monkeypatch.delenv("SMTP_USER", raising=False)
    yield box
    ctl.stop()


def test_signup_code_arrives_by_smtp_and_works(smtp):
    e = f"smtp-{uuid.uuid4().hex[:8]}@example.org"
    assert start(e).status_code == 200
    mail = smtp.got[-1]
    assert mail["To"] == e and mail["From"] == "accounts@company.example"
    assert mail["Message-ID"] and mail["Date"] and mail["Auto-Submitted"] == "auto-generated"
    code = mail.get_payload().split("is: ")[1][:6]
    assert verify(e, code).status_code == 200
    assert "customer number" in smtp.got[-1].get_payload()          # welcome email


def test_never_sends_unencrypted_to_a_remote_server(monkeypatch):
    monkeypatch.setenv("MAIL_MODE", "smtp")
    monkeypatch.setenv("SMTP_HOST", "smtp.example.com")
    monkeypatch.setenv("SMTP_TLS", "none")
    monkeypatch.setenv("MAIL_FROM", "a@example.com")
    with pytest.raises(mailer.MailError, match="unencrypted"):
        mailer.send("x@example.org", "s", "b")


def test_mail_server_down_gives_a_clear_answer_and_no_code(monkeypatch):
    monkeypatch.setenv("MAIL_MODE", "smtp")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", "1")                    # nothing listens there
    monkeypatch.setenv("SMTP_TLS", "none")
    monkeypatch.setenv("MAIL_FROM", "a@example.com")
    e = f"down-{uuid.uuid4().hex[:8]}@example.org"
    r = start(e)
    assert r.status_code == 503 and "try again" in r.json()["detail"]
    from conftest import admin_db
    assert not admin_db().execute("SELECT 1 FROM signups WHERE email=%s", (e,)).fetchone()   # rolled back
