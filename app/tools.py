"""Layer 4: tool executor. Every call is re-checked against policy here, the
caller's scope comes from its identity (never from the AI), input is validated,
writes are idempotent, risky writes wait for approval, and output is masked.
Data comes from the Company API, which checks the scope a second time."""
from __future__ import annotations

import json
from pathlib import Path
from dataclasses import dataclass
from typing import Callable, Literal, Optional

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, create_model

from . import audit
from . import company_client
from .company_client import ApiRefused
from .policy import CallerContext, Policy


class Denied(Exception):
    pass


@dataclass
class PendingApproval:
    tool: str
    args: dict
    reason: str


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


Id = Optional[int]
Txt = Optional[str]

# ---------- read tools: one per table. name -> (table, description, {filter arg: type}) ----------
READS: dict[str, tuple[str, str, dict]] = {
    "list_categories":     ("categories", "Product categories.", {"parent_id": Id}),
    "list_suppliers":      ("suppliers", "Suppliers.", {"country": Txt}),
    "list_warehouses":     ("warehouses", "Warehouses.", {"code": Txt, "city": Txt}),
    "list_products":       ("products", "Products in the catalog.", {"sku": Txt, "category_id": Id, "supplier_id": Id}),
    "check_inventory":     ("inventory", "Stock per product and warehouse.", {"product_id": Id, "warehouse_id": Id}),
    "list_employees":      ("employees", "Employees.", {"role": Txt}),
    "get_customer":        ("customers", "Customers: look one up by id or email, or list them (no filter) in id order, `limit` per call; "
                                        "to count all customers, page with offset until fewer than limit come back.", {"id": Id, "email": Txt}),
    "list_addresses":      ("addresses", "Customer addresses.", {"customer_id": Id}),
    "list_coupons":        ("coupons", "Discount coupons.", {"code": Txt}),
    "list_orders":         ("orders", "Orders.", {"customer_id": Id, "status": Txt}),
    "list_order_items":    ("order_items", "Lines of orders.", {"order_id": Id, "customer_id": Id}),
    "list_payment_gateways": ("payment_gateways", "Payment gateways.", {"code": Txt}),
    "list_payments":       ("payments", "Payments.", {"order_id": Id, "customer_id": Id, "status": Txt}),
    "list_refunds":        ("refunds", "Refunds.", {"payment_id": Id, "status": Txt}),
    "list_invoices":       ("invoices", "Invoices.", {"order_id": Id, "number": Txt, "customer_id": Id}),
    "list_shipments":      ("shipments", "Shipments and tracking.", {"order_id": Id, "tracking_number": Txt,
                                                                    "customer_id": Id}),
    "list_returns":        ("returns", "Product returns.", {"order_item_id": Id, "status": Txt}),
    "list_purchase_orders": ("purchase_orders", "Purchase orders to suppliers.", {"supplier_id": Id, "status": Txt}),
    "list_purchase_order_items": ("purchase_order_items", "Lines of purchase orders.", {"purchase_order_id": Id}),
    "list_support_tickets": ("support_tickets", "Support tickets.", {"customer_id": Id, "status": Txt}),
}


def _read_model(name: str, fields: dict) -> type[_Args]:
    spec = {k: (t, Field(default=None)) for k, t in {"id": Id, **fields}.items()}
    spec["limit"] = (int, Field(default=20, ge=1, le=100, description="Rows per call (max 100)."))
    spec["offset"] = (int, Field(default=0, ge=0, le=1_000_000, description="Skip this many rows (paging)."))
    return create_model(name, __base__=_Args, **spec)


def _read_fn(table: str):
    def fn(a: _Args, scope: dict, caller: CallerContext, approved_by):
        filters = a.model_dump(exclude={"limit", "offset"})
        return company_client.api.list(table, filters, caller.agent_id, scope, limit=a.limit, offset=a.offset)
    return fn


# ---------- write tools ----------
class POItem(_Args):
    product_id: int = Field(gt=0)
    qty: int = Field(gt=0, le=10_000)
    unit_cost: float = Field(ge=0)


