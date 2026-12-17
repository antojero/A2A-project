"""Readable view of data/audit.jsonl: who did what, and was it allowed.

  .venv/bin/python partner_test/audit.py              # last 30 entries
  .venv/bin/python partner_test/audit.py 100          # last 100
  .venv/bin/python partner_test/audit.py denied       # only blocked attempts
  .venv/bin/python partner_test/audit.py supplier     # only one partner (any part of its name)
"""
import json
import sys
import time
from pathlib import Path

LOG = Path(__file__).resolve().parent.parent / "data" / "audit.jsonl"
args = sys.argv[1:]
n = next((int(a) for a in args if a.isdigit()), 30)
words = [a.lower() for a in args if not a.isdigit()]

rows = [json.loads(l) for l in LOG.read_text().splitlines() if l.strip()]
if "denied" in words:
    rows = [r for r in rows if not r["decision"].startswith(("allowed", "pending"))]
    words.remove("denied")
for w in words:
    rows = [r for r in rows if w in r["agent"].lower()]

ICON = {"allowed": "OK  ", "denied": "DENY", "invalid": "BAD ", "pending_approval": "WAIT", "error": "ERR "}
print(f"{'time':19}  {'':4}  {'agent':22} {'action':26} params -> result")
for r in rows[-n:]:
    when = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(r["ts"]))
    icon = next((v for k, v in ICON.items() if r["decision"].startswith(k)), r["decision"][:4])
    params = json.dumps(r["params"])[:60]
    result = r["result"][:70].replace("\n", " ")
    if "by " in r["decision"]:                       # "allowed (approved by owner)" / "denied by owner"
        result = "[" + r["decision"].split("(")[-1].rstrip(")") + "] " + result
    print(f"{when}  {icon}  {r['agent']:22} {r['action']:26} {params} -> {result}")
total = len(rows)
print(f"\n{min(n, total)} of {total} matching entries shown.")
