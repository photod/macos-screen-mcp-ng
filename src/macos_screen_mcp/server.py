"""macos-screen-mcp — a stdio MCP server for window screenshots + scoped input.

Hardened rewrite:
  * stdio transport only (no network socket → no LAN/CORS/DNS-rebinding exposure)
  * default-deny allowlist gates every capture and every keystroke/click
  * keyboard + mouse require the target to be FRONTMOST (input goes to the
    focused app; we refuse otherwise so "act on window X" is honest)
  * mouse coordinates are window-relative and validated against window bounds
  * screenshots returned as inline base64 MCP images (never written to disk)
  * Secure Input + TCC permission checks with clear feedback
  * every action (allowed or denied) is written to a JSON-lines audit log

Tool surface is intentionally lean: one keyboard tool (press_key, tap or hold),
capture (with downscale + region + change detection folded in as params), and
click/drag for the mouse. run_actions chains them in one call. All tools and run_actions steps share the same gated
``_do_*`` primitives, so batching can never bypass a security check.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Iterable
from importlib import resources
from typing import Annotated, Any, Literal

import anyio
from mcp.server.fastmcp import FastMCP, Image
from mcp.server.fastmcp.exceptions import ToolError
from pydantic import Field

from . import __version__, audit
from .allowlist import Allowlist
from .imaging import CaptureSpec, render_png
from .keyboard_manager import (
    KEY_CODES,
    MAX_TEXT_LENGTH,
    MODIFIERS,
    KeyboardManager,
    blocked_reason,
    secure_input_enabled,
)
from .mouse_manager import BUTTONS as MOUSE_BUTTONS
from .mouse_manager import MouseManager
from .window_manager import (
    WindowManager,
    accessibility_allowed,
    automation_allowed,
    screen_recording_allowed,
)

logger = logging.getLogger(__name__)

mcp = FastMCP(
    name="window-screenshot",
    instructions=(
        "Only allowlisted windows are visible or controllable; capture and "
        "interact are gated separately, and [[capture]] rules can set per-window "
        "capture defaults. Flow: list_windows -> find_window(name) -> focus() -> "
        "act. focus() is required before press_key/click/drag/type_text (input "
        "goes to the frontmost app) and may prompt once for Automation. Refusal "
        "order: allowlist -> Secure Input (a focused password field blocks input) "
        "-> frontmost; on failure read reason+hint or call permissions(). "
        "press_key takes named keys, hold>0 holds N seconds; type_text is for "
        "text fields, not keys. capture de-Retinas by default -- set native_grid "
        '(pixel-art snap), region=[x,y,w,h], max_long_edge, or if_changed (returns '
        'a {"unchanged":true} text marker, not an image) per call or in the '
        "allowlist. run_actions batches <=32 steps / <=4 captures in one "
        "round-trip; key_down/key_up exist only there and auto-release at the end. "
        "Refused: Cmd+Q/W/H/M/Tab/Space, force-quit, lock."
    ),
)
# FastMCP has no version parameter and otherwise reports the mcp SDK version;
# advertise this package's real version in the MCP initialize handshake. Guarded
# because it reaches into a private attribute that a future FastMCP could rename.
try:
    mcp._mcp_server.version = __version__
except Exception:  # pragma: no cover - defensive against SDK internals changing
    logger.warning("could not set server version (FastMCP internals changed?)")

_ALLOWLIST: Allowlist | None = None

# Per-(window, capture-spec) last frame: (sha1 hex, consecutive-unchanged count).
# Bounded so a long-running agent capturing many windows/specs can't grow it
# without limit (oldest entry is evicted in insertion order).
_LAST_CAPTURE_HASH: dict[tuple[int, tuple[Any, ...]], tuple[str, int]] = {}
_MAX_CAPTURE_HASHES = 256

_MODIFIER_KEYS = frozenset(MODIFIERS)  # command/shift/control/option
# Right-hand modifier keycodes map to the same OS modifier, so the cross-step
# danger-combo guard must treat them as their canonical base (else Cmd+RightOpt+Esc
# could assemble a force-quit past the {command,option} check).
_RIGHT_MODIFIER_ALIAS = {"right_shift": "shift", "right_option": "option", "right_control": "control"}


def _held_modifier_set(held: set[str]) -> set[str]:
    """Canonical modifier names among the currently-held keys."""
    out: set[str] = set()
    for k in held:
        canon = _RIGHT_MODIFIER_ALIAS.get(k, k)
        if canon in _MODIFIER_KEYS:
            out.add(canon)
    return out

# run_actions safety bounds (mirror the single-tool caps so batching can't
# amplify input/captures/blocking-time past a single call's limits).
_MAX_BATCH_STEPS = 32
_MAX_BATCH_CAPTURES = 4
_MAX_STEP_WAIT = 5.0
_MAX_BATCH_WAIT = 30.0


def _allowlist() -> Allowlist:
    global _ALLOWLIST
    al = _ALLOWLIST
    if al is None:
        al = Allowlist.load()
        _ALLOWLIST = al
        logger.info("allowlist loaded from %s", al.source)
    return al


def _resolve(window_identifier: str) -> dict[str, Any] | None:
    return WindowManager.find_window(window_identifier)


def _audit(tool: str, rec: dict[str, Any] | None, allowed: bool, **detail: Any) -> None:
    audit.record(
        tool,
        allowed=allowed,
        owner=(rec.get("owner") if rec else None),
        window=(rec.get("name") if rec else None),
        detail=detail or None,
    )


def _gate_rec(rec: dict[str, Any]) -> dict[str, Any] | None:
    """Allowlist + secure-input + frontmost checks for an already-resolved window.

    Returns an error dict, or None if the window may receive input right now.
    Shared by the input tools and by run_actions (re-checked per step, since
    the frontmost app can change between steps).
    """
    decision = _allowlist().can_interact(rec["owner"], rec["name"])
    if not decision.allowed:
        return {
            "ok": False,
            "reason": decision.reason,
            "hint": "add an [[interact]] rule for this window, then call reload_allowlist",
        }
    if secure_input_enabled():
        return {
            "ok": False,
            "reason": "macOS Secure Input is active (a password field is likely "
            "focused); synthetic input is blocked by the OS.",
            "hint": "move focus off the password field, then retry",
        }
    front = WindowManager.frontmost_owner()
    if front is None or front.lower() != rec["owner"].lower():
        return {
            "ok": False,
            "reason": f"'{rec['owner']}' is not frontmost (focused app: {front!r}). "
            "Call focus() first — input goes to the focused window.",
            "hint": f"focus({rec['owner']!r}) then retry",
        }
    return None


def _interact_gate(
    window_identifier: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Resolve a window then run _gate_rec. Returns (record, error)."""
    rec = _resolve(window_identifier)
    if rec is None:
        return None, {
            "ok": False,
            "reason": f"No window matches {window_identifier!r}.",
            "hint": "call list_windows or find_window to see what's available",
        }
    return rec, _gate_rec(rec)


