"""Generate an API key for a caller. Prints the raw key (give it to the partner)
and the sha256 line for .env.

Usage: python -m app.keys SUPPLIER      (env names: STAFF, SUPPLIER, PAYGATE, SUPPORT)"""
import hashlib
import secrets
import sys


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


if __name__ == "__main__":
    name = (sys.argv[1] if len(sys.argv) > 1 else "AGENT").upper()
    key = f"a2a_{secrets.token_urlsafe(32)}"
    print(f"# raw key for the partner (store it now, it is not saved anywhere):\n{key}")
    print(f"# line for .env:\n{name}_KEY_SHA256={hash_key(key)}")
