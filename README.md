# Company A2A Agent (secure by code, not by AI)

Partner agents call the **agent** over A2A. The agent reads and writes data only through the
**Company API**, which owns the 20-table database. Permissions live in `permissions.yaml` and are
enforced in code at four points: before Gemini, at each tool call, in the API (scope), and in the
database (foreign keys, checks, triggers).

```
Partner agent --Bearer partner key--> A2A Agent :8000 (public)
   app/main.py     auth, rate limit, task ownership, approvals
   app/brain.py    Gemini sees ONLY the caller's allowed tools
   app/tools.py    re-check policy, validate, mask, audit
        |  Bearer service token + X-Acting-Agent + X-Scope {"customer_id":101}
        v
Company API :8001 (internal only)          company_api/main.py
   REST for all 20 tables, scope re-checked on every read/write, idempotent POSTs
        v
Database (company_api/schema.sql): 20 tables, FKs, CHECKs, cross-row triggers
```

## The 20 tables
| Area | Tables |
|---|---|
| Catalog & stock | categories, suppliers, warehouses, products, inventory |
| People | employees, customers, addresses |
| Sales | coupons, orders, order_items |
| Money | payment_gateways, payments, refunds, invoices |
| Fulfilment | shipments, returns |
| Purchasing | purchase_orders, purchase_order_items |
| Support | support_tickets |

Rules the database enforces itself: every link is a foreign key; an order ships only to its own
customer's address; a ticket's order belongs to its customer; purchase orders only hold that
supplier's products; refunds never exceed the payment; returns never exceed the quantity bought;
payment status only moves forward. Cards are stored as brand + last 4 digits only.

## Company API (internal)
For every table `T`:
```
GET    /api/tables              list tables and columns
GET    /api/T?col=value&limit=50&offset=0
GET    /api/T/{id}
POST   /api/T                   header Idempotency-Key required; orders and purchase_orders accept "items": [...]
PATCH  /api/T/{id}
DELETE /api/T/{id}
```
Headers: `Authorization: Bearer $COMPANY_API_TOKEN`, `X-Acting-Agent: <who>`, optional
`X-Scope: {"customer_id":101}` / `{"supplier_id":1}` / `{"gateway":"paygate"}`.
Never expose port 8001 to the internet; only the agent should call it.

## Agent tools (29)
20 read tools (one per table, e.g. `list_orders`, `check_inventory`) + 6 writes:
`create_purchase_order`, `update_order_status`, `update_payment_status`,
`create_support_ticket`, `request_return`, `refund_payment` (human approval).
Who can use which is in `permissions.yaml`.

## Run locally
Needs PostgreSQL (Homebrew `postgresql@18`) and Java 21 + Keycloak in `~/a2a-tools` (see scripts/keycloak.sh).
```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                              # fill in (chmod 600)
.venv/bin/python -m company_api.db_setup --seed   # database + roles + row-level security (new install)
.venv/bin/python -m company_api.migrate_sqlite    # OR: move old SQLite data (checks every table)
.venv/bin/python scripts/keycloak_setup.py        # realm + one OAuth client per partner
.venv/bin/pytest -q                               # 68 tests (fresh test database each run)
./start.sh     # Keycloak :8180, API :8001, admin :8002 (this Mac only), agent :8000 (public)
```

## Security layers (each one refuses on its own)
1. **Login: OAuth 2.0 (Keycloak).** A partner exchanges its client id + secret at `PUBLIC_URL/oauth/token`
   (client-credentials flow) for a 5-minute signed token. The agent checks the signature (RS256, Keycloak's
   keys), issuer, audience `company-agent`, and expiry on every request. The token's client id is the
   partner name in permissions.yaml. API keys only work where a caller lists `auth: [..., api_key]`.
2. **Policy** (permissions.yaml): tools, own-rows-only filters, columns, masks, human approval.
3. **Executor**: re-checks the policy on every tool call, validates input, masks output, writes the audit log.
4. **Company API**: service token, scope check on every query and write, idempotency.
5. **PostgreSQL row-level security**: each request runs in one transaction tagged with the caller's scope.
   The API's login `company_api` cannot bypass the policies. If the scope is missing, it sees **no** rows.
   Cross-row rules (refund limit, return quantity, payment status) are triggers that lock the row first.