def _abs_point(rec: dict[str, Any], x: float, y: float) -> tuple[float, float] | str:
    """Convert window-relative (x, y) to absolute screen coords, or a reason str."""
    bounds = rec.get("bounds") or {}
    try:
        bx, by, bw, bh = bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"]
    except KeyError:
        return "Target window has no bounds."
    if not (0 <= x <= bw and 0 <= y <= bh):
        return f"Point ({x}, {y}) is outside the window (size {bw:.0f}x{bh:.0f})."
    return (bx + x, by + y)


# --------------------------------------------------------------------------- #
# Internal action primitives. Each assumes the interact gate has already passed
# for ``rec`` and performs only the action-specific validation (danger-combo,
# bounds, length) + audit. Both the @mcp.tool wrappers and run_actions call
# these, so there is exactly one gated path for every kind of input.
# --------------------------------------------------------------------------- #


def _bad_modifiers(modifiers: list[str] | None) -> list[str]:
    """Modifier names that aren't recognised (so a typo like 'cmd' is rejected
    instead of silently sending no modifier)."""
    return [m for m in (modifiers or []) if m.lower() not in MODIFIERS]


async def _do_press_key(
    rec: dict[str, Any],
    key: str,
    hold: float = 0.0,
    modifiers: list[str] | None = None,
    *,
    held_modifiers: Iterable[str] = (),
) -> dict[str, Any]:
    bad = _bad_modifiers(modifiers)
    if bad:
        return {"ok": False, "reason": f"Unknown modifier(s) {bad}; use {sorted(MODIFIERS)}."}
    resolved = key.lower()
    if resolved not in KEY_CODES:
        return {"ok": False, "reason": f"Unknown key {key!r}; see the supported key list."}
    effective = {m.lower() for m in (modifiers or [])} | {m.lower() for m in held_modifiers}
    reason = blocked_reason(resolved, list(effective))
    if reason is not None:
        _audit("press_key", rec, False, key=resolved, reason=f"blocked: {reason}")
        return {"ok": False, "reason": f"Refused dangerous combo: {reason}."}
    if hold and hold > 0:
        ok = await anyio.to_thread.run_sync(KeyboardManager.hold_key, resolved, hold, modifiers)
        held_out = min(max(hold, 0.0), 10.0)
    else:
        ok = await anyio.to_thread.run_sync(KeyboardManager.send_key, resolved, modifiers)
        held_out = 0.0
    _audit("press_key", rec, bool(ok), key=resolved, modifiers=sorted(effective), held=held_out)
    return {"ok": bool(ok), "key": resolved, "held": held_out}


