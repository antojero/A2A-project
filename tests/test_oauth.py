"""OAuth 2.0 login: each test is one attack a real token verifier must stop."""
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient

from conftest import RAW_KEYS, mint
from app.main import app

c = TestClient(app)


def status(token):
    return c.post("/", json={"jsonrpc": "2.0", "id": 1, "method": "GetExtendedAgentCard", "params": {}},
                  headers={"Authorization": f"Bearer {token}"}).status_code


def test_valid_token_works():
    assert status(mint("supplier-agent")) == 200


def test_expired_token_refused():
    now = int(time.time())
    assert status(mint("supplier-agent", iat=now - 600, exp=now - 120)) == 401


def test_token_for_another_audience_refused():
    assert status(mint("supplier-agent", aud="some-other-api")) == 401


def test_token_from_another_issuer_refused():
    assert status(mint("supplier-agent", iss="https://evil.example/realms/company")) == 401


def test_forged_signature_refused():
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert status(mint("supplier-agent", key=other)) == 401


def test_alg_none_and_hmac_confusion_refused():
    now = int(time.time())
    claims = {"iss": "http://test-issuer/realms/company", "aud": "company-agent", "azp": "staff-agent",
              "typ": "Bearer", "iat": now, "exp": now + 300}
    assert status(jwt.encode(claims, None, algorithm="none")) == 401
    assert status(jwt.encode(claims, "guessable-secret-guessable-secret!", algorithm="HS256")) == 401


def test_missing_claims_and_wrong_type_refused():
    assert status(mint("staff-agent", azp=None)) == 401
    assert status(mint("staff-agent", typ="ID")) == 401


def test_unknown_partner_refused():
    assert status(mint("not-in-permissions")) == 401


def test_api_keys_only_where_policy_allows():
    assert status(RAW_KEYS["STAFF"]) == 401                     # staff: OAuth only now
    assert status(RAW_KEYS["SUPPLIER"]) == 401


def test_token_door_only_does_client_credentials():
    r = c.post("/oauth/token", content="grant_type=password&username=a&password=b",
               headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 400 and r.json() == {"error": "unsupported_grant_type"}
    assert r.headers["cache-control"] == "no-store"
    r = c.post("/oauth/token", content="grant_type=client_credentials&client_id=nobody&client_secret=x",
               headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 401 and r.json() == {"error": "invalid_client"}
