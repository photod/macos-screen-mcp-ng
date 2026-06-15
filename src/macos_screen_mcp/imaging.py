"""Pure image rendering for window captures.

No macOS dependencies (PIL only) so the resize/snap math is unit-testable with
synthetic buffers. For a Claude client the screenshot token cost scales with the
OUTPUT pixel dimensions (~w*h/750), so the job here is to emit the fewest pixels
that keep the content legible for the workload — while PNG `optimize` keeps the
byte payload (wire latency) down too.

Sizing precedence (highest first): native_grid > scale > max_long_edge >
de-Retina default. The filter matters as much as the size: NEAREST preserves
crisp pixel art (and is lossless on an integer-ratio downscale of integer-upscaled
content, e.g. PICO-8); LANCZOS keeps continuous-tone/text legible.
"""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image

RESAMPLE_MODES = ("auto", "nearest", "smooth")


def snap_backing_scale(raw: float, tolerance: float = 0.1) -> float:
    """Snap a near-integer backing scale to {1, 2, 3}.

    The captured-pixel / logical-bounds ratio can come out slightly off an
    integer (e.g. 2.08 from sub-pixel bounds), which would skew the de-Retina
    resize by a pixel or two. Snap when it's within `tolerance` of 1/2/3, but
    leave genuine fractional-HiDPI scales (e.g. 1.5) untouched.
    """
    if raw <= 0:
        return 1.0
    nearest = round(raw)
    if nearest in (1, 2, 3) and abs(raw - nearest) <= tolerance:
        return float(nearest)
    return raw


def decode_bgra(width: int, height: int, stride: int, data: bytes) -> Image.Image:
    """Decode a CoreGraphics BGRA framebuffer (with row stride padding) to RGBA.

    PIL handles the BGRA→RGBA channel swap AND the per-row stride padding in a
    single pass; sizing to (width, height) crops away the right-edge padding, so
    Retina captures no longer show garbage on the right (the upstream bug).
    """
    return Image.frombuffer("RGBA", (width, height), data, "raw", "BGRA", stride, 1)


@dataclass(frozen=True)
class CaptureSpec:
    """How to downscale a captured frame. All size knobs are optional (0/None).

    region is in LOGICAL (point) coordinates relative to the window's top-left,
    matching the mouse coordinate space; it is converted to physical pixels here.
    """

    scale: float = 0.0  # fraction of captured pixels, 0<scale<=1; 0 = unset
    max_long_edge: int = 0  # cap the longer edge to N px; 0 = unset
    native_grid: int = 0  # snap long edge to N via integer ratio + NEAREST; 0 = unset
    resample: str = "auto"  # auto | nearest | smooth
    region: tuple[int, int, int, int] | None = None  # logical x, y, w, h
    de_retina: bool = True  # default: downscale to logical resolution


def _filter(resample: str, native: bool) -> Image.Resampling:
    if native or resample == "nearest":
        return Image.Resampling.NEAREST
    # auto + smooth both use a high-quality kernel for continuous-tone/text.
    return Image.Resampling.LANCZOS


def _target_size(pw: int, ph: int, backing_scale: float, spec: CaptureSpec) -> tuple[tuple[int, int], Image.Resampling]:
    long_edge = max(pw, ph)
    if spec.native_grid > 0:
        ratio = max(1, round(long_edge / spec.native_grid))
        return (max(1, pw // ratio), max(1, ph // ratio)), Image.Resampling.NEAREST
    if spec.scale > 0:
        s = min(spec.scale, 1.0)  # never upscale beyond native — wastes tokens
        return (max(1, round(pw * s)), max(1, round(ph * s))), _filter(spec.resample, False)
    if spec.max_long_edge > 0 and long_edge > spec.max_long_edge:
        f = spec.max_long_edge / long_edge
        return (max(1, round(pw * f)), max(1, round(ph * f))), _filter(spec.resample, False)
    if spec.de_retina and backing_scale > 1.0:
        return (max(1, round(pw / backing_scale)), max(1, round(ph / backing_scale))), _filter(spec.resample, False)
    return (pw, ph), _filter(spec.resample, False)


def render_png(img: Image.Image, backing_scale: float, spec: CaptureSpec) -> bytes:
    """Apply region crop + downscale per `spec` and encode PNG bytes.

    `backing_scale` is physical_px / logical_pt (≈2.0 on Retina, 1.0 otherwise).
    """
    if img.mode != "RGBA":
        img = img.convert("RGBA")
    bs = backing_scale if backing_scale and backing_scale > 0 else 1.0

    if spec.region is not None:
        x, y, w, h = spec.region
        left, top = max(0, round(x * bs)), max(0, round(y * bs))
        right, bottom = min(img.width, round((x + w) * bs)), min(img.height, round((y + h) * bs))
        if right > left and bottom > top:
            img = img.crop((left, top, right, bottom))

    target, flt = _target_size(img.width, img.height, bs, spec)
    if target != img.size:
        img = img.resize(target, flt)

    buf = io.BytesIO()
    img.save(buf, format="PNG", optimize=True)
    return buf.getvalue()
