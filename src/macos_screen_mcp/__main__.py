"""Entrypoint: run the MCP server over stdio.

Logging goes to STDERR — stdout is the MCP (JSON-RPC) channel and must not be
polluted.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys


def _doctor() -> None:
    from .allowlist import Allowlist
    from .keyboard_manager import secure_input_enabled
    from .window_manager import (
        accessibility_allowed,
        automation_allowed,
        screen_recording_allowed,
    )

    al = Allowlist.load()
    print("Screen Recording :", screen_recording_allowed())
    print("Accessibility    :", accessibility_allowed())
    print("Automation       :", automation_allowed(), "(focus; first check may prompt)")
    print("Secure Input     :", secure_input_enabled())
    print("Allowlist source :", al.source)
    print("  capture rules  :", len(al.capture))
    print("  interact rules :", len(al.interact))


def main() -> None:
    parser = argparse.ArgumentParser(
        description="macOS window screenshot + input MCP server (stdio)"
    )
    parser.add_argument(
        "--log-level",
        default="warning",
        choices=["debug", "info", "warning", "error"],
        help="logging verbosity (to stderr)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="log intended keystrokes without sending them",
    )
    parser.add_argument(
        "--doctor",
        action="store_true",
        help="print TCC permission + allowlist status and exit",
    )
    args = parser.parse_args()

    if sys.platform != "darwin":
        sys.exit(
            "macos-screen-mcp requires macOS (it uses CoreGraphics/AppKit via "
            f"pyobjc); this is {sys.platform!r}."
        )

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.WARNING),
        stream=sys.stderr,
        format="%(asctime)s %(name)s %(levelname)s %(message)s",
    )
    if args.dry_run:
        os.environ["MACOS_SCREEN_MCP_DRY_RUN"] = "1"

    if args.doctor:
        _doctor()
        return

    # Imported here so logging/env are configured first.
    from .server import mcp

    mcp.run()


if __name__ == "__main__":
    main()
