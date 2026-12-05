"""
Pi-Brain OS Console Launcher
Runs headless on the Raspberry Pi 3B (or tests directly over USB from any PC).
When the TI-83 Premium CE connects with PIBRAIN.8xp open:
  - Displays live Raspberry Pi microSD storage space (e.g. 16GB/32GB/etc.)
  - Shows Wi-Fi IP, RAM, CPU temperature, and USB FPS
  - Lists all games/apps/ROMs installed on the Raspberry Pi
  - Launches Python Pi-Brain native games, X11 Linux apps/emulators (via Xvfb + uinput),
    or a full 320x240 Linux X11 Desktop streamed live over USB!
"""

from __future__ import annotations

import argparse
import glob
import importlib.util
import os
import shutil
import socket
import sys
import textwrap
import time
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pibrain_protocol import (
    CalcLink,
    LCD_HEIGHT,
    LCD_WIDTH,
    RES_AUTO,
    RES_FIVE,
    RES_FULL,
    RES_HALF,
    RES_ORDER,
    RES_SPECS,
    RES_THREE,
    current_clock_str,
    draw_tiny_text,
    effective_res_mode,
    res_dims,
    res_short_tag,
    scale_array_to_res,
)
from pibrain_ui import (
    PIBOS_ACCENT,
    PIBOS_BG,
    PIBOS_BORDER,
    PIBOS_CARD,
    PIBOS_CARD_ALT,
    PIBOS_CARD_SEL,
    PIBOS_GLOW,
    PIBOS_HDR,
    PIBOS_MUTED,
    pibos_backdrop,
)
try:
    from pibos_splash import draw_calculator_logo, render_boot_splash
except Exception:
    draw_calculator_logo = None
    render_boot_splash = None

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
BUILTIN_GAMES_DIR = os.path.join(SCRIPT_DIR, "games")


def _default_user_games_dir() -> str:
    p_new = os.path.expanduser("~/pibos_games")
    p_old = os.path.expanduser("~/pi_games")
    if os.path.exists(p_new) or not os.path.exists(p_old):
        return p_new
    return p_old


DEFAULT_USER_GAMES_DIR = _default_user_games_dir()


@dataclass
class GameEntry:
    title: str
    kind: str  # "native_py", "xvfb_py", "xvfb_sh", "desktop", "rom", "sysinfo"
    path: str
    subtitle: str


def _load_fonts() -> Tuple[ImageFont.ImageFont, ImageFont.ImageFont, ImageFont.ImageFont]:
    candidates = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ]
    font_path = next((p for p in candidates if os.path.exists(p)), None)
    if font_path:
        try:
            return (
                ImageFont.truetype(font_path, 14),
                ImageFont.truetype(font_path, 11),
                ImageFont.truetype(font_path, 9),
            )
        except Exception:
            pass
    d = ImageFont.load_default()
    return d, d, d


FONT_LG, FONT_MD, FONT_SM = _load_fonts()


def get_wifi_ip() -> str:
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(0.1)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "offline"


def get_cpu_temp_c() -> Optional[float]:
    path = "/sys/class/thermal/thermal_zone0/temp"
    if os.path.exists(path):
        try:
            with open(path, "r", encoding="utf-8") as f:
                return int(f.read().strip()) / 1000.0
        except Exception:
            pass
    return None


def get_storage_stats(target_path: str) -> Tuple[float, float, float, float]:
    """Returns (used_gb, free_gb, total_gb, used_pct)."""
    check_path = target_path if os.path.exists(target_path) else os.path.expanduser("~")
    usage = shutil.disk_usage(check_path)
    total_gb = usage.total / (1024 ** 3)
    free_gb = usage.free / (1024 ** 3)
    used_gb = usage.used / (1024 ** 3)
    pct = (usage.used / usage.total * 100.0) if usage.total else 0.0
    return used_gb, free_gb, total_gb, pct


def scan_games(user_games_dir: str) -> List[GameEntry]:
    entries: List[GameEntry] = [
        GameEntry(
            title="Resolution",
            kind="display_cfg",
            path="",
            subtitle="Set Global Res (64..320)",
        )
    ]
    os.makedirs(user_games_dir, exist_ok=True)

    seen_paths = set()
    seen_names = set()
    folders = [(BUILTIN_GAMES_DIR, "Pi Demo"), (user_games_dir, "SD Game")]
    alt_old_dir = os.path.expanduser("~/pi_games")
    if os.path.isdir(alt_old_dir) and os.path.abspath(alt_old_dir) != os.path.abspath(user_games_dir):
        folders.append((alt_old_dir, "SD Game"))

    for folder, tag in folders:
        if not os.path.isdir(folder):
            continue
        for fname in sorted(os.listdir(folder)):
            if fname.startswith(".") or fname == "__pycache__":
                continue
            fpath = os.path.join(folder, fname)
            rpath = os.path.realpath(fpath)
            if rpath in seen_paths or fname.lower() in seen_names or os.path.isdir(fpath):
                continue
            seen_paths.add(rpath)
            seen_names.add(fname.lower())

            lower = fname.lower()
            nice_name = os.path.splitext(fname)[0].replace("_", " ").strip()
            # Strip numeric sort prefixes like "01 "
            if len(nice_name) > 3 and nice_name[:2].isdigit() and nice_name[2] == " ":
                nice_name = nice_name[3:]

            if lower.endswith(".py"):
                is_native = False
                try:
                    with open(fpath, "r", encoding="utf-8", errors="ignore") as f:
                        src = f.read(4096)
                    if "def run_pibrain" in src:
                        is_native = True
                except OSError:
                    pass
                entries.append(
                    GameEntry(
                        title=nice_name[:24],
                        kind="native_py" if is_native else "xvfb_py",
                        path=fpath,
                        subtitle=f"{tag} • {'Fast USB' if is_native else 'X11'}",
                    )
                )
            elif lower.endswith(".sh") or (os.name != "nt" and os.access(fpath, os.X_OK)):
                entries.append(
                    GameEntry(
                        title=nice_name[:24],
                        kind="xvfb_sh",
                        path=fpath,
                        subtitle=f"{tag} • Linux App",
                    )
                )
            elif lower.endswith((".gb", ".gbc", ".gba", ".nes", ".sfc", ".smc", ".md", ".gen")):
                ext = os.path.splitext(fname)[1].upper().lstrip(".")
                entries.append(
                    GameEntry(
                        title=nice_name[:24],
                        kind="rom",
                        path=fpath,
                        subtitle=f"{tag} • {ext} ROM",
                    )
                )

    entries.append(
        GameEntry(
            title="Web Browser (NetSurf)",
            kind="browser",
            path="",
            subtitle="Wi-Fi Web Browser (320x240)",
        )
    )
    entries.append(
        GameEntry(
            title="pibfetch (Perf/DLSS)",
            kind="pibfetch",
            path="",
            subtitle="USB Speed, CPU/RAM, DLSS, FG",
        )
    )
    entries.append(
        GameEntry(
            title="Overclock (Pi & CE)",
            kind="overclock",
            path="",
            subtitle="Pi 3B MHz + CE Hardware",
        )
    )
    entries.append(
        GameEntry(
            title="PIBos App Store",
            kind="appstore",
            path="",
            subtitle="Install Games & Apps (APT)",
        )
    )
    entries.append(
        GameEntry(
            title="Wi-Fi Settings",
            kind="wifi_cfg",
            path="",
            subtitle="Scan, Connect & 123 Keys",
        )
    )
    entries.append(
        GameEntry(
            title="YouTube & Video (Pi)",
            kind="youtube",
            path="",
            subtitle="YouTube / Archive Stream",
        )
    )
    entries.append(
        GameEntry(
            title="Ongezellig (320x240)",
            kind="ongezellig",
            path="",
            subtitle="Full Series (60F + Subs)",
        )
    )
    entries.append(
        GameEntry(
            title="Linux X11 Desktop",
            kind="desktop",
            path="",
            subtitle="Openbox + Terminal",
        )
    )
    entries.append(
        GameEntry(
            title="Install Games & Storage",
            kind="sysinfo",
            path="",
            subtitle="How to add games to Pi SD",
        )
    )
    return entries


