"""Talk to your agent over A2A by hand, as one of your partners.

Uses Google's official A2A client, exactly like a real partner agent would.

  .venv/bin/python partner_test/chat.py SUPPLIER                 # via public link (data/public_url.txt)
  .venv/bin/python partner_test/chat.py SUPPORT http://localhost:8000

Partners: STAFF, SUPPLIER, PAYGATE, SUPPORT, CHATGPT, GEMINI_CLI (OAuth clients from secrets/oauth_clients.txt)

In the chat:
  any text                        -> plain-English question (Gemini plans the tool calls)
  /tool <name> {json args}        -> exact tool call, no AI   e.g. /tool check_inventory {"warehouse_id": 1}
  /skills                         -> what this partner is allowed to do
  /task <id>                      -> look up a task again (GetTask)
  /quit
"""
from __future__ import annotations

import asyncio
import json
import sys
import uuid
from pathlib import Path

import httpx
from a2a.client import ClientConfig, create_client
from a2a.client.card_resolver import A2ACardResolver
from a2a.types import GetExtendedAgentCardRequest, GetTaskRequest, Message, SendMessageRequest
from google.protobuf.json_format import MessageToDict, ParseDict

ROOT = Path(__file__).resolve().parent.parent
PARTNERS = ["STAFF", "SUPPLIER", "PAYGATE", "SUPPORT", "CHATGPT", "GEMINI_CLI"]


def _ints(v):
    """A2A data travels as protobuf Struct, where every number is a float. Show 8.0 as 8."""
    if isinstance(v, float) and v.is_integer():
        return int(v)
    if isinstance(v, dict):
        return {k: _ints(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_ints(x) for x in v]
    return v


def show_task(task: dict):
    st = task["status"]["state"].replace("TASK_STATE_", "")
    text = " ".join(p.get("text", "") for p in task["status"].get("message", {}).get("parts", []))
    print(f"  [{st}]  task {task['id'][:8]}…")
    if text:
        print("  agent: " + text.replace("\n", "\n         "))
    for a in task.get("artifacts", []):
        for p in a.get("parts", []):
            if "data" in p:
                rows = p["data"].get("rows", [])
                print(f"  data: {len(rows)} row(s)")
                for r in rows[:10]:
                    print("    " + json.dumps(_ints(r), default=str))
                if len(rows) > 10:
                    print(f"    … {len(rows) - 10} more")


async def main():
    args = sys.argv[1:]
    who = next((a.upper() for a in args if a.upper() in PARTNERS), None)
    if not who:
        print(__doc__)
        return
    url_file = ROOT / "data/public_url.txt"
    base = next((a for a in args if a.startswith("http")), None) or \
        (url_file.read_text().strip() if url_file.exists() else "http://localhost:8000")

    sys.path.insert(0, str(Path(__file__).parent))
    from oauth_token import ClientCredentials
    http = httpx.AsyncClient(auth=ClientCredentials(who, base), timeout=120)   # OAuth, renewed automatically
    async with httpx.AsyncClient(timeout=30) as anon:
        card = await A2ACardResolver(anon, base).get_agent_card()
    print(f"Connected to '{card.name}' at {base}")
    print(f"Agent card says: send messages to {card.supported_interfaces[0].url}")
    client = await create_client(card, ClientConfig(streaming=False, httpx_client=http))
    ext = await client.get_extended_agent_card(GetExtendedAgentCardRequest())
    skills = [s.id for s in ext.skills]
    print(f"Logged in as {who}. Allowed tools ({len(skills)}): {', '.join(skills)}")
    print("Type a question, /tool <name> {json}, /skills, /task <id>, or /quit\n")

    loop = asyncio.get_running_loop()
    while True:
        try:
            line = (await loop.run_in_executor(None, input, f"{who.lower()}> ")).strip()
        except EOFError:
            break
        if not line:
            continue
        if line in ("/quit", "/exit"):
            break
        try:
            if line == "/skills":
                print("  " + "\n  ".join(skills))
                continue
            if line.startswith("/task "):
                t = await client.get_task(GetTaskRequest(id=line.split(maxsplit=1)[1]))
                show_task(MessageToDict(t))
                continue
            if line.startswith("/tool "):
                parts = line.split(maxsplit=2)
                part = {"data": {"tool": parts[1], "args": json.loads(parts[2]) if len(parts) > 2 else {}}}
            else:
                part = {"text": line}
            msg = ParseDict({"messageId": str(uuid.uuid4()), "role": "ROLE_USER", "parts": [part]}, Message())
            async for resp in client.send_message(SendMessageRequest(message=msg)):
                d = MessageToDict(resp)
                if "task" in d:
                    show_task(d["task"])
        except Exception as e:
            print(f"  error: {str(e)[:200]}")
        print()
    await http.aclose()


if __name__ == "__main__":
    asyncio.run(main())
