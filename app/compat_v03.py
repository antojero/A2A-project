"""A2A 0.3 compatibility: format translation ONLY.

Some clients (e.g. Google Gemini CLI) still speak A2A 0.3 (`message/send`, `kind` fields,
lower-case states). This module converts 0.3 <-> 1.0 shapes. It makes no security
decisions: the /v03 endpoint in main.py uses the same login, rate limit, executor,
approvals and audit as the 1.0 endpoint.
"""
from __future__ import annotations

import uuid

STATE = {
    "TASK_STATE_SUBMITTED": "submitted", "TASK_STATE_WORKING": "working",
    "TASK_STATE_COMPLETED": "completed", "TASK_STATE_FAILED": "failed",
    "TASK_STATE_CANCELED": "canceled", "TASK_STATE_REJECTED": "rejected",
    "TASK_STATE_INPUT_REQUIRED": "input-required", "TASK_STATE_AUTH_REQUIRED": "auth-required",
}


# ---------- 0.3 -> 1.0 (incoming) ----------
def message_in(m: dict) -> dict:
    parts = []
    for p in m.get("parts") or []:
        if not isinstance(p, dict):
            continue
        if isinstance(p.get("text"), str):
            parts.append({"text": p["text"]})
        elif isinstance(p.get("data"), dict):
            parts.append({"data": p["data"]})
        # file parts are not accepted by this agent: dropped
    out = {"messageId": str(m.get("messageId") or uuid.uuid4()), "role": "ROLE_USER", "parts": parts}
    if m.get("contextId"):
        out["contextId"] = str(m["contextId"])
    return out


# ---------- 1.0 -> 0.3 (outgoing) ----------
def _parts_out(parts: list) -> list:
    out = []
    for p in parts or []:
        if "text" in p:
            out.append({"kind": "text", "text": p["text"]})
        elif "data" in p:
            out.append({"kind": "data", "data": p["data"]})
    return out


def _msg_out(m: dict, task_id: str, ctx: str) -> dict:
    return {"kind": "message", "messageId": m.get("messageId") or str(uuid.uuid4()),
            "role": "agent" if m.get("role") == "ROLE_AGENT" else "user",
            "parts": _parts_out(m.get("parts")), "taskId": task_id, "contextId": ctx}


def task_out(t: dict) -> dict:
    tid, ctx = t["id"], t.get("contextId", "")
    st = t.get("status") or {"state": "TASK_STATE_WORKING"}
    status = {"state": STATE.get(st["state"], "unknown")}
    if st.get("message"):
        status["message"] = _msg_out(st["message"], tid, ctx)
    if st.get("timestamp"):
        status["timestamp"] = st["timestamp"]
    return {"kind": "task", "id": tid, "contextId": ctx, "status": status,
            "history": [_msg_out(m, tid, ctx) for m in t.get("history", [])],
            "artifacts": [{"artifactId": a.get("artifactId"), "name": a.get("name"),
                           "parts": _parts_out(a.get("parts"))} for a in t.get("artifacts", [])]}


def card_out(card: dict, url: str) -> dict:
    return {
        "protocolVersion": "0.3.0",
        "name": card["name"], "description": card["description"], "version": card["version"],
        "url": url, "preferredTransport": "JSONRPC",
        "capabilities": {"streaming": False, "pushNotifications": False},
        "securitySchemes": {
            "oauth2": {"type": "oauth2", "description": "OAuth 2.0 client credentials (tokens last 5 minutes).",
                       "flows": {"clientCredentials": {"tokenUrl": url.rsplit("/v03", 1)[0] + "/oauth/token",
                                                       "scopes": {}}}},
            "bearer": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT",
                       "description": "Send the OAuth access token as a Bearer token."}},
        "security": [{"oauth2": []}, {"bearer": []}],
        "defaultInputModes": card["defaultInputModes"], "defaultOutputModes": card["defaultOutputModes"],
        "skills": card["skills"],
        "supportsAuthenticatedExtendedCard": True,
    }
