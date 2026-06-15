"""Window enumeration, screenshot capture, focus control, and TCC checks.

Pure CoreGraphics/AppKit; no FastAPI, no numpy. Screenshot bytes are produced
in-memory and returned to the caller (never written to disk).
"""

from __future__ import annotations

import ctypes
import ctypes.util
import logging
import time
from typing import Any

from AppKit import (
    NSRunningApplication,
    NSWorkspace,
)
from Foundation import NSAppleScript
from PIL import Image
from Quartz import (
    CGDataProviderCopyData,
    CGImageGetBytesPerRow,
    CGImageGetDataProvider,
    CGImageGetHeight,
    CGImageGetWidth,
    CGRectMake,
    CGWindowListCopyWindowInfo,
    CGWindowListCreateImage,
    kCGNullWindowID,
    kCGWindowImageBoundsIgnoreFraming,
    kCGWindowListOptionIncludingWindow,
    kCGWindowListOptionOnScreenOnly,
)

from .imaging import decode_bgra, snap_backing_scale

logger = logging.getLogger(__name__)


def _s(value: Any) -> str:
    """Coerce a possibly-None CoreGraphics string field to str."""
    return "" if value is None else str(value)


def screen_recording_allowed() -> bool | None:
    """Best-effort Screen Recording TCC check. None if undeterminable."""
    try:
        from Quartz import CGPreflightScreenCaptureAccess

        return bool(CGPreflightScreenCaptureAccess())
    except Exception as exc:  # pragma: no cover - platform/version dependent
        logger.debug("screen-recording preflight unavailable: %s", exc)
        return None


def accessibility_allowed() -> bool | None:
    """Best-effort Accessibility TCC check via AXIsProcessTrusted(). None if undeterminable."""
    try:
        lib = ctypes.util.find_library("ApplicationServices")
        if not lib:
            return None
        appservices = ctypes.cdll.LoadLibrary(lib)
        appservices.AXIsProcessTrusted.restype = ctypes.c_bool
        return bool(appservices.AXIsProcessTrusted())
    except Exception as exc:  # pragma: no cover - platform dependent
        logger.debug("accessibility probe failed: %s", exc)
        return None


# errAEEventNotPermitted — macOS refused the Apple Event on TCC (Automation) grounds.
_AE_NOT_PERMITTED = -1743
_automation_cache: tuple[bool | None] | None = None


def automation_allowed() -> bool | None:
    """Best-effort Automation (Apple Events) TCC probe.

    ``focus`` activates apps via AppleScript, which needs an Automation grant.
    There is no global Automation flag — it is per target app — so we send a
    harmless read-only event to System Events and classify the result: True if
    permitted, False if macOS blocked it (errAEEventNotPermitted), None if
    undeterminable. The first probe may raise a one-time TCC prompt (the same
    grant ``focus`` needs). Only a True result is cached: a denial re-probes on
    the next call (macOS won't re-prompt once it has a decision) so a permission
    granted mid-session is picked up without a restart.
    """
    global _automation_cache
    if _automation_cache is not None:
        return _automation_cache[0]
    result: bool | None
    try:
        script = NSAppleScript.alloc().initWithSource_(
            'tell application "System Events" to get name'
        )
        _, err = script.executeAndReturnError_(None)
        if err is None:
            result = True
        else:
            num = err.objectForKey_("NSAppleScriptErrorNumber")
            result = False if (num is not None and int(num) == _AE_NOT_PERMITTED) else None
        if result is True:
            _automation_cache = (True,)
        return result
    except Exception as exc:  # pragma: no cover - platform dependent
        logger.debug("automation probe failed: %s", exc)
        return None


