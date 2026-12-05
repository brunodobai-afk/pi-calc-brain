"""
Shared UI Widgets for Pi-Brain OS (Text/Numeric/Symbol Input Dialog + Font Helpers).
Supports full 320x240 PIL UI as well as crisp 3x5 compact fallbacks (64x48..192x144).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pibrain_protocol import (
    CalcLink,
    LCD_HEIGHT,
    LCD_WIDTH,
    PiTextInput,
    RES_FULL,
    TI_SYM_CHOICES,
    current_clock_str,
    draw_tiny_text,
    effective_res_mode,
    res_dims,
    scale_array_to_res,
)

_PS4_BG_CACHE: Dict[Tuple[int, int], np.ndarray] = {}

PS4_ACCENT = (74, 182, 255)
PS4_CARD = (12, 34, 82)
PS4_CARD_ALT = (16, 46, 108)
PS4_CARD_SEL = (24, 78, 168)
PS4_BORDER = (52, 118, 208)
PS4_GLOW = (225, 244, 255)


def ps4_backdrop(w: int = LCD_WIDTH, h: int = LCD_HEIGHT) -> np.ndarray:
    """Cached authentic PlayStation 4 Orbis Flow blue-wave background."""
    cached = _PS4_BG_CACHE.get((w, h))
    if cached is not None:
        return cached

    y = np.linspace(0.0, 1.0, max(1, h), dtype=np.float32)[:, None]
    x = np.linspace(0.0, 1.0, max(1, w), dtype=np.float32)[None, :]

    # Deep PS4 midnight ocean gradient with diagonal glow
    diag = 0.55 * y + 0.45 * (1.0 - np.abs(x - 0.38))
    r = 4.0 + 10.0 * diag
    g = 18.0 + 44.0 * diag
    b = 54.0 + 102.0 * diag

    # Dual silky sine-wave ribbons across mid-canvas
    wave1 = 0.50 + 0.14 * np.sin(x * 5.2 + 0.4) + 0.05 * np.cos(x * 9.6)
    band1 = np.exp(-((y - wave1) / 0.095) ** 2)
    wave2 = 0.63 + 0.11 * np.sin(x * 4.4 + 2.1)
    band2 = np.exp(-((y - wave2) / 0.13) ** 2)

    glow = band1 * 0.85 + band2 * 0.50
    r = np.clip(r + glow * 34.0, 0, 255)
    g = np.clip(g + glow * 86.0, 0, 255)
    b = np.clip(b + glow * 135.0, 0, 255)

    arr = np.stack([r, g, b], axis=-1).astype(np.uint8)
    # Soft drifting light particles along wave band (deterministic locations)
    if w >= 64 and h >= 48:
        rng = np.random.default_rng(404)
        n_dots = 28 if w >= 240 else 10
        xs = rng.integers(2, max(3, w - 2), size=n_dots)
        ys = rng.integers(max(2, h // 5), max(3, (h * 4) // 5), size=n_dots)
        for px, py in zip(xs, ys):
            arr[py, px] = (min(255, int(arr[py, px, 0]) + 65), min(255, int(arr[py, px, 1]) + 105), 255)

    _PS4_BG_CACHE[(w, h)] = arr
    return arr


def load_fonts() -> Tuple[ImageFont.ImageFont, ImageFont.ImageFont, ImageFont.ImageFont]:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ):
        if os.path.exists(path):
            try:
                return (
                    ImageFont.truetype(path, 13),
                    ImageFont.truetype(path, 11),
                    ImageFont.truetype(path, 9),
                )
            except Exception:
                pass
    d = ImageFont.load_default()
    return d, d, d


FONT_LG, FONT_MD, FONT_SM = load_fonts()


def _sym_display(ch: str) -> str:
    return "SP" if ch == " " else ch


def render_text_prompt(
    title: str,
    subtitle: str,
    editor: PiTextInput,
    mode_label: str,
    allow_mask: bool = False,
    accent: Tuple[int, int, int] = (74, 182, 255),
    res_mode: str = RES_FULL,
) -> np.ndarray:
    shown = editor.rendered_text()
    clk = current_clock_str()
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = ps4_backdrop(tw, th).copy()
        arr[:7, :] = (8, 24, 64)
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"{title[:mc - 6]} [{mode_label}]", accent)
        draw_tiny_text(arr, 1, 9, subtitle[:mc], (190, 222, 255))
        arr[16:25, :] = (10, 28, 72)
        disp = (shown + "_")[-(mc - 1) :]
        draw_tiny_text(arr, 2, 18, disp, (255, 255, 255))
        if editor.mode == "SYM":
            cols = 8
            cell_w = max(8, (tw - 2) // cols)
            top_y = 27
            for idx, ch in enumerate(TI_SYM_CHOICES):
                r, c = divmod(idx, cols)
                cy = top_y + r * 6
                if cy + 5 > th - 7:
                    break
                cx = 1 + c * cell_w
                if idx == editor.sym_idx:
                    arr[cy : cy + 6, cx : min(tw, cx + cell_w - 1)] = (32, 96, 188)
                col = (255, 255, 255) if idx == editor.sym_idx else (200, 225, 255)
                draw_tiny_text(arr, cx + 1, cy + 1, _sym_display(ch)[:2], col)
        else:
            draw_tiny_text(arr, 1, 28, "[ALPHA] abc/ABC/123/SYM"[:mc], (155, 235, 255))
            if allow_mask and th >= 44:
                msk = "MASK:ON" if editor.masked else "MASK:OFF"
                draw_tiny_text(arr, 1, 35, f"[MODE] {msk}"[:mc], (245, 225, 145))
        arr[th - 7 :, :] = (6, 18, 48)
        ftr = ("[Y=]OK" if editor.mode == "SYM" else "[ENT]OK") + f" {clk}"
        draw_tiny_text(arr, 1, th - 6, ftr[:mc], (250, 230, 140))
        return arr

    img = Image.fromarray(ps4_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
    d = ImageDraw.Draw(img)

    # PS4 Header bar + Live Clock
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(7, 22, 58))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=accent, width=1)
    d.text((8, 5), title[:22], font=FONT_LG, fill=(245, 250, 255))

    badge_col = (
        (26, 118, 86)
        if mode_label in ("abc", "ABC")
        else ((30, 102, 182) if mode_label.startswith("123") else (175, 92, 34))
    )
    d.rectangle([206, 4, 268, 20], fill=badge_col, outline=(220, 235, 250))
    d.text((212, 6), f"[{mode_label}]", font=FONT_SM, fill=(255, 255, 255))
    d.text((276, 6), clk, font=FONT_MD, fill=(225, 242, 255))

    d.text((10, 31), subtitle[:48], font=FONT_SM, fill=(195, 222, 255))

    # Input field
    d.rectangle([10, 48, LCD_WIDTH - 11, 78], fill=PS4_CARD, outline=accent)
    tail = (shown + "_")[-34:]
    d.text((16, 56), tail, font=FONT_LG, fill=(255, 255, 255))

    if editor.mode == "SYM":
        d.text((10, 86), "Pick Symbol ([Arrows] Move, [ENTER/2nd] Add, [Y=] Done):", font=FONT_SM, fill=(255, 225, 160))
        cols = 8
        gx0, gy0 = 10, 102
        cw, ch_h = 37, 24
        for idx, ch in enumerate(TI_SYM_CHOICES):
            r, c = divmod(idx, cols)
            x0 = gx0 + c * cw
            y0 = gy0 + r * ch_h
            is_sel = idx == editor.sym_idx
            d.rectangle(
                [x0, y0, x0 + cw - 3, y0 + ch_h - 3],
                fill=PS4_CARD_SEL if is_sel else PS4_CARD,
                outline=PS4_GLOW if is_sel else PS4_BORDER,
            )
            lbl = _sym_display(ch)
            tx = x0 + (10 if len(lbl) > 1 else 14)
            d.text((tx, y0 + 5), lbl, font=FONT_MD, fill=(255, 255, 255))
    else:
        d.rectangle([10, 88, LCD_WIDTH - 11, 198], fill=PS4_CARD, outline=PS4_BORDER)
        d.text((18, 96), "[ALPHA] Switch Mode: abc -> ABC -> 123 -> SYM", font=FONT_SM, fill=(140, 230, 255))
        if mode_label.startswith("123"):
            d.text((18, 114), "0-9 keys type DIGITS 0..9   ([2nd]+0..9 = !@#$%^&*())", font=FONT_SM, fill=(235, 245, 255))
            d.text((18, 132), "[.] .   [(-)] -   [+] +   [*] *   [/] /   [X,T] _   [STAT] @", font=FONT_SM, fill=(195, 222, 255))
        else:
            d.text((18, 114), "Green ALPHA keys type A-Z   ([0] = Space, [2nd] = Shift)", font=FONT_SM, fill=(235, 245, 255))
            d.text((18, 132), "[.] .   [(-)] /   [+] -   [X,T] :   [STAT] @/#", font=FONT_SM, fill=(195, 222, 255))
        d.text((18, 152), "[DEL] Backspace (hold to repeat)", font=FONT_SM, fill=(195, 222, 255))
        if allow_mask:
            vis_lbl = "HIDDEN (****)" if editor.masked else "VISIBLE"
            d.text((18, 172), f"[MODE] Password View: {vis_lbl}", font=FONT_SM, fill=(255, 225, 135))

    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=(7, 20, 52))
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=PS4_BORDER, width=1)
    foot = (
        "[ENTER/2nd] Insert  [Y=] Submit  [ALPHA] abc  [ANNUL] Cancel"
        if editor.mode == "SYM"
        else "[ENTER] Submit  [ALPHA] 123/SYM  [DEL] Del  [ANNUL] Cancel"
    )
    d.text((6, 222), foot[:54], font=FONT_SM, fill=(195, 220, 250))

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def run_text_prompt(
    link: CalcLink,
    title: str,
    subtitle: str,
    initial: str = "",
    mode: str = "abc",
    max_len: int = 64,
    allow_mask: bool = False,
    initial_masked: bool = False,
    accent: Tuple[int, int, int] = (48, 196, 150),
) -> Optional[str]:
    """Blocking text dialog with abc / ABC / 123 / SYM picker. Returns text or None if cancelled."""
    link.keypad.consume_edges()
    editor = PiTextInput(initial=initial, mode=mode, max_len=max_len, masked=initial_masked)
    dirty = True
    force_next = True
    prev_lbl = ""

    while link.connected:
        now = time.monotonic()
        lbl = editor.active_label(link.keypad)
        if lbl != prev_lbl:
            prev_lbl = lbl
            dirty = True

        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_text_prompt(
                title=title,
                subtitle=subtitle,
                editor=editor,
                mode_label=lbl,
                allow_mask=allow_mask,
                accent=accent,
                res_mode=ui_res,
            )
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=force_next, for_ui=True):
                return None
            dirty = False
            force_next = False
        else:
            if not link.poll_input() and not link.connected:
                return None

        kp = link.keypad
        if allow_mask and kp.debounced_press("MODE", 0.15, now):
            editor.masked = not editor.masked
            dirty = True
        action = editor.handle_keys(kp, now)
        if action == "cancel":
            kp.consume_edges()
            return None
        if action == "submit":
            kp.consume_edges()
            return editor.text
        if action == "changed":
            dirty = True

        kp.consume_edges()
        time.sleep(0.015)

    return None


ADMIN_HELPER_BIN = "/usr/local/sbin/pibrain-admin-helper"
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def admin_helper_cmd(sub_args: List[str]) -> List[str]:
    """Build privileged command for Pi-Brain Wi-Fi and APT management."""
    is_root = hasattr(os, "geteuid") and os.geteuid() == 0
    if is_root:
        local_py = os.path.join(SCRIPT_DIR, "pibrain_admin_helper.py")
        if os.path.isfile(local_py):
            return [sys.executable, local_py, *sub_args]
        if os.path.isfile(ADMIN_HELPER_BIN):
            return [ADMIN_HELPER_BIN, *sub_args]
    helper_bin = ADMIN_HELPER_BIN if os.path.isfile(ADMIN_HELPER_BIN) else os.path.join(SCRIPT_DIR, "pibrain_admin_helper.py")
    if is_root:
        return [sys.executable, helper_bin, *sub_args]
    return ["sudo", "-n", helper_bin, *sub_args]


def run_admin_json(
    sub_args: List[str],
    payload: Optional[Dict[str, Any]] = None,
    timeout: float = 25.0,
) -> Dict[str, Any]:
    """Execute a pibrain-admin-helper subcommand returning parsed JSON."""
    if os.name == "nt":
        return {"ok": False, "error": "Linux Pi required (running on Windows)"}
    cmd = admin_helper_cmd(sub_args)
    try:
        res = subprocess.run(
            cmd,
            input=(json.dumps(payload) if payload is not None else None),
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        out = (res.stdout or "").strip()
        if out:
            last_line = out.splitlines()[-1]
            data = json.loads(last_line)
            if isinstance(data, dict):
                return data
        err = (res.stderr or out or f"Helper exit {res.returncode}").strip()
        if "password" in err.lower() or "sudo:" in err.lower():
            err = "Reboot Pi once to activate helper perms"
        return {"ok": False, "error": err[:160]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": "Operation timed out"}
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:160]}


def spawn_admin_stream(sub_args: List[str]) -> subprocess.Popen[str]:
    """Start a long-running helper command (e.g. apt-install) streaming stdout lines."""
    cmd = admin_helper_cmd(sub_args)
    return subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )

