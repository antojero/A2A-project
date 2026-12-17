"""Create (or check) the PostgreSQL company database, its roles and its row-level security.

  python -m company_api.db_setup            create roles + database + schema if missing (safe to re-run)
  python -m company_api.db_setup --seed     ... and load the sample data
  python -m company_api.db_setup --reset    DROP and recreate the database (tests only)

Needs two settings (in .env):
  COMPANY_DATABASE_URL    the API's login, e.g. postgresql://company_api:<password>@localhost:5432/company_a2a
  COMPANY_DB_ADMIN_URL    an admin login used only here (default: local socket as the current OS user)
"""
from __future__ import annotations

import sys
from pathlib import Path
from urllib.parse import urlparse, unquote

import psycopg
from psycopg import sql

HERE = Path(__file__).parent
TABLES = ["categories", "suppliers", "warehouses", "products", "inventory", "employees", "customers",
          "addresses", "coupons", "orders", "order_items", "payment_gateways", "payments", "refunds",
          "invoices", "shipments", "returns", "purchase_orders", "purchase_order_items", "support_tickets"]
SYSTEM_TABLES = ["idempotency_keys", "signups"]

# Row-level security: which rows each scope may see/write, per table. A table missing for a
# scope is closed to that scope. Must match SCOPES in company_api/main.py (the API checks first).
RLS: dict[str, dict[str, str]] = {
    "customer": {
        "customers": "id = rls.cid()",
        "addresses": "customer_id = rls.cid()",
        "orders": "customer_id = rls.cid()",
        "order_items": "order_id IN (SELECT rls.customer_order_ids())",
        "payments": "order_id IN (SELECT rls.customer_order_ids())",
        "refunds": "payment_id IN (SELECT rls.customer_payment_ids())",
        "invoices": "order_id IN (SELECT rls.customer_order_ids())",
        "shipments": "order_id IN (SELECT rls.customer_order_ids())",
        "returns": "order_item_id IN (SELECT rls.customer_order_item_ids())",
        "support_tickets": "customer_id = rls.cid()",
    },
    "supplier": {
        "suppliers": "id = rls.sid()",
        "products": "supplier_id = rls.sid()",
        "purchase_orders": "supplier_id = rls.sid()",
        "purchase_order_items": "purchase_order_id IN (SELECT rls.supplier_po_ids())",
    },
    "gateway": {
        "payment_gateways": "code = rls.gw()",
        "payments": "gateway_id IN (SELECT rls.gateway_ids())",
        "refunds": "payment_id IN (SELECT rls.gateway_payment_ids())",
        "invoices": "order_id IN (SELECT rls.gateway_order_ids())",
        "customers": "id IN (SELECT rls.gateway_customer_ids())",
    },
}
_KEY_FN = {"customer": "rls.cid()", "supplier": "rls.sid()", "gateway": "rls.gw()"}