async def _do_key_down(
    rec: dict[str, Any],
    key: str,
    modifiers: list[str] | None = None,
    *,
    held_modifiers: Iterable[str] = (),
) -> dict[str, Any]:
    bad = _bad_modifiers(modifiers)
    if bad:
        return {"ok": False, "reason": f"Unknown modifier(s) {bad}; use {sorted(MODIFIERS)}."}
    resolved = key.lower()
    if resolved not in KEY_CODES:
        return {"ok": False, "reason": f"Unknown key {key!r}."}
    effective = {m.lower() for m in (modifiers or [])} | {m.lower() for m in held_modifiers}
    reason = blocked_reason(resolved, list(effective))
    if reason is not None:
        _audit("key_down", rec, False, key=resolved, reason=f"blocked: {reason}")
        return {"ok": False, "reason": f"Refused dangerous combo: {reason}."}
    ok = await anyio.to_thread.run_sync(KeyboardManager.key_down, resolved, modifiers)
    _audit("key_down", rec, bool(ok), key=resolved)
    return {"ok": bool(ok), "key": resolved, "state": "down"}


async def _do_key_up(
    rec: dict[str, Any], key: str, modifiers: list[str] | None = None
) -> dict[str, Any]:
    # Intentionally skips blocked_reason: releasing a key is benign, and the
    # matching key_down was already vetted (incl. the cross-step held-modifier
    # guard). Do not call with user-supplied modifiers without a prior gate.
    resolved = key.lower()
    if resolved not in KEY_CODES:
        return {"ok": False, "reason": f"Unknown key {key!r}."}
    ok = await anyio.to_thread.run_sync(KeyboardManager.key_up, resolved, modifiers)
    _audit("key_up", rec, bool(ok), key=resolved)
    return {"ok": bool(ok), "key": resolved, "state": "up"}


async def _do_type(rec: dict[str, Any], text: str, delay: float = 0.02) -> dict[str, Any]:
    if len(text) > MAX_TEXT_LENGTH:
        return {"ok": False, "reason": f"Text too long ({len(text)} > {MAX_TEXT_LENGTH})."}
    ok = await anyio.to_thread.run_sync(KeyboardManager.type_text, text, max(delay, 0.0))
    # Never echo or log `text` — it may contain secrets.
    _audit("type_text", rec, bool(ok), chars=len(text))
    return {"ok": bool(ok), "chars_typed": len(text) if ok else 0}


async def _do_move(rec: dict[str, Any], x: float, y: float) -> dict[str, Any]:
    pt = _abs_point(rec, x, y)
    if isinstance(pt, str):
        _audit("move", rec, False, x=x, y=y, reason=pt)
        return {"ok": False, "reason": pt}
    ok = await anyio.to_thread.run_sync(MouseManager.move, pt[0], pt[1])
    _audit("move", rec, bool(ok), x=x, y=y)
    return {"ok": bool(ok), "x": x, "y": y}


async def _do_click(
    rec: dict[str, Any], x: float, y: float, button: str = "left", count: int = 1
) -> dict[str, Any]:
    if button.lower() not in MOUSE_BUTTONS:
        return {"ok": False, "reason": f"Unknown button {button!r}; use {list(MOUSE_BUTTONS)}."}
    pt = _abs_point(rec, x, y)
    if isinstance(pt, str):
        _audit("click", rec, False, x=x, y=y, button=button, reason=pt)
        return {"ok": False, "reason": pt}
    ok = await anyio.to_thread.run_sync(MouseManager.click, pt[0], pt[1], button, count)
    _audit("click", rec, bool(ok), x=x, y=y, button=button, count=count)
    return {"ok": bool(ok), "x": x, "y": y, "button": button, "count": count}


