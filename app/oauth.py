"""OAuth 2.0 access-token checks (Keycloak) + the public token door.

A partner gets a token with the client-credentials flow (RFC 6749 4.4) at PUBLIC_URL/oauth/token,
then sends it as "Authorization: Bearer <token>". Every request, the token is verified locally:
  * signature: RS256 only, key from Keycloak's JWKS (cached, refreshed on key rotation)
  * iss = OAUTH_ISSUER, aud contains OAUTH_AUDIENCE, exp/iat/nbf valid (30 s clock leeway)
  * typ = Bearer, azp (the partner's client id) present
The partner's identity is azp; what it may do still comes only from permissions.yaml.
"""
from __future__ import annotations

import os

import httpx
import jwt
from jwt import PyJWKClient

KC_INTERNAL = os.getenv("KEYCLOAK_INTERNAL_URL", "http://127.0.0.1:8180")
REALM = os.getenv("KEYCLOAK_REALM", "company")
ISSUER = os.getenv("OAUTH_ISSUER", f"http://localhost:8180/realms/{REALM}")
AUDIENCE = os.getenv("OAUTH_AUDIENCE", "company-agent")
TOKEN_URL_INTERNAL = f"{KC_INTERNAL}/realms/{REALM}/protocol/openid-connect/token"
_jwks = PyJWKClient(f"{KC_INTERNAL}/realms/{REALM}/protocol/openid-connect/certs",
                    cache_keys=True, lifespan=300, timeout=5)


def looks_like_jwt(token: str) -> bool:
    return token.count(".") == 2 and token.startswith("eyJ")


def verify(token: str) -> str | None:
    """Returns the partner's client id, or None if the token is not valid for this agent."""
    try:
        key = _jwks.get_signing_key_from_jwt(token)
        claims = jwt.decode(token, key.key, algorithms=["RS256"], audience=AUDIENCE, issuer=ISSUER,
                            leeway=30, options={"require": ["exp", "iat", "iss", "aud", "azp"]})
    except (jwt.PyJWTError, httpx.HTTPError, OSError):
        return None
    if claims.get("typ") != "Bearer":
        return None
    azp = claims.get("azp")
    return azp if isinstance(azp, str) and azp else None


def fetch_token(client_id: str, client_secret: str) -> httpx.Response:
    """Forward ONE client-credentials request to Keycloak (used by the public /oauth/token door)."""
    return httpx.post(TOKEN_URL_INTERNAL, data={"grant_type": "client_credentials"},
                      auth=(client_id, client_secret), timeout=10)
