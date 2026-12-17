"""A2A tasks saved in SQLite (data/agent.db), so a restart keeps everything,
including requests waiting for human approval. Separate from the company DB.

For several servers at once, point this at PostgreSQL instead; the operations
are the same (claim_pending is a single atomic UPDATE)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path

DB_PATH = Path(os.getenv("AGENT_DB_PATH", Path(__file__).parent.parent / "data" / "agent.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
  id       TEXT PRIMARY KEY,
  owner    TEXT NOT NULL,
  doc      TEXT NOT NULL,          -- the whole task as JSON
  pending  TEXT,                   -- JSON {"tool","args"} while waiting for approval, else NULL
  claimed  TEXT,                   -- same JSON while a decision is being carried out (crash recovery)
  updated  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_tasks_owner   ON tasks(owner);
CREATE INDEX IF NOT EXISTS ix_tasks_pending ON tasks(pending) WHERE pending IS NOT NULL;
"""


class TaskStore:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA busy_timeout = 5000")
        self._conn.executescript(SCHEMA)
        cols = {r[1] for r in self._conn.execute("PRAGMA table_info(tasks)")}
        if "claimed" not in cols:                                    # upgrade an older agent.db
            self._conn.execute("ALTER TABLE tasks ADD COLUMN claimed TEXT")
        self._mu = threading.Lock()        # one connection shared by worker threads
        self.recovered = self.recover_claimed()
        self.pruned = self.prune(int(os.getenv("TASK_RETENTION_DAYS", "90")))

    def _q(self, sql: str, args=()):
        with self._mu:
            return self._conn.execute(sql, args).fetchall()

    def _rowcount(self, sql: str, args=()) -> int:
        with self._mu:
            return self._conn.execute(sql, args).rowcount

    @staticmethod
    def _load(doc: str, pending: str | None) -> dict:
        t = json.loads(doc)
        if pending:
            t["pending"] = json.loads(pending)
        return t

    def save(self, t: dict):
        doc = {k: v for k, v in t.items() if k != "pending"}
        pending = json.dumps(t["pending"]) if t.get("pending") else None
        # saving a task means its decision (if any) is finished: clear "claimed"
        self._q("INSERT INTO tasks(id, owner, doc, pending, claimed, updated) VALUES (?,?,?,?,NULL,?) "
                "ON CONFLICT(id) DO UPDATE SET doc=excluded.doc, pending=excluded.pending, claimed=NULL, "
                "updated=excluded.updated",
                (t["id"], t["owner"], json.dumps(doc, default=str), pending, time.time()))

    def get(self, task_id: str) -> dict | None:
        rows = self._q("SELECT doc, pending FROM tasks WHERE id = ?", (task_id,))
        return self._load(*rows[0]) if rows else None

    def delete(self, task_id: str):
        self._q("DELETE FROM tasks WHERE id = ?", (task_id,))

    def by_owner(self, owner: str, limit: int = 100) -> list[dict]:
        rows = self._q("SELECT doc, pending FROM tasks WHERE owner = ? ORDER BY updated DESC LIMIT ?", (owner, limit))
        return [self._load(*r) for r in rows]

    def pending(self) -> list[dict]:
        rows = self._q("SELECT doc, pending FROM tasks WHERE pending IS NOT NULL ORDER BY updated")
        return [self._load(*r) for r in rows]

    def claim_pending(self, task_id: str) -> bool:
        """Atomically take a task out of the approval queue. Only one caller can win,
        even with several servers sharing the database. The request is MOVED to
        "claimed" (not deleted) until the outcome is saved, so a crash can't lose it."""
        return self._rowcount("UPDATE tasks SET claimed = pending, pending = NULL, updated = ? "
                              "WHERE id = ? AND pending IS NOT NULL", (time.time(), task_id)) == 1

    def recover_claimed(self) -> int:
        """On startup: decisions that were interrupted (crash, reboot) go back into the queue.
        Re-approving is safe: the idempotency key stops a second order/refund."""
        return self._rowcount("UPDATE tasks SET pending = claimed, claimed = NULL "
                              "WHERE claimed IS NOT NULL AND pending IS NULL")

    def prune(self, days: int) -> int:
        """Delete finished tasks older than `days` (waiting ones are always kept). 0 = keep forever."""
        if days <= 0:
            return 0
        return self._rowcount("DELETE FROM tasks WHERE pending IS NULL AND claimed IS NULL AND updated < ?",
                              (time.time() - days * 86400,))
