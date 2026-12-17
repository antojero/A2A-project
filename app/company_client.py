"""HTTP client from the agent to the Company API. Sends the service token, who is
acting, and the caller's scope (from policy, never from the AI)."""
from __future__ import annotations

import json
import os

import httpx


class ApiRefused(Exception):
    """The API refused the request (4xx). Message is safe to show the caller."""


class CompanyAPI:
    def __init__(self, client: httpx.Client | None = None):
        self.client = client or httpx.Client(base_url=os.getenv("COMPANY_API_URL", "http://localhost:8001"),
                                              timeout=15)

    def _headers(self, actor: str, scope: dict, idem: str | None = None) -> dict:
        h = {"Authorization": f"Bearer {os.getenv('COMPANY_API_TOKEN', '')}", "X-Acting-Agent": actor}
        if scope:
            h["X-Scope"] = json.dumps(scope)
        if idem:
            h["Idempotency-Key"] = idem
        return h

    def _do(self, method: str, path: str, actor: str, scope: dict, **kw):
        r = self.client.request(method, path, headers=self._headers(actor, scope, kw.pop("idem", None)), **kw)
        if 400 <= r.status_code < 500:
            try:
                detail = r.json().get("detail", r.text)
            except ValueError:
                detail = r.text
            raise ApiRefused(detail if isinstance(detail, str) else json.dumps(detail))
        r.raise_for_status()                      # 5xx -> internal error, not shown to caller
        return r.json()

    def list(self, table: str, filters: dict, actor: str, scope: dict, limit: int = 50, offset: int = 0) -> list[dict]:
        params = {k: v for k, v in filters.items() if v is not None}
        params["limit"] = limit
        if offset:
            params["offset"] = offset
        return self._do("GET", f"/api/{table}", actor, scope, params=params)["rows"]

    def create(self, table: str, body: dict, actor: str, scope: dict, idem: str) -> dict:
        return self._do("POST", f"/api/{table}", actor, scope, json=body, idem=idem)

    def update(self, table: str, row_id: int, body: dict, actor: str, scope: dict) -> dict:
        return self._do("PATCH", f"/api/{table}/{row_id}", actor, scope, json=body)


api = CompanyAPI()


def _post_plain(path: str, body: dict, actor: str, scope: dict) -> dict:
    return api._do("POST", path, actor, scope, json=body)


def signup_start(body: dict, actor: str, scope: dict) -> dict:
    return _post_plain("/signup/start", body, actor, scope)


def signup_verify(body: dict, actor: str, scope: dict) -> dict:
    return _post_plain("/signup/verify", body, actor, scope)