_draw_tiny_text = draw_tiny_text


def _gpu_status_summary() -> str:
    if os.name == "nt":
        return "PI LINUX ONLY"
    has_xorg = shutil.which("Xorg") is not None or os.path.exists("/usr/lib/xorg/Xorg")
    if not has_xorg:
        return "NO XORG PKG"
    drm_conn = any(
        "connected" in open(p, "r", encoding="utf-8", errors="ignore").read()
        for p in glob.glob("/sys/class/drm/card*-*/status")
        if os.path.exists(p)
    )
    if drm_conn:
        return "GPU:KMS READY"
    try:
        with open("/boot/firmware/cmdline.txt", "r", encoding="utf-8", errors="ignore") as f:
            if "video=HDMI-A-1:" in f.read():
                return "REBOOT FOR GPU"
    except OSError:
        pass
    return "GPU:NO HDMI-D"


def _pibos_cover_theme(entry: GameEntry) -> Tuple[Tuple[int, int, int], Tuple[int, int, int], str]:
    t = entry.title.lower()
    k = entry.kind
    if k == "display_cfg":
        return (12, 34, 24), PIBOS_ACCENT, "gear"
    if k == "pibfetch":
        return (12, 40, 28), PIBOS_GLOW, "fetch"
    if k == "overclock":
        return (18, 44, 24), (176, 255, 160), "bolt"
    if k == "appstore":
        return (44, 24, 16), (255, 168, 92), "store"
    if k == "wifi_cfg":
        return (12, 36, 44), (105, 240, 225), "wifi"
    if k == "youtube":
        return (46, 16, 22), (255, 130, 145), "video"
    if k == "ongezellig":
        return (42, 26, 14), (255, 198, 120), "tv"
    if k == "browser":
        return (14, 34, 48), (125, 225, 255), "globe"
    if k == "desktop":
        return (10, 28, 20), PIBOS_ACCENT, "term"
    if k == "sysinfo":
        return (14, 34, 28), (165, 240, 205), "sd"
    if "doom" in t:
        return (44, 14, 14), (255, 195, 75), "doom"
    if "openarena" in t or "arena" in t:
        return (48, 22, 12), (255, 205, 110), "arena"
    if "dodger" in t or "space" in t:
        return (14, 26, 48), (130, 235, 255), "rocket"
    if "brick" in t or "tetris" in t:
        return (14, 36, 42), (255, 215, 90), "bricks"
    if "bench" in t:
        return (12, 38, 28), PIBOS_GLOW, "gauge"
    return (14, 34, 24), PIBOS_GLOW, "pad"