class CreatePurchaseOrder(_Args):
    warehouse_id: int = Field(gt=0)
    items: list[POItem] = Field(min_length=1, max_length=50)
    idempotency_key: str = Field(min_length=8, max_length=64)
    supplier_id: Optional[int] = Field(default=None, gt=0, description="Omit if you are the supplier.")


def pre_purchase_order(a: CreatePurchaseOrder, scope: dict, caller: CallerContext):
    """Runs BEFORE the approval queue (and again at execution), so reviewers only see valid orders."""
    if "supplier_id" in scope and a.supplier_id not in (None, scope["supplier_id"]):
        raise Denied("cannot create purchase orders for another supplier")
    supplier_id = scope.get("supplier_id", a.supplier_id)
    if supplier_id is None:
        raise Denied("supplier_id is required")
    api = company_client.api
    if not api.list("warehouses", {"id": a.warehouse_id}, caller.agent_id, {}):
        raise Denied(f"warehouse {a.warehouse_id} does not exist")
    for item in a.items:
        found = api.list("products", {"id": item.product_id}, caller.agent_id, scope)
        if not found or found[0]["supplier_id"] != supplier_id:
            raise Denied(f"product {item.product_id} is not supplied by supplier {supplier_id}")
    return a.model_copy(update={"supplier_id": supplier_id})   # the approver sees the real supplier


def t_create_purchase_order(a: CreatePurchaseOrder, scope: dict, caller: CallerContext, approved_by):
    supplier_id = scope.get("supplier_id", a.supplier_id)
    body = {"supplier_id": supplier_id, "warehouse_id": a.warehouse_id,
            "items": [i.model_dump() for i in a.items]}
    return [company_client.api.create("purchase_orders", body, caller.agent_id, scope, a.idempotency_key)]


class UpdatePaymentStatus(_Args):
    payment_id: int = Field(gt=0)
    status: Literal["authorized", "captured", "failed"]
    gateway_txn_id: Optional[str] = Field(default=None, max_length=64)


def t_update_payment_status(a: UpdatePaymentStatus, scope: dict, caller: CallerContext, approved_by):
    body = {"status": a.status}
    if a.gateway_txn_id:
        body["gateway_txn_id"] = a.gateway_txn_id
    return [company_client.api.update("payments", a.payment_id, body, caller.agent_id, scope)]


class UpdateOrderStatus(_Args):
    order_id: int = Field(gt=0)
    status: Literal["pending", "paid", "shipped", "delivered", "cancelled", "returned"]


def t_update_order_status(a: UpdateOrderStatus, scope: dict, caller: CallerContext, approved_by):
    return [company_client.api.update("orders", a.order_id, {"status": a.status}, caller.agent_id, scope)]


class CreateSupportTicket(_Args):
    subject: str = Field(min_length=3, max_length=200)
    body: str = Field(min_length=1, max_length=2000)
    idempotency_key: str = Field(min_length=8, max_length=64)
    customer_id: Optional[int] = Field(default=None, gt=0, description="Omit if acting for one customer.")
    order_id: Optional[int] = Field(default=None, gt=0)
    priority: Literal["low", "normal", "high", "urgent"] = "normal"


def t_create_support_ticket(a: CreateSupportTicket, scope: dict, caller: CallerContext, approved_by):
    if "customer_id" in scope and a.customer_id not in (None, scope["customer_id"]):
        raise Denied("cannot open tickets for another customer")
    customer_id = scope.get("customer_id", a.customer_id)
    if customer_id is None:
        raise Denied("customer_id is required")
    body = {"customer_id": customer_id, "subject": a.subject, "body": a.body, "priority": a.priority}
    if a.order_id:
        body["order_id"] = a.order_id
    return [company_client.api.create("support_tickets", body, caller.agent_id, scope, a.idempotency_key)]


class RequestReturn(_Args):
    order_item_id: int = Field(gt=0)
    qty: int = Field(gt=0, le=1000)
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=64)


def t_request_return(a: RequestReturn, scope: dict, caller: CallerContext, approved_by):
    body = {"order_item_id": a.order_item_id, "qty": a.qty, "reason": a.reason}
    return [company_client.api.create("returns", body, caller.agent_id, scope, a.idempotency_key)]


