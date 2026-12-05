#!/usr/bin/env python3
"""PIBos Matrix + Calculator logo and HDMI framebuffer boot splash."""
from __future__ import annotations

import argparse
import os
import sys
import time
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

# Matrix-Obsidian palette shared with PIBos UI
BG_VOID = (4, 8, 6)
EMERALD = (46, 229, 139)
EMERALD_BRIGHT = (180, 255, 214)
EMERALD_MID = (22, 148, 86)
EMERALD_DIM = (10, 62, 36)
SLATE_BODY = (16, 24, 21)
SLATE_KEY = (32, 46, 40)
SCREEN_DARK = (6, 20, 14)

_GLYPHS = list("01PIBOS:/<>[]#*+=~")
_FONT_CACHE: Dict[Tuple[int, bool], ImageFont.ImageFont] = {}
_RAIN_CACHE: Dict[Tuple[int, int], Tuple[np.ndarray, np.ndarray, np.ndarray, List[Image.Image]]] = {}


def _load_mono_font(size: int, bold: bool = True) -> ImageFont.ImageFont:
    key = (int(size), bool(bold))
    if key in _FONT_CACHE:
        return _FONT_CACHE[key]
    candidates = (
        [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
            "C:/Windows/Fonts/consolab.ttf",
            "C:/Windows/Fonts/arialbd.ttf",
        ]
        if bold
        else [
            "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
            "/usr/share/fonts/truetype/liberation/LiberationMono-Regular.ttf",
            "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
            "C:/Windows/Fonts/consola.ttf",
            "C:/Windows/Fonts/arial.ttf",
        ]
    )
    font = None
    for path in candidates:
        if os.path.exists(path):
            try:
                font = ImageFont.truetype(path, max(8, int(size)))
                break
            except Exception:
                pass
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[key] = font
    return font


