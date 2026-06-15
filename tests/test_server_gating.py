"""Gating tests for the MCP tools — mocks all macOS calls.

Verifies the security-critical behavior: default-deny, frontmost-required input,
danger blocklist, length cap. No real Quartz/AppKit events are posted.
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from mcp.server.fastmcp.exceptions import ToolError

from macos_screen_mcp import server
from macos_screen_mcp.allowlist import Allowlist, Rule

PICO = {"id": 5, "name": "celeste", "owner": "PICO-8", "owner_pid": 123}


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture
def pico_window(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: PICO)
    monkeypatch.setattr(server, "secure_input_enabled", lambda: False)


@pytest.fixture
def allow_pico(monkeypatch: pytest.MonkeyPatch) -> None:
    al = Allowlist(
        capture=(Rule(owner="pico*8"),),
        interact=(Rule(owner="pico*8"),),
        source="test",
    )
    monkeypatch.setattr(server, "_ALLOWLIST", al)


def _frontmost(monkeypatch: pytest.MonkeyPatch, owner: str | None) -> None:
    monkeypatch.setattr(server.WindowManager, "frontmost_owner", lambda: owner)


def _captured_keys(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, Any]]:
    calls: list[tuple[str, Any]] = []
    monkeypatch.setattr(
        server.KeyboardManager, "send_key", lambda key, mods=None: calls.append((key, mods)) or True
    )
    return calls


def test_capture_denied_when_not_allowlisted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: {**PICO, "owner": "Safari"})
    monkeypatch.setattr(server, "_ALLOWLIST", Allowlist(source="empty"))
    with pytest.raises(ToolError) as exc:
        _run(server.capture("Safari"))
    assert "Safari" in str(exc.value)


def test_press_key_denied_when_owner_not_in_interact(
    monkeypatch: pytest.MonkeyPatch, pico_window: None
) -> None:
    # capture-only allowlist: interact must still be denied
    monkeypatch.setattr(server, "_ALLOWLIST", Allowlist(capture=(Rule(owner="pico*8"),), source="t"))
    calls = _captured_keys(monkeypatch)
    res = _run(server.press_key("PICO-8", "z"))
    assert res["ok"] is False
    assert "[[interact]]" in res["reason"]
    assert calls == []  # never reached the keyboard


def test_press_key_refused_when_not_frontmost(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "Finder")
    calls = _captured_keys(monkeypatch)
    res = _run(server.press_key("PICO-8", "z"))
    assert res["ok"] is False
    assert "not frontmost" in res["reason"]
    assert calls == []


def test_gate_refusal_includes_actionable_hint(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "Finder")
    res = _run(server.press_key("PICO-8", "z"))
    assert res["ok"] is False
    assert "focus" in res["hint"].lower()  # tells the caller the next action


def test_press_key_blocked_dangerous_combo(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_keys(monkeypatch)
    res = _run(server.press_key("PICO-8", "q", modifiers=["command"]))
    assert res["ok"] is False
    assert "dangerous" in res["reason"].lower()
    assert calls == []


def test_press_key_blocked_combo_superset(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    # An extra modifier must NOT sneak a dangerous shortcut past the guard:
    # Cmd+Shift+Q is still blocked by the Cmd+Q rule.
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_keys(monkeypatch)
    res = _run(server.press_key("PICO-8", "q", modifiers=["command", "shift"]))
    assert res["ok"] is False
    assert "dangerous" in res["reason"].lower()
    assert calls == []


def test_press_key_happy_path(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_keys(monkeypatch)
    res = _run(server.press_key("PICO-8", "z"))
    assert res["ok"] is True
    assert calls == [("z", None)]


def test_secure_input_blocks(monkeypatch: pytest.MonkeyPatch, allow_pico: None) -> None:
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: PICO)
    monkeypatch.setattr(server, "secure_input_enabled", lambda: True)
    res = _run(server.press_key("PICO-8", "z"))
    assert res["ok"] is False
    assert "Secure Input" in res["reason"]


def test_type_text_length_capped(allow_pico: None) -> None:
    res = _run(server.type_text("PICO-8", "x" * 5000))
    assert res["ok"] is False
    assert "too long" in res["reason"].lower()


def test_press_key_rejects_unknown_modifier(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_keys(monkeypatch)
    res = _run(server.press_key("PICO-8", "z", modifiers=["cmd"]))  # 'cmd' is not 'command'
    assert res["ok"] is False
    assert "Unknown modifier" in res["reason"]
    assert calls == []


def test_press_key_unknown_key(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    res = _run(server.press_key("PICO-8", "start"))
    assert res["ok"] is False
    assert "Unknown key" in res["reason"]


def test_press_key_supports_function_and_keypad_keys(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_keys(monkeypatch)
    for k in ("f5", "grave", "keypad_5", "home"):
        assert _run(server.press_key("PICO-8", k))["ok"] is True, k
    assert calls == [("f5", None), ("grave", None), ("keypad_5", None), ("home", None)]


def test_focus_honest_failure_when_not_focused(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    # focus_pid reports it could not bring the window forward (macOS background
    # reality) — focus must NOT claim success.
    monkeypatch.setattr(server.WindowManager, "focus_pid", lambda pid: False)
    _frontmost(monkeypatch, "Finder")
    res = _run(server.focus("PICO-8"))
    assert res["ok"] is False
    assert res["frontmost"] == "Finder"
    assert "Automation" in res["reason"]


def test_focus_success(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    monkeypatch.setattr(server.WindowManager, "focus_pid", lambda pid: True)
    _frontmost(monkeypatch, "PICO-8")
    res = _run(server.focus("PICO-8"))
    assert res["ok"] is True
    assert res["frontmost"] == "PICO-8"
    assert "reason" not in res


def test_focus_denied_when_not_in_interact(
    monkeypatch: pytest.MonkeyPatch, pico_window: None
) -> None:
    monkeypatch.setattr(server, "_ALLOWLIST", Allowlist(capture=(Rule(owner="pico*8"),), source="t"))
    res = _run(server.focus("PICO-8"))
    assert res["ok"] is False
    assert "[[interact]]" in res["reason"]


def test_list_windows_compact_and_filters_system(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_ALLOWLIST", Allowlist(capture=(Rule(owner="pico*8"),), source="t"))
    windows = [
        {"id": 1, "name": "celeste", "owner": "PICO-8", "layer": 0},
        {"id": 2, "name": "Menubar", "owner": "Window Server", "layer": 25},
        {"id": 3, "name": "Item-0", "owner": "Control Centre", "layer": 25},
        {"id": 4, "name": "notes", "owner": "Notes", "layer": 0},
    ]
    monkeypatch.setattr(server.WindowManager, "get_window_list", lambda: windows)

    res = server.list_windows()
    assert isinstance(res, dict)
    names = [w["name"] for w in res["windows"]]
    assert names == ["celeste", "notes"]  # system chrome filtered out
    assert res["hidden_system"] == 2
    assert all("note" not in w for w in res["windows"])  # notes dropped to stay light
    pico = next(w for w in res["windows"] if w["name"] == "celeste")
    assert pico["can_capture"] is True

    full = server.list_windows(include_system=True)
    assert len(full["windows"]) == 4
    assert "hidden_system" not in full


def test_find_window_includes_note_only_when_denied(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_ALLOWLIST", Allowlist(source="t"))  # deny-all
    monkeypatch.setattr(
        server.WindowManager,
        "find_window",
        lambda *a, **k: {"id": 9, "name": "Home", "owner": "Safari"},
    )
    res = server.find_window("Safari")
    assert res["can_capture"] is False
    assert "[[capture]]" in res["note"]


def _captured_kb(monkeypatch: pytest.MonkeyPatch) -> dict[str, list[str]]:
    calls: dict[str, list[str]] = {"down": [], "up": [], "send": []}
    monkeypatch.setattr(server.KeyboardManager, "key_down", lambda key, mods=None: calls["down"].append(key) or True)
    monkeypatch.setattr(server.KeyboardManager, "key_up", lambda key, mods=None: calls["up"].append(key) or True)
    monkeypatch.setattr(server.KeyboardManager, "send_key", lambda key, mods=None: calls["send"].append(key) or True)
    return calls


def test_run_actions_blocks_temporal_combo_and_releases_held(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    # key_down(command) then key_down(q) must NOT assemble Cmd+Q across steps.
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_kb(monkeypatch)
    res = _run(
        server.run_actions(
            "PICO-8",
            [{"action": "key_down", "key": "command"}, {"action": "key_down", "key": "q"}],
        )
    )
    assert res[0]["ok"] is True
    assert res[1]["ok"] is False and "dangerous" in res[1]["reason"].lower()
    assert "q" not in calls["down"]  # q key_down never posted
    assert "command" in calls["up"]  # held command released on exit


def test_run_actions_right_modifier_cannot_assemble_combo(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    # right_option must count as 'option': Cmd + right_option + escape == force-quit.
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_kb(monkeypatch)
    res = _run(
        server.run_actions(
            "PICO-8",
            [
                {"action": "key_down", "key": "command"},
                {"action": "key_down", "key": "right_option"},
                {"action": "key_down", "key": "escape"},
            ],
        )
    )
    assert res[2]["ok"] is False and "dangerous" in res[2]["reason"].lower()
    assert "escape" not in calls["down"]  # never posted
    assert "command" in calls["up"] and "right_option" in calls["up"]  # both released


def test_run_actions_releases_held_key_on_failure(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    calls = _captured_kb(monkeypatch)
    res = _run(
        server.run_actions(
            "PICO-8", [{"action": "key_down", "key": "z"}, {"action": "bogus"}]
        )
    )
    assert res[0]["ok"] is True
    assert res[1]["ok"] is False
    assert "z" in calls["up"]  # cleanup released the held key even after the bad step


def test_run_actions_happy_sequence(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    monkeypatch.setattr(server.WindowManager, "focus_pid", lambda pid: True)
    calls = _captured_kb(monkeypatch)
    res = _run(server.run_actions("PICO-8", [{"action": "focus"}, {"action": "press_key", "key": "z"}]))
    assert all(r["ok"] for r in res)
    assert calls["send"] == ["z"]


def test_run_actions_stop_on_error(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "Finder")  # not frontmost: every input is gated out
    res = _run(
        server.run_actions(
            "PICO-8", [{"action": "press_key", "key": "z"}, {"action": "press_key", "key": "x"}]
        )
    )
    assert len(res) == 1 and res[0]["ok"] is False  # stopped after the first failure


def test_run_actions_rejects_too_many_steps(allow_pico: None) -> None:
    with pytest.raises(ToolError):
        _run(server.run_actions("PICO-8", [{"action": "wait", "seconds": 0} for _ in range(33)]))


def test_capture_renders_image_and_passes_bounds(
    monkeypatch: pytest.MonkeyPatch, allow_pico: None
) -> None:
    from PIL import Image as PILImage

    rec = {"id": 7, "name": "celeste", "owner": "PICO-8", "bounds": {"X": 0, "Y": 0, "Width": 256, "Height": 256}}
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: rec)
    seen: dict[str, Any] = {}

    def fake_capture(window_id: int, bounds: dict[str, Any]) -> tuple[Any, float]:
        seen["id"] = window_id
        seen["bounds"] = bounds
        return PILImage.new("RGBA", (512, 512), (1, 2, 3, 255)), 2.0

    monkeypatch.setattr(server.WindowManager, "capture_window_image", fake_capture)
    res = _run(server.capture("PICO-8", max_long_edge=64))
    assert isinstance(res, server.Image)  # rendered to an MCP image
    assert seen["id"] == 7
    assert seen["bounds"]["Width"] == 256  # bounds passed in (no second enumeration)


def test_run_actions_rejects_too_many_captures(allow_pico: None) -> None:
    with pytest.raises(ToolError, match="Too many capture"):
        _run(server.run_actions("PICO-8", [{"action": "capture"} for _ in range(5)]))


def test_run_actions_per_step_wait_clamped(
    monkeypatch: pytest.MonkeyPatch, pico_window: None
) -> None:
    async def _nosleep(_: float) -> None:
        return None

    monkeypatch.setattr(server.anyio, "sleep", _nosleep)
    res = _run(server.run_actions("PICO-8", [{"action": "wait", "seconds": 10}]))
    assert res[0]["ok"] is True and res[0]["waited"] == 5.0  # clamped to _MAX_STEP_WAIT


def test_run_actions_total_wait_budget_exceeded(
    monkeypatch: pytest.MonkeyPatch, pico_window: None
) -> None:
    async def _nosleep(_: float) -> None:
        return None

    monkeypatch.setattr(server.anyio, "sleep", _nosleep)
    # Each step clamps to 5s; the 30s total budget trips on the 7th (6*5=30).
    res = _run(server.run_actions("PICO-8", [{"action": "wait", "seconds": 5} for _ in range(7)]))
    assert res[5]["ok"] is True
    assert res[6]["ok"] is False and "budget" in res[6]["reason"].lower()


def test_run_actions_typed_char_aggregate_cap(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "PICO-8")
    monkeypatch.setattr(server.KeyboardManager, "type_text", lambda text, delay=0.02: True)
    res = _run(
        server.run_actions(
            "PICO-8",
            [{"action": "type", "text": "a" * 600}, {"action": "type", "text": "b" * 500}],
        )
    )
    assert res[0]["ok"] is True
    assert res[1]["ok"] is False and "typed-char cap" in res[1]["reason"]


def test_run_actions_continues_when_stop_on_error_false(
    monkeypatch: pytest.MonkeyPatch, pico_window: None, allow_pico: None
) -> None:
    _frontmost(monkeypatch, "Finder")  # not frontmost: every input step fails
    res = _run(
        server.run_actions(
            "PICO-8",
            [{"action": "press_key", "key": "z"}, {"action": "press_key", "key": "x"}],
            stop_on_error=False,
        )
    )
    assert len(res) == 2 and all(r["ok"] is False for r in res)  # did NOT stop early


def test_capture_bad_region_zero_dimension_raises(
    monkeypatch: pytest.MonkeyPatch, allow_pico: None
) -> None:
    from PIL import Image as PILImage

    rec = {"id": 7, "name": "celeste", "owner": "PICO-8", "bounds": {"X": 0, "Y": 0, "Width": 256, "Height": 256}}
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: rec)
    monkeypatch.setattr(
        server.WindowManager, "capture_window_image", lambda wid, bounds: (PILImage.new("RGBA", (256, 256)), 1.0)
    )
    with pytest.raises(ToolError, match="region must be"):
        _run(server.capture("PICO-8", region=[0, 0, 0, 100]))  # zero width


def test_capture_failure_raises_with_permission_hint(
    monkeypatch: pytest.MonkeyPatch, allow_pico: None
) -> None:
    rec = {"id": 7, "name": "celeste", "owner": "PICO-8", "bounds": {"X": 0, "Y": 0, "Width": 256, "Height": 256}}
    monkeypatch.setattr(server.WindowManager, "find_window", lambda *a, **k: rec)
    monkeypatch.setattr(server.WindowManager, "capture_window_image", lambda *a: None)
    monkeypatch.setattr(server, "screen_recording_allowed", lambda: False)
    with pytest.raises(ToolError) as exc:
        _run(server.capture("PICO-8"))
    assert "Screen Recording" in str(exc.value)


def test_capture_spec_uses_profile_default_when_call_arg_unset() -> None:
    al = Allowlist(capture=(Rule(owner="pico*8", native_grid=16),), source="t")
    server_allowlist = server._ALLOWLIST
    try:
        server._ALLOWLIST = al
        rec = {"id": 1, "name": "celeste", "owner": "PICO-8", "bounds": {"Width": 128, "Height": 128}}
        spec = server._capture_spec(
            rec, scale=0.0, max_long_edge=0, native_grid=0, resample="auto", region=None, de_retina=True
        )
        assert spec.native_grid == 16  # came from the allowlist profile, not the call
    finally:
        server._ALLOWLIST = server_allowlist


def test_permissions_reports_automation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server, "_ALLOWLIST", Allowlist(source="t"))
    monkeypatch.setattr(server, "screen_recording_allowed", lambda: True)
    monkeypatch.setattr(server, "accessibility_allowed", lambda: True)
    monkeypatch.setattr(server, "automation_allowed", lambda: False)
    monkeypatch.setattr(server, "secure_input_enabled", lambda: False)
    res = server.permissions()
    assert res["automation"] is False
    assert {"screen_recording", "accessibility", "automation", "secure_input_active"} <= res.keys()
