"""Company REST API over the 20 tables (PostgreSQL).

Endpoints (for every table T):
  GET    /api/tables                 table + column list
  GET    /api/T?col=value&limit=&offset=
  GET    /api/T/{id}
  POST   /api/T            (Idempotency-Key header required; orders/purchase_orders accept "items")
  PATCH  /api/T/{id}
  DELETE /api/T/{id}
  POST   /signup/start, /signup/verify   (customer self sign-up, company_api/signup.py)

Security (this is the "check again at the API" layer, and the database checks a 4th time):
  * Authorization: Bearer <service token>. Only trusted services (the A2A agent) hold one.
  * X-Acting-Agent: who the request is for (recorded, and part of idempotency keys).
  * X-Scope: JSON like {"customer_id": 101}. Every read and write is limited to rows inside
    the scope, using the join paths below. A table with no path for that scope is refused (fail closed).
  * Every request runs in ONE transaction that first tells PostgreSQL who is asking and the scope
    (app.mode / app.actor / app.customer_id ...). Row-level security policies (company_api/db_setup.py)
    then hide every row outside that scope, even if this code had a bug. The API's database login
    (company_api) cannot bypass those policies.
"""
from __future__ import annotations

import datetime as dt
import hmac
import json
import os
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path

from dotenv import load_dotenv
from fastapi import Body, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse
from psycopg import errors as pgerr
from psycopg import sql
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

MAX_LIMIT = 200
app = FastAPI(title="Company API")

_O = "SELECT id FROM orders WHERE customer_id = %s"
_GW = "SELECT id FROM payment_gateways WHERE code = %s"
# scope key -> table -> SQL condition (each %s = the scope value). Mirrors the database policies.
SCOPES: dict[str, dict[str, str]] = {
    "customer_id": {
        "customers": "id = %s",
        "addresses": "customer_id = %s",
        "orders": "customer_id = %s",
        "order_items": f"order_id IN ({_O})",
        "payments": f"order_id IN ({_O})",
        "refunds": f"payment_id IN (SELECT id FROM payments WHERE order_id IN ({_O}))",
        "invoices": f"order_id IN ({_O})",
        "shipments": f"order_id IN ({_O})",
        "returns": f"order_item_id IN (SELECT id FROM order_items WHERE order_id IN ({_O}))",
        "support_tickets": "customer_id = %s",
    },
    "supplier_id": {
        "suppliers": "id = %s",
        "products": "supplier_id = %s",
        "purchase_orders": "supplier_id = %s",
        "purchase_order_items": "purchase_order_id IN (SELECT id FROM purchase_orders WHERE supplier_id = %s)",
    },
    "gateway": {
        "payment_gateways": "code = %s",
        "payments": f"gateway_id IN ({_GW})",
        "refunds": f"payment_id IN (SELECT id FROM payments WHERE gateway_id IN ({_GW}))",
        "invoices": f"order_id IN (SELECT order_id FROM payments WHERE gateway_id IN ({_GW}))",
        # orders are hidden from a gateway by row-level security, so follow the join with the
        # database's own look-up function (SECURITY DEFINER, reads the gateway from the transaction)
        "customers": "id IN (SELECT rls.gateway_customer_ids()) AND %s::text IS NOT NULL",
    },
}
_SETTING = {"customer_id": "app.customer_id", "supplier_id": "app.supplier_id", "gateway": "app.gateway"}
CHILDREN = {"orders": ("order_items", "order_id"), "purchase_orders": ("purchase_order_items", "purchase_order_id")}
READ_ONLY_COLS = {"id", "created_at"}
HIDDEN_TABLES = ("idempotency_keys", "signups")


# ---------- db ----------
def _dsn() -> str:
    url = os.getenv("COMPANY_DATABASE_URL", "")
    if not url:
        raise RuntimeError("COMPANY_DATABASE_URL is not set (see .env.example)")
    return url


POOL = ConnectionPool(_dsn(), min_size=1, max_size=int(os.getenv("COMPANY_DB_POOL", "10")),
                      kwargs={"row_factory": dict_row, "application_name": "company_api", "options": "-c timezone=UTC"}, open=True)


