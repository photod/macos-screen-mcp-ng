"""Drive a live PICO-8 window through the MCP server: focus, move, two
screenshots, send escapes, click, and demonstrate the close-shortcut blocklist.

Uses the consolidated tool surface (focus / press_key / capture / click).
Screenshots are saved to /tmp for inspection (the server never persists them —
this is the client decoding the inline base64).

Usage: ~/.venvs/macos-screen/bin/python scripts/drive_pico8.py
"""

from __future__ import annotations

import asyncio
import base64
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TARGET = "pico8"  # owner substring; resolves the live PICO-8 window


def _texts(result: object) -> list[str]:
    out: list[str] = []
    for block in getattr(result, "content", []):
        text = getattr(block, "text", None)
        if text:
            out.append(text)
    return out


def _save_image(result: object, path: str) -> str:
    for block in getattr(result, "content", []):
        data = getattr(block, "data", None)
        mime = getattr(block, "mimeType", None)
        if data and mime and "image" in mime:
            raw = base64.b64decode(data)
            with open(path, "wb") as fh:
                fh.write(raw)
            return f"saved {len(raw)} bytes ({mime}) -> {path}"
    return f"no image content in result: {_texts(result)}"


async def _body() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "macos_screen_mcp", "--log-level", "warning"],
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()

            print("== focus ==")
            r = await session.call_tool("focus", {"window_identifier": TARGET})
            print("  ", _texts(r))
            await asyncio.sleep(0.4)

            print("== press_key left_arrow ==")
            r = await session.call_tool(
                "press_key", {"window_identifier": TARGET, "key": "left_arrow"}
            )
            print("  ", _texts(r))
            await asyncio.sleep(0.3)

            print("== capture #1 (max_long_edge=512) ==")
            r = await session.call_tool(
                "capture", {"window_identifier": TARGET, "max_long_edge": 512}
            )
            print("  ", _save_image(r, "/tmp/pico_1.png"))

            print("== press_key escape x2 ==")
            for _ in range(2):
                r = await session.call_tool(
                    "press_key", {"window_identifier": TARGET, "key": "escape"}
                )
                print("  ", _texts(r))
                await asyncio.sleep(0.2)

            print("== click (window-relative 256,128) ==")
            r = await session.call_tool(
                "click", {"window_identifier": TARGET, "x": 256, "y": 128}
            )
            print("  ", _texts(r))
            await asyncio.sleep(0.3)

            print("== capture #2 (native_grid=128, crisp pixel art) ==")
            r = await session.call_tool(
                "capture", {"window_identifier": TARGET, "native_grid": 128}
            )
            print("  ", _save_image(r, "/tmp/pico_2.png"))

            print("== close attempt via Cmd+Q (expected: blocked) ==")
            r = await session.call_tool(
                "press_key",
                {"window_identifier": TARGET, "key": "q", "modifiers": ["command"]},
            )
            print("  ", _texts(r))
    return 0


def main() -> None:
    try:
        sys.exit(asyncio.run(asyncio.wait_for(_body(), timeout=40)))
    except asyncio.TimeoutError:
        print("[HANG] sequence exceeded 40s", file=sys.stderr)
        sys.exit(2)


if __name__ == "__main__":
    main()
