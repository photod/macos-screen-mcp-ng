"""Pure-logic tests for the keyboard layer (no CGEvent posting)."""

from __future__ import annotations

import pytest

from macos_screen_mcp.keyboard_manager import (
    KEY_CODES,
    MODIFIERS,
    _dry_run,
    _flags,
    blocked_reason,
)


def test_blocked_reason_exact_combo() -> None:
    assert blocked_reason("q", ["command"]) is not None  # Cmd+Q
    assert blocked_reason("w", ["command"]) is not None  # Cmd+W
    assert blocked_reason("escape", ["command", "option"]) is not None  # force-quit


def test_blocked_reason_superset_match() -> None:
    # An extra modifier on top of a blocked combo is still blocked.
    assert blocked_reason("q", ["command", "shift"]) is not None  # Cmd+Shift+Q
    assert blocked_reason("escape", ["command", "option", "shift"]) is not None


def test_blocked_reason_added_focus_stealers() -> None:
    for key in ("h", "m", "tab"):
        assert blocked_reason(key, ["command"]) is not None, key


def test_blocked_reason_allows_ordinary_combos() -> None:
    assert blocked_reason("q", []) is None  # plain q
    assert blocked_reason("c", ["command"]) is None  # Cmd+C is fine
    assert blocked_reason("q", ["option"]) is None  # Opt+Q is not a blocked combo


def test_flags_maps_known_modifiers_and_ignores_unknown() -> None:
    assert _flags(["command"]) == MODIFIERS["command"]
    assert _flags(["command", "shift"]) == (MODIFIERS["command"] | MODIFIERS["shift"])
    assert _flags(["bogus"]) == 0
    assert _flags(None) == 0


def test_dry_run_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MACOS_SCREEN_MCP_DRY_RUN", raising=False)
    assert _dry_run() is False
    monkeypatch.setenv("MACOS_SCREEN_MCP_DRY_RUN", "1")
    assert _dry_run() is True


def test_key_codes_cover_the_documented_set() -> None:
    for key in ("a", "z", "0", "9", "return", "escape", "left_arrow", "f5", "grave", "keypad_5"):
        assert key in KEY_CODES, key
