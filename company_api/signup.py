"""Customer self sign-up with email verification (one-time code).

  POST /signup/start   {name, email, phone?, accept_terms: true}
  POST /signup/verify  {email, code}

Industry-standard protections:
  * Proof of email ownership: the customer is created only after the 6-digit code that
    was emailed is sent back. Codes expire (10 min), allow 5 tries, and are stored only
    as an HMAC with a server secret (SIGNUP_CODE_SECRET), never in plain text.
  * No account enumeration: /start answers exactly the same whether or not the email is
    already registered (that person gets a "you already have an account" email instead).
  * One live code per email: a new /start replaces the older code.
  * Rate limits: per email and per calling agent, per hour.
  * Recorded consent: the email states the terms; entering its code is the binding acceptance
    (an AI relaying the request cannot give it for the person). Terms version + time are stored.
  * Data minimisation: name, email, optional phone. Nothing else.
  * Only unscoped callers may sign people up (an agent acting for one customer may not).
  * The verification must come from the same agent that started it.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import secrets
import uuid

from fastapi import APIRouter, Body, Header, HTTPException

from . import mailer

CODE_TTL = 600
MAX_ATTEMPTS = 5
PER_EMAIL_PER_HOUR = 3
PER_ACTOR_PER_HOUR = int(os.getenv("SIGNUP_PER_AGENT_PER_HOUR", "30"))
TERMS_VERSION = os.getenv("TERMS_VERSION", "2026-12")

EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(\.[A-Za-z0-9-]{1,63})*\.[A-Za-z]{2,24}$")
NAME_RE = re.compile(r"^[^\x00-\x1f<>@{}\[\]\\/\d]{2,100}$")
PHONE_RE = re.compile(r"^\+?[0-9][0-9 ()-]{6,19}$")

SENT = {"status": "code_sent",
        "message": "If this email address can be used for a new account, a 6-digit code has been sent to it. "
                   f"It expires in {CODE_TTL // 60} minutes. Send the code back together with the email address."}
BAD_CODE = "invalid or expired code"


def _secret() -> bytes:
    s = os.getenv("SIGNUP_CODE_SECRET", "")
    if len(s) < 32:
        raise HTTPException(503, "sign-up is not configured")          # fail closed
    return s.encode()


def _hash(signup_id: str, code: str) -> str:
    return hmac.new(_secret(), f"{signup_id}:{code}".encode(), hashlib.sha256).hexdigest()


def _clean_email(v) -> str:
    email = str(v or "").strip().lower()
    if not EMAIL_RE.match(email):
        raise HTTPException(422, "a valid email address is required")
    return email


def make_router(tx, auth) -> APIRouter:
    r = APIRouter()

    def _caller(authorization, x_acting_agent, x_scope) -> str:
        actor, scope = auth(authorization, x_acting_agent, x_scope)
        if scope:
            raise HTTPException(403, "an agent acting for one customer cannot create accounts")
        return actor

    @r.post("/signup/start")
    def start(body: dict = Body(...), authorization: str | None = Header(None),
              x_acting_agent: str | None = Header(None), x_scope: str | None = Header(None)):
        actor = _caller(authorization, x_acting_agent, x_scope)
        email = _clean_email(body.get("email"))
        name = " ".join(str(body.get("name") or "").split())
        if not NAME_RE.match(name):
            raise HTTPException(422, "a full name (2-100 letters) is required")
        phone = body.get("phone")
        if phone in ("", None):
            phone = None
        elif not PHONE_RE.match(str(phone)):
            raise HTTPException(422, "phone must be digits, optionally starting with +")
        if body.get("accept_terms") is not True:
            raise HTTPException(422, "the person must accept the Terms of Service and Privacy Policy")
        _secret()

        with tx(actor, {}) as c:
            c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 1))", (email,))  # one start per email at a time
            if c.execute("SELECT count(*) AS n FROM signups WHERE email = %s AND created_at > now() - interval '1 hour'",
                         (email,)).fetchone()["n"] >= PER_EMAIL_PER_HOUR:
                raise HTTPException(429, "too many sign-up attempts for this email; try again in an hour")
            if c.execute("SELECT count(*) AS n FROM signups WHERE actor = %s AND created_at > now() - interval '1 hour'",
                         (actor,)).fetchone()["n"] >= PER_ACTOR_PER_HOUR:
                raise HTTPException(429, "too many sign-ups from this agent; try again later")

            exists = c.execute("SELECT 1 FROM customers WHERE lower(email) = %s", (email,)).fetchone()
            sid = uuid.uuid4().hex
            c.execute("UPDATE signups SET status = 'superseded' WHERE email = %s AND status = 'pending'", (email,))
            if exists:
                c.execute("INSERT INTO signups(id, actor, email, name, phone, terms_version, consent_at, code_hash, "
                          "status, expires_at) VALUES (%s, %s, %s, %s, %s, %s, now(), NULL, 'notice', now())",
                          (sid, actor, email, name, phone, TERMS_VERSION))
                subject, text = ("Sign-up attempt for your account",
                                 "Someone asked to create an account with this email address, but you already "
                                 "have one. No new account was created. If this was not you, you can ignore this email.")
            else:
                code = f"{secrets.randbelow(10**6):06d}"
                c.execute("INSERT INTO signups(id, actor, email, name, phone, terms_version, consent_at, code_hash, "
                          "status, expires_at) VALUES (%s, %s, %s, %s, %s, %s, now(), %s, 'pending', "
                          "now() + make_interval(secs => %s))",
                          (sid, actor, email, name, phone, TERMS_VERSION, _hash(sid, code), CODE_TTL))
                subject, text = ("Your verification code",
                                 f"Your code to create your account is: {code}\n\n"
                                 f"By entering this code you confirm that you accept our Terms of Service and "
                                 f"Privacy Policy (version {TERMS_VERSION}). It expires in {CODE_TTL // 60} "
                                 "minutes. We will never ask for your password or card number. If you did not "
                                 "ask for an account, ignore this email: nothing is created without the code.")
            try:
                mailer.send(email, subject, text)      # inside the transaction: no email -> no sign-up row
            except mailer.MailError:
                raise HTTPException(503, "could not send the email right now; please try again in a few minutes")
        return SENT

    @r.post("/signup/verify")
    def verify(body: dict = Body(...), authorization: str | None = Header(None),
               x_acting_agent: str | None = Header(None), x_scope: str | None = Header(None)):
        actor = _caller(authorization, x_acting_agent, x_scope)
        email = _clean_email(body.get("email"))
        code = str(body.get("code") or "").strip()
        if not re.fullmatch(r"\d{6}", code):
            raise HTTPException(422, "the code is 6 digits")

        error = None                                    # decided inside, raised after commit
        with tx(actor, {}) as c:
            row = c.execute("SELECT *, expires_at < now() AS expired FROM signups "
                            "WHERE email = %s AND actor = %s AND status = 'pending' "
                            "ORDER BY created_at DESC LIMIT 1 FOR UPDATE", (email, actor)).fetchone()
            if not row or row["expired"]:
                error = BAD_CODE
            elif not hmac.compare_digest(row["code_hash"], _hash(row["id"], code)):
                attempts = row["attempts"] + 1         # a wrong try is counted and kept
                status = "locked" if attempts >= MAX_ATTEMPTS else "pending"
                c.execute("UPDATE signups SET attempts = %s, status = %s WHERE id = %s", (attempts, status, row["id"]))
                error = BAD_CODE + ("; too many tries, this code is locked: start again" if status == "locked" else "")
            elif c.execute("SELECT 1 FROM customers WHERE lower(email) = %s", (email,)).fetchone():
                c.execute("UPDATE signups SET status = 'superseded' WHERE id = %s", (row["id"],))
                error = BAD_CODE                        # registered meanwhile: do not say so
            else:
                cid = c.execute("INSERT INTO customers(name, email, phone) VALUES (%s, %s, %s) RETURNING id",
                                (row["name"], email, row["phone"])).fetchone()["id"]
                # Binding consent = entering the emailed code (which states the terms). An AI in between can
                # claim "they accept"; only the person who owns the mailbox can enter the code.
                c.execute("UPDATE signups SET status = 'verified', customer_id = %s, consent_at = now() WHERE id = %s",
                          (cid, row["id"]))
        if error:
            raise HTTPException(400, error)
        try:                                            # best effort, after the account is saved
            mailer.send(email, "Your account is ready", f"Welcome, {row['name']}. Your customer number is {cid}.")
        except mailer.MailError:
            pass
        return {"status": "verified", "customer_id": cid, "name": row["name"], "email": email,
                "message": f"Account created. Customer number {cid}."}

    return r
