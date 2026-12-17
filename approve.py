"""Review and approve waiting requests in one step.

  .venv/bin/python approve.py

It asks for your approver token (hidden while you paste), shows every waiting
request in plain words, and asks approve / deny / skip for each one.
Lost your token? Answer  n  to the first question and it makes a fresh one.
"""
import getpass
import os
import re
import secrets
import sys
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
ADMIN = "http://127.0.0.1:8002"
API = os.getenv("COMPANY_API_URL", "http://127.0.0.1:8001")


def new_owner_token() -> str:
    from app.approvers import _read, _write
    from app.keys import hash_key
    token = f"apr_{secrets.token_urlsafe(32)}"
    _write([p for p in _read() if p[0] != "owner"] + [("owner", hash_key(token))])
    print("\nYour NEW approver token (the old one no longer works). Save it in your password manager now:\n")
    print("   " + token + "\n")
    input("Press Enter once you have saved it... ")
    return token


def names() -> dict[int, str]:
    """Product names for readable summaries (local Company API)."""
    try:
        r = httpx.get(f"{API}/api/products", params={"limit": 200}, timeout=5,
                      headers={"Authorization": f"Bearer {os.getenv('COMPANY_API_TOKEN', '')}",
                               "X-Acting-Agent": "approve-tool"})
        return {p["id"]: p["name"] for p in r.json()["rows"]}
    except Exception:
        return {}


def describe(item: dict, product: dict[int, str]) -> str:
    a, tool = item["args"], item["tool"]
    lines = [f"From:    {item['owner']}   (submitted {item['submitted'].replace('T', ' ').rstrip('Z')} UTC"
             + (f", sent {item['submissions']} times" if item.get("submissions", 1) > 1 else "") + ")"]
    if tool == "create_purchase_order":
        total = 0
        lines.append(f"Wants:   a purchase order from supplier {a.get('supplier_id')} into warehouse {a['warehouse_id']}")
        for it in a["items"]:
            cost = it["qty"] * it["unit_cost"]
            total += cost
            lines.append(f"           {it['qty']:>4} x {product.get(it['product_id'], 'product ' + str(it['product_id']))}"
                         f" @ {it['unit_cost']:g} = {cost:g}")
        lines.append(f"         total {total:g}")
    elif tool == "refund_payment":
        lines.append(f"Wants:   refund {a['amount']:g} on payment {a['payment_id']}  (reason: {a['reason']})")
    else:
        lines.append(f"Wants:   {tool} {a}")
    return "\n".join(lines)


def main():
    try:
        httpx.get(f"{ADMIN}/healthz", timeout=3).raise_for_status()
    except Exception:
        sys.exit("The agent isn't running. Start it first:  ./go-public.sh   (or ./start.sh)")

    have = ""
    while have not in ("y", "n"):
        have = input("Do you have your approver token saved? [y/n]: ").strip().lower()[:1]
    if have == "n":
        token = new_owner_token()
    else:
        token = getpass.getpass("Paste your token and press Enter (it stays hidden, that's normal): ").strip()
    h = {"X-Admin-Token": token}
    r = httpx.get(f"{ADMIN}/admin/pending", headers=h, timeout=10)
    if r.status_code == 401:
        sys.exit("That token isn't valid. Run again and answer  n  to make a fresh one.")
    r.raise_for_status()
    waiting = r.json()
    if not waiting:
        print("Nothing is waiting for approval.")
        return
    product = names()
    print(f"\n{len(waiting)} request(s) waiting.\n")
    for i, item in enumerate(waiting, 1):
        print(f"--- {i} of {len(waiting)} ------------------------------------------")
        print(describe(item, product))
        ans = ""
        while ans not in ("a", "d", "s"):
            ans = input("Approve, Deny or Skip? [a/d/s]: ").strip().lower()[:1]
        if ans == "s":
            print("Skipped (still waiting).\n")
            continue
        res = httpx.post(f"{ADMIN}/admin/tasks/{item['id']}/{'approve' if ans == 'a' else 'deny'}",
                         headers=h, timeout=60)
        if res.status_code != 200:
            print(f"Could not record that: HTTP {res.status_code} {res.text}\n")
            continue
        t = res.json()
        state = t["status"]["state"].replace("TASK_STATE_", "")
        msg = " ".join(p.get("text", "") for p in t["status"]["message"]["parts"])
        print(f"Result:  {state}  {msg}")
        for art in t.get("artifacts", []):
            for part in art.get("parts", []):
                for row in part.get("data", {}).get("rows", []):
                    label = "purchase order" if item["tool"] == "create_purchase_order" else "record"
                    print(f"         created {label} #{row.get('id')}")
        print()


if __name__ == "__main__":
    main()
