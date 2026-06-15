"""Tests for the pure capture-rendering math (no macOS; synthetic PIL buffers)."""

from __future__ import annotations

from PIL import Image

from macos_screen_mcp.imaging import CaptureSpec, decode_bgra, render_png, snap_backing_scale


def test_snap_backing_scale() -> None:
    assert snap_backing_scale(2.08) == 2.0  # shadow-inflated 2x snaps to 2
    assert snap_backing_scale(1.02) == 1.0
    assert snap_backing_scale(2.95) == 3.0
    assert snap_backing_scale(1.5) == 1.5  # genuine fractional HiDPI: untouched
    assert snap_backing_scale(3.5) == 3.5  # too far from any of {1,2,3}
    assert snap_backing_scale(0.0) == 1.0


def _decode(png: bytes) -> Image.Image:
    import io

    return Image.open(io.BytesIO(png))


def test_de_retina_default_halves_physical() -> None:
    # A 256x256 physical capture at backing-scale 2 should de-Retina to 128x128.
    img = Image.new("RGBA", (256, 256), (10, 20, 30, 255))
    out = _decode(render_png(img, backing_scale=2.0, spec=CaptureSpec()))
    assert out.size == (128, 128)


def test_no_op_when_not_retina_and_no_knobs() -> None:
    img = Image.new("RGBA", (300, 200), (0, 0, 0, 255))
    out = _decode(render_png(img, backing_scale=1.0, spec=CaptureSpec()))
    assert out.size == (300, 200)


def test_native_grid_snap_is_lossless_for_integer_upscaled_pixel_art() -> None:
    # Build a 16x16 "pixel art" frame, integer-upscale 8x (as PICO-8 does), then
    # snap back to the 16-grid with NEAREST: must recover the original exactly.
    import random

    rng = random.Random(1234)
    base = Image.new("RGBA", (16, 16))
    base.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256), 255) for _ in range(16 * 16)])
    upscaled = base.resize((128, 128), Image.Resampling.NEAREST)

    out = _decode(render_png(upscaled, backing_scale=1.0, spec=CaptureSpec(native_grid=16)))
    assert out.size == (16, 16)
    assert out.convert("RGBA").tobytes() == base.tobytes()  # lossless point-sample


def test_max_long_edge_caps_longer_side() -> None:
    img = Image.new("RGBA", (1000, 500), (1, 2, 3, 255))
    out = _decode(render_png(img, backing_scale=1.0, spec=CaptureSpec(max_long_edge=200)))
    assert out.size == (200, 100)


def test_max_long_edge_no_upscale() -> None:
    img = Image.new("RGBA", (100, 80), (1, 2, 3, 255))
    out = _decode(render_png(img, backing_scale=1.0, spec=CaptureSpec(max_long_edge=500)))
    assert out.size == (100, 80)


def test_scale_takes_precedence_over_de_retina() -> None:
    img = Image.new("RGBA", (400, 400), (9, 9, 9, 255))
    out = _decode(render_png(img, backing_scale=2.0, spec=CaptureSpec(scale=0.5)))
    assert out.size == (200, 200)


def test_scale_clamped_to_one() -> None:
    img = Image.new("RGBA", (120, 120), (9, 9, 9, 255))
    out = _decode(render_png(img, backing_scale=1.0, spec=CaptureSpec(scale=4.0)))
    assert out.size == (120, 120)  # never upscales


def test_decode_bgra_swaps_channels_and_crops_stride_padding() -> None:
    # 2x2 image, 8 real bytes/row + 4 padding bytes (stride=12). The padding must
    # be cropped (the upstream Retina right-edge-garbage bug) and B/R swapped.
    width, height, stride = 2, 2, 12
    # Input is BGRA; output RGBA reverses B/R. Desired output pixels (RGBA):
    #   (0,0)=(10,20,30,255) (1,0)=(40,50,60,255) (0,1)=(70,80,90,255) (1,1)=(100,110,120,255)
    def bgra(r: int, g: int, b: int) -> bytes:
        return bytes((b, g, r, 255))

    pad = bytes((1, 2, 3, 4))  # junk that must not appear in the output
    data = (
        bgra(10, 20, 30) + bgra(40, 50, 60) + pad
        + bgra(70, 80, 90) + bgra(100, 110, 120) + pad
    )
    img = decode_bgra(width, height, stride, data)
    assert img.size == (2, 2)
    assert img.getpixel((0, 0)) == (10, 20, 30, 255)
    assert img.getpixel((1, 0)) == (40, 50, 60, 255)
    assert img.getpixel((0, 1)) == (70, 80, 90, 255)
    assert img.getpixel((1, 1)) == (100, 110, 120, 255)


def test_region_crop_in_logical_coords() -> None:
    # 200x200 physical at backing-scale 2 == 100x100 logical. Crop logical (10,10,40,30).
    img = Image.new("RGBA", (200, 200), (0, 0, 0, 255))
    spec = CaptureSpec(region=(10, 10, 40, 30), de_retina=False)
    out = _decode(render_png(img, backing_scale=2.0, spec=spec))
    assert out.size == (80, 60)  # (40*2, 30*2)
