"""Manage approvers: each person gets their own token; .env stores only its hash.

  python -m app.approvers add maria      # prints maria's token once, saves hash to .env
  python -m app.approvers remove maria   # her token stops working after a restart
  python -m app.approvers list
"""
import re
import secrets
import sys
from pathlib import Path

from .keys import hash_key

ENV = Path(__file__).resolve().parent.parent / ".env"


def _read() -> list[tuple[str, str]]:
    m = re.search(r"^APPROVERS=(.*)$", ENV.read_text(), re.M)
    pairs = [x.strip().partition(":") for x in (m.group(1) if m else "").split(",") if ":" in x]
    return [(n, d) for n, _, d in pairs]


def _write(pairs: list[tuple[str, str]]):
    line = "APPROVERS=" + ",".join(f"{n}:{d}" for n, d in pairs)
    text = ENV.read_text()
    text = re.sub(r"^APPROVERS=.*$", line, text, flags=re.M) if re.search(r"^APPROVERS=", text, re.M) \
        else text.rstrip("\n") + "\n" + line + "\n"
    ENV.write_text(text)


if __name__ == "__main__":
    cmd, name = (sys.argv[1:] + ["", ""])[:2]
    pairs = _read()
    if cmd == "add" and re.fullmatch(r"[a-z0-9_.-]{2,32}", name or ""):
        token = f"apr_{secrets.token_urlsafe(32)}"
        _write([p for p in pairs if p[0] != name] + [(name, hash_key(token))])
        print(f"Token for {name} (shown once; give it only to {name}):\n{token}\nRestart the agent to apply.")
    elif cmd == "remove" and name:
        _write([p for p in pairs if p[0] != name])
        print(f"Removed {name}. Restart the agent to apply.")
    elif cmd == "list":
        print("\n".join(n for n, _ in pairs) or "(no approvers)")
    else:
        print(__doc__)