class WindowManager:
    @staticmethod
    def get_window_list() -> list[dict[str, Any]]:
        """List on-screen windows that have a title."""
        try:
            raw = CGWindowListCopyWindowInfo(
                kCGWindowListOptionOnScreenOnly, kCGNullWindowID
            )
        except Exception as exc:
            logger.error("window enumeration failed: %s", exc)
            return []

        windows: list[dict[str, Any]] = []
        for window in raw or []:
            wd = dict(window)
            if not wd.get("kCGWindowName"):
                continue
            windows.append(
                {
                    "id": wd.get("kCGWindowNumber"),
                    "name": _s(wd.get("kCGWindowName")),
                    "owner": _s(wd.get("kCGWindowOwnerName")),
                    "owner_pid": wd.get("kCGWindowOwnerPID"),
                    "bounds": dict(wd.get("kCGWindowBounds") or {}),
                    "layer": wd.get("kCGWindowLayer"),
                }
            )
        return windows

    @staticmethod
    def find_window(title: str, search_in_owner: bool = True) -> dict[str, Any] | None:
        """Resolve a window by numeric id or by case-insensitive name/owner match.

        Returns the full window record (so callers don't re-enumerate).
        """
        if not str(title).strip():
            return None  # an empty query would substring-match the first window
        windows = WindowManager.get_window_list()

        # Numeric id?
        try:
            wid = int(title)
        except (TypeError, ValueError):
            wid = None
        if wid is not None:
            for w in windows:
                if w["id"] == wid:
                    return w
            return None

        term = title.lower()
        # Prefer an exact owner match, then substring in name/owner.
        if search_in_owner:
            for w in windows:
                if w["owner"].lower() == term:
                    return w
        for w in windows:
            if term in w["name"].lower() or (search_in_owner and term in w["owner"].lower()):
                return w
        return None

    @staticmethod
    def capture_window_image(
        window_id: int, bounds: dict[str, Any]
    ) -> tuple[Image.Image, float] | None:
        """Capture a window as an RGBA PIL image + its backing scale, or None.

        ``bounds`` is the window's logical rect (X/Y/Width/Height) from the
        already-resolved record, so we don't re-enumerate every window here. The
        backing scale is physical_px / logical_pt (≈2.0 on Retina, 1.0
        otherwise), snapped to the nearest integer, so callers can de-Retina
        precisely.
        """
        try:
            if not bounds or "Width" not in bounds:
                logger.error("no bounds for window %s", window_id)
                return None

            rect = CGRectMake(
                bounds["X"], bounds["Y"], bounds["Width"], bounds["Height"]
            )
            # BoundsIgnoreFraming clips out the window drop-shadow, so the pixel
            # dimensions match the logical bounds exactly — otherwise the shadow
            # inflates the width and the de-Retina / native-grid math drifts.
            image = CGWindowListCreateImage(
                rect,
                kCGWindowListOptionIncludingWindow,
                window_id,
                kCGWindowImageBoundsIgnoreFraming,
            )
            if image is None:
                logger.error(
                    "capture returned nil for window %s (Screen Recording permission?)",
                    window_id,
                )
                return None

            width = int(CGImageGetWidth(image))
            height = int(CGImageGetHeight(image))
            stride = int(CGImageGetBytesPerRow(image))
            provider = CGImageGetDataProvider(image)
            if provider is None:
                logger.error("no data provider for window %s", window_id)
                return None
            data = CGDataProviderCopyData(provider)
            if data is None:
                logger.error("no image data for window %s", window_id)
                return None

            pil = decode_bgra(width, height, stride, bytes(data))
            logical_w = float(bounds.get("Width") or 0.0)
            backing = snap_backing_scale(width / logical_w) if logical_w > 0 else 1.0
            return pil, backing
        except Exception as exc:
            logger.error("capture failed for window %s: %s", window_id, exc)
            return None

    @staticmethod
    def frontmost_owner() -> str | None:
        """Name of the frontmost (focused) application."""
        try:
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            return str(app.localizedName()) if app else None
        except Exception as exc:
            logger.error("frontmost lookup failed: %s", exc)
            return None

    @staticmethod
    def _frontmost_pid() -> int | None:
        """PID of the frontmost (focused) application."""
        try:
            app = NSWorkspace.sharedWorkspace().frontmostApplication()
            return int(app.processIdentifier()) if app else None
        except Exception as exc:
            logger.error("frontmost pid lookup failed: %s", exc)
            return None

    @staticmethod
    def focus_pid(pid: int, timeout: float = 1.2) -> bool:
        """Bring the application owning ``pid`` to the front and verify it landed.

        macOS throttles ``NSRunningApplication.activate`` from a background
        helper (it returns success but does nothing), so we activate via an
        AppleScript Apple Event — the only mechanism that reliably works from a
        non-GUI process — then poll the frontmost application to confirm.

        Returns True only if ``pid`` is actually frontmost afterwards, so
        callers never report a focus that did not happen. A first AppleScript
        send may require an Automation permission grant (TCC); until granted the
        event is refused and this returns False.
        """
        try:
            app = NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is None:
                return False
            if WindowManager._frontmost_pid() == pid:
                return True

            bundle_id = app.bundleIdentifier()
            if bundle_id:
                source = f'tell application id "{bundle_id}" to activate'
            else:
                name = app.localizedName()
                if not name:
                    return False
                escaped = str(name).replace("\\", "\\\\").replace('"', '\\"')
                source = f'tell application "{escaped}" to activate'

            script = NSAppleScript.alloc().initWithSource_(source)
            _, err = script.executeAndReturnError_(None)
            if err is not None:
                logger.error("AppleScript activate failed for pid %s: %s", pid, err)
                return False

            # Activation is asynchronous; poll briefly for it to land.
            deadline_steps = max(1, int(timeout / 0.1))
            for _ in range(deadline_steps):
                if WindowManager._frontmost_pid() == pid:
                    return True
                time.sleep(0.1)
            return False
        except Exception as exc:
            logger.error("focus pid %s failed: %s", pid, exc)
            return False