@contextmanager
def _tx(actor: str, scope: dict):
    """One transaction per request, tagged with the caller's identity and scope for row-level security."""
    with POOL.connection() as conn:
        with conn.transaction():
            conn.execute("SELECT set_config('app.mode', %s, true), set_config('app.actor', %s, true)",
                         ("scoped" if scope else "all", actor))
            for key, value in scope.items():
                conn.execute("SELECT set_config(%s, %s, true)", (_SETTING[key], str(value)))
            yield conn


def _plain(v):
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, (dt.datetime, dt.date)):
        return v.isoformat()
    return v


def _row(r: dict | None) -> dict | None:
    return None if r is None else {k: _plain(v) for k, v in r.items()}


_TYPES = {"integer": "INTEGER", "smallint": "INTEGER", "bigint": "INTEGER", "numeric": "NUMERIC",
          "text": "TEXT", "character": "TEXT", "character varying": "TEXT",
          "timestamp with time zone": "TEXT", "date": "TEXT"}


def _load_columns() -> dict[str, dict[str, dict]]:
    with _tx("system", {}) as c:
        rows = c.execute(
            "SELECT table_name, column_name, data_type, is_nullable, column_default, is_identity "
            "FROM information_schema.columns WHERE table_schema = 'public' AND table_name <> ALL(%s) "
            "ORDER BY table_name, ordinal_position", (list(HIDDEN_TABLES),)).fetchall()
    out: dict[str, dict[str, dict]] = {}
    for r in rows:
        out.setdefault(r["table_name"], {})[r["column_name"]] = {
            "type": _TYPES.get(r["data_type"], "TEXT"),
            "required": r["is_nullable"] == "NO" and r["column_default"] is None and r["is_identity"] == "NO"}
    return dict(sorted(out.items()))


TABLES = _load_columns()


# ---------- auth + scope ----------
def _auth(authorization: str | None, x_acting_agent: str | None, x_scope: str | None) -> tuple[str, dict]:
    expected = os.getenv("COMPANY_API_TOKEN", "")
    token = authorization[7:] if authorization and authorization.startswith("Bearer ") else ""
    if not expected or not hmac.compare_digest(expected, token):
        raise HTTPException(401, "invalid service token")
    if not x_acting_agent or len(x_acting_agent) > 100:
        raise HTTPException(400, "X-Acting-Agent header required")
    try:
        scope = json.loads(x_scope) if x_scope else {}
        assert isinstance(scope, dict)
    except Exception:
        raise HTTPException(400, "X-Scope must be a JSON object")
    for k, v in scope.items():
        if k not in SCOPES:
            raise HTTPException(403, f"unknown scope {k}")
        if v is None or isinstance(v, (dict, list, bool)):
            raise HTTPException(400, f"bad value for scope {k}")
    return x_acting_agent, scope


def _table(name: str) -> dict:
    if name not in TABLES:
        raise HTTPException(404, f"unknown table {name}")
    return TABLES[name]


def _scope_sql(table: str, scope: dict) -> tuple[list[str], list]:
    where, params = [], []
    for key, value in scope.items():
        cond = SCOPES[key].get(table)
        if cond is None:
            raise HTTPException(403, f"table {table} is not available in this scope")
        where.append(f"({cond})")
        params.extend([value] * cond.count("%s"))
    return where, params


def _check_value(table: str, col: str, value):
    cols = _table(table)
    if col not in cols:
        raise HTTPException(422, f"unknown column {table}.{col}")
    t = cols[col]["type"]
    if value is None:
        return value
    if t == "INTEGER" and not (isinstance(value, int) and not isinstance(value, bool)):
        raise HTTPException(422, f"{col} must be an integer")
    if t == "NUMERIC" and not (isinstance(value, (int, float)) and not isinstance(value, bool)):
        raise HTTPException(422, f"{col} must be a number")
    if t == "TEXT" and (not isinstance(value, str) or len(value) > 2000):
        raise HTTPException(422, f"{col} must be text (max 2000 chars)")
    return value


def _in_scope(conn, table: str, row_id: int, scope: dict) -> bool:
    where, params = _scope_sql(table, scope)
    q = sql.SQL("SELECT 1 FROM {} WHERE id = %s").format(sql.Identifier(table)).as_string(conn) + \
        "".join(f" AND {w}" for w in where)
    return conn.execute(q, [row_id, *params]).fetchone() is not None


