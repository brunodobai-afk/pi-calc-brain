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
    draw_tiny_text,
    effective_res_mode,
    res_dims,
    res_short_tag,
    scale_array_to_res,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)
BUILTIN_GAMES_DIR = os.path.join(SCRIPT_DIR, "games")
DEFAULT_USER_GAMES_DIR = os.path.expanduser("~/pi_games")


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
    for folder, tag in [(BUILTIN_GAMES_DIR, "Pi Demo"), (user_games_dir, "SD Game")]:
        if not os.path.isdir(folder):
            continue
        for fname in sorted(os.listdir(folder)):
            if fname.startswith(".") or fname == "__pycache__":
                continue
            fpath = os.path.join(folder, fname)
            if fpath in seen_paths or os.path.isdir(fpath):
                continue
            seen_paths.add(fpath)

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
            title="App Store (Ubuntu)",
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


def _render_launcher_compact(
    w: int,
    h: int,
    games: List[GameEntry],
    selected: int,
    ip_addr: str,
    fps: float,
    res_label: str,
    toast: str,
) -> np.ndarray:
    """Pixel-crisp UI rendered natively at 64x48..192x144 without blurred tiny TTF text."""
    arr = np.full((h, w, 3), (12, 16, 28), dtype=np.uint8)
    hdr_h = 7
    ftr_h = 7
    arr[:hdr_h, :] = (24, 38, 66)
    arr[hdr_h, :] = (48, 196, 150)

    max_chars = max(10, (w - 2) // 4)
    hdr_txt = f"{res_label} {fps:.0f}F" if w <= 88 else f"PI {res_label} {ip_addr[:12]}"
    _draw_tiny_text(arr, 1, 1, hdr_txt[:max_chars], (140, 245, 200))

    row_h = 7
    top_y = hdr_h + 2
    vis = max(1, (h - top_y - ftr_h - 1) // row_h)
    first = max(0, min(len(games) - vis, selected - vis // 2))
    for slot in range(vis):
        idx = first + slot
        if idx >= len(games):
            break
        ry = top_y + slot * row_h
        is_sel = idx == selected
        if is_sel:
            arr[ry : ry + 6, :] = (36, 92, 128)
        prefix = ">" if is_sel else " "
        title = games[idx].title
        _draw_tiny_text(arr, 1, ry + 1, f"{prefix}{title}"[:max_chars], (255, 255, 255) if is_sel else (195, 215, 235))

    arr[h - ftr_h :, :] = (20, 28, 46)
    ftr = toast if toast else ("[STAT]RES [OK]GO" if w < 120 else "[STAT]RES [ENT]GO [ON]QUIT")
    _draw_tiny_text(arr, 1, h - ftr_h + 1, ftr[:max_chars], (250, 225, 130) if toast else (175, 200, 230))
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
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        return _render_launcher_compact(tw, th, games, selected, ip_addr, fps, global_tag, toast)

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
    d = ImageDraw.Draw(img)

    # Top title bar
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(24, 34, 58))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=(48, 196, 150), width=1)
    d.text((8, 5), "PI-BRAIN OS", font=FONT_LG, fill=(240, 250, 255))

    right_bits = [f"RES:{global_tag}", f"IP:{ip_addr[:12]}"]
    if temp_c is not None:
        right_bits.append(f"{temp_c:.0f}C")
    if fps > 0.1:
        right_bits.append(f"{fps:.0f}f")
    d.text((112, 7), " ".join(right_bits)[:34], font=FONT_SM, fill=(130, 225, 195))

    # Pi microSD Storage Widget
    used_gb, free_gb, total_gb, pct = get_storage_stats(user_games_dir)
    d.rectangle([8, 30, LCD_WIDTH - 9, 64], fill=(20, 27, 45), outline=(52, 72, 108))
    d.text(
        (14, 34),
        f"SD: {free_gb:.1f}/{total_gb:.1f}GB Free | [STAT] Global Res",
        font=FONT_MD,
        fill=(255, 255, 255),
    )
    bar_x0, bar_y0, bar_x1, bar_y1 = 14, 50, LCD_WIDTH - 15, 58
    d.rectangle([bar_x0, bar_y0, bar_x1, bar_y1], fill=(10, 14, 24), outline=(70, 92, 130))
    fill_w = int((bar_x1 - bar_x0 - 2) * min(100.0, max(2.0, pct)) / 100.0)
    bar_col = (50, 210, 130) if pct < 75 else ((240, 190, 50) if pct < 90 else (235, 70, 70))
    d.rectangle([bar_x0 + 1, bar_y0 + 1, bar_x0 + 1 + fill_w, bar_y1 - 1], fill=bar_col)

    # Installed Games List (5 visible rows)
    list_top = 70
    row_h = 28
    visible_rows = 5
    for slot in range(visible_rows):
        idx = scroll + slot
        if idx >= len(games):
            break
        entry = games[idx]
        y0 = list_top + slot * row_h
        y1 = y0 + row_h - 3
        is_sel = idx == selected
        bg = (36, 86, 118) if is_sel else (18, 24, 40)
        outline = (90, 235, 185) if is_sel else (38, 48, 72)
        d.rectangle([8, y0, LCD_WIDTH - 9, y1], fill=bg, outline=outline)

        marker = ">" if is_sel else " "
        sub = f"Now: {global_tag}" if entry.kind == "display_cfg" else entry.subtitle
        d.text((13, y0 + 3), f"{marker} {entry.title}", font=FONT_MD, fill=(255, 255, 255))
        d.text((182, y0 + 5), sub[:22], font=FONT_SM, fill=(175, 215, 235))

    # Footer controls / toast
    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=(18, 25, 42))
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=(48, 70, 105), width=1)
    footer = toast if toast else "[UP/DN] Move  [ENTER] Run  [STAT] Res  [ON] Quit"
    d.text((8, 222), footer, font=FONT_SM, fill=(235, 235, 140) if toast else (175, 195, 220))

    arr = np.asarray(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _ensure_netsurf_hotlist() -> None:
    """Populate lightweight HTML bookmarks (including Invidious HTML) if absent."""
    html = (
        "<!DOCTYPE NETSCAPE-Bookmark-file-1>\n"
        "<TITLE>Pi-Brain Bookmarks</TITLE><H1>Pi-Brain Bookmarks</H1>\n<DL><p>\n"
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
    tw, th = res_dims(ui_res)
    if tw < 240:
        arr = np.full((th, tw, 3), (14, 18, 32), dtype=np.uint8)
        arr[:7, :] = (28, 48, 82)
        mc = max(10, (tw - 2) // 4)
        _draw_tiny_text(arr, 1, 1, title[:mc], (90, 240, 185))
        y = 9
        for line in lines:
            wrapped = textwrap.wrap(line, width=mc) if line else [""]
            for sub in wrapped:
                if y + 6 > th - 8:
                    break
                _draw_tiny_text(arr, 1, y, sub, (240, 245, 255))
                y += 6
        if wait_key:
            arr[th - 7 :, :] = (20, 28, 46)
            _draw_tiny_text(arr, 1, th - 6, "[CLEAR/ENT] BACK"[:mc], (250, 220, 110))
        link.send_frame_rgb(arr, res_mode=ui_res, force_full=True, for_ui=True)
    else:
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
        d = ImageDraw.Draw(img)
        d.rectangle([10, 12, LCD_WIDTH - 11, LCD_HEIGHT - 13], fill=(22, 30, 50), outline=(70, 210, 155))
        d.text((20, 22), title[:26], font=FONT_LG, fill=(90, 240, 185))
        y = 48
        for line in lines:
            wrapped = textwrap.wrap(line, width=44) if line else [""]
            for sub in wrapped:
                if y > 190:
                    break
                d.text((20, y), sub, font=FONT_SM, fill=(240, 245, 255))
                y += 15
        if wait_key:
            d.text((20, 206), "Press [ANNUL/CLEAR] or [ENTER] to go back", font=FONT_SM, fill=(250, 220, 110))
        link.send_frame_rgb(np.asarray(img, dtype=np.uint8), force_full=True, for_ui=True)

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

    tw, th = res_dims(ui_res)
    if tw < 240:
        arr = np.full((th, tw, 3), (12, 16, 28), dtype=np.uint8)
        arr[:7, :] = (26, 40, 70)
        mc = max(10, (tw - 2) // 4)
        cur_lbl = "AUTO" if active_res == RES_AUTO else active_res
        _draw_tiny_text(arr, 1, 1, f"RES:{cur_lbl} {gpu_state}"[:mc], (110, 245, 195))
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
                arr[ry : ry + 6, :] = (40, 96, 132)
            mark = "*" if is_act else (">" if is_sel else " ")
            short = key if key in RES_SPECS else ("ALL:" + ("ON" if apply_everything else "OFF") if key == "__SCOPE__" else "AUTO")
            txt = f"{mark}{lbl}" if tw >= 120 else f"{mark}{short}"
            col = (95, 250, 175) if is_act else ((255, 255, 255) if is_sel else (190, 210, 235))
            _draw_tiny_text(arr, 1, ry + 1, txt[:mc], col)
        arr[th - 7 :, :] = (20, 28, 46)
        _draw_tiny_text(arr, 1, th - 6, "[ENT]SET [CLR]BACK"[:mc], (240, 210, 120))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(24, 34, 58))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=(48, 196, 150), width=1)
    d.text((8, 5), "RESOLUTION MENU", font=FONT_LG, fill=(240, 250, 255))
    d.text((192, 7), gpu_state[:22], font=FONT_SM, fill=(130, 225, 195))

    y0 = 30
    row_h = 18
    for idx, (key, lbl) in enumerate(items):
        ry = y0 + idx * row_h
        is_sel = idx == cursor
        is_act = (key == active_res)
        bg = (36, 86, 118) if is_sel else ((22, 40, 44) if is_act else (18, 24, 40))
        outline = (90, 235, 185) if (is_sel or is_act) else (38, 48, 72)
        d.rectangle([8, ry, LCD_WIDTH - 9, ry + row_h - 2], fill=bg, outline=outline)
        prefix = "*" if is_act else (">" if is_sel else " ")
        col = (110, 250, 175) if is_act else ((255, 255, 255) if is_sel else (210, 225, 245))
        d.text((14, ry + 3), f"{prefix} {lbl}", font=FONT_SM, fill=col)

    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=(18, 25, 42))
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=(48, 70, 105), width=1)
    d.text((8, 222), "[UP/DN] Select  [ENT] Apply  [L/R] Scope  [CLR] Back", font=FONT_SM, fill=(175, 195, 220))
    arr = np.asarray(img, dtype=np.uint8)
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
            "Pi Storage & Adding Games",
            [
                f"MicroSD Free: {free_gb:.2f} GB / {total_gb:.2f} GB ({pct:.0f}% used)",
                f"Games Folder: {user_games_dir}",
                f"Pi Network IP: {ip_addr}",
                "",
                "How to install new games onto the Pi:",
                f"1. Copy .py, .sh, or ROMs into {user_games_dir}",
                f"   via SSH/SCP, USB stick, or \\\\{ip_addr}\\pi_games",
                "2. Press [ALPHA] in launcher to refresh list",
                "3. Inside any X11 game: hold [GRAPH]+[CLEAR] to exit",
            ],
        )
        return

    if entry.kind == "display_cfg":
        run_display_settings_menu(link)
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
                "Run Pi-Brain on your Raspberry Pi 3B to launch",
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
                    "[0]=Space [2nd]=Shift [ANNUL]=Cancel(^C)",
                    "[MODE] cycles abc -> MOUSE -> GAME",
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
    print(f"[pi-brain] Games folder: {user_games_dir}")
    print("[pi-brain] Waiting for TI-83 Premium CE (open PIBRAIN.8xp)...")

    while True:
        if not link.connected:
            if not link.connect(timeout_s=0.5):
                time.sleep(0.4)
                continue
            print(f"[pi-brain] Connected to calculator on {link.port_name}")

        games = scan_games(user_games_dir)
        selected = 0
        scroll = 0
        toast = ""
        toast_until = 0.0
        just_updated_flag = os.path.join(SCRIPT_DIR, ".just_updated")
        if os.path.exists(just_updated_flag):
            toast = "Pi-Brain Updated!"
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
            if kp.just_pressed("DOWN"):
                selected = (selected + 1) % len(games)
                ui_dirty = True
            elif kp.just_pressed("UP"):
                selected = (selected - 1) % len(games)
                ui_dirty = True
            elif kp.just_pressed("STAT"):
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
                entry = games[selected]
                kp.consume_edges()
                launch_entry(link, entry, user_games_dir, ip_addr)
                kp.consume_edges()
                games = scan_games(user_games_dir)
                selected = min(selected, max(0, len(games) - 1))
                force_next = True
                ui_dirty = True

            # Keep selection visible in 5-row window
            if selected < scroll:
                scroll = selected
            elif selected >= scroll + 5:
                scroll = selected - 4

            kp.consume_edges()
            time.sleep(0.012)

        print("[pi-brain] Calculator disconnected. Waiting to reconnect...")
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
    parser = argparse.ArgumentParser(description="Pi-Brain USB Launcher & Game Host")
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
        print("\n[pi-brain] Stopped.")


if __name__ == "__main__":
    main()