async def _do_drag(
    rec: dict[str, Any], x1: float, y1: float, x2: float, y2: float, button: str = "left"
) -> dict[str, Any]:
    if button.lower() not in MOUSE_BUTTONS:
        return {"ok": False, "reason": f"Unknown button {button!r}; use {list(MOUSE_BUTTONS)}."}
    start = _abs_point(rec, x1, y1)
    end = _abs_point(rec, x2, y2)
    if isinstance(start, str):
        return {"ok": False, "reason": start}
    if isinstance(end, str):
        return {"ok": False, "reason": end}
    ok = await anyio.to_thread.run_sync(MouseManager.drag, start[0], start[1], end[0], end[1], button)
    _audit("drag", rec, bool(ok), x1=x1, y1=y1, x2=x2, y2=y2, button=button)
    return {"ok": bool(ok), "from": [x1, y1], "to": [x2, y2], "button": button}


# --------------------------------------------------------------------------- #
# Discovery tools
# --------------------------------------------------------------------------- #

# Owners that only ever produce system chrome (menu-bar extras, Dock, wallpaper,
# notification widgets). Hidden from list_windows unless include_system=True.
_SYSTEM_OWNERS = frozenset(
    {
        "Control Centre",
        "Control Center",
        "Window Server",
        "WindowServer",
        "Dock",
        "Notification Centre",
        "Notification Center",
        "Spotlight",
        "WindowManager",
    }
)


def _is_system_window(w: dict[str, Any]) -> bool:
    """True for non-application chrome (non-zero window layer or a system owner)."""
    layer = w.get("layer")
    if layer not in (0, None):
        return True
    return w.get("owner", "") in _SYSTEM_OWNERS


@mcp.tool()
def list_windows(include_system: bool = False) -> dict[str, Any]:
    """List on-screen windows with capture/interact permissions (compact).

    Returns one object: {"windows": [...], "hidden_system": N}. By default only
    normal application windows are listed; menu-bar extras, the Dock, wallpaper
    and other system chrome are hidden (pass include_system=True to include
    them). To target a single window, prefer find_window(name).
    """
    al = _allowlist()
    windows: list[dict[str, Any]] = []
    hidden = 0
    for w in WindowManager.get_window_list():
        if not include_system and _is_system_window(w):
            hidden += 1
            continue
        windows.append(
            {
                "id": w["id"],
                "name": w["name"],
                "owner": w["owner"],
                "can_capture": al.can_capture(w["owner"], w["name"]).allowed,
                "can_interact": al.can_interact(w["owner"], w["name"]).allowed,
            }
        )
    result: dict[str, Any] = {"windows": windows}
    if hidden:
        result["hidden_system"] = hidden
    return result


@mcp.tool()
def find_window(query: str, search_in_owner: bool = True) -> dict[str, Any]:
    """Find one window by id or by name/owner substring; reports permissions + bounds.

    On a capture denial, includes the full 'how to allow' guidance for that one
    window (kept out of list_windows to keep it light).
    """
    rec = WindowManager.find_window(query, search_in_owner)
    if rec is None:
        return {"found": False, "reason": f"No window matches {query!r}."}
    al = _allowlist()
    cap = al.can_capture(rec["owner"], rec["name"])
    bounds = rec.get("bounds") or {}
    out: dict[str, Any] = {
        "found": True,
        "id": rec["id"],
        "name": rec["name"],
        "owner": rec["owner"],
        "can_capture": cap.allowed,
        "can_interact": al.can_interact(rec["owner"], rec["name"]).allowed,
        "size": [round(bounds.get("Width", 0)), round(bounds.get("Height", 0))],
    }
    if not cap.allowed:
        out["note"] = cap.reason
    return out


# --------------------------------------------------------------------------- #
# Capture
# --------------------------------------------------------------------------- #


def _capture_spec(
    rec: dict[str, Any],
    *,
    scale: float,
    max_long_edge: int,
    native_grid: int,
    resample: str,
    region: list[int] | None,
    de_retina: bool,
) -> CaptureSpec:
    """Build a CaptureSpec; precedence is call arg > allowlist profile > default."""
    prof = _allowlist().capture_rule(rec["owner"], rec["name"])

    def pick_num(call_val: float, attr: str) -> float:
        if call_val:
            return float(call_val)
        if prof is not None and getattr(prof, attr) is not None:
            return float(getattr(prof, attr))
        return 0.0

    chosen_resample = resample
    if resample == "auto" and prof is not None and prof.resample is not None:
        chosen_resample = prof.resample
    chosen_region: tuple[int, int, int, int] | None = None
    if region:
        chosen_region = (int(region[0]), int(region[1]), int(region[2]), int(region[3]))
    elif prof is not None and prof.region is not None:
        chosen_region = prof.region
    return CaptureSpec(
        scale=float(pick_num(scale, "scale")),
        max_long_edge=int(pick_num(max_long_edge, "max_long_edge")),
        native_grid=int(pick_num(native_grid, "native_grid")),
        resample=chosen_resample,
        region=chosen_region,
        de_retina=de_retina,
    )