class RefundPayment(_Args):
    payment_id: int = Field(gt=0)
    amount: float = Field(gt=0, le=100_000)
    reason: str = Field(min_length=3, max_length=500)
    idempotency_key: str = Field(min_length=8, max_length=64)


def pre_refund(a: RefundPayment, scope: dict, caller: CallerContext):
    api = company_client.api
    pay = api.list("payments", {"id": a.payment_id}, caller.agent_id, scope)
    if not pay:
        raise Denied(f"payment {a.payment_id} not found")
    if pay[0]["status"] not in ("captured", "partially_refunded"):
        raise Denied(f"payment {a.payment_id} is {pay[0]['status']}, only captured payments can be refunded")
    done = sum(r["amount"] for r in api.list("refunds", {"payment_id": a.payment_id}, caller.agent_id, scope, limit=200)
               if r["status"] != "rejected")
    if a.amount + done > pay[0]["amount"]:
        raise Denied(f"refund too large: payment {pay[0]['amount']}, already refunded {done}")


def t_refund_payment(a: RefundPayment, scope: dict, caller: CallerContext, approved_by):
    body = {"payment_id": a.payment_id, "amount": a.amount, "reason": a.reason,
            "status": "approved", "approved_by": approved_by}
    return [company_client.api.create("refunds", body, caller.agent_id, scope, a.idempotency_key)]


@dataclass
class ToolSpec:
    model: type[_Args]
    fn: Callable
    description: str
    precheck: Optional[Callable] = None     # runs before approval; raise Denied to refuse early,
                                            # or return completed args so the approver sees exactly what will run


TOOLS: dict[str, ToolSpec] = {
    name: ToolSpec(_read_model(name, fields), _read_fn(table), desc)
    for name, (table, desc, fields) in READS.items()
}
TOOLS.update({
    "create_purchase_order": ToolSpec(CreatePurchaseOrder, t_create_purchase_order,
                                      "Create a purchase order with items. Needs a unique idempotency_key. "
                                      "May need human approval.", pre_purchase_order),
    "update_payment_status": ToolSpec(UpdatePaymentStatus, t_update_payment_status,
                                      "Move a payment to authorized, captured or failed."),
    "update_order_status": ToolSpec(UpdateOrderStatus, t_update_order_status, "Change an order's status."),
    "create_support_ticket": ToolSpec(CreateSupportTicket, t_create_support_ticket,
                                      "Open a support ticket. Needs a unique idempotency_key."),
    "request_return": ToolSpec(RequestReturn, t_request_return,
                               "Request a return for an order item. Needs a unique idempotency_key."),
    "refund_payment": ToolSpec(RefundPayment, t_refund_payment,
                               "Refund a payment. Needs a unique idempotency_key. Needs human approval.", pre_refund),
})


# ---------- company procedures + customer self sign-up ----------
_PROCEDURES = yaml.safe_load((Path(__file__).resolve().parent.parent / "procedures.yaml").read_text())


class CompanyProcedure(_Args):
    topic: Literal[tuple(_PROCEDURES["procedures"])]  # type: ignore[valid-type]


def t_company_procedure(a: CompanyProcedure, scope: dict, caller: CallerContext, approved_by):
    return [{"topic": a.topic, "text": _PROCEDURES["procedures"][a.topic]}]


class StartCustomerSignup(_Args):
    name: str = Field(min_length=2, max_length=100, description="The person's full name, as they gave it.")
    email: str = Field(min_length=6, max_length=254, description="The person's own email address, as they gave it.")
    phone: Optional[str] = Field(default=None, max_length=20, description="Only if the person gave one.")
    accept_terms: Literal[True] = Field(description="true ONLY after the person explicitly said they accept the "
                                                    "Terms of Service and Privacy Policy. Never assume it.")


def t_start_customer_signup(a: StartCustomerSignup, scope: dict, caller: CallerContext, approved_by):
    return [company_client.signup_start(a.model_dump(), caller.agent_id, scope)]


class VerifyCustomerSignup(_Args):
    email: str = Field(min_length=6, max_length=254)
    code: str = Field(pattern=r"^\d{6}$", description="The 6-digit code the person received by email.")


