"""Synthetic keyboard input via CoreGraphics events.

Two code paths:
  * named keys / shortcuts -> scancode table + modifier flags (send_key, hold_key)
  * arbitrary text          -> CGEventKeyboardSetUnicodeString (full Unicode)

All methods are BLOCKING (they sleep). The server offloads them to a worker
thread so the async event loop is never stalled. A dangerous-combo blocklist
refuses globally disruptive shortcuts (quit / close / lock / force-quit /
Spotlight) as a prompt-injection guard.

Set MACOS_SCREEN_MCP_DRY_RUN=1 to log intended keystrokes WITHOUT posting them.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import os
import time

from Quartz import (
    CGEventCreateKeyboardEvent,
    CGEventKeyboardSetUnicodeString,
    CGEventPost,
    CGEventSetFlags,
    kCGEventFlagMaskAlternate,
    kCGEventFlagMaskCommand,
    kCGEventFlagMaskControl,
    kCGEventFlagMaskShift,
    kCGHIDEventTap,
)

logger = logging.getLogger(__name__)

MAX_TEXT_LENGTH = 1000

KEY_CODES: dict[str, int] = {
    "a": 0x00, "b": 0x0B, "c": 0x08, "d": 0x02, "e": 0x0E, "f": 0x03, "g": 0x05,
    "h": 0x04, "i": 0x22, "j": 0x26, "k": 0x28, "l": 0x25, "m": 0x2E, "n": 0x2D,
    "o": 0x1F, "p": 0x23, "q": 0x0C, "r": 0x0F, "s": 0x01, "t": 0x11, "u": 0x20,
    "v": 0x09, "w": 0x0D, "x": 0x07, "y": 0x10, "z": 0x06,
    "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "5": 0x17, "6": 0x16, "7": 0x1A,
    "8": 0x1C, "9": 0x19, "0": 0x1D,
    "return": 0x24, "tab": 0x30, "space": 0x31, "delete": 0x33, "escape": 0x35,
    "command": 0x37, "shift": 0x38, "capslock": 0x39, "option": 0x3A,
    "control": 0x3B, "right_shift": 0x3C, "right_option": 0x3D,
    "right_control": 0x3E, "left_arrow": 0x7B, "right_arrow": 0x7C,
    "down_arrow": 0x7D, "up_arrow": 0x7E,
    # Function keys (layout-independent virtual keycodes).
    "f1": 0x7A, "f2": 0x78, "f3": 0x63, "f4": 0x76, "f5": 0x60, "f6": 0x61,
    "f7": 0x62, "f8": 0x64, "f9": 0x65, "f10": 0x6D, "f11": 0x67, "f12": 0x6F,
    "f13": 0x69, "f14": 0x6B, "f15": 0x71, "f16": 0x6A, "f17": 0x40,
    "f18": 0x4F, "f19": 0x50, "f20": 0x5A,
    # Navigation / editing.
    "home": 0x73, "end": 0x77, "page_up": 0x74, "page_down": 0x79,
    "forward_delete": 0x75,
    # Punctuation — positions on a US/ANSI layout (labels differ on other layouts;
    # for arbitrary text prefer type_text, which is layout-independent Unicode).
    "grave": 0x32, "backtick": 0x32, "minus": 0x1B, "equal": 0x18,
    "left_bracket": 0x21, "right_bracket": 0x1E, "backslash": 0x2A,
    "semicolon": 0x29, "quote": 0x27, "comma": 0x2B, "period": 0x2F, "slash": 0x2C,
    # Numeric keypad.
    "keypad_0": 0x52, "keypad_1": 0x53, "keypad_2": 0x54, "keypad_3": 0x55,
    "keypad_4": 0x56, "keypad_5": 0x57, "keypad_6": 0x58, "keypad_7": 0x59,
    "keypad_8": 0x5B, "keypad_9": 0x5C, "keypad_decimal": 0x41, "keypad_plus": 0x45,
    "keypad_minus": 0x4E, "keypad_multiply": 0x43, "keypad_divide": 0x4B,
    "keypad_enter": 0x4C, "keypad_equals": 0x51, "keypad_clear": 0x47,
}

MODIFIERS: dict[str, int] = {
    "command": kCGEventFlagMaskCommand,
    "shift": kCGEventFlagMaskShift,
    "control": kCGEventFlagMaskControl,
    "option": kCGEventFlagMaskAlternate,
}

# (key, frozenset(required modifiers)) -> human reason. Matched by SUPERSET:
# the combo is refused whenever the pressed modifiers *contain* this set (so
# Cmd+Shift+Q is blocked by the Cmd+Q rule — an extra modifier can't sneak a
# dangerous shortcut past the guard). These also protect the frontmost
# guarantee (hide/minimize/switch move focus away from the target window).
_BLOCKED: dict[tuple[str, frozenset[str]], str] = {
    ("q", frozenset({"command"})): "Cmd+Q quits the app",
    ("w", frozenset({"command"})): "Cmd+W closes the window",
    ("h", frozenset({"command"})): "Cmd+H hides the app",
    ("m", frozenset({"command"})): "Cmd+M minimizes the window",
    ("tab", frozenset({"command"})): "Cmd+Tab switches apps",
    ("space", frozenset({"command"})): "Cmd+Space opens Spotlight",
    ("escape", frozenset({"command", "option"})): "Cmd+Opt+Esc force-quit",
    ("q", frozenset({"command", "control"})): "Ctrl+Cmd+Q locks the screen",
}


def _dry_run() -> bool:
    return os.environ.get("MACOS_SCREEN_MCP_DRY_RUN", "").lower() in {"1", "true", "yes"}


def secure_input_enabled() -> bool:
    """True if macOS Secure Input is active (synthetic keystrokes are dropped)."""
    try:
        lib = ctypes.util.find_library("Carbon")
        if not lib:
            return False
        carbon = ctypes.cdll.LoadLibrary(lib)
        carbon.IsSecureEventInputEnabled.restype = ctypes.c_bool
        return bool(carbon.IsSecureEventInputEnabled())
    except Exception as exc:  # pragma: no cover - platform dependent
        logger.debug("secure input probe failed: %s", exc)
        return False


def blocked_reason(key: str, modifiers: list[str] | None) -> str | None:
    """Reason this key+modifier combo is refused, or None. Superset match: any
    extra modifier on top of a blocked combo is still blocked."""
    k = key.lower()
    mods = frozenset(m.lower() for m in (modifiers or []))
    for (bkey, bmods), reason in _BLOCKED.items():
        if k == bkey and bmods <= mods:
            return reason
    return None


def _flags(modifiers: list[str] | None) -> int:
    flags = 0
    for mod in modifiers or []:
        flags |= MODIFIERS.get(mod.lower(), 0)
    return flags


def _post(key_code: int, key_down: bool, flags: int) -> bool:
    if _dry_run():
        logger.info("[dry-run] keycode=%s down=%s flags=%s", key_code, key_down, flags)
        return True
    event = CGEventCreateKeyboardEvent(None, key_code, key_down)
    if event is None:
        logger.error("failed to create keyboard event")
        return False
    if flags:
        CGEventSetFlags(event, flags)
    CGEventPost(kCGHIDEventTap, event)
    return True


class KeyboardManager:
    @classmethod
    def send_key(cls, key: str, modifiers: list[str] | None = None) -> bool:
        """Tap a named key (down then up) with optional modifiers."""
        key = key.lower()
        if key not in KEY_CODES:
            logger.error("unknown key: %s", key)
            return False
        code = KEY_CODES[key]
        flags = _flags(modifiers)
        if not _post(code, True, flags):
            return False
        time.sleep(0.01)
        return _post(code, False, flags)

    @classmethod
    def key_down(cls, key: str, modifiers: list[str] | None = None) -> bool:
        key = key.lower()
        if key not in KEY_CODES:
            logger.error("unknown key: %s", key)
            return False
        return _post(KEY_CODES[key], True, _flags(modifiers))

    @classmethod
    def key_up(cls, key: str, modifiers: list[str] | None = None) -> bool:
        key = key.lower()
        if key not in KEY_CODES:
            logger.error("unknown key: %s", key)
            return False
        return _post(KEY_CODES[key], False, _flags(modifiers))

    @classmethod
    def hold_key(
        cls, key: str, duration: float, modifiers: list[str] | None = None
    ) -> bool:
        """Press and hold a key for ``duration`` seconds (e.g. walk/run in games)."""
        duration = max(0.0, min(duration, 10.0))
        if not cls.key_down(key, modifiers):
            return False
        try:
            time.sleep(duration)
            return True
        finally:
            # Always release, even on cancellation/exception — a stuck modifier
            # would let the next plain key compose a dangerous combo.
            cls.key_up(key, modifiers)

    @classmethod
    def type_text(cls, text: str, delay: float = 0.02) -> bool:
        """Type arbitrary Unicode text via CGEventKeyboardSetUnicodeString."""
        for ch in text:
            if _dry_run():
                logger.info("[dry-run] type %r", ch)
                continue
            event = CGEventCreateKeyboardEvent(None, 0, True)
            if event is None:
                logger.error("failed to create text event")
                return False
            CGEventKeyboardSetUnicodeString(event, len(ch), ch)
            CGEventPost(kCGHIDEventTap, event)
            up = CGEventCreateKeyboardEvent(None, 0, False)
            if up is not None:
                CGEventKeyboardSetUnicodeString(up, len(ch), ch)
                CGEventPost(kCGHIDEventTap, up)
            if delay > 0:
                time.sleep(delay)
        return True
