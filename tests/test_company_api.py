"""Company API: 20 tables, foreign keys, cross-row rules, scope, idempotency."""
import json

from conftest import company

SVC = {"Authorization": "Bearer svc-token-123", "X-Acting-Agent": "test"}


def h(scope=None, idem=None):
    out = dict(SVC)
    if scope:
        out["X-Scope"] = json.dumps(scope)
    if idem:
        out["Idempotency-Key"] = idem
    return out


def test_twenty_tables_exist():
    tables = company.get("/api/tables", headers=SVC).json()
    assert len(tables) == 20 and "idempotency_keys" not in tables


def test_service_token_required():
    assert company.get("/api/orders").status_code == 401
    assert company.get("/api/orders", headers={**SVC, "Authorization": "Bearer nope"}).status_code == 401


def test_foreign_key_is_enforced():
    r = company.post("/api/orders", json={"customer_id": 999}, headers=h(idem="fk-test-001"))
    assert r.status_code == 409 and "foreign key" in r.json()["detail"]


def test_cross_row_rules():
    # address 2 belongs to customer 102, not 101
    r = company.post("/api/orders", json={"customer_id": 101, "shipping_address_id": 2}, headers=h(idem="xrow-0001"))
    assert r.status_code == 422 and "another customer" in r.json()["detail"]
    # refunds cannot exceed the payment (payment 2 = 120)
    r = company.post("/api/refunds", json={"payment_id": 2, "amount": 500, "reason": "x"}, headers=h(idem="xrow-0002"))
    assert r.status_code == 422 and "exceed" in r.json()["detail"]
    # payment status cannot go backwards
    r = company.patch("/api/payments/1", json={"status": "pending"}, headers=h())
    assert r.status_code == 422


def test_scope_limits_reads_and_writes():
    rows = company.get("/api/payments", headers=h({"customer_id": 101})).json()["rows"]
    assert {r["order_id"] for r in rows} == {1, 3}
    assert company.get("/api/orders/2", headers=h({"customer_id": 101})).status_code == 404
    assert company.get("/api/employees", headers=h({"customer_id": 101})).status_code == 403   # fail closed
    r = company.post("/api/purchase_orders", json={"supplier_id": 2, "warehouse_id": 1,
                     "items": [{"product_id": 3, "qty": 1, "unit_cost": 15}]},
                     headers=h({"supplier_id": 1}, "scope-0001"))
    assert r.status_code == 403
    assert company.get("/api/purchase_orders", headers=h({"supplier_id": 2})).json()["rows"] == []  # rolled back


def test_purchase_order_with_items_is_atomic_and_idempotent():
    body = {"supplier_id": 1, "warehouse_id": 1, "items": [{"product_id": 1, "qty": 2, "unit_cost": 140},
                                                           {"product_id": 3, "qty": 1, "unit_cost": 15}]}
    r = company.post("/api/purchase_orders", json=body, headers=h(idem="atomic-001"))
    assert r.status_code == 422 and "not supplied by this supplier" in r.json()["detail"]   # product 3 is supplier 2
    before = len(company.get("/api/purchase_orders", headers=SVC).json()["rows"])
    body["items"] = body["items"][:1]
    a = company.post("/api/purchase_orders", json=body, headers=h(idem="atomic-002")).json()
    b = company.post("/api/purchase_orders", json=body, headers=h(idem="atomic-002")).json()
    assert a["id"] == b["id"] and b["idempotent_replay"] and len(a["items"]) == 1
    assert len(company.get("/api/purchase_orders", headers=SVC).json()["rows"]) == before + 1


def test_bad_input_rejected():
    assert company.get("/api/orders?password=1", headers=SVC).status_code == 422
    assert company.get("/api/no_such_table", headers=SVC).status_code == 404
    r = company.post("/api/customers", json={"name": "X", "email": 5}, headers=h(idem="badinput1"))
    assert r.status_code == 422
    assert company.post("/api/customers", json={"name": "X", "email": "x@y.z"}, headers=SVC).status_code == 400