## Make it public (temporary address, from your Mac)
`./go-public.sh` starts everything, opens a Cloudflare quick tunnel, writes the new address into
`.env` (`PUBLIC_URL`) so the Agent Card points to it, and prints it. `./go-public.sh stop` stops all.
The address changes each run: send partners the new one.

## Use it from ChatGPT (Custom GPT Action, over A2A)
ChatGPT calls the same A2A door with its own read-only key (`chatgpt-gpt` in permissions.yaml;
contact details masked, no writes). After each `./go-public.sh`:
1. `.venv/bin/python chatgpt/make_action.py` -> writes `chatgpt/openapi.json` with the current address.
2. ChatGPT -> Explore GPTs -> Create -> Configure: paste `chatgpt/instructions.txt` into Instructions;
   Actions -> Create new action -> paste `chatgpt/openapi.json`; Authentication: API Key, Bearer,
   key = the `CHATGPT=` line in secrets/partner_keys.txt. (Address changed? just replace the schema.)

## Talk to it from other A2A tools (free)
- **A2A Inspector** (official A2A test UI, speaks 1.0): `./partner_test/inspector.sh SUPPLIER`
  then open the printed `http://127.0.0.1:8080/?token=...` link. Any name from `secrets/partner_keys.txt` works.
  Binary: `~/a2a-tools/dl/a2a-inspector` (v1.0.0-alpha.2, checksum verified).