@mcp.tool()
async def capture(
    window_identifier: str,
    scale: float = 0.0,
    max_long_edge: int = 0,
    native_grid: int = 0,
    resample: Literal["auto", "nearest", "smooth"] = "auto",
    region: Annotated[
        list[int] | None, Field(description="[x, y, w, h] in window-logical px; capture only this sub-rect")
    ] = None,
    if_changed: bool = False,
    de_retina: bool = True,
) -> Any:
    """Screenshot an allowlisted window as an inline PNG (downscaled by default).

    Frames are de-Retina'd to logical resolution by default (far fewer tokens);
    sizing precedence is native_grid > scale > max_long_edge > de-Retina. A
    matching [[capture]] allowlist profile supplies defaults so you usually need
    no sizing args. Raises a tool error if not found / not capture-allowlisted /
    capture fails.

    Args:
        window_identifier: window id or name/owner substring.
        scale: 0<scale<=1 — fraction of captured pixels.
        max_long_edge: cap the longer edge to N px.
        native_grid: snap to an N-px grid via integer ratio + nearest (pixel art).
        resample: auto | nearest | smooth.
        region: [x, y, w, h] in window-logical coords — capture only that sub-rect.
        if_changed: if the frame is identical to the previous capture, return a
            tiny "unchanged" marker instead of the image (saves tokens in loops).
        de_retina: set False to keep full native (Retina) resolution.
    """
    rec = _resolve(window_identifier)
    if rec is None:
        _audit("capture", None, False, target=window_identifier, reason="no match")
        raise ToolError(f"No window matches {window_identifier!r}.")
    decision = _allowlist().can_capture(rec["owner"], rec["name"])
    if not decision.allowed:
        _audit("capture", rec, False, reason="allowlist")
        raise ToolError(decision.reason)
    return await _do_capture(
        rec,
        scale=scale,
        max_long_edge=max_long_edge,
        native_grid=native_grid,
        resample=resample,
        region=region,
        if_changed=if_changed,
        de_retina=de_retina,
    )


async def _do_capture(
    rec: dict[str, Any],
    *,
    scale: float = 0.0,
    max_long_edge: int = 0,
    native_grid: int = 0,
    resample: str = "auto",
    region: list[int] | None = None,
    if_changed: bool = False,
    de_retina: bool = True,
) -> Image | str:
    """Render + return a capture for an already capture-allowlisted window.

    Raises ToolError on bad region / capture failure; returns an Image, or a
    JSON text marker (str) when if_changed and the frame is unchanged.
    """
    if region is not None and (len(region) != 4 or region[2] <= 0 or region[3] <= 0):
        raise ToolError("region must be [x, y, w, h] with positive width and height.")
    captured = await anyio.to_thread.run_sync(
        WindowManager.capture_window_image, rec["id"], rec.get("bounds") or {}
    )
    if captured is None:
        _audit("capture", rec, False, reason="capture failed")
        hint = " Screen Recording permission may be missing." if screen_recording_allowed() is False else ""
        raise ToolError(f"Capture failed for {rec['owner']}.{hint}")

    img, backing = captured
    spec = _capture_spec(
        rec,
        scale=scale,
        max_long_edge=max_long_edge,
        native_grid=native_grid,
        resample=resample,
        region=region,
        de_retina=de_retina,
    )
    png = await anyio.to_thread.run_sync(render_png, img, backing, spec)

    digest = hashlib.sha1(png, usedforsecurity=False).hexdigest()  # change detection only
    key = (int(rec["id"]), _spec_signature(spec))
    prev = _LAST_CAPTURE_HASH.get(key)
    if if_changed and prev is not None and prev[0] == digest:
        count = prev[1] + 1
        _LAST_CAPTURE_HASH[key] = (digest, count)
        _audit("capture", rec, True, unchanged=True)
        # `unchanged_for` lets an agent detect a stuck loop without re-fetching frames.
        return json.dumps({"unchanged": True, "unchanged_for": count, "window": rec["owner"]})
    if key not in _LAST_CAPTURE_HASH and len(_LAST_CAPTURE_HASH) >= _MAX_CAPTURE_HASHES:
        _LAST_CAPTURE_HASH.pop(next(iter(_LAST_CAPTURE_HASH)))  # evict oldest
    _LAST_CAPTURE_HASH[key] = (digest, 0)
    _audit("capture", rec, True, bytes=len(png))
    return Image(data=png, format="png")


