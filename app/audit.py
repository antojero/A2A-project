"""Audit log: who, what tool, params, allowed/denied, result. Append-only JSONL."""
import json
import os
import threading
import time
from pathlib import Path

AUDIT_PATH = Path(os.getenv("AUDIT_PATH", Path(__file__).parent.parent / "data" / "audit.jsonl"))
_lock = threading.Lock()


SECRET_PARAMS = {"code"}           # one-time codes are never written to the audit log


def log(agent_id: str, action: str, params: dict, decision: str, result: str = "", task_id: str = ""):
    AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
    rec = {"ts": time.time(), "agent": agent_id, "task": task_id, "action": action,
           "params": {k: ("[redacted]" if k in SECRET_PARAMS else v) for k, v in (params or {}).items()}, "decision": decision, "result": result[:500]}
    with _lock, AUDIT_PATH.open("a") as f:
        f.write(json.dumps(rec, default=str) + "\n")