FUNCTIONS = r"""
-- settings for this transaction (set by the API); missing => NULL
CREATE OR REPLACE FUNCTION rls.mode()  RETURNS text    LANGUAGE sql STABLE AS $$ SELECT current_setting('app.mode', true) $$;
CREATE OR REPLACE FUNCTION rls.actor() RETURNS text    LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.actor', true), '') $$;
CREATE OR REPLACE FUNCTION rls.cid()   RETURNS integer LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.customer_id', true), '')::integer $$;
CREATE OR REPLACE FUNCTION rls.sid()   RETURNS integer LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.supplier_id', true), '')::integer $$;
CREATE OR REPLACE FUNCTION rls.gw()    RETURNS text    LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.gateway', true), '') $$;

-- scope look-ups: SECURITY DEFINER (owner company_rls bypasses RLS) so a policy can follow joins
CREATE OR REPLACE FUNCTION rls.customer_order_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$ SELECT id FROM orders WHERE customer_id = rls.cid() $$;
CREATE OR REPLACE FUNCTION rls.customer_payment_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
  SELECT p.id FROM payments p JOIN orders o ON o.id = p.order_id WHERE o.customer_id = rls.cid() $$;
CREATE OR REPLACE FUNCTION rls.customer_order_item_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
  SELECT i.id FROM order_items i JOIN orders o ON o.id = i.order_id WHERE o.customer_id = rls.cid() $$;
CREATE OR REPLACE FUNCTION rls.supplier_po_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$ SELECT id FROM purchase_orders WHERE supplier_id = rls.sid() $$;
CREATE OR REPLACE FUNCTION rls.gateway_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$ SELECT id FROM payment_gateways WHERE code = rls.gw() $$;
CREATE OR REPLACE FUNCTION rls.gateway_payment_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
  SELECT p.id FROM payments p JOIN payment_gateways g ON g.id = p.gateway_id WHERE g.code = rls.gw() $$;
CREATE OR REPLACE FUNCTION rls.gateway_order_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
  SELECT p.order_id FROM payments p JOIN payment_gateways g ON g.id = p.gateway_id WHERE g.code = rls.gw() $$;
CREATE OR REPLACE FUNCTION rls.gateway_customer_ids() RETURNS SETOF integer LANGUAGE sql STABLE SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
  SELECT o.customer_id FROM orders o JOIN payments p ON p.order_id = o.id
  JOIN payment_gateways g ON g.id = p.gateway_id WHERE g.code = rls.gw() $$;

-- ===== cross-row business rules (SECURITY DEFINER: always checked against the real data) =====
CREATE OR REPLACE FUNCTION rls.tr_order_address() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
BEGIN
  IF NEW.shipping_address_id IS NOT NULL AND
     (SELECT customer_id FROM addresses WHERE id = NEW.shipping_address_id) IS DISTINCT FROM NEW.customer_id THEN
    RAISE EXCEPTION 'shipping address belongs to another customer' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION rls.tr_ticket_order() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
BEGIN
  IF NEW.order_id IS NOT NULL AND
     (SELECT customer_id FROM orders WHERE id = NEW.order_id) IS DISTINCT FROM NEW.customer_id THEN
    RAISE EXCEPTION 'order belongs to another customer' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION rls.tr_poi_supplier() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
BEGIN
  IF (SELECT supplier_id FROM products WHERE id = NEW.product_id) IS DISTINCT FROM
     (SELECT supplier_id FROM purchase_orders WHERE id = NEW.purchase_order_id) THEN
    RAISE EXCEPTION 'product is not supplied by this supplier' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

-- Locks the payment first, so two refunds at the same moment cannot both pass the check.
CREATE OR REPLACE FUNCTION rls.tr_refund_limit() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
DECLARE paid numeric; done numeric;
BEGIN
  SELECT amount INTO paid FROM payments WHERE id = NEW.payment_id FOR UPDATE;
  SELECT COALESCE(SUM(amount), 0) INTO done FROM refunds
   WHERE payment_id = NEW.payment_id AND status <> 'rejected' AND id IS DISTINCT FROM NEW.id;
  IF NEW.status <> 'rejected' AND NEW.amount + done > paid THEN
    RAISE EXCEPTION 'refunds exceed payment amount' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION rls.tr_return_qty() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
DECLARE bought integer; done integer;
BEGIN
  SELECT qty INTO bought FROM order_items WHERE id = NEW.order_item_id FOR UPDATE;
  SELECT COALESCE(SUM(qty), 0) INTO done FROM returns
   WHERE order_item_id = NEW.order_item_id AND status <> 'rejected' AND id IS DISTINCT FROM NEW.id;
  IF NEW.status <> 'rejected' AND NEW.qty + done > bought THEN
    RAISE EXCEPTION 'return quantity exceeds quantity ordered' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;

CREATE OR REPLACE FUNCTION rls.tr_payment_status() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
  SET search_path = public, pg_temp AS $$
BEGIN
  IF NEW.status <> OLD.status AND NOT (
     (OLD.status = 'pending'    AND NEW.status IN ('authorized','captured','failed')) OR
     (OLD.status = 'authorized' AND NEW.status IN ('captured','failed')) OR
     (OLD.status = 'captured'   AND NEW.status IN ('refunded','partially_refunded')) OR
     (OLD.status = 'partially_refunded' AND NEW.status = 'refunded')) THEN
    RAISE EXCEPTION 'invalid payment status change' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END $$;
"""

