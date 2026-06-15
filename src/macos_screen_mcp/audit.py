"""Append-only JSON-lines audit log of every capture/input action.

One JSON object per line. Records the tool, target window, allow/deny outcome,
and action detail. Typed text is recorded as a character count only (never the
text itself). Override the path with MACOS_SCREEN_MCP_AUDIT_LOG.

Size-bounded: when the log reaches MACOS_SCREEN_MCP_AUDIT_MAX_BYTES (default
5 MB) it rotates (audit.log -> audit.log.1 -> ... up to
MACOS_SCREEN_MCP_AUDIT_BACKUPS files, default 3) so a long-running agent loop
can't grow it without limit.
"""

from __future__ import annotations

import json
import logging
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_VAR = "MACOS_SCREEN_MCP_AUDIT_LOG"
DEFAULT_PATH = Path.home() / ".config" / "macos-screen-mcp" / "audit.log"
DEFAULT_MAX_BYTES = 5_000_000
DEFAULT_BACKUPS = 3


def audit_path() -> Path:
    return Path(os.environ.get(ENV_VAR, DEFAULT_PATH))


def _env_int(name: str, default: int) -> int:
    try:
        return max(0, int(os.environ.get(name, default)))
    except ValueError:
        return default


def _rotate(path: Path) -> None:
    """Roll path -> path.1 -> path.2 ... when it exceeds the size cap."""
    max_bytes = _env_int("MACOS_SCREEN_MCP_AUDIT_MAX_BYTES", DEFAULT_MAX_BYTES)
    if max_bytes <= 0:
        return  # rotation disabled
    try:
        if not path.exists() or path.stat().st_size < max_bytes:
            return
        backups = _env_int("MACOS_SCREEN_MCP_AUDIT_BACKUPS", DEFAULT_BACKUPS)
        if backups <= 0:
            path.unlink(missing_ok=True)  # cap with no history → truncate
            return
        # Shift .{n-1} -> .{n} (oldest dropped), then current -> .1.
        for i in range(backups, 0, -1):
            src = path if i == 1 else path.with_name(f"{path.name}.{i - 1}")
            if src.exists():
                src.replace(path.with_name(f"{path.name}.{i}"))
    except OSError as exc:  # pragma: no cover - disk/permission edge
        logger.error("audit rotate failed: %s", exc)


def record(
    tool: str,
    *,
    allowed: bool,
    owner: str | None = None,
    window: str | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    """Append one audit entry. Never raises (logs on failure)."""
    entry: dict[str, Any] = {
        "ts": datetime.now(UTC).isoformat(timespec="seconds"),
        "tool": tool,
        "owner": owner,
        "window": window,
        "allowed": allowed,
    }
    if detail:
        entry.update(detail)
    try:
        path = audit_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        _rotate(path)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError as exc:  # pragma: no cover - disk/permission edge
        logger.error("audit write failed: %s", exc)
