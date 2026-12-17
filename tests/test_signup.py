"""Customer self sign-up: each test is one industry-standard rule."""
import json
import os
import uuid
from pathlib import Path

from conftest import admin_db, company

SVC = {"Authorization": "Bearer svc-token-123", "X-Acting-Agent": "gemini-cli"}
OUTBOX = Path(os.environ["OUTBOX_DIR"])


def new_email():
    return f"t-{uuid.uuid4().hex[:10]}@example.org"


def start(email, name="Test Person", headers=SVC, **extra):
    return company.post("/signup/start", json={"name": name, "email": email, "accept_terms": True, **extra},
                        headers=headers)


def verify(email, code, headers=SVC):
    return company.post("/signup/verify", json={"email": email, "code": code}, headers=headers)


def mails(email):
    return [p.read_text() for p in sorted(OUTBOX.glob(f"*{email}*"))]


def code_for(email):
    return mails(email)[-1].split("Your code to create your account is: ")[1][:6]


def db():
    return admin_db()


def test_account_is_created_only_after_the_emailed_code():
    e = new_email()
    assert start(e, phone="+91 98400 22222").json()["status"] == "code_sent"
    assert not db().execute("SELECT 1 FROM customers WHERE email=%s", (e,)).fetchone()   # not yet
    code = code_for(e)
    assert verify(e, "000000" if code != "000000" else "111111").status_code == 400
    ok = verify(e, code)
    assert ok.status_code == 200 and ok.json()["status"] == "verified"
    row = db().execute("SELECT * FROM customers WHERE email=%s", (e,)).fetchone()
    assert row["id"] == ok.json()["customer_id"] and row["phone"] == "+91 98400 22222"
    assert verify(e, code).status_code == 400                                  # a code works once
    assert "customer number" in mails(e)[-1]                                    # welcome email


def test_code_is_never_stored_in_plain_text():
    e = new_email()
    start(e)
    code = code_for(e)
    row = dict(db().execute("SELECT * FROM signups WHERE email=%s", (e,)).fetchone())
    assert code not in json.dumps(row, default=str) and len(row["code_hash"]) == 64


def test_existing_email_gets_the_same_answer_and_no_code():
    new, taken = start(new_email()), start("asha@example.com", name="Someone Else")
    assert taken.status_code == new.status_code == 200 and taken.json() == new.json()   # no enumeration
    last = mails("asha@example.com")[-1]
    assert "already have one" in last and "Your code" not in last
    assert verify("asha@example.com", "123456").status_code == 400


def test_five_wrong_codes_lock_it():
    e = new_email()
    start(e)
    code = code_for(e)
    wrong = "000000" if code != "000000" else "111111"
    for _ in range(4):
        assert verify(e, wrong).status_code == 400
    assert "locked" in verify(e, wrong).json()["detail"]
    assert verify(e, code).status_code == 400                                  # even the right one, now


def test_expired_code_fails_and_new_code_replaces_old():
    e = new_email()
    start(e)
    old = code_for(e)
    start(e)
    new = code_for(e)
    if old != new:
        assert verify(e, old).status_code == 400                               # only the latest code is live
    db().execute("UPDATE signups SET expires_at = now() - interval '1 second' WHERE email=%s AND status='pending'", (e,))
    assert verify(e, new).status_code == 400


def test_consent_and_valid_details_are_required():
    e = new_email()
    no_terms = company.post("/signup/start", json={"name": "Test Person", "email": e}, headers=SVC)
    assert no_terms.status_code == 422 and "Terms" in no_terms.json()["detail"]
    assert start("not-an-email").status_code == 422
    assert start(new_email(), name="<script>").status_code == 422
    assert start(new_email(), phone="call me").status_code == 422
    rec = db().execute("SELECT terms_version, consent_at FROM signups ORDER BY created_at DESC LIMIT 1").fetchone()
    assert rec["terms_version"] and rec["consent_at"]                          # consent is recorded


def test_only_the_starting_agent_can_verify_and_scoped_agents_cannot_sign_up():
    e = new_email()
    start(e)
    other = {**SVC, "X-Acting-Agent": "someone-else"}
    assert verify(e, code_for(e), headers=other).status_code == 400
    scoped = {**SVC, "X-Scope": json.dumps({"customer_id": 101})}
    assert start(new_email(), headers=scoped).status_code == 403


def test_rate_limit_per_email():
    e = new_email()
    assert [start(e).status_code for _ in range(4)] == [200, 200, 200, 429]


def test_signups_table_is_not_reachable_through_the_generic_api():
    assert company.get("/api/signups", headers=SVC).status_code == 404
    assert len(company.get("/api/tables", headers=SVC).json()) == 20


def test_fails_closed_without_a_secret(monkeypatch):
    monkeypatch.setenv("SIGNUP_CODE_SECRET", "short")
    assert start(new_email()).status_code == 503


def test_binding_consent_is_entering_the_emailed_code():
    e = new_email()
    start(e)
    mail = mails(e)[-1]
    assert "By entering this code you confirm that you accept our Terms of Service" in mail
    db().execute("UPDATE signups SET consent_at = '2000-01-01T00:00:00Z' WHERE email=%s", (e,))
    assert verify(e, code_for(e)).status_code == 200
    rec = db().execute("SELECT consent_at FROM signups WHERE email=%s AND status='verified'", (e,)).fetchone()
    assert rec["consent_at"].year > 2000                     # recorded when the person entered the code