@contextmanager
def _db_errors():
    """Database refusals -> clear HTTP errors (and never a stack trace)."""
    try:
        yield
    except (pgerr.UniqueViolation, pgerr.ForeignKeyViolation) as e:
        raise HTTPException(409, e.diag.message_primary or "conflict")
    except (pgerr.CheckViolation, pgerr.NotNullViolation, pgerr.DataError) as e:
        raise HTTPException(422, e.diag.message_primary or "invalid value")
    except pgerr.InsufficientPrivilege as e:            # row-level security refused the write
        raise HTTPException(403, "write outside caller's scope" if "row-level security" in str(e)
                            else "not permitted")


# ---------- endpoints ----------
# customer self sign-up with email verification (company_api/signup.py)
from .signup import make_router  # noqa: E402
app.include_router(make_router(_tx, _auth))


@app.get("/healthz")
def healthz():
    with _tx("health", {}) as c:
        c.execute("SELECT 1")
    return {"ok": True, "tables": len(TABLES), "db": "postgresql"}


@app.get("/", response_class=HTMLResponse)
def home():
    rows = "".join(f"<li><code>{t}</code> ({len(c)} columns)</li>" for t, c in TABLES.items())
    return f"""<!doctype html><meta charset=utf-8><title>Company API</title>
<body style="font:16px system-ui;max-width:640px;margin:40px auto;line-height:1.5">
<h1>Company API is running ✅</h1>
<p>Internal only. Data is under <code>/api/&lt;table&gt;</code> and needs the service token
(<code>COMPANY_API_TOKEN</code> in .env), so opening those links in a browser returns 401.</p>
<p><a href="/docs">API docs</a> · <a href="/healthz">Health check</a></p>
<h2>{len(TABLES)} tables (PostgreSQL, row-level security on)</h2><ul>{rows}</ul></body>"""


@app.get("/api/tables")
def tables(authorization: str | None = Header(None), x_acting_agent: str | None = Header(None)):
    _auth(authorization, x_acting_agent, None)
    return {t: list(cols) for t, cols in TABLES.items()}


@app.get("/api/{table}")
def list_rows(table: str, request: Request, limit: int = 50, offset: int = 0,
              authorization: str | None = Header(None), x_acting_agent: str | None = Header(None),
              x_scope: str | None = Header(None)):
    actor, scope = _auth(authorization, x_acting_agent, x_scope)
    cols = _table(table)
    where, params = _scope_sql(table, scope)
    for k, v in request.query_params.items():
        if k in ("limit", "offset"):
            continue
        if k in cols:                                  # plain column filter
            if cols[k]["type"] == "INTEGER":
                if not v.lstrip("-").isdigit():
                    raise HTTPException(422, f"{k} must be an integer")
                v = int(v)
            where.append(f"{sql.Identifier(k).as_string()} = %s")
            params.append(v)
        elif k in SCOPES and table in SCOPES[k]:       # narrowing filter via join path, e.g. payments?customer_id=
            cond = SCOPES[k][table]
            where.append(f"({cond})")
            params.extend([int(v) if v.isdigit() else v] * cond.count("%s"))
        else:
            raise HTTPException(422, f"cannot filter {table} by {k}")
    limit = max(1, min(limit, MAX_LIMIT))
    q = f"SELECT * FROM {sql.Identifier(table).as_string()}" + \
        (" WHERE " + " AND ".join(where) if where else "") + " ORDER BY id LIMIT %s OFFSET %s"
    with _db_errors(), _tx(actor, scope) as c:
        rows = [_row(r) for r in c.execute(q, [*params, limit, max(0, offset)]).fetchall()]
    return {"rows": rows, "limit": limit, "offset": offset}


@app.get("/api/{table}/{row_id}")
def get_row(table: str, row_id: int, authorization: str | None = Header(None),
            x_acting_agent: str | None = Header(None), x_scope: str | None = Header(None)):
    actor, scope = _auth(authorization, x_acting_agent, x_scope)
    _table(table)
    where, params = _scope_sql(table, scope)
    q = f"SELECT * FROM {sql.Identifier(table).as_string()} WHERE id = %s" + "".join(f" AND {w}" for w in where)
    with _tx(actor, scope) as c:
        row = c.execute(q, [row_id, *params]).fetchone()
    if not row:                                        # out of scope looks the same as missing
        raise HTTPException(404, "not found")
    return _row(row)


