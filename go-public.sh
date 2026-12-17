#!/bin/sh
# Start everything and make the agent public with a temporary Cloudflare tunnel.
# Gets a new https://....trycloudflare.com address, writes it into .env (PUBLIC_URL)
# so the Agent Card points partners to it, and restarts the servers.
#   ./go-public.sh          start / restart everything
#   ./go-public.sh stop     stop servers and tunnel
cd "$(dirname "$0")"

stop() {
  pkill -f "caffeinate -dims -w" 2>/dev/null
  pkill -f "cloudflared tunnel" 2>/dev/null
  pkill -f "start.sh" 2>/dev/null
  pkill -f "app.serve" 2>/dev/null
  pkill -f "uvicorn company_api" 2>/dev/null
  pkill -f "keycloak-.*/lib/quarkus-run.jar" 2>/dev/null
  pkill -f "scripts/keycloak.sh" 2>/dev/null
  sleep 1.5
}

wait_up() {
  for i in $(seq 1 180); do
    curl -s localhost:8000/healthz >/dev/null && curl -s 127.0.0.1:8002/healthz >/dev/null \
      && curl -s localhost:8001/healthz >/dev/null \
      && curl -s 127.0.0.1:9180/health/ready | grep -q '"UP"' && return 0
    sleep 0.5
  done
  echo "servers did not start; see data/server.log"; exit 1
}

stop
if [ "$1" = "stop" ]; then
  # the tunnel address is dead now: point the Agent Card back to this Mac
  sed -i '' "s#^PUBLIC_URL=.*#PUBLIC_URL=http://localhost:8000#" .env
  rm -f data/public_url.txt
  echo "stopped"; exit 0
fi

: > data/tunnel.log
nohup cloudflared tunnel --no-autoupdate --url http://localhost:8000 > data/tunnel.log 2>&1 &
for i in $(seq 1 60); do grep -q "Registered tunnel connection" data/tunnel.log && break; sleep 1; done
URL=$(grep -o 'https://[a-z0-9-]*\.trycloudflare\.com' data/tunnel.log | head -1)
[ -z "$URL" ] && { echo "tunnel failed; see data/tunnel.log"; exit 1; }
echo "$URL" > data/public_url.txt
if grep -q '^PUBLIC_URL=' .env; then sed -i '' "s#^PUBLIC_URL=.*#PUBLIC_URL=$URL#" .env; else echo "PUBLIC_URL=$URL" >> .env; fi

nohup ./start.sh > data/server.log 2>&1 &
SERVERS=$!
wait_up
# keep the Mac awake for as long as the servers run (-s needs the Mac plugged in)
nohup caffeinate -dims -w "$SERVERS" >/dev/null 2>&1 &

echo "Waiting for the new address to go live..."
H=${URL#https://}
for i in $(seq 1 30); do [ -n "$(dig +short @1.1.1.1 "$H")" ] && break; sleep 2; done
sleep 15
CODE=$(curl -s -o /dev/null -w '%{http_code}' -m 10 --resolve "$H:443:$(dig +short @1.1.1.1 "$H" | head -1)" "$URL/.well-known/agent-card.json")
echo ""
echo "Agent is public:   $URL"
echo "Agent Card:        $URL/.well-known/agent-card.json   (check: HTTP $CODE)"
echo "Admin (this Mac):  http://127.0.0.1:8002"
echo "Mac kept awake while the agent runs (keep it plugged in)."
echo "Give each partner the address above plus ONLY its own OAuth client id + secret (secrets/oauth_clients.txt)."
