"""Synthetic mouse input via CoreGraphics events.

Coordinates handed to these methods are ABSOLUTE screen points (top-left
origin) — the server converts window-relative coords to absolute and validates
them against the target window's bounds before calling in. Dry-run aware.
"""

from __future__ import annotations

import logging
import time

from Quartz import (
    CGEventCreateMouseEvent,
    CGEventPost,
    CGEventSetIntegerValueField,
    kCGEventLeftMouseDown,
    kCGEventLeftMouseDragged,
    kCGEventLeftMouseUp,
    kCGEventMouseMoved,
    kCGEventOtherMouseDown,
    kCGEventOtherMouseDragged,
    kCGEventOtherMouseUp,
    kCGEventRightMouseDown,
    kCGEventRightMouseDragged,
    kCGEventRightMouseUp,
    kCGHIDEventTap,
    kCGMouseButtonCenter,
    kCGMouseButtonLeft,
    kCGMouseButtonRight,
    kCGMouseEventClickState,
)

from .keyboard_manager import _dry_run

logger = logging.getLogger(__name__)

# button -> (down_event, up_event, drag_event, button_const)
_BUTTONS: dict[str, tuple[int, int, int, int]] = {
    "left": (kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGEventLeftMouseDragged, kCGMouseButtonLeft),
    "right": (kCGEventRightMouseDown, kCGEventRightMouseUp, kCGEventRightMouseDragged, kCGMouseButtonRight),
    "middle": (kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGEventOtherMouseDragged, kCGMouseButtonCenter),
}

BUTTONS = tuple(_BUTTONS)


def _post(event_type: int, x: float, y: float, button: int, click_state: int = 0) -> bool:
    if _dry_run():
        logger.info("[dry-run] mouse type=%s pos=(%.0f,%.0f) btn=%s", event_type, x, y, button)
        return True
    event = CGEventCreateMouseEvent(None, event_type, (float(x), float(y)), button)
    if event is None:
        logger.error("failed to create mouse event")
        return False
    if click_state:
        CGEventSetIntegerValueField(event, kCGMouseEventClickState, click_state)
    CGEventPost(kCGHIDEventTap, event)
    return True


class MouseManager:
    @staticmethod
    def move(x: float, y: float) -> bool:
        return _post(kCGEventMouseMoved, x, y, 0)

    @classmethod
    def click(cls, x: float, y: float, button: str = "left", count: int = 1) -> bool:
        spec = _BUTTONS.get(button.lower())
        if spec is None:
            logger.error("unknown mouse button: %s", button)
            return False
        down, up, _drag, const = spec
        count = max(1, min(count, 3))
        ok = cls.move(x, y)
        for i in range(1, count + 1):
            ok = _post(down, x, y, const, i) and ok
            time.sleep(0.01)
            ok = _post(up, x, y, const, i) and ok
            time.sleep(0.02)
        return ok

    @classmethod
    def drag(
        cls, x1: float, y1: float, x2: float, y2: float, button: str = "left", steps: int = 12
    ) -> bool:
        spec = _BUTTONS.get(button.lower())
        if spec is None:
            logger.error("unknown mouse button: %s", button)
            return False
        down, up, drag, const = spec
        steps = max(1, min(steps, 100))
        ok = _post(down, x1, y1, const, 1)
        for i in range(1, steps + 1):
            xi = x1 + (x2 - x1) * i / steps
            yi = y1 + (y2 - y1) * i / steps
            ok = _post(drag, xi, yi, const) and ok
            time.sleep(0.005)
        return _post(up, x2, y2, const) and ok
