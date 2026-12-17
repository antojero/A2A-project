"""PostgreSQL row-level security: the database refuses on its own, even if the API had a bug.
Every test connects as the API's real role (company_api), never as an admin."""
import os
import threading

import psycopg
import pytest
from psycopg.rows import dict_row

import conftest  # noqa: F401  (creates the test database)

URL = os.environ["COMPANY_DATABASE_URL"]


def run(settings: dict, sql: str, args=()):
    with psycopg.connect(URL, row_factory=dict_row) as c, c.transaction():
        for k, v in settings.items():
            c.execute("SELECT set_config(%s, %s, true)", (k, v))
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


ALL = {"app.mode": "all", "app.actor": "test"}


def test_no_scope_set_means_no_rows():                       # fail closed
    assert run({}, "SELECT count(*) AS n FROM customers")[0]["n"] == 0
    assert run({}, "SELECT count(*) AS n FROM payments")[0]["n"] == 0


def test_customer_scope_sees_only_its_own_rows():
    s = {"app.mode": "scoped", "app.actor": "t", "app.customer_id": "101"}
    assert {r["id"] for r in run(s, "SELECT id FROM customers")} == {101}
    assert {r["customer_id"] for r in run(s, "SELECT customer_id FROM orders")} == {101}
    assert run(s, "SELECT count(*) AS n FROM products")[0]["n"] == 0   # not part of a customer's scope


def test_scoped_write_outside_scope_is_refused_by_the_database():
    s = {"app.mode": "scoped", "app.actor": "t", "app.supplier_id": "1"}
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run(s, "INSERT INTO purchase_orders(supplier_id, warehouse_id) VALUES (2, 1)")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run(s, "UPDATE products SET supplier_id = 2 WHERE id = 1 RETURNING id")   # moving a row out


def test_scoped_update_cannot_touch_other_rows():
    s = {"app.mode": "scoped", "app.actor": "t", "app.supplier_id": "1"}
    assert run(s, "UPDATE products SET name = name WHERE supplier_id = 2 RETURNING id") == []


def test_idempotency_records_are_private_per_agent():
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run({**ALL, "app.actor": "agent-a"}, "INSERT INTO idempotency_keys(key, response) VALUES ('agent-b:x:1', '{}')")


def test_api_role_cannot_escape():
    me = run(ALL, "SELECT rolsuper, rolbypassrls, rolcreaterole FROM pg_roles WHERE rolname = current_user")[0]
    assert me == {"rolsuper": False, "rolbypassrls": False, "rolcreaterole": False}
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run({}, "SET ROLE company_owner")
    with pytest.raises(psycopg.errors.InsufficientPrivilege):
        run(ALL, "ALTER TABLE customers DISABLE ROW LEVEL SECURITY")


def test_two_refunds_at_the_same_moment_cannot_both_pass():
    # payment 4 is 90.00: each refund of 60 fits alone, both together do not
    results, gate = [], threading.Barrier(2)

    def refund():
        try:
            with psycopg.connect(URL) as c, c.transaction():
                c.execute("SELECT set_config('app.mode', 'all', true)")
                gate.wait()
                c.execute("INSERT INTO refunds(payment_id, amount, reason) VALUES (4, 60, 'race test')")
            results.append("ok")
        except psycopg.errors.CheckViolation:
            results.append("refused")

    threads = [threading.Thread(target=refund) for _ in range(2)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(results) == ["ok", "refused"]
