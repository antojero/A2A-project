"""Build the ChatGPT Custom GPT files for the CURRENT public address.

  .venv/bin/python chatgpt/make_action.py

Writes chatgpt/openapi.json (paste into the GPT's Action schema) and prints the GPT
instructions. Re-run after every ./go-public.sh, because the address changes.
"""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
url_file = ROOT / "data" / "public_url.txt"
if not url_file.exists():
    raise SystemExit("No public address. Run ./go-public.sh first.")
URL = url_file.read_text().strip()

spec = {
    "openapi": "3.1.0",
    "info": {
        "title": "Company Data Agent (A2A)",
        "version": "1.0.0",
        "description": "Ask the company's data agent questions over the A2A protocol (JSON-RPC SendMessage). "
                       "Read-only: orders, payments, inventory, products, customers (contact details masked).",
    },
    "servers": [{"url": URL}],
    "paths": {
        "/": {
            "post": {
                "operationId": "askCompanyAgent",
                "summary": "Ask the company data agent a question in plain English",
                "description": "Sends one A2A SendMessage. Put the user's full question in params.message.parts[0].text. "
                               "The answer is in result.task.status.message.parts[0].text.",
                "x-openai-isConsequential": False,
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": {
                        "type": "object",
                        "required": ["jsonrpc", "id", "method", "params"],
                        "properties": {
                            "jsonrpc": {"type": "string", "enum": ["2.0"]},
                            "id": {"type": "integer", "description": "Any number, e.g. 1"},
                            "method": {"type": "string", "enum": ["SendMessage"]},
                            "params": {
                                "type": "object",
                                "required": ["message"],
                                "properties": {"message": {
                                    "type": "object",
                                    "required": ["role", "messageId", "parts"],
                                    "properties": {
                                        "role": {"type": "string", "enum": ["ROLE_USER"]},
                                        "messageId": {"type": "string", "description": "A new random id for each message"},
                                        "parts": {
                                            "type": "array", "minItems": 1, "maxItems": 1,
                                            "items": {"type": "object", "required": ["text"],
                                                      "properties": {"text": {"type": "string",
                                                                              "description": "The question, in plain English"}}},
                                        },
                                    },
                                }},
                            },
                        },
                    }}},
                },
                "responses": {"200": {
                    "description": "A2A JSON-RPC response with the finished task",
                    "content": {"application/json": {"schema": {
                        "type": "object",
                        "properties": {
                            "result": {"type": "object", "properties": {"task": {"type": "object", "properties": {
                                "id": {"type": "string"},
                                "status": {"type": "object", "properties": {
                                    "state": {"type": "string"},
                                    "message": {"type": "object", "properties": {"parts": {
                                        "type": "array", "items": {"type": "object",
                                                                   "properties": {"text": {"type": "string"}}}}}},
                                }},
                            }}}},
                            "error": {"type": "object", "properties": {"code": {"type": "integer"},
                                                                       "message": {"type": "string"}}},
                        },
                    }}},
                }},
            }
        }
    },
    "components": {"schemas": {}, "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}}},
    "security": [{"bearerAuth": []}],
}

INSTRUCTIONS = """You answer questions about our company's data (orders, payments, invoices, shipments,
inventory, products, purchase orders, support tickets, customers) by calling the askCompanyAgent action.

How to call it:
- Send the user's question in plain English as params.message.parts[0].text.
- Always use jsonrpc "2.0", method "SendMessage", role "ROLE_USER", and a new random messageId.
- Read the answer from result.task.status.message.parts[0].text and present it clearly.

Rules:
- Only report what the agent returns. Never invent numbers or records.
- Some fields (phone numbers, emails) are masked on purpose; do not try to work around that.
- You can only read data. If the user asks to create, change, refund or delete something, say that must
  be done by staff in the company system.
- If the state is TASK_STATE_FAILED and the message says the AI planner is busy, wait a minute and try once more.
- If the state is TASK_STATE_REJECTED, explain briefly that the request isn't allowed."""

out = ROOT / "chatgpt" / "openapi.json"
out.write_text(json.dumps(spec, indent=2))
(ROOT / "chatgpt" / "instructions.txt").write_text(INSTRUCTIONS + "\n")
print(f"Action schema written: {out}  (server: {URL})")
print(f"Instructions written:  {ROOT / 'chatgpt' / 'instructions.txt'}")