def _draw_pibos_glyph(
    d: ImageDraw.ImageDraw, x0: int, y0: int, size: int, icon: str, fg: Tuple[int, int, int], bg: Tuple[int, int, int]
) -> None:
    m = size // 2
    q = max(2, size // 4)
    w_line = max(1, size // 14)
    x1, y1 = x0 + size - 1, y0 + size - 1
    if icon == "store":
        d.rectangle([x0 + q, y0 + q + 1, x1 - q, y1 - q + 1], outline=fg, width=w_line)
        d.arc([x0 + m - q // 2, y0 + q - 3, x0 + m + q // 2, y0 + q + 3], 180, 360, fill=fg, width=w_line)
    elif icon == "fetch":
        d.ellipse([x0 + q, y0 + q, x1 - q, y1 - q], outline=fg, width=w_line)
        d.line(
            [x0 + q + 1, y0 + m, x0 + m - 2, y0 + m - 3, x0 + m + 2, y0 + m + 3, x1 - q - 1, y0 + m],
            fill=PIBOS_ACCENT,
            width=w_line,
        )
    elif icon == "wifi":
        d.arc([x0 + 3, y0 + 3, x1 - 3, y1 - 2], 215, 325, fill=fg, width=w_line)
        d.arc([x0 + q, y0 + q + 1, x1 - q, y1 - 3], 215, 325, fill=fg, width=w_line)
        d.ellipse([x0 + m - 1, y1 - q, x0 + m + 1, y1 - q + 2], fill=fg)
    elif icon == "video":
        d.polygon([(x0 + q + 1, y0 + q), (x1 - q, y0 + m), (x0 + q + 1, y1 - q)], fill=fg)
    elif icon == "tv":
        d.rectangle([x0 + q - 1, y0 + q + 1, x1 - q + 1, y1 - q], outline=fg, width=w_line)
        d.line([x0 + m, y0 + q + 1, x0 + q + 1, y0 + 2], fill=fg, width=1)
        d.line([x0 + m, y0 + q + 1, x1 - q - 1, y0 + 2], fill=fg, width=1)
    elif icon == "globe":
        d.ellipse([x0 + q - 1, y0 + q - 1, x1 - q + 1, y1 - q + 1], outline=fg, width=w_line)
        d.line([x0 + q, y0 + m, x1 - q, y0 + m], fill=fg, width=1)
        d.line([x0 + m, y0 + q, x0 + m, y1 - q], fill=fg, width=1)
    elif icon == "gear":
        d.ellipse([x0 + q, y0 + q, x1 - q, y1 - q], outline=fg, width=max(1, size // 9))
        d.ellipse([x0 + m - 2, y0 + m - 2, x0 + m + 2, y0 + m + 2], fill=fg)
    elif icon == "term":
        d.line([x0 + q, y0 + q + 1, x0 + m, y0 + m, x0 + q, y1 - q - 1], fill=fg, width=w_line)
        d.line([x0 + m + 1, y1 - q - 1, x1 - q, y1 - q - 1], fill=fg, width=w_line)
    elif icon in ("doom", "arena"):
        d.polygon([(x0 + m, y0 + q - 1), (x1 - q + 1, y0 + m), (x0 + m, y1 - q + 1), (x0 + q - 1, y0 + m)], fill=fg)
        d.polygon([(x0 + m, y0 + m - 2), (x0 + m + 2, y0 + m), (x0 + m, y0 + m + 2), (x0 + m - 2, y0 + m)], fill=bg)
    elif icon == "rocket":
        d.polygon([(x0 + m, y0 + q - 1), (x1 - q, y1 - q), (x0 + m, y1 - q - 3), (x0 + q, y1 - q)], fill=fg)
    elif icon == "bricks":
        d.rectangle([x0 + q, y0 + q, x0 + m - 1, y0 + m - 1], fill=fg)
        d.rectangle([x0 + m + 1, y0 + q, x1 - q, y0 + m - 1], fill=PIBOS_ACCENT)
        d.rectangle([x0 + q, y0 + m + 1, x1 - q, y1 - q], fill=fg)
    elif icon == "gauge":
        d.arc([x0 + q - 1, y0 + q, x1 - q + 1, y1 - q + 2], 180, 360, fill=fg, width=w_line)
        d.line([x0 + m, y1 - q - 1, x1 - q - 1, y0 + q + 2], fill=(255, 225, 115), width=w_line)
    elif icon == "bolt":
        d.polygon(
            [
                (x0 + m + 2, y0 + q - 1),
                (x0 + q + 1, y0 + m + 1),
                (x0 + m, y0 + m + 1),
                (x0 + m - 2, y1 - q + 1),
                (x1 - q - 1, y0 + m - 1),
                (x0 + m, y0 + m - 1),
            ],
            fill=fg,
        )
    else:
        d.rounded_rectangle([x0 + q - 1, y0 + q + 1, x1 - q + 1, y1 - q - 1], radius=2, outline=fg, width=w_line)
        d.line([x0 + q + 2, y0 + m, x0 + q + 5, y0 + m], fill=fg, width=1)
        d.line([x0 + q + 3, y0 + m - 1, x0 + q + 3, y0 + m + 1], fill=fg, width=1)


def _draw_pibos_cover(d: ImageDraw.ImageDraw, x0: int, y0: int, size: int, entry: GameEntry) -> None:
    bg, fg, icon = _pibos_cover_theme(entry)
    x1, y1 = x0 + size - 1, y0 + size - 1
    d.rounded_rectangle([x0, y0, x1, y1], radius=max(4, size // 7), fill=bg, outline=PIBOS_BORDER, width=1)
    if entry.kind == "sysinfo" and draw_calculator_logo is not None and size >= 32:
        draw_calculator_logo(d, x0 + 5, y0 + 5, size - 10, bg=(12, 24, 18), accent=PIBOS_ACCENT)
    else:
        _draw_pibos_glyph(d, x0 + 2, y0 + 2, size - 4, icon, fg, bg)


def _render_launcher_compact(
    w: int,
    h: int,
    games: List[GameEntry],
    selected: int,
    ip_addr: str,
    fps: float,
    res_label: str,
    toast: str,
    focus_top: bool = False,
    top_idx: int = 0,
) -> np.ndarray:
    """Pixel-crisp Matrix-Obsidian PIBos menu rendered natively at 64x48..192x144."""
    arr = pibos_backdrop(w, h).copy()
    hdr_h = 7
    ftr_h = 7
    arr[:hdr_h, :] = PIBOS_HDR
    arr[hdr_h, :] = PIBOS_ACCENT
    clk = current_clock_str()

    max_chars = max(10, (w - 2) // 4)
    hdr_txt = f"PIBos {clk}" if w <= 112 else f"PIBos {res_label} {clk} {ip_addr[:8]}"
    _draw_tiny_text(arr, 1, 1, hdr_txt[:max_chars], PIBOS_GLOW)

    row_h = 7
    top_y = hdr_h + 2
    vis = max(1, (h - top_y - ftr_h - 1) // row_h)
    first = max(0, min(max(0, len(games) - vis), selected - vis // 2))
    for slot in range(vis):
        idx = first + slot
        if idx >= len(games):
            break
        ry = top_y + slot * row_h
        is_sel = idx == selected
        if is_sel:
            arr[ry : ry + 6, :] = PIBOS_CARD_SEL
            arr[ry : ry + 6, :2] = PIBOS_ACCENT
        prefix = ">" if is_sel else " "
        _draw_tiny_text(
            arr,
            3,
            ry + 1,
            f"{prefix}{games[idx].title}"[: max_chars - 1],
            (245, 255, 248) if is_sel else PIBOS_MUTED,
        )

    arr[h - ftr_h :, :] = PIBOS_HDR
    ftr = toast if toast else ("[UP/DN] [ENT]GO" if w < 120 else "[UP/DN]MOVE [ENT]RUN [STAT]RES")
    _draw_tiny_text(arr, 1, h - ftr_h + 1, ftr[:max_chars], (255, 226, 130) if toast else PIBOS_ACCENT)
    return arr


def render_launcher_frame(
    games: List[GameEntry],
    selected: int,
    scroll: int,
    user_games_dir: str,
    ip_addr: str,
    temp_c: Optional[float],
    fps: float,
    toast: str,
    res_mode: str = RES_FULL,
    global_tag: str = "AUTO",
    focus_top: bool = False,
    top_idx: int = 0,
    dlss_mode: str = "off",
    framegen_mode: str = "off",
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        return _render_launcher_compact(tw, th, games, selected, ip_addr, fps, global_tag, toast)

    img = Image.fromarray(pibos_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
    d = ImageDraw.Draw(img)
    clk = current_clock_str()

    # PIBos Top Brand Bar (Calculator Logo + PIBos + Network/Perf + Live Clock)
    d.rectangle([0, 0, LCD_WIDTH - 1, 22], fill=PIBOS_HDR)
    d.line([0, 23, LCD_WIDTH - 1, 23], fill=PIBOS_ACCENT, width=1)
    if draw_calculator_logo is not None:
        draw_calculator_logo(d, 5, 2, 18, bg=(12, 24, 18), accent=PIBOS_ACCENT)
    else:
        d.rectangle([6, 4, 20, 18], fill=PIBOS_CARD_SEL, outline=PIBOS_ACCENT)
    d.text((27, 4), "PIBos", font=FONT_LG, fill=PIBOS_GLOW)

    online = ip_addr != "offline"
    d.ellipse([76, 8, 82, 14], fill=(64, 240, 145) if online else (235, 145, 55))
    net_lbl = ip_addr[:14] if online else "offline"
    perf_bits = []
    if dlss_mode != "off":
        perf_bits.append(f"DLSS:{dlss_mode[:1].upper()}")
    if framegen_mode != "off":
        perf_bits.append("FG")
    if temp_c is not None:
        perf_bits.append(f"{temp_c:.0f}C")
    if fps > 0.1:
        perf_bits.append(f"{fps:.0f}f")
    mid_txt = f"{net_lbl} {' '.join(perf_bits)}"
    d.text((87, 6), mid_txt[:26], font=FONT_SM, fill=PIBOS_MUTED)
    d.text((277, 5), clk, font=FONT_MD, fill=(240, 255, 246))

    # Left Pane: Clean Single Vertical Menu (7 spacious rows)
    n_total = len(games)
    vis_rows = 7
    safe_sel = selected % n_total if n_total else 0
    if safe_sel < scroll:
        view_top = safe_sel
    elif safe_sel >= scroll + vis_rows:
        view_top = safe_sel - vis_rows + 1
    else:
        view_top = max(0, min(max(0, n_total - vis_rows), scroll))

    list_x0, list_x1 = 6, 185
    list_y0 = 28
    row_h = 24
    row_step = 26

    for slot in range(vis_rows):
        idx = view_top + slot
        if idx >= n_total:
            break
        g = games[idx]
        ry = list_y0 + slot * row_step
        is_sel = idx == safe_sel
        row_bg = PIBOS_CARD_SEL if is_sel else PIBOS_CARD
        row_out = PIBOS_GLOW if is_sel else PIBOS_BORDER
        d.rounded_rectangle([list_x0, ry, list_x1, ry + row_h], radius=4, fill=row_bg, outline=row_out)
        if is_sel:
            d.rectangle([list_x0 + 1, ry + 3, list_x0 + 4, ry + row_h - 3], fill=PIBOS_ACCENT)

        bg_ic, fg_ic, icon_name = _pibos_cover_theme(g)
        _draw_pibos_glyph(d, list_x0 + 7, ry + 4, 16, icon_name, fg_ic, bg_ic)
        title_col = (248, 255, 250) if is_sel else (206, 232, 218)
        d.text((list_x0 + 27, ry + 6), g.title[:22], font=FONT_SM if len(g.title) > 14 else FONT_MD, fill=title_col)

    # Tiny vertical scroll indicator on list right edge
    if n_total > vis_rows:
        trk_y0, trk_y1 = list_y0 + 2, list_y0 + vis_rows * row_step - 4
        d.line([188, trk_y0, 188, trk_y1], fill=(18, 52, 34), width=2)
        thumb_h = max(16, int((trk_y1 - trk_y0) * vis_rows / float(n_total)))
        thumb_y = trk_y0 + int((trk_y1 - trk_y0 - thumb_h) * (view_top / float(max(1, n_total - vis_rows))))
        d.line([188, thumb_y, 188, thumb_y + thumb_h], fill=PIBOS_ACCENT, width=2)

    # Right Top Pane: Particular Inspector Card for highlighted entry
    ins_x0, ins_x1 = 193, LCD_WIDTH - 6
    d.rounded_rectangle([ins_x0, 28, ins_x1, 146], radius=5, fill=PIBOS_CARD_ALT, outline=PIBOS_BORDER)
    if games:
        cur_entry = games[safe_sel]
        d.text((ins_x1 - 36, 33), f"{safe_sel + 1}/{n_total}", font=FONT_SM, fill=PIBOS_MUTED)
        _draw_pibos_cover(d, ins_x0 + 36, 34, 44, cur_entry)
        d.text(
            (ins_x0 + 7, 84),
            cur_entry.title[:19],
            font=FONT_SM if len(cur_entry.title) > 15 else FONT_MD,
            fill=PIBOS_GLOW,
        )
        sub_src = f"Global: {global_tag}" if cur_entry.kind == "display_cfg" else cur_entry.subtitle
        wrapped = textwrap.wrap(sub_src, width=18)
        for li, line_txt in enumerate(wrapped[:2]):
            d.text((ins_x0 + 7, 102 + li * 13), line_txt, font=FONT_SM, fill=(210, 238, 224))
        d.rounded_rectangle([ins_x0 + 28, 129, ins_x1 - 28, 142], radius=3, fill=PIBOS_CARD_SEL, outline=PIBOS_ACCENT)
        d.text((ins_x0 + 44, 131), "LAUNCH", font=FONT_SM, fill=(255, 255, 255))

    # Right Bottom Pane: Live MicroSD & Perf Status Card
    used_gb, free_gb, total_gb, pct = get_storage_stats(user_games_dir)
    d.rounded_rectangle([ins_x0, 151, ins_x1, 209], radius=5, fill=PIBOS_CARD, outline=PIBOS_BORDER)
    d.text((ins_x0 + 7, 156), f"SD {free_gb:.1f}/{total_gb:.0f}GB", font=FONT_SM, fill=(230, 250, 238))
    bar_x0, bar_y0, bar_x1, bar_y1 = ins_x0 + 7, 170, ins_x1 - 7, 176
    d.rectangle([bar_x0, bar_y0, bar_x1, bar_y1], fill=(6, 16, 12), outline=PIBOS_BORDER)
    fill_w = max(2, int((bar_x1 - bar_x0 - 2) * min(100.0, max(2.0, pct)) / 100.0))
    bar_col = PIBOS_ACCENT if pct < 75 else ((240, 190, 50) if pct < 90 else (235, 70, 70))
    d.rectangle([bar_x0 + 1, bar_y0 + 1, bar_x0 + 1 + fill_w, bar_y1 - 1], fill=bar_col)
    d.text((ins_x0 + 7, 181), f"RES:{global_tag[:4]} FG:{framegen_mode[:4].upper()}", font=FONT_SM, fill=PIBOS_MUTED)
    d.text((ins_x0 + 7, 194), f"DLSS:{dlss_mode[:4].upper()} [STAT]", font=FONT_SM, fill=PIBOS_ACCENT)

    # Bottom Footer Guide Bar
    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=PIBOS_HDR)
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=PIBOS_BORDER, width=1)
    footer = toast if toast else "[UP/DN] Move   [ENTER] Open   [STAT] Res   [ON] Quit"
    d.text((8, 222), footer[:52], font=FONT_SM, fill=(255, 226, 130) if toast else PIBOS_MUTED)

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _ensure_netsurf_hotlist() -> None:
    """Populate lightweight HTML bookmarks (including Invidious HTML) if absent."""
    html = (
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"
        "<TITLE>PIBos Bookmarks</TITLE><H1>PIBos Bookmarks</H1>\n<DL><p>\n"
        '<DT><A HREF="https://lite.duckduckgo.com">DuckDuckGo Lite (Search)</A>\n'
        '<DT><A HREF="https://inv.nadeko.net">YouTube HTML (Invidious)</A>\n'
        '<DT><A HREF="https://en.m.wikipedia.org">Wikipedia Mobile</A>\n'
        '<DT><A HREF="https://68k.news">68k Lightweight News</A>\n'
        "</DL><p>\n"
    )
    for d in ("~/.netsurf", "~/.config/netsurf"):
        path = os.path.join(os.path.expanduser(d), "Hotlist")
        if not os.path.exists(path):
            try:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as fp:
                    fp.write(html)
            except OSError:
                pass


def show_message_screen(link: CalcLink, title: str, lines: List[str], wait_key: bool = True) -> None:
    ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
    clk = current_clock_str()
    tw, th = res_dims(ui_res)
    if tw < 240:
        arr = pibos_backdrop(tw, th).copy()
        arr[:7, :] = PIBOS_HDR
        mc = max(10, (tw - 2) // 4)
        _draw_tiny_text(arr, 1, 1, title[:mc], PIBOS_ACCENT)
        y = 9
        for line in lines:
            wrapped = textwrap.wrap(line, width=mc) if line else [""]
            for sub in wrapped:
                if y + 6 > th - 8:
                    break
                _draw_tiny_text(arr, 1, y, sub, (240, 255, 248))
                y += 6
        if wait_key:
            arr[th - 7 :, :] = PIBOS_HDR
            _draw_tiny_text(arr, 1, th - 6, "[CLEAR/ENT] BACK"[:mc], PIBOS_ACCENT)
        link.send_frame_rgb(arr, res_mode=ui_res, force_full=True, for_ui=True)
    else:
        img = Image.fromarray(pibos_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
        d = ImageDraw.Draw(img)
        d.rounded_rectangle([10, 12, LCD_WIDTH - 11, LCD_HEIGHT - 13], radius=6, fill=PIBOS_CARD, outline=PIBOS_GLOW)
        d.text((20, 22), title[:24], font=FONT_LG, fill=PIBOS_ACCENT)
        d.text((262, 24), clk, font=FONT_MD, fill=PIBOS_MUTED)
        y = 48
        for line in lines:
            wrapped = textwrap.wrap(line, width=44) if line else [""]
            for sub in wrapped:
                if y > 190:
                    break
                d.text((20, y), sub, font=FONT_SM, fill=(238, 255, 246))
                y += 15
        if wait_key:
            d.text((20, 206), "Press [ANNUL/CLEAR] or [ENTER] to go back", font=FONT_SM, fill=PIBOS_ACCENT)
        link.send_frame_rgb(np.array(img, dtype=np.uint8), force_full=True, for_ui=True)

    if not wait_key:
        return

    while link.connected:
        link.poll_input()
        hit = (
            link.keypad.just_pressed("CLEAR")
            or link.keypad.just_pressed("ENTER")
            or link.keypad.just_pressed("2ND")
        )
        link.keypad.consume_edges()
        if hit:
            break
        time.sleep(0.02)


def _render_display_menu_frame(
    ui_res: str,
    cursor: int,
    active_res: str,
    apply_everything: bool,
    gpu_state: str,
) -> np.ndarray:
    items: List[Tuple[str, str]] = [
        (RES_AUTO, "AUTO (App Default)"),
    ]
    for rm in RES_ORDER:
        items.append((rm, RES_SPECS[rm][10]))
    items.append(("__SCOPE__", f"On Everything: {'YES' if apply_everything else 'APPS ONLY'}"))

    clk = current_clock_str()
    tw, th = res_dims(ui_res)
    if tw < 240:
        arr = pibos_backdrop(tw, th).copy()
        arr[:7, :] = PIBOS_HDR
        mc = max(10, (tw - 2) // 4)
        cur_lbl = "AUTO" if active_res == RES_AUTO else active_res
        _draw_tiny_text(arr, 1, 1, f"SET:{cur_lbl} {clk}"[:mc], PIBOS_ACCENT)
        vis = max(1, (th - 16) // 7)
        first = max(0, min(len(items) - vis, cursor - vis // 2))
        for slot in range(vis):
            idx = first + slot
            if idx >= len(items):
                break
            key, lbl = items[idx]
            ry = 8 + slot * 7
            is_sel = idx == cursor
            is_act = (key == active_res)
            if is_sel:
                arr[ry : ry + 6, :] = PIBOS_CARD_SEL
            mark = "*" if is_act else (">" if is_sel else " ")
            short = key if key in RES_SPECS else ("ALL:" + ("ON" if apply_everything else "OFF") if key == "__SCOPE__" else "AUTO")
            txt = f"{mark}{lbl}" if tw >= 120 else f"{mark}{short}"
            col = PIBOS_ACCENT if is_act else ((248, 255, 250) if is_sel else PIBOS_MUTED)
            _draw_tiny_text(arr, 1, ry + 1, txt[:mc], col)
        arr[th - 7 :, :] = PIBOS_HDR
        _draw_tiny_text(arr, 1, th - 6, "[ENT]SET [CLR]BACK"[:mc], PIBOS_ACCENT)
        return arr

    img = Image.fromarray(pibos_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=PIBOS_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=PIBOS_ACCENT, width=1)
    d.text((8, 5), "PIBos DISPLAY SETTINGS", font=FONT_LG, fill=PIBOS_GLOW)
    d.text((184, 7), gpu_state[:14], font=FONT_SM, fill=PIBOS_ACCENT)
    d.text((274, 6), clk, font=FONT_MD, fill=PIBOS_GLOW)

    y0 = 30
    row_h = 18
    for idx, (key, lbl) in enumerate(items):
        ry = y0 + idx * row_h
        is_sel = idx == cursor
        is_act = (key == active_res)
        bg = PIBOS_CARD_SEL if is_sel else ((14, 46, 32) if is_act else PIBOS_CARD)
        outline = PIBOS_GLOW if is_sel else (PIBOS_ACCENT if is_act else PIBOS_BORDER)
        d.rounded_rectangle([8, ry, LCD_WIDTH - 9, ry + row_h - 2], radius=3, fill=bg, outline=outline)
        prefix = "*" if is_act else (">" if is_sel else " ")
        col = PIBOS_GLOW if is_act else ((248, 255, 250) if is_sel else PIBOS_MUTED)
        d.text((14, ry + 3), f"{prefix} {lbl}", font=FONT_SM, fill=col)

    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=PIBOS_HDR)
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=PIBOS_BORDER, width=1)
    d.text((8, 222), "[UP/DN] Select  [ENT] Apply  [L/R] Scope  [CLR] Back", font=FONT_SM, fill=PIBOS_MUTED)
    arr = np.array(img, dtype=np.uint8)
    return arr if ui_res == RES_FULL else scale_array_to_res(arr, ui_res)


def run_display_settings_menu(link: CalcLink) -> None:
    keys: List[str] = [RES_AUTO] + list(RES_ORDER) + ["__SCOPE__"]
    active_res = link.global_res_override if link.global_res_override in RES_SPECS else RES_AUTO
    apply_everything = link.override_everything
    cursor = keys.index(active_res) if active_res in keys else 0
    gpu_state = _gpu_status_summary()
    dirty = True

    while link.connected:
        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = _render_display_menu_frame(ui_res, cursor, active_res, apply_everything, gpu_state)
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=True, for_ui=True):
                break
            dirty = False
        else:
            if not link.poll_input() and not link.connected:
                break

        kp = link.keypad
        if kp.just_pressed("CLEAR"):
            kp.consume_edges()
            break
        if kp.just_pressed("UP"):
            cursor = (cursor - 1) % len(keys)
            dirty = True
        elif kp.just_pressed("DOWN"):
            cursor = (cursor + 1) % len(keys)
            dirty = True
        if kp.just_pressed("LEFT") or kp.just_pressed("RIGHT") or kp.just_pressed("MODE"):
            apply_everything = not apply_everything
            link.set_display_config(active_res, apply_everything, persist=True)
            dirty = True
        if kp.just_pressed("ENTER") or kp.just_pressed("2ND"):
            chosen = keys[cursor]
            if chosen == "__SCOPE__":
                apply_everything = not apply_everything
            else:
                active_res = chosen
            link.set_display_config(active_res, apply_everything, persist=True)
            dirty = True
        kp.consume_edges()
        time.sleep(0.015)


def launch_entry(link: CalcLink, entry: GameEntry, user_games_dir: str, ip_addr: str) -> None:
    if entry.kind == "sysinfo":
        used_gb, free_gb, total_gb, pct = get_storage_stats(user_games_dir)
        show_message_screen(
            link,
            "PIBos Storage & Games",
            [
                f"MicroSD Free: {free_gb:.2f} GB / {total_gb:.2f} GB ({pct:.0f}% used)",
                f"Games Folder: {user_games_dir}",
                f"Pi Network IP: {ip_addr}",
                "",
                "How to install new games onto PIBos:",
                f"1. Copy .py, .sh, or ROMs into {user_games_dir}",
                "   via App Store, SSH/SCP, or USB stick",
                "2. Press [ALPHA] in launcher to refresh list",
                "3. Inside any X11 game: hold [GRAPH]+[CLEAR] to exit",
            ],
        )
        return

    if entry.kind == "display_cfg":
        run_display_settings_menu(link)
        link.prev_frame = None
        return

    if entry.kind == "pibfetch":
        try:
            from pibrain_fetch import run_pibfetch_app

            link.prev_frame = None
            run_pibfetch_app(link, storage_path=user_games_dir)
        except Exception as exc:
            show_message_screen(link, "PibFetch Error", [str(exc), "", "Press [CLEAR] to go back."])
        link.prev_frame = None
        return

    if entry.kind == "overclock":
        try:
            from pibrain_oc import run_overclock_app

            link.prev_frame = None
            run_overclock_app(link)
        except Exception as exc:
            show_message_screen(link, "Overclock Error", [str(exc), "", "Press [CLEAR] to go back."])
        link.prev_frame = None
        return

    if entry.kind == "appstore":
        try:
            from pibrain_store import StoreApp, run_app_store

            def _launch_from_store(app: StoreApp) -> None:
                if app.script_name:
                    spath = os.path.join(user_games_dir, app.script_name)
                    if os.path.isfile(spath):
                        launch_entry(
                            link,
                            GameEntry(title=app.name, kind="xvfb_sh", path=spath, subtitle="Store App"),
                            user_games_dir,
                            ip_addr,
                        )
                        return
                if app.builtin_kind:
                    launch_entry(
                        link,
                        GameEntry(title=app.name, kind=app.builtin_kind, path="", subtitle="Store App"),
                        user_games_dir,
                        ip_addr,
                    )
                    return
                if app.detect_bin and shutil.which(app.detect_bin) and os.name != "nt":
                    from xvfb_bridge import run_in_xvfb

                    run_in_xvfb(link, [app.detect_bin], with_openbox=True, dither=False)

            link.prev_frame = None
            run_app_store(link, user_games_dir, on_launch_app=_launch_from_store)
        except Exception as exc:
            show_message_screen(link, "App Store Error", [str(exc), "", "Press [CLEAR] to go back."])
        link.prev_frame = None
        return

    if entry.kind == "wifi_cfg":
        try:
            from pibrain_wifi import run_wifi_app

            link.prev_frame = None
            run_wifi_app(link)
        except Exception as exc:
            show_message_screen(link, "Wi-Fi Error", [str(exc), "", "Press [CLEAR] to go back."])
        link.prev_frame = None
        return

    if entry.kind == "youtube":
        try:
            from pibrain_youtube import run_youtube_app

            link.prev_frame = None
            run_youtube_app(link)
        except Exception as exc:
            show_message_screen(link, "YouTube Error", [str(exc), "", "Press [CLEAR] to go back."])
        link.prev_frame = None
        return

    if entry.kind == "ongezellig":
        try:
            from pibrain_ongezellig import run_ongezellig_menu

            link.prev_frame = None
            run_ongezellig_menu(link)
        except Exception as exc:
            show_message_screen(link, "Ongezellig Error", [str(exc), "", "Press [CLEAR] to go back."])
        link.prev_frame = None
        return

    if entry.kind == "native_py":
        try:
            spec = importlib.util.spec_from_file_location("pibrain_native_game", entry.path)
            if spec and spec.loader:
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                fn: Optional[Callable[[CalcLink], None]] = getattr(mod, "run_pibrain", None)
                if fn is not None:
                    link.prev_frame = None
                    fn(link)
                    link.prev_frame = None
                    return
        except Exception as exc:
            show_message_screen(link, "App Error", [str(exc), "", "Press [CLEAR] to go back."])
            link.prev_frame = None
            return

    # Everything else uses Linux Xvfb + uinput
    if os.name == "nt":
        show_message_screen(
            link,
            "Linux X11 Required",
            [
                f"'{entry.title}' runs in Linux Xvfb + uinput.",
                "Run PIBos on your Raspberry Pi 3B to launch",
                "X11 Desktop, shell apps, and ROM emulators!",
            ],
        )
        return

    from xvfb_bridge import run_in_xvfb

    try:
        if entry.kind == "browser":
            browser_bin = shutil.which("netsurf-gtk") or shutil.which("dillo")
            if not browser_bin:
                raise RuntimeError("No browser installed. Run: sudo apt install -y netsurf-gtk")
            _ensure_netsurf_hotlist()
            show_message_screen(
                link,
                "Starting Web Browser...",
                [
                    "[ENTER] Clicks box & starts [abc] typing!",
                    "[2nd] Clicks link   [+]/[-] Scrolls",
                    "[ANNUL] Cancels typing -> back to MOUSE",
                    "Hold [GRAPH] + [ANNUL] to exit.",
                ],
                wait_key=False,
            )
            time.sleep(0.8)
            run_in_xvfb(
                link,
                [browser_bin, "https://lite.duckduckgo.com"],
                with_openbox=True,
                dither=False,
                start_mode="MOUSE",
                app_profile="browser",
            )
        elif entry.kind == "desktop":
            term = shutil.which("xterm") or shutil.which("lxterminal") or shutil.which("sh")
            if not term:
                raise RuntimeError("No terminal (xterm) installed.")
            show_message_screen(
                link,
                "Starting Linux X11 Terminal...",
                [
                    "Starts in [abc] typing mode (green keys!)",
                    "[ALPHA] switches abc/123 | [0]=Space [2nd]=Shift",
                    "[MODE] cycles abc -> 123 -> MOUSE -> GAME",
                    "Hold [GRAPH] + [ANNUL] to exit.",
                ],
                wait_key=False,
            )
            time.sleep(0.9)
            run_in_xvfb(
                link,
                [term, "-fa", "Monospace", "-fs", "8", "-geometry", "50x18+4+4"],
                with_openbox=True,
                dither=False,
                start_mode="ABC",
                app_profile="terminal",
            )
        elif entry.kind == "xvfb_py":
            run_in_xvfb(link, [sys.executable, entry.path], with_openbox=False, dither=False)
        elif entry.kind == "xvfb_sh":
            res_mode: Optional[str] = None
            fb_res = (LCD_WIDTH, LCD_HEIGHT)
            force_fb_320 = False
            use_gpu = False
            try:
                with open(entry.path, "r", encoding="utf-8", errors="ignore") as sf:
                    hdr = sf.read(768)
                for rm_cand in RES_ORDER:
                    if f"PIBRAIN_RES={rm_cand}" in hdr:
                        res_mode = rm_cand
                        fb_res = res_dims(rm_cand)
                        break
                if res_mode is None and "PIBRAIN_HALF_RES=1" in hdr:
                    res_mode = RES_HALF
                if "PIBRAIN_FB=320x240" in hdr:
                    force_fb_320 = True
                    fb_res = (LCD_WIDTH, LCD_HEIGHT)
                if "PIBRAIN_GPU=1" in hdr:
                    use_gpu = True
            except OSError:
                pass
            if link.global_res_override in RES_SPECS:
                res_mode = link.global_res_override
                if not force_fb_320:
                    gw, gh = res_dims(res_mode)
                    fb_res = (max(128, gw), max(96, gh)) if use_gpu else (gw, gh)
            elif use_gpu and res_mode is not None and not force_fb_320:
                gw, gh = res_dims(res_mode)
                fb_res = (max(128, gw), max(96, gh))
            extra_env = {
                "PIBRAIN_TARGET_RES": res_mode or RES_FULL,
                "PIBRAIN_TARGET_W": str(fb_res[0]),
                "PIBRAIN_TARGET_H": str(fb_res[1]),
            }
            run_in_xvfb(
                link,
                ["bash", entry.path],
                res_mode=res_mode,
                fb_res=fb_res,
                with_openbox=not use_gpu,
                prefer_gpu=use_gpu,
                dither=False,
                extra_env=extra_env,
            )
        elif entry.kind == "rom":
            ext = os.path.splitext(entry.path)[1].lower()
            cmd: Optional[List[str]] = None
            if ext in (".gb", ".gbc", ".gba") and shutil.which("mgba-qt"):
                cmd = ["mgba-qt", "-f", entry.path]
            elif shutil.which("mednafen"):
                cmd = ["mednafen", entry.path]
            elif shutil.which("retroarch"):
                cmd = ["retroarch", "-f", entry.path]
            if not cmd:
                raise RuntimeError("Install mgba-qt, mednafen, or retroarch on Pi to run ROMs.")
            run_in_xvfb(link, cmd, half_res=True, dither=False)
    except Exception as exc:
        show_message_screen(link, "Launch Error", [str(exc), "", "Press [CLEAR] or [ENTER] to continue."])

    link.prev_frame = None


def run_launcher(port: Optional[str], user_games_dir: str) -> None:
    link = CalcLink(port=port)
    print(f"[pibos] Games folder: {user_games_dir}")
    print("[pibos] Waiting for TI-83 Premium CE (open PIBRAIN.8xp)...")

    while True:
        if not link.connected:
            if not link.connect(timeout_s=0.5):
                time.sleep(0.4)
                continue
            print(f"[pibos] Connected to calculator on {link.port_name}")
            if render_boot_splash is not None:
                try:
                    ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
                    rw, rh = res_dims(ui_res)
                    splash = render_boot_splash(rw, rh, step=6, status="PIBos MATRIX LINK READY", progress=1.0)
                    link.send_frame_rgb(splash, res_mode=ui_res, force_full=True, for_ui=True)
                    time.sleep(0.45)
                except Exception:
                    pass

        games = scan_games(user_games_dir)
        selected = 1 if len(games) > 1 else 0
        scroll = 0
        vis_rows = 7
        toast = ""
        toast_until = 0.0
        just_updated_flag = os.path.join(SCRIPT_DIR, ".just_updated")
        if os.path.exists(just_updated_flag):
            toast = "PIBos Updated!"
            toast_until = time.monotonic() + 5.0
            try:
                os.remove(just_updated_flag)
            except OSError:
                pass
        last_meta_check = 0.0
        last_ui_draw = 0.0
        ip_addr = get_wifi_ip()
        temp_c = get_cpu_temp_c()
        force_next = True
        ui_dirty = True

        while link.connected:
            now = time.monotonic()
            if now - last_meta_check > 3.0:
                ip_addr = get_wifi_ip()
                temp_c = get_cpu_temp_c()
                last_meta_check = now
                ui_dirty = True

            if toast and now > toast_until:
                toast = ""
                ui_dirty = True

            if ui_dirty or force_next or (now - last_ui_draw >= 1.0):
                ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
                g_tag = res_short_tag(link.global_res_override) if link.global_res_override in RES_SPECS else "AUTO"
                rgb = render_launcher_frame(
                    games=games,
                    selected=selected,
                    scroll=scroll,
                    user_games_dir=user_games_dir,
                    ip_addr=ip_addr,
                    temp_c=temp_c,
                    fps=link.fps,
                    toast=toast,
                    res_mode=ui_res,
                    global_tag=g_tag,
                    dlss_mode=link.dlss_mode,
                    framegen_mode=link.framegen_mode,
                )
                if not link.send_frame_rgb(rgb, res_mode=ui_res, force_full=force_next, for_ui=True):
                    break
                force_next = False
                ui_dirty = False
                last_ui_draw = now
            else:
                if not link.poll_input() and not link.connected:
                    break

            kp = link.keypad
            if games:
                if kp.just_pressed("UP"):
                    selected = (selected - 1) % len(games)
                    ui_dirty = True
                elif kp.just_pressed("DOWN"):
                    selected = (selected + 1) % len(games)
                    ui_dirty = True
                elif kp.just_pressed("LEFT"):
                    selected = (selected - 4) % len(games)
                    ui_dirty = True
                elif kp.just_pressed("RIGHT"):
                    selected = (selected + 4) % len(games)
                    ui_dirty = True

            if kp.just_pressed("STAT"):
                kp.consume_edges()
                run_display_settings_menu(link)
                force_next = True
                ui_dirty = True
            elif kp.just_pressed("ALPHA"):
                games = scan_games(user_games_dir)
                selected = min(selected, max(0, len(games) - 1))
                toast = f"Rescanned! Found {len(games)} items."
                toast_until = now + 2.0
                ui_dirty = True
            elif kp.just_pressed("ENTER") or kp.just_pressed("2ND"):
                if games:
                    entry = games[selected]
                    kp.consume_edges()
                    launch_entry(link, entry, user_games_dir, ip_addr)
                    kp.consume_edges()
                    games = scan_games(user_games_dir)
                    selected = min(selected, max(0, len(games) - 1))
                    force_next = True
                    ui_dirty = True

            if selected < scroll:
                scroll = selected
            elif selected >= scroll + vis_rows:
                scroll = selected - vis_rows + 1

            kp.consume_edges()
            time.sleep(0.012)

        print("[pibos] Calculator disconnected. Waiting to reconnect...")
        link.disconnect()
        time.sleep(0.4)


def show_banner_once(port: Optional[str], title: str, subtitle: str) -> None:
    """Briefly connect (if calc already attached) and show a status screen."""
    link = CalcLink(port=port)
    if not link.connect(timeout_s=0.15):
        return
    try:
        show_message_screen(link, title, ["", subtitle], wait_key=False)
    finally:
        link.disconnect()


def main() -> None:
    parser = argparse.ArgumentParser(description="PIBos USB Launcher & Game Host")
    parser.add_argument("--port", default=None, help="Serial port (e.g. /dev/ttyACM0 or COM4)")
    parser.add_argument(
        "--games-dir",
        default=DEFAULT_USER_GAMES_DIR,
        help="Directory on Raspberry Pi SD card containing user games/ROMs",
    )
    parser.add_argument("--banner", default=None, help="Show a one-shot status message on calc and exit")
    args = parser.parse_args()
    if args.banner:
        show_banner_once(args.port, args.banner, "Please wait a moment...")
        return
    try:
        run_launcher(args.port, args.games_dir)
    except KeyboardInterrupt:
        print("\n[pibos] Stopped.")


if __name__ == "__main__":
    main()