def t_verify_customer_signup(a: VerifyCustomerSignup, scope: dict, caller: CallerContext, approved_by):
    return [company_client.signup_verify(a.model_dump(), caller.agent_id, scope)]


TOOLS.update({
    "company_procedure": ToolSpec(CompanyProcedure, t_company_procedure,
                                  "Official company procedure text for a topic (how to create an account, returns, "
                                  "support, privacy). Quote it; do not invent procedures."),
    "start_customer_signup": ToolSpec(StartCustomerSignup, t_start_customer_signup,
                                      "Step 1 of opening a customer account: emails a 6-digit code to the person. "
                                      "First show the create_account procedure, collect name and email (phone "
                                      "optional) from the person, and get their explicit acceptance of the terms. "
                                      "Never make up any detail."),
    "verify_customer_signup": ToolSpec(VerifyCustomerSignup, t_verify_customer_signup,
                                       "Step 2: the person sends back the code from their email together with "
                                       "the email address; creates the account and returns the customer number."),
})


# ---------- masking ----------
def _mask(value) -> str:
    s = str(value)
    return "****" + s[-4:] if len(s) > 4 else "****"


def _shape(rows: list[dict], rule: dict, blocked: set[str]) -> list[dict]:
    allowed_cols = set(rule.get("columns", [])) or None
    masked = set(rule.get("mask", []))

    def one(r: dict) -> dict:
        out = {}
        for k, v in r.items():
            if k == "items" and isinstance(v, list):
                out[k] = [one(x) for x in v]
                continue
            if (allowed_cols is not None and k not in allowed_cols) or k in blocked:
                continue                                  # hidden column / egress block
            out[k] = _mask(v) if (k in masked and v is not None) else v
        return out
    return [one(r) for r in rows]


# ---------- the single entry point ----------
class Executor:
    def __init__(self, policy: Policy):
        self.policy = policy

    def allowed_tools(self, caller: CallerContext) -> list[str]:
        return [t for t in TOOLS if self.policy.rule(caller, t) is not None]

    def run(self, caller: CallerContext, tool: str, args: dict, task_id: str = "",
            approved_by: str | None = None) -> list[dict] | PendingApproval:
        params = dict(args or {})
        rule = self.policy.rule(caller, tool)               # re-check, every call
        if tool not in TOOLS or rule is None:
            audit.log(caller.agent_id, tool, params, "denied", "not permitted", task_id)
            raise Denied(f"tool '{tool}' is not permitted")

        scope = {}
        for key in rule.get("row_filter", []):
            if key not in caller.bound:                     # fail closed
                audit.log(caller.agent_id, tool, params, "denied", f"missing bound {key}", task_id)
                raise Denied("policy misconfigured")
            scope[key] = caller.bound[key]

        spec = TOOLS[tool]
        try:
            parsed = spec.model.model_validate(params)
        except ValidationError as e:
            audit.log(caller.agent_id, tool, params, "invalid", str(e), task_id)
            raise Denied(f"invalid arguments: {e.errors(include_url=False, include_context=False)}")

        if spec.precheck:                                   # business checks before anyone is asked
            try:
                parsed = spec.precheck(parsed, scope, caller) or parsed
            except (Denied, ApiRefused) as e:
                audit.log(caller.agent_id, tool, params, "denied", str(e), task_id)
                raise Denied(str(e))

        if rule.get("approval") and not approved_by:
            audit.log(caller.agent_id, tool, params, "pending_approval", "", task_id)
            return PendingApproval(tool, parsed.model_dump(), "This action needs human approval.")

        try:
            rows = spec.fn(parsed, scope, caller, approved_by)
        except (Denied, ApiRefused) as e:
            audit.log(caller.agent_id, tool, params, "denied", str(e), task_id)
            raise Denied(str(e))
        result = _shape(rows, rule, self.policy.blocked_fields(caller))
        audit.log(caller.agent_id, tool, params,
                  "allowed" + (f" (approved by {approved_by})" if approved_by else ""),
                  json.dumps(result, default=str), task_id)
        return result