def _spec_signature(spec: CaptureSpec) -> tuple[Any, ...]:
    return (spec.scale, spec.max_long_edge, spec.native_grid, spec.resample, spec.region, spec.de_retina)


# --------------------------------------------------------------------------- #
# Input tools (thin wrappers over the gated _do_* primitives)
# --------------------------------------------------------------------------- #


@mcp.tool()
async def focus(window_identifier: str) -> dict[str, Any]:
    """Bring an allowlisted (interact) window to the front so input can target it."""
    rec = _resolve(window_identifier)
    if rec is None:
        return {"ok": False, "reason": f"No window matches {window_identifier!r}."}
    decision = _allowlist().can_interact(rec["owner"], rec["name"])
    if not decision.allowed:
        _audit("focus", rec, False, reason="allowlist")
        return {"ok": False, "reason": decision.reason}
    pid = rec.get("owner_pid")
    if pid is None:
        return {"ok": False, "reason": f"No pid for {rec['owner']}."}
    ok = await anyio.to_thread.run_sync(WindowManager.focus_pid, int(pid))
    _audit("focus", rec, ok)
    result: dict[str, Any] = {
        "ok": bool(ok),
        "owner": rec["owner"],
        "frontmost": WindowManager.frontmost_owner(),
    }
    if not ok:
        result["reason"] = (
            f"Could not bring {rec['owner']!r} to the front. If this is the first "
            "activation, grant Automation permission to this Python interpreter "
            "(System Settings → Privacy & Security → Automation), or click the "
            "window manually."
        )
    return result


@mcp.tool()
async def press_key(
    window_identifier: str, key: str, hold: float = 0.0, modifiers: list[str] | None = None
) -> dict[str, Any]:
    """Press a key into a frontmost allowlisted window.

    `key` is a named key: letters 'a'-'z', digits '0'-'9', 'return', 'tab',
    'space', 'delete', 'escape', the arrows ('left_arrow'/'right_arrow'/
    'up_arrow'/'down_arrow'), 'f1'-'f20', the numeric keypad ('keypad_0'…), and
    US-layout punctuation ('grave', 'minus', …). `hold` > 0 presses and holds it
    that many seconds. `modifiers`: command/shift/control/option. Dangerous
    combos are refused.
    """
    rec, err = _interact_gate(window_identifier)
    if err is not None:
        _audit("press_key", rec, False, key=key, reason=err["reason"])
        return err
    assert rec is not None  # nosec B101 - rec is set whenever the gate returned no error
    return await _do_press_key(rec, key, hold, modifiers)


@mcp.tool()
async def type_text(window_identifier: str, text: str, delay: float = 0.02) -> dict[str, Any]:
    """Type Unicode text into a frontmost allowlisted window (length-capped)."""
    if len(text) > MAX_TEXT_LENGTH:
        return {"ok": False, "reason": f"Text too long ({len(text)} > {MAX_TEXT_LENGTH})."}
    rec, err = _interact_gate(window_identifier)
    if err is not None:
        _audit("type_text", rec, False, chars=len(text), reason=err["reason"])
        return err
    assert rec is not None  # nosec B101 - rec is set whenever the gate returned no error
    return await _do_type(rec, text, delay)


@mcp.tool()
async def click(
    window_identifier: str,
    x: float,
    y: float,
    button: Literal["left", "right", "middle"] = "left",
    count: Annotated[int, Field(ge=1, le=3)] = 1,
) -> dict[str, Any]:
    """Click at window-relative (x, y). count=2 for double-click (max 3)."""
    rec, err = _interact_gate(window_identifier)
    if err is not None:
        _audit("click", rec, False, x=x, y=y, button=button, reason=err["reason"])
        return err
    assert rec is not None  # nosec B101 - rec is set whenever the gate returned no error
    return await _do_click(rec, x, y, button, count)


@mcp.tool()
async def drag(
    window_identifier: str,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    button: Literal["left", "right", "middle"] = "left",
) -> dict[str, Any]:
    """Drag from window-relative (x1,y1) to (x2,y2) inside a frontmost allowlisted window."""
    rec, err = _interact_gate(window_identifier)
    if err is not None:
        _audit("drag", rec, False, reason=err["reason"])
        return err
    assert rec is not None  # nosec B101 - rec is set whenever the gate returned no error
    return await _do_drag(rec, x1, y1, x2, y2, button)