def _insert(conn, table: str, body: dict, actor: str) -> dict:
    data = {k: _check_value(table, k, v) for k, v in body.items()}
    if "created_by" in TABLES[table] and "created_by" not in data:
        data["created_by"] = actor
    bad = READ_ONLY_COLS & data.keys()
    if bad:
        raise HTTPException(422, f"read-only columns: {sorted(bad)}")
    missing = [c for c, m in TABLES[table].items() if m["required"] and c not in data]
    if missing:
        raise HTTPException(422, f"missing required columns: {missing}")
    q = sql.SQL("INSERT INTO {} ({}) VALUES ({}) RETURNING *").format(
        sql.Identifier(table), sql.SQL(", ").join(map(sql.Identifier, data)),
        sql.SQL(", ").join(sql.Placeholder() * len(data)))
    return _row(conn.execute(q, list(data.values())).fetchone())


@app.post("/api/{table}", status_code=201)
def create(table: str, body: dict = Body(...), authorization: str | None = Header(None),
           x_acting_agent: str | None = Header(None), x_scope: str | None = Header(None),
           idempotency_key: str | None = Header(None)):
    actor, scope = _auth(authorization, x_acting_agent, x_scope)
    _table(table)
    if not idempotency_key or not (8 <= len(idempotency_key) <= 64):
        raise HTTPException(400, "Idempotency-Key header (8-64 chars) required")
    ikey = f"{actor}:{table}:{idempotency_key}"
    body = dict(body)
    items = body.pop("items", None)
    if items is not None and (table not in CHILDREN or not isinstance(items, list) or not items):
        raise HTTPException(422, "items is only allowed (non-empty) for orders and purchase_orders")
    with _db_errors(), _tx(actor, scope) as c:
        c.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (ikey,))   # same key: one at a time
        prev = c.execute("SELECT response FROM idempotency_keys WHERE key = %s", (ikey,)).fetchone()
        if prev:
            return {**prev["response"], "idempotent_replay": True}
        row = _insert(c, table, body, actor)
        if items:
            child_table, fk = CHILDREN[table]
            row["items"] = []
            for it in items:
                if not isinstance(it, dict):
                    raise HTTPException(422, "each item must be an object")
                row["items"].append(_insert(c, child_table, {**it, fk: row["id"]}, actor))
        if scope and not _in_scope(c, table, row["id"], scope):
            raise HTTPException(403, "write outside caller's scope")   # rolls back
        c.execute("INSERT INTO idempotency_keys(key, response) VALUES (%s, %s)", (ikey, Jsonb(row)))
        return row


@app.patch("/api/{table}/{row_id}")
def update(table: str, row_id: int, body: dict = Body(...), authorization: str | None = Header(None),
           x_acting_agent: str | None = Header(None), x_scope: str | None = Header(None)):
    actor, scope = _auth(authorization, x_acting_agent, x_scope)
    _table(table)
    data = {k: _check_value(table, k, v) for k, v in body.items()}
    if not data or READ_ONLY_COLS & data.keys():
        raise HTTPException(422, "nothing to update, or read-only column")
    q = sql.SQL("UPDATE {} SET {} WHERE id = %s RETURNING *").format(
        sql.Identifier(table), sql.SQL(", ").join(sql.SQL("{} = %s").format(sql.Identifier(k)) for k in data))
    with _db_errors(), _tx(actor, scope) as c:
        if not _in_scope(c, table, row_id, scope):
            raise HTTPException(404, "not found")
        row = c.execute(q, [*data.values(), row_id]).fetchone()
        if scope and not _in_scope(c, table, row_id, scope):
            raise HTTPException(403, "update would move row outside caller's scope")
        return _row(row)


@app.delete("/api/{table}/{row_id}")
def delete(table: str, row_id: int, authorization: str | None = Header(None),
           x_acting_agent: str | None = Header(None), x_scope: str | None = Header(None)):
    actor, scope = _auth(authorization, x_acting_agent, x_scope)
    _table(table)
    with _db_errors(), _tx(actor, scope) as c:
        if not _in_scope(c, table, row_id, scope):
            raise HTTPException(404, "not found")
        c.execute(sql.SQL("DELETE FROM {} WHERE id = %s").format(sql.Identifier(table)), (row_id,))
        return {"deleted": row_id}
