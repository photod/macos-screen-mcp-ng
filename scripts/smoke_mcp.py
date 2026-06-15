"""Smoke-test the stdio MCP server end-to-end via the official MCP client.

Spawns the server as a subprocess, performs the JSON-RPC handshake, lists
tools, and calls the read-only tools (list_windows / permissions /
reload_allowlist). Everything is wrapped in a hard timeout so a hang in the
server can never block the caller — on timeout we exit non-zero with a clear
message instead of waiting forever.

Usage:
    ~/.venvs/macos-screen/bin/python scripts/smoke_mcp.py [--timeout SECONDS]
"""

from __future__ import annotations

import argparse
import asyncio
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


async def _run(timeout: float) -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "macos_screen_mcp", "--log-level", "info"],
    )

    async def _body() -> int:
        async with stdio_client(params) as (read, write):
            async with ClientSession(read, write) as session:
                init = await session.initialize()
                print(f"[ok] initialized: server={init.serverInfo.name} "
                      f"v{init.serverInfo.version}")

                tools = await session.list_tools()
                names = sorted(t.name for t in tools.tools)
                print(f"[ok] {len(names)} tools: {', '.join(names)}")

                perms = await session.call_tool("permissions", {})
                print("[ok] permissions:")
                for block in perms.content:
                    text = getattr(block, "text", None)
                    if text:
                        for line in text.splitlines():
                            print(f"       {line}")

                reload = await session.call_tool("reload_allowlist", {})
                for block in reload.content:
                    text = getattr(block, "text", None)
                    if text:
                        print(f"[ok] reload_allowlist: {text}")

                wins = await session.call_tool("list_windows", {})
                for block in wins.content:
                    text = getattr(block, "text", None)
                    if text:
                        snippet = text if len(text) <= 2000 else text[:2000] + " …(truncated)"
                        print(f"[ok] list_windows:\n{snippet}")
        return 0

    try:
        return await asyncio.wait_for(_body(), timeout=timeout)
    except asyncio.TimeoutError:
        print(f"[HANG] server did not respond within {timeout}s", file=sys.stderr)
        return 2


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--timeout", type=float, default=20.0)
    args = ap.parse_args()
    sys.exit(asyncio.run(_run(args.timeout)))


if __name__ == "__main__":
    main()
