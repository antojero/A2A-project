#!/bin/bash
# Open the official A2A Inspector (web UI) on the company agent, logged in as one partner.
#   ./partner_test/inspector.sh            -> as SUPPLIER (shows scoping + approvals)
#   ./partner_test/inspector.sh SUPPORT    -> STAFF, SUPPLIER, PAYGATE, SUPPORT, CHATGPT, GEMINI_CLI
# The Inspector listens on 127.0.0.1 only and prints a link with a one-time token.
# It speaks A2A 1.0 to the agent's main door. Ctrl+C stops it.
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BIN="$HOME/a2a-tools/dl/a2a-inspector"
WHO="${1:-SUPPLIER}"

[ -x "$BIN" ] || { echo "A2A Inspector missing at $BIN"; exit 1; }
URL=$(cat "$ROOT/data/public_url.txt" 2>/dev/null || echo http://localhost:8000)
# OAuth 2.0 client credentials, like a real partner. The token lasts 5 minutes: when the Inspector
# starts getting 401, stop it (Ctrl+C) and run this again for a fresh one.
KEY=$("$ROOT/.venv/bin/python" "$ROOT/partner_test/oauth_token.py" "$WHO") || { echo "Could not get a token for $WHO"; exit 1; }

echo "Agent: $URL   logged in as: $WHO (OAuth token, valid 5 minutes)"
unset GEMINI_API_KEY GOOGLE_API_KEY      # no Inspector AI helper: you type the messages yourself
exec "$BIN" -a "$URL/.well-known/agent-card.json" --auth "Bearer $KEY" "${@:2}"