TRIGGERS = """
CREATE OR REPLACE TRIGGER tr_order_address BEFORE INSERT OR UPDATE OF shipping_address_id, customer_id ON orders
  FOR EACH ROW EXECUTE FUNCTION rls.tr_order_address();
CREATE OR REPLACE TRIGGER tr_ticket_order BEFORE INSERT OR UPDATE OF order_id, customer_id ON support_tickets
  FOR EACH ROW EXECUTE FUNCTION rls.tr_ticket_order();
CREATE OR REPLACE TRIGGER tr_poi_supplier BEFORE INSERT OR UPDATE OF product_id, purchase_order_id ON purchase_order_items
  FOR EACH ROW EXECUTE FUNCTION rls.tr_poi_supplier();
CREATE OR REPLACE TRIGGER tr_refund_limit BEFORE INSERT OR UPDATE OF amount, status, payment_id ON refunds
  FOR EACH ROW EXECUTE FUNCTION rls.tr_refund_limit();
CREATE OR REPLACE TRIGGER tr_return_qty BEFORE INSERT OR UPDATE OF qty, status, order_item_id ON returns
  FOR EACH ROW EXECUTE FUNCTION rls.tr_return_qty();
CREATE OR REPLACE TRIGGER tr_payment_status BEFORE UPDATE OF status ON payments
  FOR EACH ROW EXECUTE FUNCTION rls.tr_payment_status();
"""


def policy_expr(table: str) -> str:
    """'all' mode sees everything; 'scoped' mode needs a scope value and every set scope must allow
    the row; no mode at all (setting missing) sees nothing: fail closed."""
    parts = []
    for scope, fn in _KEY_FN.items():
        cond = RLS[scope].get(table, "false")
        parts.append(f"({fn} IS NULL OR ({cond}))")
    any_set = " OR ".join(f"{fn} IS NOT NULL" for fn in _KEY_FN.values())
    return f"rls.mode() = 'all' OR (rls.mode() = 'scoped' AND ({any_set}) AND {' AND '.join(parts)})"


def security_sql() -> str:
    out = [FUNCTIONS, TRIGGERS]
    for t in TABLES:
        e = policy_expr(t)
        out.append(f"DROP POLICY IF EXISTS scope ON {t};\n"
                   f"CREATE POLICY scope ON {t} FOR ALL TO company_api USING ({e}) WITH CHECK ({e});")
    # an agent can only see/replay its own idempotency records
    out.append("DROP POLICY IF EXISTS own_keys ON idempotency_keys;\n"
               "CREATE POLICY own_keys ON idempotency_keys FOR ALL TO company_api "
               "USING (rls.actor() IS NOT NULL AND left(key, length(rls.actor()) + 1) = rls.actor() || ':') "
               "WITH CHECK (rls.actor() IS NOT NULL AND left(key, length(rls.actor()) + 1) = rls.actor() || ':');")
    # sign-ups only in unscoped mode (an agent acting for one customer cannot sign people up)
    out.append("DROP POLICY IF EXISTS unscoped_only ON signups;\n"
               "CREATE POLICY unscoped_only ON signups FOR ALL TO company_api "
               "USING (rls.mode() = 'all' AND rls.actor() IS NOT NULL) "
               "WITH CHECK (rls.mode() = 'all' AND rls.actor() IS NOT NULL);")
    for t in TABLES + SYSTEM_TABLES:
        out.append(f"ALTER TABLE {t} ENABLE ROW LEVEL SECURITY; ALTER TABLE {t} FORCE ROW LEVEL SECURITY;")
    return "\n".join(out)


