"""Test setup: temp databases, test keys, and the agent wired to an in-process Company API."""
import os
import tempfile

from app.keys import hash_key

TMP = tempfile.mkdtemp()
KEYS = {"STAFF": "k-staff-xxxxxxxx", "SUPPLIER": "k-supplier-xxxx", "PAYGATE": "k-paygate-xxxxx",
        "SUPPORT": "k-support-xxxxx"}
RAW_KEYS = dict(KEYS)                       # legacy API keys (only work where permissions.yaml allows)
for _n, _k in KEYS.items():
    os.environ[f"{_n}_KEY_SHA256"] = hash_key(_k)

# ---- OAuth: tests sign their own tokens with a test key; the agent verifies them exactly as in
# production (RS256 signature, issuer, audience, expiry, typ, azp) -- only the key source differs.
import time as _time  # noqa: E402

import jwt as _jwt  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import rsa as _rsa  # noqa: E402

TEST_ISSUER = "http://test-issuer/realms/company"
os.environ.update(OAUTH_ISSUER=TEST_ISSUER, OAUTH_AUDIENCE="company-agent")
SIGNING_KEY = _rsa.generate_private_key(public_exponent=65537, key_size=2048)
CLIENTS = {"STAFF": "staff-agent", "SUPPLIER": "supplier-agent", "PAYGATE": "payment-gateway-agent",
           "SUPPORT": "support-bot", "GEMINI": "gemini-cli", "CHATGPT": "chatgpt-gpt"}


def mint(client_id: str, key=None, **override) -> str:
    now = int(_time.time())
    claims = {"iss": TEST_ISSUER, "aud": "company-agent", "azp": client_id, "typ": "Bearer",
              "iat": now, "exp": now + 3600, **override}
    claims = {k: v for k, v in claims.items() if v is not None}
    return _jwt.encode(claims, key or SIGNING_KEY, algorithm="RS256", headers={"kid": "test"})


class _TestJWKS:
    def get_signing_key_from_jwt(self, token):
        return type("K", (), {"key": SIGNING_KEY.public_key()})()


from app import oauth as _oauth  # noqa: E402
_oauth._jwks = _TestJWKS()
KEYS = {who: mint(cid) for who, cid in CLIENTS.items()}   # what tests send as "Authorization: Bearer"
os.environ.update(AUDIT_PATH=f"{TMP}/audit.jsonl", AGENT_DB_PATH=f"{TMP}/agent.db", APPROVERS_FILE=f"{TMP}/no-such.env",
                  APPROVERS=f"maria:{hash_key('admin-secret')},ravi:{hash_key('ravi-secret')},simulator:{hash_key('sim-secret')}", GEMINI_API_KEY="", COMPANY_API_TOKEN="svc-token-123",
                  SIGNUP_CODE_SECRET="test-signup-secret-0123456789abcdef", OUTBOX_DIR=f"{TMP}/outbox", MAIL_MODE="outbox")

# Fresh PostgreSQL test database per run (same restricted role and row-level security as production).
from dotenv import dotenv_values  # noqa: E402
_real = os.getenv("COMPANY_DATABASE_URL") or dotenv_values(os.path.join(os.path.dirname(__file__), "..", ".env")).get(
    "COMPANY_DATABASE_URL", "")
assert _real, "set COMPANY_DATABASE_URL (see .env.example) so tests can reach PostgreSQL"
TEST_DB = "company_a2a_test"
os.environ["COMPANY_DATABASE_URL"] = _real.rsplit("/", 1)[0] + "/" + TEST_DB
ADMIN_URL = os.getenv("COMPANY_DB_ADMIN_URL", "postgresql:///postgres")
from company_api.db_setup import setup as _db_setup  # noqa: E402
_db_setup(os.environ["COMPANY_DATABASE_URL"], ADMIN_URL, reset=True, seed=True)


def admin_db():
    """Superuser connection to the test database (bypasses row-level security): for test set-up only."""
    import psycopg
    from psycopg.rows import dict_row
    return psycopg.connect(ADMIN_URL.rsplit("/", 1)[0] + "/" + TEST_DB, row_factory=dict_row, autocommit=True)


from fastapi.testclient import TestClient  # noqa: E402

from app import company_client  # noqa: E402
from company_api.main import app as company_app  # noqa: E402

company = TestClient(company_app)
company_client.api.client = company          # agent -> API calls stay in-process
