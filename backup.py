"""Safe backup while the servers are running, verified, keeping the newest 14.

  * Company data (PostgreSQL): pg_dump custom format -> company_a2a.dump, then checked with
    pg_restore --list. Runs as the admin login (COMPANY_DB_ADMIN_URL), because the API's own
    login cannot see rows outside a scope (row-level security), so it could never make a full copy.
  * Agent tasks (SQLite data/agent.db): SQLite online backup + integrity check (NOT `cp`).

  .venv/bin/python backup.py
Restore company data into an EMPTY database:
  pg_restore --clean --if-exists -d company_a2a backups/<date>/company_a2a.dump
On a server, run it daily from cron:
  0 2 * * *  cd /srv/a2a && .venv/bin/python backup.py >> backups/backup.log 2>&1
"""
import glob
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
KEEP = 14
load_dotenv(ROOT / ".env")


def _pg_tool(name: str, server_major: int) -> str:
    """A pg_dump/pg_restore at least as new as the server (older ones refuse to dump)."""
    dirs = [os.getenv("PG_BIN", "")] + sorted(glob.glob("/opt/homebrew/opt/postgresql@*/bin"), reverse=True) + \
        os.environ.get("PATH", "").split(":")
    for d in dirs:
        exe = Path(d) / name
        if d and exe.exists():
            out = subprocess.run([str(exe), "--version"], capture_output=True, text=True).stdout
            m = re.search(r"\b(\d+)\.\d+", out)           # "pg_dump (PostgreSQL) 18.1 (Homebrew)"
            if m and int(m.group(1)) >= server_major:
                return str(exe)
    raise SystemExit(f"no {name} for PostgreSQL {server_major}+ found (set PG_BIN)")


def backup_postgres(dest: Path) -> bool:
    import psycopg
    app_url = os.environ.get("COMPANY_DATABASE_URL", "")
    if not app_url:
        print("skip company_a2a (COMPANY_DATABASE_URL not set)")
        return True
    dbname = app_url.rsplit("/", 1)[1]
    admin = os.environ.get("COMPANY_DB_ADMIN_URL", "postgresql:///postgres").rsplit("/", 1)[0] + "/" + dbname
    with psycopg.connect(admin) as c:
        major = int(c.execute("SHOW server_version_num").fetchone()[0]) // 10000
        customers = c.execute("SELECT count(*) FROM customers").fetchone()[0]
    out = dest / f"{dbname}.dump"
    subprocess.run([_pg_tool("pg_dump", major), "--format=custom", "--no-password", f"--file={out}", admin],
                   check=True)
    out.chmod(0o600)
    listing = subprocess.run([_pg_tool("pg_restore", major), "--list", str(out)],
                             capture_output=True, text=True, check=True).stdout
    ok = "TABLE DATA public customers" in listing and "POLICY public customers scope" in listing
    print(f"{dbname} -> {out}  ({out.stat().st_size // 1024} KB, {customers} customers)  "
          f"verified: {'ok' if ok else 'FAILED'}")
    return ok


def backup_sqlite(db: Path, dest: Path) -> bool:
    if not db.exists():
        print(f"skip {db.name} (not found)")
        return True
    src, out = sqlite3.connect(db), sqlite3.connect(dest / db.name)
    with out:
        src.backup(out)
    ok = out.execute("PRAGMA integrity_check").fetchone()[0]
    src.close(), out.close()
    (dest / db.name).chmod(0o600)
    print(f"{db.name} -> {dest / db.name}  integrity: {ok}")
    return ok == "ok"


def main() -> int:
    dest = ROOT / "backups" / time.strftime("%Y-%m-%d_%H%M")
    dest.mkdir(parents=True, exist_ok=True)
    good = backup_postgres(dest) and backup_sqlite(ROOT / "data" / "agent.db", dest)
    if not good:
        return 1
    old = sorted(p for p in (ROOT / "backups").iterdir() if p.is_dir())[:-KEEP]
    for p in old:
        shutil.rmtree(p)
    return 0


if __name__ == "__main__":
    sys.exit(main())
