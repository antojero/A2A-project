#!/bin/bash
# Talk to the company agent from Google Gemini CLI, over A2A.
#   ./partner_test/gemini_cli.sh                 -> interactive chat
#   ./partner_test/gemini_cli.sh "question"      -> one question, one answer
#
# Gemini CLI speaks A2A 0.3, so it uses the agent's /v03 door (same rules as 1.0).
# It logs in as the read-only "gemini-cli" identity (permissions.yaml).
# Gemini CLI's own AI uses GEMINI_API_KEY from .env (same free quota as the agent).
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TOOLS="$HOME/a2a-tools"
GEMINI="$TOOLS/gemini/node_modules/.bin/gemini"
WS="$TOOLS/gemini-workspace"          # folder Gemini CLI works in (empty)
export GEMINI_CLI_HOME="$TOOLS/gemini-home"   # Gemini CLI's own settings: keeps ~/.gemini untouched
CONF="$GEMINI_CLI_HOME/.gemini"

[ -x "$GEMINI" ] || { echo "Gemini CLI missing: npm install --prefix $TOOLS/gemini @google/gemini-cli"; exit 1; }
URL=$(cat "$ROOT/data/public_url.txt" 2>/dev/null || echo http://localhost:8000)

# Login: OAuth 2.0 client credentials. Gemini CLI runs oauth_token.py to get a fresh 5-minute token
# (and again after a 401). The client secret stays in secrets/oauth_clients.txt, never in the agent file.
export GEMINI_API_KEY=$(grep '^GEMINI_API_KEY=' "$ROOT/.env" | cut -d= -f2-)
grep -q '^gemini-cli=' "$ROOT/secrets/oauth_clients.txt" || { echo "No gemini-cli OAuth client (run scripts/keycloak_setup.py)"; exit 1; }

mkdir -p "$WS" "$CONF/agents"
cat > "$CONF/agents/company-agent.md" <<EOF
---
kind: remote
name: company_agent
agent_card_url: $URL/v03/.well-known/agent-card.json
auth:
  type: http
  scheme: Bearer
  token: '!$ROOT/.venv/bin/python $ROOT/partner_test/oauth_token.py GEMINI_CLI'
---
EOF
cat > "$CONF/settings.json" <<'EOF'
{ "security": { "auth": { "selectedType": "gemini-api-key" } } }
EOF

# Gemini CLI asks before calling any remote agent; one-question mode cannot ask, so it would
# refuse. This rule allows ONLY calls to company_agent (nothing else, no shell, no file writes).
mkdir -p "$CONF/policies"
cat > "$CONF/policies/company-agent.toml" <<'EOF'
[[rule]]
toolName = "company_agent"
decision = "allow"
priority = 100
EOF

echo "Company agent: $URL  (A2A 0.3 door: /v03, identity: gemini-cli via OAuth, read-only + sign-up)"
cd "$WS"
export GEMINI_CLI_TRUST_WORKSPACE=true   # empty folder made by this script
if [ $# -gt 0 ]; then
  exec "$GEMINI" ${GEMINI_CLI_MODEL:+-m "$GEMINI_CLI_MODEL"} -p "$*"
else
  exec "$GEMINI" ${GEMINI_CLI_MODEL:+-m "$GEMINI_CLI_MODEL"}
fi
