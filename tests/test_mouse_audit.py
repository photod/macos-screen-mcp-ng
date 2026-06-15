"""Mouse coordinate-gating + audit-log tests (all macOS calls mocked)."""

from __future__ import annotations

import asyncio
import json

import pytest

from macos_screen_mcp import server
from macos_screen_mcp.allowlist import Allowlist, Rule

PICO = {
    "id": 5,
    "name": "celeste",
    "owner": "PICO-8",
    "owner_pid": 7,
    "bounds": {"X": 100.0, "Y": 200.0, "Width": 400.0, "Height": 300.0},
}


def _run(coro):  # type: ignore[no-untyped-def]
    return asyncio.run(coro)


@pytest.fixture
def ready(monkeypatch: pytest.MonkeyPatch, tmp_path):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: PICO)
    monkeypatch.setattr(server.WindowManager, "frontmost_owner", lambda: "PICO-8")
    monkeypatch.setattr(server, "secure_input_enabled", lambda: False)
    monkeypatch.setattr(
        server,
        "_ALLOWLIST",
        Allowlist(capture=(Rule(owner="pico*8"),), interact=(Rule(owner="pico*8"),), source="t"),
    )
    monkeypatch.setenv("MACOS_SCREEN_MCP_AUDIT_LOG", str(tmp_path / "audit.log"))
    return tmp_path


def _audit_lines(tmp_path):  # type: ignore[no-untyped-def]
    path = tmp_path / "audit.log"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_click_maps_window_relative_to_absolute(ready, monkeypatch):  # type: ignore[no-untyped-def]
    calls: list[tuple[float, float, str, int]] = []
    monkeypatch.setattr(
        server.MouseManager,
        "click",
        lambda x, y, button="left", count=1: calls.append((x, y, button, count)) or True,
    )
    res = _run(server.click("PICO-8", 10, 20))
    assert res["ok"] is True
    assert calls == [(110.0, 220.0, "left", 1)]  # window origin (100,200) + (10,20)


def test_click_out_of_bounds_refused(ready):  # type: ignore[no-untyped-def]
    res = _run(server.click("PICO-8", 999, 999))
    assert res["ok"] is False
    assert "outside" in res["reason"]


def test_move_maps_origin_to_window_top_left(ready, monkeypatch):  # type: ignore[no-untyped-def]
    # move is internal-only (exposed via run_actions); test the gated primitive.
    calls: list[tuple[float, float]] = []
    monkeypatch.setattr(server.MouseManager, "move", lambda x, y: calls.append((x, y)) or True)
    res = _run(server._do_move(PICO, 0, 0))
    assert res["ok"] is True
    assert calls == [(100.0, 200.0)]


def test_click_unknown_button(ready):  # type: ignore[no-untyped-def]
    # The Literal schema blocks bad buttons for MCP callers; the runtime check
    # still guards run_actions' unvalidated button strings. Pass an invalid one
    # directly to exercise it.
    res = _run(server.click("PICO-8", 1, 1, button="scroll"))  # type: ignore[arg-type]
    assert res["ok"] is False
    assert "Unknown button" in res["reason"]


def test_click_refused_when_not_frontmost(ready, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(server.WindowManager, "frontmost_owner", lambda: "Finder")
    res = _run(server.click("PICO-8", 1, 1))
    assert res["ok"] is False
    assert "not frontmost" in res["reason"]


def test_audit_records_denied_action(ready, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(server.WindowManager, "frontmost_owner", lambda: "Finder")
    _run(server.press_key("PICO-8", "z"))
    lines = _audit_lines(ready)
    assert any(e["tool"] == "press_key" and e["allowed"] is False for e in lines)


def test_audit_records_success(ready, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(server.KeyboardManager, "send_key", lambda key, mods=None: True)
    _run(server.press_key("PICO-8", "z"))
    entry = [e for e in _audit_lines(ready) if e["tool"] == "press_key"][-1]
    assert entry["allowed"] is True
    assert entry["key"] == "z"
    assert entry["owner"] == "PICO-8"


def test_audit_type_text_logs_count_not_content(ready, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(server.KeyboardManager, "type_text", lambda text, delay=0.02: True)
    _run(server.type_text("PICO-8", "secret123"))
    entry = [e for e in _audit_lines(ready) if e["tool"] == "type_text"][-1]
    assert entry["chars"] == 9
    assert "secret123" not in json.dumps(entry)  # text never recorded
