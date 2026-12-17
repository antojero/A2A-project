"""Outgoing email.

MAIL_MODE=outbox (default)  each email is written to OUTBOX_DIR (data/outbox) for testing.
MAIL_MODE=smtp              real email over SMTP, encrypted:
    SMTP_HOST, SMTP_PORT (587), SMTP_USER, SMTP_PASSWORD, MAIL_FROM
    SMTP_TLS = starttls (default, port 587) | ssl (port 465) | none (ONLY allowed to localhost, for tests)
  Gmail: SMTP_HOST=smtp.gmail.com, SMTP_PORT=587, SMTP_USER=<you>@gmail.com,
         SMTP_PASSWORD=<16-letter App Password, needs 2-Step Verification>, MAIL_FROM=<you>@gmail.com
Certificates are always verified. A failed send raises, so the caller never says "sent" when it was not.
"""
from __future__ import annotations

import os
import re
import smtplib
import ssl
import time
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

OUTBOX = Path(os.getenv("OUTBOX_DIR", Path(__file__).resolve().parent.parent / "data" / "outbox"))
_LOCAL = {"localhost", "127.0.0.1", "::1"}


class MailError(RuntimeError):
    pass


def _outbox(to: str, subject: str, body: str) -> None:
    OUTBOX.mkdir(parents=True, exist_ok=True)
    safe = re.sub(r"[^a-z0-9@._-]", "_", to.lower())[:80]
    path = OUTBOX / f"{time.strftime('%Y%m%d-%H%M%S')}-{time.time_ns()}-{safe}.txt"
    path.write_text(f"To: {to}\nSubject: {subject}\n\n{body}\n")
    path.chmod(0o600)                                                # codes are secrets


def _smtp(to: str, subject: str, body: str) -> None:
    host = os.getenv("SMTP_HOST", "")
    port = int(os.getenv("SMTP_PORT", "587"))
    user, password = os.getenv("SMTP_USER", ""), os.getenv("SMTP_PASSWORD", "")
    sender = os.getenv("MAIL_FROM", user)
    tls = os.getenv("SMTP_TLS", "starttls")
    if not host or not sender:
        raise MailError("SMTP_HOST and MAIL_FROM must be set")
    if tls == "none" and host not in _LOCAL:
        raise MailError("refusing to send email unencrypted to a remote server (set SMTP_TLS=starttls or ssl)")
    if tls not in ("starttls", "ssl", "none"):
        raise MailError(f"unknown SMTP_TLS={tls}")

    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, to, subject
    msg["Date"] = formatdate(localtime=False)
    msg["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1])
    msg["Auto-Submitted"] = "auto-generated"                         # RFC 3834: no auto-replies
    msg.set_content(body)

    ctx = ssl.create_default_context()                               # verifies the server certificate
    try:
        if tls == "ssl":
            server = smtplib.SMTP_SSL(host, port, timeout=15, context=ctx)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
        with server:
            if tls == "starttls":
                server.starttls(context=ctx)
            if user:
                server.login(user, password)
            refused = server.send_message(msg)
        if refused:
            raise MailError("the mail server refused the recipient")
    except (smtplib.SMTPException, OSError) as e:
        raise MailError(f"email not sent: {type(e).__name__}") from e   # no password or server detail leaks


def send(to: str, subject: str, body: str) -> None:
    mode = os.getenv("MAIL_MODE", "outbox")
    if mode == "outbox":
        _outbox(to, subject, body)
    elif mode == "smtp":
        _smtp(to, subject, body)
    else:
        raise MailError(f"MAIL_MODE={mode} is not supported")            # fail closed: never pretend it was sent