GRANTS = """
REVOKE ALL ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO company_api, company_rls;
GRANT USAGE ON SCHEMA rls TO company_api, company_owner;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA rls FROM PUBLIC;
GRANT EXECUTE ON ALL FUNCTIONS IN SCHEMA rls TO company_api, company_owner;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO company_rls;
GRANT UPDATE ON payments, order_items TO company_rls;              -- row locks in the refund/return checks
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO company_api;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO company_api;
"""


def _parts(url: str):
    u = urlparse(url)
    return u.username, unquote(u.password or ""), (u.path or "/").lstrip("/")


def reset_sequences(conn):
    for t in TABLES:
        conn.execute(sql.SQL("SELECT setval(pg_get_serial_sequence({t}, 'id'), "
                             "COALESCE((SELECT max(id) FROM {ti}), 0) + 1, false)")
                     .format(t=sql.Literal(t), ti=sql.Identifier(t)))


def setup(app_url: str, admin_url: str, reset: bool = False, seed: bool = False) -> None:
    user, password, dbname = _parts(app_url)
    if user != "company_api" or not password or not dbname:
        raise SystemExit("COMPANY_DATABASE_URL must be postgresql://company_api:<password>@host:port/<db>")
    with psycopg.connect(admin_url, autocommit=True) as a:
        for role, attrs in (("company_owner", "NOLOGIN"), ("company_rls", "NOLOGIN BYPASSRLS")):
            if not a.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                a.execute(sql.SQL(f"CREATE ROLE {{}} {attrs}").format(sql.Identifier(role)))
        if not a.execute("SELECT 1 FROM pg_roles WHERE rolname = 'company_api'").fetchone():
            a.execute("CREATE ROLE company_api LOGIN")
        a.execute(sql.SQL("ALTER ROLE company_api LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS "
                          "NOINHERIT CONNECTION LIMIT 50 PASSWORD {}").format(sql.Literal(password)))
        exists = a.execute("SELECT 1 FROM pg_database WHERE datname = %s", (dbname,)).fetchone()
        if exists and reset:
            a.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(dbname)))
            exists = None
        if not exists:
            a.execute(sql.SQL("CREATE DATABASE {} OWNER company_owner").format(sql.Identifier(dbname)))
        a.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(dbname)))
        a.execute(sql.SQL("GRANT CONNECT, TEMPORARY ON DATABASE {} TO company_api").format(sql.Identifier(dbname)))

    db_admin = admin_url.rsplit("/", 1)[0] + "/" + dbname
    with psycopg.connect(db_admin, autocommit=False) as c:
        if not c.execute("SELECT to_regclass('public.customers')").fetchone()[0]:
            c.execute("CREATE SCHEMA IF NOT EXISTS rls AUTHORIZATION company_rls")
            c.execute("GRANT CREATE, USAGE ON SCHEMA public TO company_owner")
            c.execute("SET ROLE company_owner")
            c.execute((HERE / "schema_pg.sql").read_text().replace(
                "CREATE SCHEMA IF NOT EXISTS rls AUTHORIZATION company_rls;", ""))
            c.execute("RESET ROLE")
        c.execute(security_sql())
        for (fn,) in c.execute("SELECT p.oid::regprocedure::text FROM pg_proc p JOIN pg_namespace n "
                               "ON n.oid = p.pronamespace WHERE n.nspname = 'rls'").fetchall():
            c.execute(f"ALTER FUNCTION {fn} OWNER TO company_rls")
        c.execute(GRANTS)
        if seed:
            c.execute((HERE / "seed_pg.sql").read_text())
            reset_sequences(c)
        c.commit()


if __name__ == "__main__":
    import os
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).resolve().parent.parent / ".env")
    app_url = os.environ.get("COMPANY_DATABASE_URL", "")
    admin_url = os.environ.get("COMPANY_DB_ADMIN_URL", "postgresql:///postgres")
    setup(app_url, admin_url, reset="--reset" in sys.argv, seed="--seed" in sys.argv)
    print(f"database ready: {_parts(app_url)[2]}")
