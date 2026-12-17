#!/bin/bash
# Starts everything (Ctrl+C, or killing this script, stops what it started):
#   PostgreSQL   must already run (Homebrew service)   company data + Keycloak data
#   Keycloak     127.0.0.1:8180  (OAuth tokens; admin console local only)
#   Company API  127.0.0.1:8001  (internal)
#   A2A agent    0.0.0.0:8000    (public: the only port to tunnel/expose)
#   Admin        127.0.0.1:8002  (approvals, this machine only)
cd "$(dirname "$0")"
mkdir -p data
PG_ISREADY=$(ls /opt/homebrew/opt/postgresql@*/bin/pg_isready 2>/dev/null | sort -V | tail -1)
"${PG_ISREADY:-pg_isready}" -q -h localhost -p 5432 || { echo "PostgreSQL is not running (brew services start postgresql@18)"; exit 1; }

KC=""
if ! curl -s -o /dev/null http://127.0.0.1:9180/health/ready; then
  ./scripts/keycloak.sh >> data/keycloak.log 2>&1 &
  KC=$!
  for i in $(seq 1 120); do curl -s http://127.0.0.1:9180/health/ready | grep -q '"UP"' && break; sleep 0.5; done
fi
curl -s http://127.0.0.1:9180/health/ready | grep -q '"UP"' || { echo "Keycloak did not start (see data/keycloak.log)"; kill $KC 2>/dev/null; exit 1; }

.venv/bin/uvicorn company_api.main:app --host 127.0.0.1 --port 8001 &
API=$!
.venv/bin/python -m app.serve &
AGENT=$!
trap 'kill $API $AGENT $KC 2>/dev/null; exit 0' INT TERM
wait
