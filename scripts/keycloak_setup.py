"""Create (or update) the Keycloak realm and one OAuth2 client per partner in permissions.yaml.

  .venv/bin/python scripts/keycloak_setup.py                 set up / update everything
  .venv/bin/python scripts/keycloak_setup.py --rotate NAME   new secret for one partner (old one stops working)

Industry-standard machine-to-machine setup (OAuth 2.0 client credentials, RFC 6749 4.4):
  * realm "company"; each partner is a CONFIDENTIAL client whose id is its name in permissions.yaml
  * only the client-credentials flow: no browser login, no passwords, no implicit flow
  * access tokens: signed RS256, live 5 minutes, audience "company-agent" (the agent rejects others)
  * no roles copied into tokens (fullScopeAllowed off): permissions stay in permissions.yaml
Client secrets go to secrets/oauth_clients.txt (chmod 600), NAME=client_id:secret. Never printed.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
import yaml
from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parent.parent
ENV = {**dotenv_values(ROOT / ".env"), **{k: v for k, v in os.environ.items() if k.startswith("KEYCLOAK_")}}
KC = os.getenv("KEYCLOAK_INTERNAL_URL", "http://127.0.0.1:8180")
REALM = os.getenv("KEYCLOAK_REALM", "company")
AUDIENCE = os.getenv("OAUTH_AUDIENCE", "company-agent")
TOKEN_SECONDS = 300
SECRETS = ROOT / "secrets" / "oauth_clients.txt"


def admin() -> httpx.Client:
    r = httpx.post(f"{KC}/realms/master/protocol/openid-connect/token",
                   data={"grant_type": "password", "client_id": "admin-cli", "username": "kcadmin",
                         "password": ENV["KEYCLOAK_ADMIN_PASSWORD"]}, timeout=20)
    r.raise_for_status()
    return httpx.Client(base_url=f"{KC}/admin/realms", timeout=20,
                        headers={"Authorization": f"Bearer {r.json()['access_token']}"})


def ensure_realm(a: httpx.Client) -> None:
    rep = {"realm": REALM, "enabled": True, "accessTokenLifespan": TOKEN_SECONDS,
           "sslRequired": "external", "registrationAllowed": False, "resetPasswordAllowed": False,
           "loginWithEmailAllowed": False, "bruteForceProtected": True, "revokeRefreshToken": True,
           "defaultSignatureAlgorithm": "RS256"}
    if a.get(f"/{REALM}").status_code == 404:
        a.post("", json=rep).raise_for_status()
    else:
        a.put(f"/{REALM}", json=rep).raise_for_status()


def client_rep(name: str) -> dict:
    return {
        "clientId": name, "name": name, "enabled": True, "protocol": "openid-connect",
        "publicClient": False, "clientAuthenticatorType": "client-secret",
        "serviceAccountsEnabled": True,            # client credentials
        "standardFlowEnabled": False, "implicitFlowEnabled": False,
        "directAccessGrantsEnabled": False, "frontchannelLogout": False,
        "fullScopeAllowed": False,
        "attributes": {"access.token.lifespan": str(TOKEN_SECONDS),
                       "client_credentials.use_refresh_token": "false"},
    }


AUD_MAPPER = {"name": "audience-company-agent", "protocol": "openid-connect", "protocolMapper": "oidc-audience-mapper",
              "config": {"included.custom.audience": AUDIENCE, "access.token.claim": "true",
                         "id.token.claim": "false", "introspection.token.claim": "true"}}


def ensure_client(a: httpx.Client, name: str) -> str:
    found = a.get(f"/{REALM}/clients", params={"clientId": name}).json()
    if found:
        cid = found[0]["id"]
        a.put(f"/{REALM}/clients/{cid}", json={**found[0], **client_rep(name)}).raise_for_status()
    else:
        a.post(f"/{REALM}/clients", json=client_rep(name)).raise_for_status()
        cid = a.get(f"/{REALM}/clients", params={"clientId": name}).json()[0]["id"]
    mappers = a.get(f"/{REALM}/clients/{cid}/protocol-mappers/models").json()
    if not any(m["name"] == AUD_MAPPER["name"] for m in mappers):
        a.post(f"/{REALM}/clients/{cid}/protocol-mappers/models", json=AUD_MAPPER).raise_for_status()
    return cid


def read_secrets() -> dict[str, str]:
    if not SECRETS.exists():
        return {}
    return dict(line.split("=", 1) for line in SECRETS.read_text().split() if "=" in line)


def write_secrets(d: dict[str, str]) -> None:
    SECRETS.parent.mkdir(exist_ok=True)
    SECRETS.write_text("".join(f"{k}={v}\n" for k, v in sorted(d.items())))
    SECRETS.chmod(0o600)


def main() -> None:
    callers = yaml.safe_load((ROOT / "permissions.yaml").read_text())["callers"]
    a = admin()
    ensure_realm(a)
    saved = read_secrets()
    rotate = sys.argv[sys.argv.index("--rotate") + 1] if "--rotate" in sys.argv else None
    if rotate and rotate not in callers:
        raise SystemExit(f"unknown partner {rotate}; names: {', '.join(callers)}")
    for name in callers:
        cid = ensure_client(a, name)
        if rotate == name:
            a.post(f"/{REALM}/clients/{cid}/client-secret").raise_for_status()
        secret = a.get(f"/{REALM}/clients/{cid}/client-secret").json()["value"]
        saved[name] = f"{name}:{secret}"
        print(f"  {name:24} {'secret ROTATED' if rotate == name else 'ready'}")
    write_secrets(saved)
    print(f"realm '{REALM}' ready; client secrets in {SECRETS.relative_to(ROOT)} (chmod 600)")


if __name__ == "__main__":
    main()
