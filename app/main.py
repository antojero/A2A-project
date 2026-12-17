"""Layer 1: A2A gateway. JSON-RPC over HTTPS, Bearer auth on every request,
per-caller rate limit, task ownership checks, human approval endpoint."""
from __future__ import annotations

import hmac
from pathlib import Path
import os
import threading
import time
import uuid
from collections import defaultdict

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, Header, HTTPException, Request  # noqa: E402
from fastapi.concurrency import run_in_threadpool  # noqa: E402
from fastapi.responses import HTMLResponse, JSONResponse  # noqa: E402

from . import audit  # noqa: E402
from . import oauth  # noqa: E402
from . import compat_v03 as v03  # noqa: E402
from .brain import Brain, BrainBusy  # noqa: E402
from .keys import hash_key  # noqa: E402
from .policy import CallerContext, Policy  # noqa: E402
from .taskstore import TaskStore  # noqa: E402
from .tools import TOOLS, Denied, Executor, PendingApproval  # noqa: E402

PUBLIC_URL = os.getenv("PUBLIC_URL", "http://localhost:8000")
RATE_PER_MIN = int(os.getenv("RATE_PER_MIN", "60"))
TOKEN_URL = PUBLIC_URL.rstrip("/") + "/oauth/token"
TOKEN_RATE_PER_MIN = int(os.getenv("TOKEN_RATE_PER_MIN", "20"))

# Public app (the tunnel forwards ONLY this one). No docs or admin routes on it at all.
app = FastAPI(title="Company A2A Agent", docs_url=None, redoc_url=None, openapi_url=None)
# Admin app: served by app/serve.py on 127.0.0.1:8002, a port the tunnel never forwards.
admin_app = FastAPI(title="Company A2A Agent - admin (local only)")

policy = Policy()
executor = Executor(policy)
brain = Brain(executor)

TASKS = TaskStore()                  # saved in data/agent.db: survives restarts
if TASKS.recovered:
    print(f"[startup] {TASKS.recovered} interrupted approval(s) put back in the queue", flush=True)
_lock = threading.Lock()   # NOT re-entrant: never call anything that takes _lock while holding it
_hits: dict[str, list[float]] = defaultdict(list)

# A2A error codes
TASK_NOT_FOUND = -32001
TASK_NOT_CANCELABLE = -32002


# ---------- Agent Cards ----------
def _card(skills: list[dict], extended: bool) -> dict:
    return {
        "name": "Company Data Agent",
        "description": ("The company's own agent. Ask it anything about this company: how to open a customer "
                        "account (and it can open one, with email verification), returns, support, privacy, "
                        "and orders, payments, products and inventory. Each caller only gets what it is permitted."),
        "version": "0.1.0",
        "supportedInterfaces": [{"url": PUBLIC_URL, "protocolBinding": "JSONRPC", "protocolVersion": "1.0"},
                                {"url": PUBLIC_URL.rstrip("/") + "/v03", "protocolBinding": "JSONRPC", "protocolVersion": "0.3"}],
        "capabilities": {"streaming": False, "pushNotifications": False, "extendedAgentCard": True},
        "securitySchemes": {
            "oauth2": {"oauth2SecurityScheme": {
                "description": "OAuth 2.0 client credentials. The company gives each partner a client id and "
                               "secret; tokens last 5 minutes.",
                "flows": {"clientCredentials": {"tokenUrl": TOKEN_URL, "scopes": {}}}}},
            "bearer": {"httpAuthSecurityScheme": {
                "scheme": "Bearer", "bearerFormat": "JWT",
                "description": "Send the OAuth access token as a Bearer token."}}},
        "securityRequirements": [{"schemes": {"oauth2": {"list": []}}}, {"schemes": {"bearer": {"list": []}}}],
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json", "text/plain"],
        "skills": skills,
    }