# --------------------------------------------------------------------------- #
# Batch
# --------------------------------------------------------------------------- #


async def _batch_focus(rec: dict[str, Any]) -> dict[str, Any]:
    decision = _allowlist().can_interact(rec["owner"], rec["name"])
    if not decision.allowed:
        _audit("focus", rec, False, reason="allowlist")
        return {"ok": False, "reason": decision.reason}
    pid = rec.get("owner_pid")
    if pid is None:
        return {"ok": False, "reason": f"No pid for {rec['owner']}."}
    ok = await anyio.to_thread.run_sync(WindowManager.focus_pid, int(pid))
    _audit("focus", rec, ok)
    return {"ok": bool(ok), "frontmost": WindowManager.frontmost_owner()}


@mcp.tool()
async def run_actions(
    window_identifier: str, steps: list[dict[str, Any]], stop_on_error: bool = True
) -> list[Any]:
    """Run a sequence of actions against ONE window in a single round-trip.

    This is the efficient path: it collapses focus → act → act → capture into
    one call (fewer model turns). Each step is gated exactly like its standalone
    equivalent, with no bypass: input steps (press_key/key_down/key_up/type/move/
    click/drag) run the full interact gate (allowlist + Secure Input + frontmost
    + danger-combo, re-checked per step) and held modifiers carry across steps;
    focus and capture run their own allowlist check (interact / capture); wait
    only sleeps. Every action is audited.

    `steps` is a list of objects, each with an "action" and its params. NOTE the
    text step is "type" (not "type_text" — that's the standalone tool's name):
      {"action": "focus"}
      {"action": "press_key", "key": "left_arrow", "hold": 0.5, "modifiers": []}
      {"action": "key_down"/"key_up", "key": "z"}
      {"action": "type", "text": "...", "delay": 0.02}
      {"action": "move"/"click"/"drag", "x":.., "y":.., "x1/y1/x2/y2":.., "button":.., "count":..}
      {"action": "wait", "seconds": 1.0}
      {"action": "capture", "max_long_edge": 256, "native_grid": 0, "region": [..], ...}

    Bounds: ≤32 steps, ≤4 captures, ≤5s per wait and ≤30s total wait, ≤1000
    typed chars per batch. Stops at the first failed step when stop_on_error
    (default). Returns an array of per-step result objects (with "index"),
    interleaved with any captured images. Held keys are always released at the
    end, even on early exit.
    """
    if not isinstance(steps, list) or not steps:
        raise ToolError("steps must be a non-empty list.")
    if len(steps) > _MAX_BATCH_STEPS:
        raise ToolError(f"Too many steps ({len(steps)} > {_MAX_BATCH_STEPS}).")
    n_captures = sum(1 for s in steps if isinstance(s, dict) and s.get("action") == "capture")
    if n_captures > _MAX_BATCH_CAPTURES:
        raise ToolError(f"Too many capture steps ({n_captures} > {_MAX_BATCH_CAPTURES}).")
    rec = _resolve(window_identifier)
    if rec is None:
        raise ToolError(f"No window matches {window_identifier!r}.")

    results: list[Any] = []
    held: set[str] = set()
    total_wait = 0.0
    typed_chars = 0
    try:
        for i, step in enumerate(steps):
            if not isinstance(step, dict):
                results.append({"index": i, "ok": False, "reason": "step must be an object"})
                if stop_on_error:
                    break
                continue
            action = step.get("action")
            image: Any = None
            if action == "wait":
                dur = min(max(float(step.get("seconds", 0.0)), 0.0), _MAX_STEP_WAIT)
                if total_wait + dur > _MAX_BATCH_WAIT:
                    res: dict[str, Any] = {"ok": False, "reason": "batch wait budget exceeded"}
                else:
                    total_wait += dur
                    await anyio.sleep(dur)
                    res = {"ok": True, "waited": dur}
            elif action == "focus":
                res = await _batch_focus(rec)
            elif action == "capture":
                cap = _allowlist().can_capture(rec["owner"], rec["name"])
                if not cap.allowed:
                    res = {"ok": False, "reason": cap.reason}
                else:
                    try:
                        image = await _do_capture(
                            rec,
                            scale=float(step.get("scale", 0.0)),
                            max_long_edge=int(step.get("max_long_edge", 0)),
                            native_grid=int(step.get("native_grid", 0)),
                            resample=str(step.get("resample", "auto")),
                            region=step.get("region"),
                            if_changed=bool(step.get("if_changed", False)),
                            de_retina=bool(step.get("de_retina", True)),
                        )
                        res = {"ok": True, "captured": True}
                    except ToolError as exc:
                        res = {"ok": False, "reason": str(exc)}
                        image = None
            else:
                err = _gate_rec(rec)
                if err is not None:
                    res = err
                else:
                    res, held, typed_chars = await _dispatch_input(
                        rec, action, step, held, typed_chars
                    )
            results.append({"index": i, "action": action, **res})
            if image is not None:
                results.append(image)
            if stop_on_error and res.get("ok") is False:
                break
    finally:
        for k in sorted(held):
            await _do_key_up(rec, k)
    return results


