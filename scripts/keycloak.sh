#!/bin/bash
# Keycloak (OAuth2 / OpenID Connect) for partner agents, on this Mac.
#   ./scripts/keycloak.sh          start (foreground; start.sh runs it in the background)
# Listens on 127.0.0.1:8180 only: the admin console is never public. Partners get tokens
# through the agent's public /oauth/token door, which forwards ONLY token requests.
# Data lives in the PostgreSQL database "keycloak" (its own login, not the company data).
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
KC_HOME="${KEYCLOAK_HOME:-$HOME/a2a-tools/keycloak-26.8.2}"
export JAVA_HOME="${JAVA_HOME:-/opt/homebrew/opt/openjdk@21}"
env_get() { grep "^$1=" "$ROOT/.env" | cut -d= -f2-; }

export KC_DB=postgres
export KC_DB_URL="jdbc:postgresql://localhost:5432/keycloak"
export KC_DB_USERNAME=keycloak
export KC_DB_PASSWORD="$(env_get KEYCLOAK_DB_PASSWORD)"
export KC_HTTP_ENABLED=true
export KC_HTTP_HOST=127.0.0.1
export KC_HTTP_PORT=8180
export KC_HTTP_MANAGEMENT_PORT=9180
export KC_HOSTNAME="http://localhost:8180"      # token issuer; partners never call it directly
export KC_HEALTH_ENABLED=true
export KC_LOG_LEVEL=warn
# temporary admin, used only by scripts/keycloak_setup.py (password in .env, never printed)
export KC_BOOTSTRAP_ADMIN_USERNAME=kcadmin
export KC_BOOTSTRAP_ADMIN_PASSWORD="$(env_get KEYCLOAK_ADMIN_PASSWORD)"

[ -x "$KC_HOME/bin/kc.sh" ] || { echo "Keycloak not found at $KC_HOME"; exit 1; }
exec "$KC_HOME/bin/kc.sh" start
