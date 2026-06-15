"""Window allowlist for macos-screen-mcp.

Default-deny: a window may only be captured or interacted with if a rule in
the TOML config explicitly matches it. With no config file (or no matching
rule) the tool can see nothing and touch nothing.

Config location (first match wins):
  1. ``$MACOS_SCREEN_MCP_CONFIG``
  2. ``~/.config/macos-screen-mcp/config.toml``

See ``config.example.toml`` for the format.
"""

from __future__ import annotations

import fnmatch
import logging
import os
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENV_VAR = "MACOS_SCREEN_MCP_CONFIG"
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "macos-screen-mcp" / "config.toml"


@dataclass(frozen=True)
class Decision:
    """Outcome of an allowlist check, with a human-readable explanation."""

    allowed: bool
    reason: str


RESAMPLE_MODES = ("auto", "nearest", "smooth")
# Recognised keys inside a [[capture]] / [[interact]] rule. Unknown keys are
# warned about (so a typo'd capture-profile field isn't silently ignored).
_RULE_KEYS = frozenset(
    {"owner", "title", "native_grid", "scale", "max_long_edge", "resample", "region"}
)


@dataclass(frozen=True)
class Rule:
    """A single allow rule. ``owner``/``title`` are case-insensitive globs.

    A rule with both fields set requires BOTH to match. At least one field
    must be set; an all-``None`` rule never matches (fail-safe).

    Optional capture-profile fields (only meaningful on ``[[capture]]`` rules)
    set the default downscale strategy for matching windows, so an agent gets
    optimally-sized frames without passing per-call args. They mirror
    ``imaging.CaptureSpec``; precedence is resolved by the caller (call args >
    profile > built-in default).
    """

    owner: str | None = None
    title: str | None = None
    native_grid: int | None = None
    scale: float | None = None
    max_long_edge: int | None = None
    resample: str | None = None
    region: tuple[int, int, int, int] | None = None

    def matches(self, owner: str, title: str) -> bool:
        if self.owner is None and self.title is None:
            return False
        if self.owner is not None and not _glob_ci(owner, self.owner):
            return False
        if self.title is not None and not _glob_ci(title, self.title):
            return False
        return True

    def describe(self) -> str:
        parts: list[str] = []
        if self.owner is not None:
            parts.append(f'owner = "{self.owner}"')
        if self.title is not None:
            parts.append(f'title = "{self.title}"')
        return ", ".join(parts)


def _glob_ci(value: str | None, pattern: str) -> bool:
    return fnmatch.fnmatch((value or "").lower(), pattern.lower())


def _as_positive_int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        if value is not None:
            logger.warning("expected positive int, got %r — ignoring", value)
        return None
    return value if value > 0 else None


def _as_fraction(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        if value is not None:
            logger.warning("expected number for scale, got %r — ignoring", value)
        return None
    f = float(value)
    return f if 0.0 < f <= 1.0 else None


def _as_resample(value: Any) -> str | None:
    if value is None:
        return None
    if value in RESAMPLE_MODES:
        return str(value)
    logger.warning("unknown resample %r — expected one of %s; ignoring", value, RESAMPLE_MODES)
    return None


def _as_region(value: Any) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    if (
        isinstance(value, (list, tuple))
        and len(value) == 4
        and all(isinstance(v, int) and not isinstance(v, bool) and v >= 0 for v in value)
    ):
        return (int(value[0]), int(value[1]), int(value[2]), int(value[3]))
    logger.warning("expected region [x, y, w, h] of non-negative ints, got %r — ignoring", value)
    return None


@dataclass(frozen=True)
class Allowlist:
    """Capture + interact allow rules, loaded from TOML. Immutable."""

    capture: tuple[Rule, ...] = ()
    interact: tuple[Rule, ...] = ()
    source: str = "<no config: deny-all>"

    @classmethod
    def load(cls, path: Path | None = None) -> Allowlist:
        resolved = path or Path(os.environ.get(ENV_VAR, DEFAULT_CONFIG_PATH))
        if not resolved.exists():
            logger.warning(
                "No allowlist config at %s — default-deny (nothing allowed).", resolved
            )
            return cls(source=f"{resolved} (missing → deny-all)")
        try:
            data = tomllib.loads(resolved.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            logger.error("Failed to read allowlist %s: %s — default-deny.", resolved, exc)
            return cls(source=f"{resolved} (parse error → deny-all)")
        return cls(
            capture=cls._parse_rules(data.get("capture")),
            interact=cls._parse_rules(data.get("interact")),
            source=str(resolved),
        )

    @staticmethod
    def _parse_rules(items: Any) -> tuple[Rule, ...]:
        rules: list[Rule] = []
        if not isinstance(items, list):
            return ()
        for item in items:
            if not isinstance(item, dict):
                continue
            unknown = set(item) - _RULE_KEYS
            if unknown:
                logger.warning("ignoring unknown rule key(s) %s in rule %r", sorted(unknown), item)
            owner = item.get("owner")
            title = item.get("title")
            if owner is not None and not isinstance(owner, str):
                logger.warning("rule owner must be a string, got %r — ignoring rule", owner)
                continue
            if title is not None and not isinstance(title, str):
                logger.warning("rule title must be a string, got %r — ignoring rule", title)
                continue
            if owner is None and title is None:
                continue
            rules.append(
                Rule(
                    owner=owner,
                    title=title,
                    native_grid=_as_positive_int(item.get("native_grid")),
                    scale=_as_fraction(item.get("scale")),
                    max_long_edge=_as_positive_int(item.get("max_long_edge")),
                    resample=_as_resample(item.get("resample")),
                    region=_as_region(item.get("region")),
                )
            )
        return tuple(rules)

    def capture_rule(self, owner: str, title: str) -> Rule | None:
        """The first ``[[capture]]`` rule matching this window (for its profile)."""
        for rule in self.capture:
            if rule.matches(owner, title):
                return rule
        return None

    def can_capture(self, owner: str, title: str) -> Decision:
        return self._decide(self.capture, owner, title, "capture", "capture")

    def can_interact(self, owner: str, title: str) -> Decision:
        return self._decide(self.interact, owner, title, "interact with", "interact")

    def _decide(
        self, rules: tuple[Rule, ...], owner: str, title: str, verb: str, section: str
    ) -> Decision:
        for rule in rules:
            if rule.matches(owner, title):
                return Decision(True, f'allowed by [[{section}]] rule {{{rule.describe()}}}')
        return Decision(
            False,
            f'Not permitted to {verb} window owner="{owner}" title="{title}". '
            f"Default-deny is in effect (config: {self.source}). To allow it, add to "
            f'that file:\n\n[[{section}]]\nowner = "{owner}"   # or use title="...", globs ok',
        )