@app.get("/.well-known/agent-card.json")
def public_card():
    # minimal on purpose: no sensitive skills on the public card
    return _card([{"id": "company-data", "name": "Company data",
                   "description": "Orders, payments, products, inventory. Authenticate, then call "
                                  "GetExtendedAgentCard to see your skills.", "tags": ["data"]},
                  {"id": "customer-accounts", "name": "Customer accounts and procedures",
                   "description": "Explains how to open an account, returns, support and privacy; opens a "
                                  "new customer account after email verification.",
                   "tags": ["account", "signup", "procedures"],
                   "examples": ["How do I create an account?", "What is your returns procedure?"]}],
                 extended=False)


# ---------- auth + rate limit ----------
def _caller(authorization: str | None) -> CallerContext:
    token = authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else None
    return _login(token)


def _login(token: str | None) -> CallerContext:
    caller = None
    if token and oauth.looks_like_jwt(token):            # OAuth 2.0 access token (Keycloak)
        client_id = oauth.verify(token)
        caller = policy.authenticate_oauth(client_id) if client_id else None
    elif token:                                          # legacy API key, only where the policy allows it
        caller = policy.authenticate(token)
    if not caller:
        raise HTTPException(401, "invalid or missing credentials", headers={"WWW-Authenticate": "Bearer"})
    now = time.time()
    with _lock:
        hits = [t for t in _hits[caller.agent_id] if now - t < 60]
        if len(hits) >= RATE_PER_MIN:
            raise HTTPException(429, "rate limit")
        hits.append(now)
        _hits[caller.agent_id] = hits
    return caller


# ---------- OAuth token door (public) ----------
# Forwards ONLY client-credentials requests to Keycloak (which listens on 127.0.0.1 only, so its
# admin console and other endpoints are never reachable from outside). RFC 6749 4.4 / 5.1.
def _client_ip(request: Request) -> str:
    peer = request.client.host if request.client else ""
    if os.getenv("TRUST_PROXY_HEADERS") == "1":         # behind our own reverse proxy (Caddy on a server)
        return request.headers.get("x-forwarded-for", peer).split(",")[0].strip() or peer
    if peer in ("127.0.0.1", "::1"):                     # behind the local tunnel: trust its header only
        return request.headers.get("cf-connecting-ip", peer)
    return peer


def _token_error(status: int, error: str):
    return JSONResponse({"error": error}, status_code=status,
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


@app.post("/oauth/token")
async def token(request: Request, authorization: str | None = Header(default=None)):
    ip, now = _client_ip(request), time.time()
    with _lock:
        hits = [t for t in _hits["token:" + ip] if now - t < 60]
        if len(hits) >= TOKEN_RATE_PER_MIN:
            return _token_error(429, "slow_down")
        hits.append(now)
        _hits["token:" + ip] = hits
    body = await request.body()
    if len(body) > 4096:
        return _token_error(400, "invalid_request")
    from urllib.parse import parse_qs
    form = {k: v[0] for k, v in parse_qs(body.decode("utf-8", "replace")).items()}
    if form.get("grant_type") != "client_credentials":
        return _token_error(400, "unsupported_grant_type")
    cid, secret = form.get("client_id", ""), form.get("client_secret", "")
    if authorization and authorization.lower().startswith("basic "):   # client_secret_basic
        import base64
        try:
            from urllib.parse import unquote
            cid, secret = (unquote(x) for x in base64.b64decode(authorization[6:]).decode().split(":", 1))
        except Exception:
            return _token_error(400, "invalid_request")
    if not cid or not secret or policy.callers.get(cid) is None:
        audit.log(cid or "?", "oauth_token", {"ip": ip}, "denied", "unknown client")
        return _token_error(401, "invalid_client")
    try:
        r = await run_in_threadpool(oauth.fetch_token, cid, secret)
    except Exception:
        return _token_error(503, "temporarily_unavailable")
    if r.status_code != 200:
        audit.log(cid, "oauth_token", {"ip": ip}, "denied", "bad client secret")
        return _token_error(401 if r.status_code in (400, 401) else 503,
                            "invalid_client" if r.status_code in (400, 401) else "temporarily_unavailable")
    t = r.json()
    audit.log(cid, "oauth_token", {"ip": ip}, "allowed", f"expires_in={t.get('expires_in')}")
    return JSONResponse({k: t[k] for k in ("access_token", "token_type", "expires_in") if k in t},
                        headers={"Cache-Control": "no-store", "Pragma": "no-cache"})


def _err(rid, code, msg):
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "error": {"code": code, "message": msg}})