def draw_calculator_logo(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    size: int,
    bg: Tuple[int, int, int] = SLATE_BODY,
    accent: Tuple[int, int, int] = EMERALD,
    screen_bg: Tuple[int, int, int] = SCREEN_DARK,
) -> None:
    """Draw a crisp TI-style graphing calculator emblem inside (x0, y0, size, size)."""
    s = max(16, int(size))
    pad_x = max(2, s // 7)
    bx0 = x0 + pad_x
    bx1 = x0 + s - pad_x
    by0 = y0 + max(1, s // 16)
    by1 = y0 + s - max(1, s // 16)
    bw = max(8, bx1 - bx0)
    bh = max(12, by1 - by0)
    rad = max(2, s // 10)

    # USB trace neck at very top if emblem >= 28px
    if s >= 28:
        uw = max(4, bw // 4)
        ux0 = (bx0 + bx1 - uw) // 2
        draw.rectangle([ux0, max(0, by0 - max(2, s // 14)), ux0 + uw, by0 + 1], fill=accent)

    # Calculator shell + bright emerald outline
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=rad, fill=bg, outline=accent, width=max(1, s // 28))

    # Recessed LCD screen
    m = max(2, bw // 9)
    sx0 = bx0 + m
    sx1 = bx1 - m
    sy0 = by0 + m
    sy1 = by0 + int(bh * 0.42)
    draw.rounded_rectangle(
        [sx0, sy0, sx1, sy1],
        radius=max(1, rad // 2),
        fill=screen_bg,
        outline=EMERALD_MID,
        width=1,
    )

    # Tiny glowing Matrix bars / prompt inside LCD
    sw = max(4, sx1 - sx0)
    sh = max(4, sy1 - sy0)
    if sh >= 8 and sw >= 10:
        bar_y0 = sy0 + max(2, sh // 5)
        bar_h = max(1, sh // 6)
        draw.rectangle([sx0 + 2, bar_y0, sx0 + max(4, int(sw * 0.58)), bar_y0 + bar_h], fill=EMERALD_BRIGHT)
        wave_y = sy0 + int(sh * 0.62)
        for ix in range(sx0 + 2, sx1 - 3, max(2, sw // 7)):
            wh = 2 + ((ix - sx0) % 3)
            draw.rectangle([ix, max(sy0 + 2, wave_y - wh), ix + 1, min(sy1 - 2, wave_y + 1)], fill=accent)

    # Top row mini function keys + right D-pad hint
    ky0 = sy1 + max(2, bh // 18)
    kh_rem = max(6, by1 - ky0 - m)
    if s >= 26:
        # 5 micro function keys
        fk_w = max(2, (sx1 - sx0 - 4) // 5)
        for i in range(5):
            fx0 = sx0 + i * (fk_w + 1)
            if fx0 + fk_w <= sx1:
                col = accent if i == 0 else SLATE_KEY
                draw.rectangle([fx0, ky0, fx0 + fk_w, ky0 + max(2, kh_rem // 8)], fill=col)

        # Keypad 4 columns x 4 rows below function strip
        grid_y0 = ky0 + max(4, kh_rem // 4)
        grid_h = max(4, by1 - m - grid_y0)
        cols = 4
        rows = 4
        gap_x = max(1, bw // 18)
        gap_y = max(1, bh // 28)
        kw = max(2, (sx1 - sx0 - gap_x * (cols - 1)) // cols)
        kh = max(2, (grid_h - gap_y * (rows - 1)) // rows)
        for r in range(rows):
            for c in range(cols):
                kx = sx0 + c * (kw + gap_x)
                ky = grid_y0 + r * (kh + gap_y)
                if r == rows - 1 and c == cols - 1:
                    kcol = accent  # ENTER key
                elif r == 0 and c >= 2:
                    kcol = EMERALD_MID  # D-pad / arrows accent
                else:
                    kcol = SLATE_KEY
                draw.rectangle([kx, ky, min(sx1, kx + kw), min(by1 - m, ky + kh)], fill=kcol)
    else:
        # Compact 2x2 dots for micro icons (<26px)
        mid_x = (sx0 + sx1) // 2
        draw.rectangle([sx0, ky0, mid_x - 1, ky0 + 2], fill=SLATE_KEY)
        draw.rectangle([mid_x + 1, ky0, sx1, ky0 + 2], fill=accent)


def _init_rain_cache(w: int, h: int):
    key = (int(w), int(h))
    if key in _RAIN_CACHE:
        return _RAIN_CACHE[key]

    cell_w = max(8, w // 46)
    cell_h = max(10, h // 30)
    cols = max(12, w // cell_w)
    rng = np.random.default_rng(20261205)
    heads = rng.integers(0, max(2, h // cell_h + 12), size=cols, dtype=np.int32)
    speeds = rng.integers(1, 4, size=cols, dtype=np.int32)
    lengths = rng.integers(6, max(8, h // cell_h), size=cols, dtype=np.int32)

    gfont = _load_mono_font(max(8, cell_h - 2), bold=True)
    glyph_tiles: List[Image.Image] = []
    # Pre-render green/bright glyph tiles? Better: keep glyph strings & draw fast in PIL
    # Return empty list placeholder since PIL ImageDraw text with cached font is <2ms per frame
    _ = gfont
    val = (heads, speeds, lengths, glyph_tiles)
    _RAIN_CACHE[key] = val
    return val


def render_boot_splash(
    w: int = 640,
    h: int = 480,
    step: int = 0,
    status: str = "LOADING USB-CALC KERNEL...",
    progress: Optional[float] = None,
) -> np.ndarray:
    """Render a Matrix falling-code + Calculator PIBos logo frame (h, w, 3) uint8."""
    w = max(96, int(w))
    h = max(64, int(h))
    heads, speeds, lengths, _ = _init_rain_cache(w, h)

    img = Image.new("RGB", (w, h), BG_VOID)
    d = ImageDraw.Draw(img)

    cell_w = max(8, w // 46)
    cell_h = max(10, h // 30)
    rows = max(8, h // cell_h + 1)
    gfont = _load_mono_font(max(8, cell_h - 2), bold=True)
    n_glyphs = len(_GLYPHS)

    # 1) Matrix falling green code columns
    cols = len(heads)
    for c in range(cols):
        cx = c * cell_w + 1
        trail = int(lengths[c])
        head = (int(heads[c]) + int(step) * int(speeds[c])) % (rows + trail)
        for k in range(trail):
            r = head - k
            if r < 0 or r >= rows:
                continue
            ch = _GLYPHS[(c * 7 + r * 3 + int(step // 2)) % n_glyphs]
            if k == 0:
                col = EMERALD_BRIGHT
            elif k <= 2:
                col = EMERALD
            else:
                fade = max(0.14, 1.0 - (k / float(trail)))
                col = (int(12 * fade), int(165 * fade), int(86 * fade))
            d.text((cx, r * cell_h), ch, font=gfont, fill=col)

    # Subtle radial-like vignette / horizontal scan darkness on center card zone
    compact = w < 260 or h < 200
    card_w = int(w * (0.86 if compact else 0.72))
    card_h = int(h * (0.76 if compact else 0.56))
    cx0 = (w - card_w) // 2
    cy0 = (h - card_h) // 2
    cx1 = cx0 + card_w
    cy1 = cy0 + card_h

    # Center obsidian badge
    d.rounded_rectangle(
        [cx0, cy0, cx1, cy1],
        radius=max(6, min(w, h) // 28),
        fill=(6, 12, 9),
        outline=EMERALD_MID,
        width=max(1, min(w, h) // 160),
    )
    if min(w, h) >= 160:
        d.rounded_rectangle(
            [cx0 + 3, cy0 + 3, cx1 - 3, cy1 - 3],
            radius=max(4, min(w, h) // 34),
            outline=(16, 86, 48),
            width=1,
        )

    # Calculator logo on left of badge (or top when tiny portrait)
    logo_size = max(28, min(int(card_h * 0.62), int(card_w * 0.34)))
    if compact:
        lx0 = cx0 + max(6, card_w // 14)
        ly0 = cy0 + max(8, (card_h - logo_size) // 2 - 6)
    else:
        lx0 = cx0 + max(14, card_w // 10)
        ly0 = cy0 + (card_h - logo_size) // 2 - max(4, card_h // 14)

    draw_calculator_logo(d, lx0, ly0, logo_size)

    # Wordmark + Tagline on right of Calculator Logo
    tx = lx0 + logo_size + max(8, card_w // 18)
    title_sz = max(14, min(52, int(card_h * 0.28)))
    sub_sz = max(8, min(18, int(card_h * 0.085)))
    tiny_sz = max(8, min(14, int(card_h * 0.068)))
    f_title = _load_mono_font(title_sz, bold=True)
    f_sub = _load_mono_font(sub_sz, bold=True)
    f_tiny = _load_mono_font(tiny_sz, bold=False)

    ty = ly0 + max(2, logo_size // 10)
    # Shadow + Crisp neon PIBos title
    d.text((tx + 2, ty + 2), "PIBos", font=f_title, fill=(8, 48, 28))
    d.text((tx, ty), "PIBos", font=f_title, fill=EMERALD_BRIGHT)

    sub_y = ty + title_sz + max(2, card_h // 24)
    if sub_y + sub_sz < cy1 - 24:
        d.text((tx, sub_y), "CALC-TO-PI OS", font=f_sub, fill=EMERALD)

    spec_y = sub_y + sub_sz + max(2, card_h // 32)
    if spec_y + tiny_sz < cy1 - 24 and not compact:
        d.text((tx, spec_y), "ARM64 MATRIX // 60FPS", font=f_tiny, fill=(130, 210, 165))

    # Progress bar along bottom inside badge
    bar_x0 = cx0 + max(10, card_w // 12)
    bar_x1 = cx1 - max(10, card_w // 12)
    bar_h = max(4, card_h // 28)
    bar_y1 = cy1 - max(8, card_h // 10)
    bar_y0 = bar_y1 - bar_h
    d.rounded_rectangle([bar_x0, bar_y0, bar_x1, bar_y1], radius=2, fill=(14, 34, 24), outline=EMERALD_DIM, width=1)

    if progress is None:
        frac = min(1.0, 0.15 + 0.85 * ((step % 28) / 27.0))
    else:
        frac = max(0.0, min(1.0, float(progress)))
    fill_x1 = bar_x0 + max(4, int((bar_x1 - bar_x0) * frac))
    d.rounded_rectangle([bar_x0, bar_y0, fill_x1, bar_y1], radius=2, fill=EMERALD)

    if status and not compact:
        st_y = bar_y0 - tiny_sz - 5
        if st_y > spec_y + tiny_sz:
            d.text((bar_x0, st_y), status[:42], font=f_tiny, fill=(155, 224, 185))

    return np.asarray(img, dtype=np.uint8)


def rgb_to_fb_bytes(rgb: np.ndarray, bpp: int, stride: int = 0) -> bytes:
    """Convert an (H, W, 3) uint8 RGB image to Linux /dev/fb0 raw pixel bytes."""
    h, w, _ = rgb.shape
    bpp_val = int(bpp)
    if bpp_val == 16:
        r = (rgb[:, :, 0].astype(np.uint16) & 0xF8) << 8
        g = (rgb[:, :, 1].astype(np.uint16) & 0xFC) << 3
        b = rgb[:, :, 2].astype(np.uint16) >> 3
        pix = (r | g | b).astype("<u2")
        row_bytes = w * 2
        raw = pix.view(np.uint8).reshape(h, row_bytes)
    elif bpp_val == 24:
        raw = rgb[:, :, ::-1].copy().reshape(h, w * 3)
        row_bytes = w * 3
    else:
        # 32-bit BGRA8888 / XRGB8888 little-endian: [B, G, R, A]
        out = np.empty((h, w, 4), dtype=np.uint8)
        out[:, :, 0] = rgb[:, :, 2]
        out[:, :, 1] = rgb[:, :, 1]
        out[:, :, 2] = rgb[:, :, 0]
        out[:, :, 3] = 255
        row_bytes = w * 4
        raw = out.reshape(h, row_bytes)

    target_stride = int(stride) if int(stride) >= row_bytes else row_bytes
    if target_stride > row_bytes:
        padded = np.zeros((h, target_stride), dtype=np.uint8)
        padded[:, :row_bytes] = raw
        return padded.tobytes()
    return raw.tobytes()


def _read_fb_geometry() -> Tuple[int, int, int, int]:
    w, h, bpp, stride = 640, 480, 32, 0
    try:
        with open("/sys/class/graphics/fb0/virtual_size", "r", encoding="utf-8") as f:
            parts = f.read().strip().split(",")
            if len(parts) == 2:
                w = max(64, int(parts[0]))
                h = max(64, int(parts[1]))
    except Exception:
        pass
    try:
        with open("/sys/class/graphics/fb0/bits_per_pixel", "r", encoding="utf-8") as f:
            bpp = int(f.read().strip())
    except Exception:
        pass
    try:
        with open("/sys/class/graphics/fb0/stride", "r", encoding="utf-8") as f:
            stride = int(f.read().strip())
    except Exception:
        pass
    return w, h, bpp, stride


def play_hdmi_fb_splash(duration_s: float = 3.2, fps: float = 12.0, stop_file: str = "/run/pibos-splash.stop") -> bool:
    """Animate the Matrix + Calculator PIBos logo directly on /dev/fb0 if present."""
    fb_path = "/dev/fb0"
    if not os.path.exists(fb_path):
        return False

    w, h, bpp, stride = _read_fb_geometry()
    # Hide kernel cursor blink cleanly on fbcon
    try:
        with open("/sys/class/graphics/fbcon/cursor_blink", "w", encoding="utf-8") as f:
            f.write("0\n")
    except Exception:
        pass

    try:
        fb = open(fb_path, "r+b", buffering=0)
    except Exception:
        return False

    period = 1.0 / max(1.0, float(fps))
    t0 = time.monotonic()
    step = 0
    try:
        while True:
            elapsed = time.monotonic() - t0
            if elapsed >= duration_s:
                break
            if stop_file and os.path.exists(stop_file):
                break
            frac = min(1.0, elapsed / max(0.1, duration_s))
            msg = "INITIALIZING PIBOS PERFORMANCE DAEMONS..." if frac > 0.5 else "BOOTING MATRIX USB-CALC KERNEL..."
            rgb = render_boot_splash(w, h, step=step, status=msg, progress=frac)
            payload = rgb_to_fb_bytes(rgb, bpp=bpp, stride=stride)
            fb.seek(0)
            fb.write(payload)
            step += 1
            sleep_for = period - (time.monotonic() - t0 - elapsed)
            if sleep_for > 0:
                time.sleep(sleep_for)
        return True
    except Exception:
        return False
    finally:
        try:
            fb.close()
        except Exception:
            pass


def export_png(path: str, width: int = 640, height: int = 480) -> str:
    arr = render_boot_splash(width, height, step=8, status="PIBos READY  //  PLUG TI-83 CE", progress=1.0)
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    Image.fromarray(arr).save(path)
    return path


def export_icon_png(path: str, size: int = 128) -> str:
    s = max(32, int(size))
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, s - 3, s - 3], radius=max(6, s // 6), fill=BG_VOID, outline=EMERALD, width=max(2, s // 32))
    draw_calculator_logo(d, s // 8, s // 10, int(s * 0.76))
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    img.save(path)
    return path


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description="PIBos Matrix + Calculator splash")
    ap.add_argument("--fb", action="store_true", help="Render animated Matrix splash to /dev/fb0")
    ap.add_argument("--duration", type=float, default=3.2, help="Framebuffer splash duration in seconds")
    ap.add_argument("--fps", type=float, default=12.0, help="Framebuffer splash FPS")
    ap.add_argument("--export-png", default="", help="Save boot splash PNG to path")
    ap.add_argument("--export-icon", default="", help="Save square PIBos calculator icon PNG to path")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=480)
    ap.add_argument("--size", type=int, default=128)
    args = ap.parse_args(argv)

    if args.export_png:
        out = export_png(args.export_png, args.width, args.height)
        print(f"wrote {out}")
        return 0
    if args.export_icon:
        out = export_icon_png(args.export_icon, args.size)
        print(f"wrote {out}")
        return 0
    if args.fb:
        ok = play_hdmi_fb_splash(duration_s=args.duration, fps=args.fps)
        return 0 if ok else 1
    ap.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