async def _dispatch_input(
    rec: dict[str, Any],
    action: Any,
    step: dict[str, Any],
    held: set[str],
    typed_chars: int,
) -> tuple[dict[str, Any], set[str], int]:
    """Dispatch one input step, tracking held keys (for combo guard + cleanup)."""
    held_mods = _held_modifier_set(held)
    key = str(step.get("key", ""))
    resolved = key.lower()
    if action == "press_key":
        res = await _do_press_key(
            rec, key, float(step.get("hold", 0.0)), step.get("modifiers"), held_modifiers=held_mods
        )
    elif action == "key_down":
        res = await _do_key_down(rec, key, step.get("modifiers"), held_modifiers=held_mods)
        if res.get("ok"):
            held.add(resolved)
    elif action == "key_up":
        res = await _do_key_up(rec, key)
        held.discard(resolved)
    elif action == "type":
        text = str(step.get("text", ""))
        if typed_chars + len(text) > MAX_TEXT_LENGTH:
            res = {"ok": False, "reason": f"batch typed-char cap exceeded ({MAX_TEXT_LENGTH})."}
        else:
            res = await _do_type(rec, text, float(step.get("delay", 0.02)))
            if res.get("ok"):
                typed_chars += len(text)
    elif action == "move":
        res = await _do_move(rec, float(step.get("x", 0)), float(step.get("y", 0)))
    elif action == "click":
        res = await _do_click(
            rec,
            float(step.get("x", 0)),
            float(step.get("y", 0)),
            str(step.get("button", "left")),
            int(step.get("count", 1)),
        )
    elif action == "drag":
        res = await _do_drag(
            rec,
            float(step.get("x1", 0)),
            float(step.get("y1", 0)),
            float(step.get("x2", 0)),
            float(step.get("y2", 0)),
            str(step.get("button", "left")),
        )
    else:
        res = {"ok": False, "reason": f"unknown action {action!r}"}
    return res, held, typed_chars


# --------------------------------------------------------------------------- #
# Diagnostics
# --------------------------------------------------------------------------- #


@mcp.tool()
def permissions() -> dict[str, Any]:
    """Report TCC + Secure Input state so capture/input failures are explainable.

    `automation` reflects whether Apple Events are permitted (needed by focus);
    the first check may trigger a one-time macOS prompt.
    """
    return {
        "screen_recording": screen_recording_allowed(),
        "accessibility": accessibility_allowed(),
        "automation": automation_allowed(),
        "secure_input_active": secure_input_enabled(),
        "allowlist_source": _allowlist().source,
        "audit_log": str(audit.audit_path()),
    }


@mcp.tool()
def reload_allowlist() -> dict[str, Any]:
    """Reload the allowlist config from disk."""
    global _ALLOWLIST
    al = Allowlist.load()
    _ALLOWLIST = al
    return {
        "ok": True,
        "source": al.source,
        "capture_rules": len(al.capture),
        "interact_rules": len(al.interact),
    }


@mcp.resource("guide://skills", name="SKILLS", mime_type="text/markdown")
def skills_guide() -> str:
    """The full agent usage guide (SKILLS.md), shipped inside the package.

    Exposed as an MCP *resource*, not a tool — clients can pull it on demand
    without it consuming the standing tool-context every request.
    """
    try:
        return (resources.files("macos_screen_mcp") / "SKILLS.md").read_text(encoding="utf-8")
    except (FileNotFoundError, OSError) as exc:  # pragma: no cover - packaging edge
        logger.warning("SKILLS.md not found in package: %s", exc)
        return "SKILLS.md is unavailable in this install."