- **Gemini CLI** (Google's AI in Terminal, speaks A2A 0.3): `./partner_test/gemini_cli.sh "how many customers?"`
  or no argument for a chat. Identity `gemini-cli`: read-only, contacts masked (same as ChatGPT).
  Uses the agent's `/v03` door: format translation only (`app/compat_v03.py`), same rules and audit.
  Its own settings live in `~/a2a-tools/gemini-home` (not `~/.gemini`), with one policy rule that
  allows only calls to `company_agent`. Its AI uses the same free Gemini key: ~20 requests/day on
  some models, so set `GEMINI_CLI_MODEL=gemini-3.5-flash-lite`.

## Customer sign-up (open an account through any agent)
Ask any permitted agent "how do I create an account?". It answers from `procedures.yaml` (edit that
text to your real policies). Then:
1. `start_customer_signup` (name, email, optional phone, terms accepted): a 6-digit code is emailed.
2. `verify_customer_signup` (email + code): the customer is created and the number returned.

Rules (company_api/signup.py): no account without the emailed code (proves the email is theirs);
entering the code is the binding acceptance of the terms (an AI in between cannot accept for the
person); code valid 10 min, 5 tries, stored only as an HMAC (`SIGNUP_CODE_SECRET` in .env); same
answer whether or not the email already has an account; 3 starts per email per hour; only unscoped
agents (staff, gemini-cli) may sign people up; the code is redacted in the audit log.
Email: `MAIL_MODE=outbox` writes emails to `data/outbox/` for testing. For real customers, add a
sender in `company_api/mailer.py` (SMTP or an email service) before going live.

## Call it (as a partner)
```bash
curl localhost:8000/ -H "Authorization: Bearer $PARTNER_KEY" -H 'content-type: application/json' -d '{
 "jsonrpc":"2.0","id":1,"method":"SendMessage","params":{"message":{"role":"ROLE_USER","messageId":"1",
 "parts":[{"text":"Where is my desk order?"}]}}}'
```
Plain `text` goes through Gemini. A `data` part `{"tool": "...", "args": {...}}` skips the AI.
Methods: SendMessage, GetTask, ListTasks, CancelTask, GetExtendedAgentCard.

## Test it like a real partner agent
`partner_test/run_partner_tests.py` connects with Google's official A2A client (`a2a-sdk`) as each
partner and checks 34 things: discovery, login, each partner's limits, idempotency, task privacy,
approvals, and plain-English questions through Gemini.
```bash
./start.sh                                                     # in one terminal
.venv/bin/python partner_test/run_partner_tests.py --ai        # in another
.venv/bin/python partner_test/run_partner_tests.py https://<tunnel>.trycloudflare.com --ai
```

Chat by hand as a partner: `.venv/bin/python partner_test/chat.py SUPPLIER` (or STAFF, PAYGATE, SUPPORT).
Read the audit log: `.venv/bin/python partner_test/audit.py` (add `denied`, a partner name, or a count).

## Partner credentials (OAuth)
`secrets/oauth_clients.txt` (chmod 600) holds one `name=client_id:secret` per partner. Give each partner
only its own line, privately (password manager share). Leaked: `scripts/keycloak_setup.py --rotate <name>`
(the old secret stops working at once; tokens already issued die within 5 minutes).
Legacy keys in `secrets/partner_keys.txt` now work only for `chatgpt-gpt` (ChatGPT Actions can't do OAuth).
Get a token yourself: `.venv/bin/python partner_test/oauth_token.py SUPPLIER`.

## Approvals (refunds, supplier purchase orders)
**Easiest:** `.venv/bin/python approve.py`: paste your token (or type `new` if you lost it), then
approve / deny / skip each waiting request, shown in plain words with product names and totals.

These return `TASK_STATE_INPUT_REQUIRED`. Impossible requests (too-large refund, another supplier's
product, ...) are refused before they reach the queue, and every check runs again at approval time
(so two pending refunds can never add up to more than the payment). Sending the same request twice
(same idempotency_key) shows as ONE queue item with `submissions: 2`.
Admin runs on its own port, **127.0.0.1:8002**, which the tunnel never forwards; the public port
8000 has no `/admin` or `/docs` at all. API docs for this machine: http://127.0.0.1:8002/docs
```bash
read -s T                      # paste YOUR approver token (from your password manager), press Enter
curl 127.0.0.1:8002/admin/pending -H "X-Admin-Token: $T"          # 1. LOOK first: partner, tool, amounts, items
curl -X POST "127.0.0.1:8002/admin/tasks/<id>/approve" -H "X-Admin-Token: $T"   # 2. approve
curl -X POST "127.0.0.1:8002/admin/tasks/<id>/deny"    -H "X-Admin-Token: $T"   #    or deny
```
Each approver has their own token (`python -m app.approvers add <name>`), kept in a password manager,
never in a file. The `simulator` token (secrets/approver_tokens.txt) can only see and approve test tasks
(idempotency_key starting `sim-`); remove it before real use: `python -m app.approvers remove simulator`.
The name in the audit
log comes from the token, not the URL. Docker: admin is published to the host's 127.0.0.1:8002 only.
Tasks, including pending approvals, are saved in `data/agent.db` and survive restarts. Taking a task
out of the queue (approve, deny, cancel) is one atomic database update, so only one decision can win.
If the server dies in the middle of carrying out an approval, the request goes back into the queue on
the next start (re-approving is safe: the idempotency key prevents a second order or refund).
Finished tasks older than `TASK_RETENTION_DAYS` (default 90) are deleted on start; waiting ones never.

## Backups
`.venv/bin/python backup.py`: `pg_dump` of the company database (checked with `pg_restore --list`) plus the
agent's task store (SQLite online backup), into `backups/<date>/`, keeping the newest 14.
Restore: `pg_restore --clean --if-exists -d company_a2a backups/<date>/company_a2a.dump`.

## Deploy (server)
Ready, not deployed yet: `docker compose up -d --build` runs Postgres, migrations, Keycloak, the API, the
agent and Caddy (automatic HTTPS, the only public ports: 80/443). Step by step: [deploy/DEPLOY.md](deploy/DEPLOY.md).

## Before real production
Done: PostgreSQL + row-level security, Keycloak OAuth 2.0, SMTP email sender, deploy package.
Still to do (each needs something only you can provide):
- **Server + domain** (deploy/DEPLOY.md): fixes the address, which today dies whenever the free
  Cloudflare quick tunnel drops.
- **Paid Gemini key**: billing on, in Google AI Studio (same key works). On the free tier Google may use the data.
- **Real email**: put SMTP settings in `.env`, `MAIL_MODE=smtp` (Gmail: an App Password).
- **Edit `procedures.yaml`** to your real terms, returns and support policies.
- **Test identities per role** (e.g. `supplier-agent-test` bound to a test supplier) before the first real partner.
- Approvers: sign in through Keycloak (SSO + MFA) instead of approver tokens.
- Rate limits are in memory: Redis when running several agent containers.
- The support bot is bound to customer 101 in config; a real customer bot must take the customer
  id from the end user's login token.
