# Deploying the Company A2A Agent to a server

For whoever runs the server. Takes about 30 minutes. Result: the agent at `https://<your domain>`,
with automatic HTTPS, PostgreSQL with row-level security, and Keycloak (OAuth 2.0).

## What you need
- A Linux server (Ubuntu 24.04, 2 vCPU / 4 GB RAM; for example a Hetzner CX22 or DigitalOcean 4 GB droplet).
- A domain or subdomain, e.g. `agent.yourcompany.com`, with a DNS **A record** pointing at the server's IP.
- Docker with the compose plugin on the server (`curl -fsSL https://get.docker.com | sh`).
- Firewall: open only 22 (SSH), 80 and 443. Nothing else.

## 1. Copy the project and create `.env`
```bash
git clone <your private repo> /srv/a2a && cd /srv/a2a      # or rsync, WITHOUT .env, secrets/, data/
cp .env.example .env && chmod 600 .env
```
Fill in `.env`. Generate every secret with
`python3 -c 'import secrets;print(secrets.token_urlsafe(32))'`:

| Setting | Value |
|---|---|
| `DOMAIN` | `agent.yourcompany.com` |
| `PUBLIC_URL` | `https://agent.yourcompany.com` |
| `POSTGRES_PASSWORD`, `COMPANY_DB_PASSWORD`, `KEYCLOAK_DB_PASSWORD`, `KEYCLOAK_ADMIN_PASSWORD` | new random values |
| `COMPANY_API_TOKEN`, `SIGNUP_CODE_SECRET` | new random values |
| `GEMINI_API_KEY` | a **paid** (billing-enabled) key: free-tier data may be used by Google |
| `MAIL_MODE=smtp` + `SMTP_*`, `MAIL_FROM` | your email provider (see `company_api/mailer.py`) |
| `APPROVERS` | empty for now (step 4) |

## 2. Start
```bash
docker compose up -d --build
docker compose ps        # every service "healthy"; migrate and keycloak-setup "exited (0)"
```
Order: Postgres → `migrate` (roles, database, row-level security) → Keycloak → `keycloak-setup`
(the realm plus one OAuth client per partner, written to `./secrets/oauth_clients.txt`, chmod 600)
→ Company API → agent → Caddy, which gets the HTTPS certificate automatically.

## 3. Move the existing data (once)
On the Mac: `.venv/bin/python backup.py`, then copy `backups/<date>/company_a2a.dump` to the server:
```bash
docker compose exec -T postgres pg_restore -U postgres --clean --if-exists -d company_a2a < company_a2a.dump
docker compose exec -T postgres psql -U postgres -d company_a2a -c "select count(*) from customers"
```

## 4. Approvers and partners
```bash
docker compose exec agent python -m app.approvers add <name>   # prints that person's token once
```
- Give each partner the agent address plus ONLY its own line from `secrets/oauth_clients.txt`
  (client id + secret), through a private channel such as a password manager share. Never by email or chat.
- New partner: add it to `permissions.yaml`, then `docker compose up -d --build agent && docker compose run --rm keycloak-setup`.
- Leaked secret: `docker compose run --rm keycloak-setup python scripts/keycloak_setup.py --rotate <partner>`.
- Approvals run on the server only: `ssh` in, then `docker compose exec -it agent python approve.py`
  (admin is published on the server's 127.0.0.1:8002 only).

## 5. Check from outside
```bash
curl -s https://agent.yourcompany.com/.well-known/agent-card.json | head -c 200   # 200, the card
curl -s -o /dev/null -w "%{http_code}\n" https://agent.yourcompany.com/admin/pending   # 404
```
Then run the partner simulator from any machine that has the secrets:
`python partner_test/run_partner_tests.py https://agent.yourcompany.com`

## 6. Daily backups (on the server)
```bash
crontab -e
0 2 * * * cd /srv/a2a && docker compose exec -T postgres pg_dump -U postgres -Fc company_a2a > backups/company_$(date +\%F).dump && find backups -name 'company_*.dump' -mtime +14 -delete
```
Copy backups off the server too (for example to object storage). Test a restore once a month.

## Not covered by this stack yet
- Approver sign-in through Keycloak (SSO + MFA) instead of approver tokens.
- Central logs and alerts (for example Grafana Loki or a hosted log service).
- Redis for rate limits if you run more than one agent container.
