"""Run the agent: public A2A app + local-only admin app in ONE process
(they share the in-memory task list).

  public  0.0.0.0:8000     A2A + Agent Card   <- the tunnel / proxy forwards only this
  admin   127.0.0.1:8002   /admin + /docs     <- never forwarded; this machine only
"""
import asyncio
import os

import uvicorn

from .main import admin_app, app


async def main():
    servers = [
        uvicorn.Server(uvicorn.Config(app, host=os.getenv("HOST", "0.0.0.0"), port=int(os.getenv("PORT", "8000")),
                                      access_log=False, proxy_headers=True)),
        uvicorn.Server(uvicorn.Config(admin_app, host=os.getenv("ADMIN_HOST", "127.0.0.1"),
                                      port=int(os.getenv("ADMIN_PORT", "8002")), access_log=False)),
    ]
    tasks = [asyncio.create_task(s.serve()) for s in servers]
    # uvicorn gives Ctrl+C to only one server; when one stops, stop the other too
    await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    for s in servers:
        s.should_exit = True
    await asyncio.gather(*tasks, return_exceptions=True)


if __name__ == "__main__":
    asyncio.run(main())
