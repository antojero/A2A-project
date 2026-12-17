"""Get an OAuth access token for one partner, the way a real partner agent does:
POST <agent>/oauth/token with grant_type=client_credentials and the partner's client id + secret.

  .venv/bin/python partner_test/oauth_token.py GEMINI_CLI     -> prints a 5-minute access token
(Gemini CLI calls this itself; see partner_test/gemini_cli.sh.) Secrets: secrets/oauth_clients.txt
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
# short names used by the test tools -> partner (client id) in permissions.yaml
CLIENTS = {"STAFF": "staff-agent", "SUPPLIER": "supplier-agent", "PAYGATE": "payment-gateway-agent",
           "SUPPORT": "support-bot", "CHATGPT": "chatgpt-gpt", "GEMINI_CLI": "gemini-cli"}


def base_url() -> str:
    p = ROOT / "data" / "public_url.txt"
    return p.read_text().strip() if p.exists() else "http://localhost:8000"


def credentials(who: str) -> tuple[str, str]:
    client = CLIENTS.get(who.upper(), who)
    saved = dict(line.split("=", 1) for line in (ROOT / "secrets/oauth_clients.txt").read_text().split()
                 if "=" in line)
    if client not in saved:
        raise SystemExit(f"no OAuth client '{client}' (run scripts/keycloak_setup.py)")
    cid, secret = saved[client].split(":", 1)
    return cid, secret


def get_token(who: str, base: str | None = None, **httpx_kw) -> str:
    cid, secret = credentials(who)
    r = httpx.post(f"{(base or base_url()).rstrip('/')}/oauth/token",
                   data={"grant_type": "client_credentials", "client_id": cid, "client_secret": secret},
                   timeout=20, **httpx_kw)
    r.raise_for_status()
    return r.json()["access_token"]


class ClientCredentials(httpx.Auth):
    """httpx auth for long sessions: gets a token, renews it 30 s before it expires, and once after a 401."""

    def __init__(self, who: str, base: str | None = None):
        self.who, self.base, self.token, self.expires = who, base, "", 0.0

    def _refresh(self):
        cid, secret = credentials(self.who)
        r = httpx.post(f"{(self.base or base_url()).rstrip('/')}/oauth/token", timeout=20,
                       data={"grant_type": "client_credentials", "client_id": cid, "client_secret": secret})
        r.raise_for_status()
        t = r.json()
        self.token, self.expires = t["access_token"], time.time() + int(t.get("expires_in", 300))

    def auth_flow(self, request):
        if time.time() > self.expires - 30:
            self._refresh()
        request.headers["Authorization"] = f"Bearer {self.token}"
        response = yield request
        if response.status_code == 401:
            self._refresh()
            request.headers["Authorization"] = f"Bearer {self.token}"
            yield request


if __name__ == "__main__":
    print(get_token(sys.argv[1] if len(sys.argv) > 1 else "GEMINI_CLI"))