def _ok(rid, result):
    return JSONResponse({"jsonrpc": "2.0", "id": rid, "result": result})


def _owned_task(caller: CallerContext, task_id) -> dict | None:
    # ownership is checked BEFORE revealing anything: someone else's task looks
    # exactly like a task that does not exist
    t = TASKS.get(str(task_id)) if task_id else None
    return t if t and hmac.compare_digest(t["owner"], caller.agent_id) else None


def _public(t: dict) -> dict:
    return {k: v for k, v in t.items() if k not in ("owner", "pending", "submissions")}


def _agent_msg(text: str | None = None, data=None) -> dict:
    parts = []
    if text:
        parts.append({"text": text})
    if data is not None:
        parts.append({"data": data, "mediaType": "application/json"})
    return {"role": "ROLE_AGENT", "messageId": str(uuid.uuid4()), "parts": parts}


def _set(t: dict, state: str, msg: dict):
    t["status"] = {"state": state, "message": msg, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    t["history"].append(msg)
    TASKS.save(t)                                        # every state change is written to data/agent.db


# ---------- JSON-RPC endpoint ----------
@app.post("/")
async def rpc(request: Request, authorization: str | None = Header(default=None)):
    caller = _caller(authorization)                      # every method needs auth
    try:
        body = await request.json()
    except Exception:
        return _err(None, -32700, "parse error")
    rid, method, params = body.get("id"), body.get("method"), body.get("params") or {}

    if method == "SendMessage":
        # run in a worker thread: Gemini calls must not block other partners
        return _ok(rid, {"task": await run_in_threadpool(_send, caller, params)})

    if method == "GetTask":
        t = _owned_task(caller, params.get("id"))
        return _ok(rid, _public(t)) if t else _err(rid, TASK_NOT_FOUND, "task not found")

    if method == "ListTasks":
        mine = [_public(t) for t in TASKS.by_owner(caller.agent_id)]
        return _ok(rid, {"tasks": mine})

    if method == "CancelTask":
        t, code, msg = _cancel(caller, params.get("id"))
        return _ok(rid, _public(t)) if t else _err(rid, code, msg)

    if method == "GetExtendedAgentCard":
        return _ok(rid, _extended_card(caller))

    return _err(rid, -32601, f"method not found: {method}")


def _cancel(caller: CallerContext, task_id):
    t = _owned_task(caller, task_id)
    if not t:
        return None, TASK_NOT_FOUND, "task not found"
    if t["status"]["state"] != "TASK_STATE_INPUT_REQUIRED" or not TASKS.claim_pending(t["id"]):
        return None, TASK_NOT_CANCELABLE, "task is not cancelable"   # e.g. a human just approved it
    t.pop("pending", None)
    _set(t, "TASK_STATE_CANCELED", _agent_msg("Canceled by caller."))
    audit.log(caller.agent_id, "CancelTask", {"id": t["id"]}, "allowed", task_id=t["id"])
    return t, None, None


def _extended_card(caller: CallerContext) -> dict:
    skills = [{"id": n, "name": n, "description": TOOLS[n].description, "tags": ["tool"]}
              for n in executor.allowed_tools(caller)]
    return _card(skills, extended=True)


# ---------- A2A 0.3 door (/v03) for older clients such as Gemini CLI ----------
# Format translation only (app/compat_v03.py). Same login, rate limit, executor,
# approvals and audit as the 1.0 endpoint above.
V03_URL = PUBLIC_URL.rstrip("/") + "/v03"


@app.get("/v03/.well-known/agent-card.json")
def public_card_v03():
    return v03.card_out(public_card(), V03_URL)


@app.post("/v03")
async def rpc_v03(request: Request, authorization: str | None = Header(default=None)):
    caller = _caller(authorization)
    try:
        body = await request.json()
    except Exception:
        return _err(None, -32700, "parse error")
    rid, method, params = body.get("id"), body.get("method"), body.get("params") or {}

    if method == "message/send":
        msg = v03.message_in(params.get("message") or {})
        return _ok(rid, v03.task_out(await run_in_threadpool(_send, caller, {"message": msg})))

    if method == "tasks/get":
        t = _owned_task(caller, params.get("id"))
        return _ok(rid, v03.task_out(_public(t))) if t else _err(rid, TASK_NOT_FOUND, "task not found")

    if method == "tasks/cancel":
        t, code, msg = _cancel(caller, params.get("id"))
        return _ok(rid, v03.task_out(_public(t))) if t else _err(rid, code, msg)

    if method == "agent/getAuthenticatedExtendedCard":
        return _ok(rid, v03.card_out(_extended_card(caller), V03_URL))

    if method in ("message/stream", "tasks/resubscribe"):
        return _err(rid, -32004, "streaming is not supported by this agent")

    return _err(rid, -32601, f"method not found: {method}")


def _send(caller: CallerContext, params: dict) -> dict:
    msg = params.get("message") or {}
    parts = msg.get("parts") or []
    task_id = str(uuid.uuid4())
    t = {"id": task_id, "contextId": msg.get("contextId") or str(uuid.uuid4()),
         "owner": caller.agent_id, "history": [msg], "artifacts": []}
    TASKS.save(t)

    data = next((p["data"] for p in parts if isinstance(p.get("data"), dict)), None)
    text = " ".join(p["text"] for p in parts if isinstance(p.get("text"), str)).strip()

    try:
        if data and "tool" in data:                      # structured call: no AI involved
            out = executor.run(caller, str(data["tool"]), data.get("args") or {}, task_id)
            reply_text = None
        elif text:
            reply_text, out = brain.handle_text(caller, text[:4000], task_id)
        else:
            raise Denied("empty message")
    except Denied as e:
        _set(t, "TASK_STATE_REJECTED", _agent_msg(str(e)))
        return _public(t)
    except BrainBusy as e:
        audit.log(caller.agent_id, "SendMessage", {}, "error", "AI rate limited", task_id)
        _set(t, "TASK_STATE_FAILED", _agent_msg(str(e)))
        return _public(t)
    except Exception as e:                               # never leak internals
        audit.log(caller.agent_id, "SendMessage", {}, "error", repr(e), task_id)
        _set(t, "TASK_STATE_FAILED", _agent_msg("Internal error."))
        return _public(t)

    if isinstance(out, PendingApproval):
        key = out.args.get("idempotency_key")
        with _lock:
            same = next((x for x in TASKS.pending() if x["id"] != task_id and x["owner"] == caller.agent_id
                         and x["pending"]["tool"] == out.tool and key and x["pending"]["args"].get("idempotency_key") == key),
                        None)
            if same is not None:
                TASKS.delete(task_id)                    # one request = one item in the approval queue
                if same["pending"]["args"] != out.args:
                    audit.log(caller.agent_id, out.tool, out.args, "denied", "idempotency key reused", task_id)
                    _set(t, "TASK_STATE_REJECTED", _agent_msg(
                        f"idempotency_key already used for a different {out.tool} request (task {same['id']})"))
                    return _public(t)
                same["submissions"] = same.get("submissions", 1) + 1
                TASKS.save(same)
                return _public(same)                     # the existing pending task, same id
            t["pending"] = {"tool": out.tool, "args": out.args}
        _set(t, "TASK_STATE_INPUT_REQUIRED", _agent_msg(out.reason, {"tool": out.tool, "args": out.args}))
        return _public(t)

    if reply_text is None:
        t["artifacts"].append({"artifactId": str(uuid.uuid4()), "name": "result",
                               "parts": [{"data": {"rows": out}, "mediaType": "application/json"}]})
        _set(t, "TASK_STATE_COMPLETED", _agent_msg("Done."))
    else:
        _set(t, "TASK_STATE_COMPLETED", _agent_msg(reply_text))
    return _public(t)


# ---------- human approval (admin app only: 127.0.0.1:8002) ----------
# Each approver has their OWN token. The name recorded in the audit log comes from the
# token, never from the request, so "approved_by" is real accountability.
# .env:  APPROVERS=maria:<sha256 of maria's token>,ravi:<sha256 of ravi's token>
# New approver:  python -m app.approvers add <name>
APPROVERS_FILE = Path(os.getenv("APPROVERS_FILE", Path(__file__).resolve().parent.parent / ".env"))


def _approvers() -> dict[str, str]:
    """Read fresh on every request, so adding or removing an approver works without a restart
    (a removed token stops working immediately)."""
    raw = os.getenv("APPROVERS", "")
    if APPROVERS_FILE.exists():
        for line in APPROVERS_FILE.read_text().splitlines():
            if line.startswith("APPROVERS="):
                raw = line.split("=", 1)[1]
    out = {}
    for item in raw.split(","):
        name, _, digest = item.strip().partition(":")
        if name and len(digest) == 64:
            out[digest] = name
    return out


# Approvers listed here may only see and decide TEST tasks (idempotency_key starting "sim-"),
# so the test script's token can never approve a real refund or order.
TEST_APPROVERS = {n.strip() for n in os.getenv("TEST_APPROVERS", "simulator").split(",") if n.strip()}


def _visible_to(approver: str, t: dict) -> bool:
    if approver not in TEST_APPROVERS:
        return True
    return str(t["pending"]["args"].get("idempotency_key", "")).startswith("sim-")


def _admin(x_admin_token: str | None) -> str:
    """Returns the approver's name, or 401."""
    if x_admin_token:
        h = hash_key(x_admin_token)
        for digest, name in _approvers().items():
            if hmac.compare_digest(digest, h):
                return name
    raise HTTPException(401, "approver token required")


@admin_app.get("/admin/pending")
def pending(x_admin_token: str | None = Header(default=None)):
    approver = _admin(x_admin_token)
    return [{"id": t["id"], "owner": t["owner"], "submitted": t["status"]["timestamp"],
             "submissions": t.get("submissions", 1), **t["pending"]}
            for t in TASKS.pending() if _visible_to(approver, t)]


@admin_app.post("/admin/tasks/{task_id}/{decision}")
def decide(task_id: str, decision: str, x_admin_token: str | None = Header(default=None)):
    approver = _admin(x_admin_token)                     # who is approving comes from their token
    with _lock:                                          # two clicks on approve can't both run
        t = TASKS.get(task_id)
        if not t or not t.get("pending") or decision not in ("approve", "deny") or not _visible_to(approver, t):
            raise HTTPException(404, "no pending action")      # a test approver can't even see real tasks
        p = t.pop("pending")
        if not TASKS.claim_pending(task_id):             # atomic: only one approval can win
            raise HTTPException(409, "already being decided")
    owner = policy.authenticate_by_id(t["owner"])        # re-check policy at approval time
    if decision == "deny" or owner is None:
        audit.log(t["owner"], p["tool"], p["args"], f"denied by {approver}", task_id=task_id)
        _set(t, "TASK_STATE_REJECTED", _agent_msg("Denied by a human reviewer."))
        return _public(t)
    try:
        out = executor.run(owner, p["tool"], p["args"], task_id, approved_by=approver)
    except Denied as e:
        _set(t, "TASK_STATE_REJECTED", _agent_msg(str(e)))
        return _public(t)
    t["artifacts"].append({"artifactId": str(uuid.uuid4()), "name": "result",
                           "parts": [{"data": {"rows": out}, "mediaType": "application/json"}]})
    _set(t, "TASK_STATE_COMPLETED", _agent_msg(f"Approved by {approver}. Done."))
    return _public(t)


@app.get("/healthz")
@admin_app.get("/healthz")
def healthz():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
def home():
    return """<!doctype html><meta charset=utf-8><title>A2A Agent</title>
<body style="font:16px system-ui;max-width:640px;margin:40px auto;line-height:1.5">
<h1>Company A2A Agent is running ✅</h1>
<p>Partner agents talk to this server with <code>POST /</code> (JSON-RPC) and their API key.
A browser can't call it directly; that is expected.</p>
<ul>
<li><a href="/.well-known/agent-card.json">Public Agent Card</a> (what partners see first)</li>
<li><a href="/healthz">Health check</a></li>
</ul></body>"""
