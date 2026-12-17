"""One-time move of the company data from SQLite (data/company.db) to PostgreSQL.

  python -m company_api.migrate_sqlite [path/to/company.db]

Creates the database if needed (company_api/db_setup.py), copies every row of every table
(ids kept), resets the id counters, then VERIFIES: same row count and same ids per table,
and no row pointing at a missing record. Refuses to run if the target already has data.
The SQLite file is not changed (keep it as a backup).
"""
from __future__ import annotations

import datetime as dt
import json
import os
import sqlite3
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg import sql
from psycopg.types.json import Jsonb

from .db_setup import SYSTEM_TABLES, TABLES, reset_sequences, setup

ROOT = Path(__file__).resolve().parent.parent


def _convert(table: str, col: str, v):
    if v is None:
        return None
    if table == "signups" and col in ("expires_at", "created_at") and isinstance(v, (int, float)):
        return dt.datetime.fromtimestamp(v, dt.timezone.utc)
    if table == "idempotency_keys" and col == "response":
        return Jsonb(json.loads(v))
    return v


def main(src: Path) -> None:
    load_dotenv(ROOT / ".env")
    app_url = os.environ["COMPANY_DATABASE_URL"]
    admin_url = os.environ.get("COMPANY_DB_ADMIN_URL", "postgresql:///postgres")
    dbname = app_url.rsplit("/", 1)[1]
    setup(app_url, admin_url)

    s = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
    s.row_factory = sqlite3.Row
    with psycopg.connect(admin_url.rsplit("/", 1)[0] + "/" + dbname) as pg:
        if pg.execute("SELECT count(*) FROM customers").fetchone()[0]:
            raise SystemExit("target database already has data: refusing to overwrite")
        pg.execute("SET TIME ZONE 'UTC'")                       # SQLite CURRENT_TIMESTAMP values are UTC
        pg.execute("SET session_replication_role = replica")    # bulk copy: checks run after, below
        pg_cols = {t: [r[0] for r in pg.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_schema='public' AND table_name=%s",
            (t,))] for t in TABLES + SYSTEM_TABLES}
        copied = {}
        for t in TABLES + SYSTEM_TABLES:
            if not s.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone():
                copied[t] = 0
                continue
            rows = s.execute(f"SELECT * FROM {t}").fetchall()
            cols = [c for c in rows[0].keys() if c in pg_cols[t]] if rows else []
            if rows:
                q = sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                    sql.Identifier(t), sql.SQL(", ").join(map(sql.Identifier, cols)),
                    sql.SQL(", ").join(sql.Placeholder() * len(cols)))
                with pg.cursor() as cur:
                    cur.executemany(q, [[_convert(t, c, r[c]) for c in cols] for r in rows])
            copied[t] = len(rows)
        pg.execute("SET session_replication_role = DEFAULT")
        reset_sequences(pg)

        # ---- verify ----
        problems = []
        for t in TABLES:
            if not copied[t]:
                continue
            a = s.execute(f"SELECT count(*), coalesce(sum(id), 0) FROM {t}").fetchone()
            b = pg.execute(sql.SQL("SELECT count(*), coalesce(sum(id), 0) FROM {}").format(sql.Identifier(t))).fetchone()
            if tuple(a) != (b[0], int(b[1])):
                problems.append(f"{t}: sqlite {tuple(a)} vs postgres {tuple(b)}")
        fks = pg.execute("""
            SELECT c.conrelid::regclass::text, a.attname, c.confrelid::regclass::text, af.attname
            FROM pg_constraint c
            JOIN pg_attribute a  ON a.attrelid = c.conrelid  AND a.attnum = c.conkey[1]
            JOIN pg_attribute af ON af.attrelid = c.confrelid AND af.attnum = c.confkey[1]
            WHERE c.contype = 'f' AND c.connamespace = 'public'::regnamespace""").fetchall()
        for child, col, parent, pcol in fks:
            n = pg.execute(sql.SQL("SELECT count(*) FROM {} x WHERE x.{} IS NOT NULL AND NOT EXISTS "
                                   "(SELECT 1 FROM {} p WHERE p.{} = x.{})").format(
                sql.Identifier(child), sql.Identifier(col), sql.Identifier(parent), sql.Identifier(pcol),
                sql.Identifier(col))).fetchone()[0]
            if n:
                problems.append(f"{child}.{col}: {n} row(s) point at a missing {parent}")
        if problems:
            pg.rollback()
            raise SystemExit("NOT migrated (rolled back):\n  " + "\n  ".join(problems))
        pg.commit()
    print("migrated and verified:")
    for t, n in copied.items():
        print(f"  {t:22} {n}")


if __name__ == "__main__":
    main(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "data" / "company.db")
