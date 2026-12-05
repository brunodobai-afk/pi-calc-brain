"""
Ubuntu-Inspired App Store for Pi-Brain OS (pi/pibrain_store.py).
Browse curated Pi-ready games/emulators/apps OR search all Debian/Pi APT packages,
inspect real package details, install/remove with live progress bars, and launch straight to X11/USB.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import textwrap
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Set, Tuple

import numpy as np
from PIL import Image, ImageDraw

from pibrain_protocol import (
    CalcLink,
    LCD_HEIGHT,
    LCD_WIDTH,
    RES_FULL,
    current_clock_str,
    draw_tiny_text,
    effective_res_mode,
    res_dims,
    scale_array_to_res,
)
from pibrain_ui import FONT_LG, FONT_MD, FONT_SM, run_admin_json, run_text_prompt, spawn_admin_stream

CATEGORIES: Tuple[str, ...] = (
    "Featured",
    "Games",
    "Emulators",
    "Media",
    "Internet",
    "Tools",
    "Installed",
    "APT Search",
)

# Ubuntu Software / Yaru theme colors
UB_BG = (24, 14, 24)
UB_HDR = (48, 10, 36)
UB_ORANGE = (233, 84, 32)
UB_ORANGE_LT = (255, 138, 88)
UB_CARD = (34, 22, 36)
UB_SEL = (88, 34, 52)
UB_BORDER = (78, 48, 76)
UB_GREEN = (36, 148, 92)


@dataclass
class StoreApp:
    app_id: str
    name: str
    category: str
    packages: List[str]
    summary: str
    description: str
    icon: str = "pkg"
    featured: bool = False
    detect_bin: str = ""
    script_name: str = ""
    script_body: str = ""
    builtin_kind: str = ""  # Optional direct launcher kind ('browser', 'desktop', etc.)
    extra_meta: Dict[str, str] = field(default_factory=dict)


def _x11_script(cmd_line: str, res_tag: str = "320x240", gpu: bool = False) -> str:
    hdr = f"#!/usr/bin/env bash\n# PIBRAIN_RES={res_tag}\n"
    if gpu:
        hdr += "# PIBRAIN_GPU=1\n"
    return hdr + f"export DISPLAY=\"${{DISPLAY:-:0}}\"\n{cmd_line}\n"


def _term_script(bin_cmd: str, title: str) -> str:
    return (
        "#!/usr/bin/env bash\n"
        "# PIBRAIN_RES=320x240\n"
        "export DISPLAY=\"${DISPLAY:-:0}\"\n"
        f"exec xterm -T {title!r} -fa Monospace -fs 9 -geometry 50x18+0+0 -e {bin_cmd}\n"
    )


def _freedoom_script() -> str:
    return (
        "#!/usr/bin/env bash\n"
        "# PIBRAIN_RES=192x144\n"
        "export DISPLAY=\"${DISPLAY:-:0}\"\n"
        "for wad in /usr/share/games/doom/freedoom1.wad /usr/share/doom/freedoom1.wad "
        "/usr/share/games/doom/freedoom2.wad /usr/share/doom/freedoom2.wad; do\n"
        "  if [[ -f \"$wad\" ]]; then\n"
        "    exec chocolate-doom -iwad \"$wad\" -window -nograbmouse -geometry 320x200\n"
        "  fi\n"
        "done\n"
        "exec chocolate-doom -window -nograbmouse -geometry 320x200\n"
    )


def _openarena_script() -> str:
    return (
        "#!/usr/bin/env bash\n"
        "# PIBRAIN_RES=240x180\n"
        "# PIBRAIN_GPU=1\n"
        "export DISPLAY=\"${DISPLAY:-:0}\"\n"
        "W=\"${PIBRAIN_TARGET_W:-240}\"\n"
        "H=\"${PIBRAIN_TARGET_H:-180}\"\n"
        "exec /usr/games/openarena +set r_fullscreen 1 +set r_mode -1 "
        "+set r_customwidth \"$W\" +set r_customheight \"$H\" "
        "+set r_colorbits 16 +set r_texturebits 16 +set r_finish 0 +set in_mouse 0\n"
    )


STORE_CATALOG: List[StoreApp] = [
    StoreApp(
        app_id="freedoom",
        name="Freedoom (DOOM 1+2)",
        category="Games",
        packages=["chocolate-doom", "freedoom"],
        summary="Classic 3D FPS powered by Chocolate Doom",
        description="Full open-source Freedoom campaign running fast on Pi-Brain with crisp 96x72..192x144 presets and USB gamepad keys.",
        icon="doom",
        featured=True,
        detect_bin="chocolate-doom",
        script_name="Freedoom_3D.sh",
        script_body=_freedoom_script(),
    ),
    StoreApp(
        app_id="openarena",
        name="OpenArena 3D",
        category="Games",
        packages=["openarena", "xserver-xorg", "libgl1-mesa-dri"],
        summary="Quake III arena shooter with Pi KMS GPU",
        description="Fast 3D arena FPS using VideoCore GPU acceleration and auto-scaled 16-bit rendering for 60 FPS on lower res presets.",
        icon="arena",
        featured=True,
        detect_bin="openarena",
        script_name="OpenArena_3D.sh",
        script_body=_openarena_script(),
    ),
    StoreApp(
        app_id="scummvm",
        name="ScummVM Retro",
        category="Emulators",
        packages=["scummvm"],
        summary="Classic 320x200 adventure game engine",
        description="Run Beneath a Steel Sky, Flight of the Amazon Queen, and classic point-and-click adventures natively made for 320x200.",
        icon="retro",
        featured=True,
        detect_bin="scummvm",
        script_name="ScummVM_Games.sh",
        script_body=_x11_script("exec scummvm --no-fullscreen --gfx-mode=normal"),
    ),
    StoreApp(
        app_id="mgba",
        name="mGBA (Game Boy Adv.)",
        category="Emulators",
        packages=["mgba-qt"],
        summary="Fast Game Boy / GBC / GBA emulator",
        description="High-speed GBA emulator! Once installed, drop .gba/.gbc/.gb ROMs in pi_games/ and launch straight from Pi-Brain.",
        icon="retro",
        featured=True,
        detect_bin="mgba-qt",
        script_name="mGBA_Emulator.sh",
        script_body=_x11_script("exec mgba-qt", res_tag="240x180"),
    ),
    StoreApp(
        app_id="mednafen",
        name="Mednafen Multi-Emu",
        category="Emulators",
        packages=["mednafen"],
        summary="NES / SNES / Genesis / GBA / PCE emulator",
        description="Multi-system classic console emulator integrated with Pi-Brain's ROM launcher for .nes, .sfc, .md, and .gba files.",
        icon="retro",
        detect_bin="mednafen",
    ),
    StoreApp(
        app_id="dosbox",
        name="DOSBox PC Emulator",
        category="Emulators",
        packages=["dosbox"],
        summary="Classic MS-DOS 320x200 PC games",
        description="Run classic MS-DOS games and demos built originally for 320x200 VGA straight on your calculator display.",
        icon="retro",
        detect_bin="dosbox",
        script_name="DOSBox_PC.sh",
        script_body=_x11_script("exec dosbox"),
    ),
    StoreApp(
        app_id="bastet",
        name="Bastet (Tetris)",
        category="Games",
        packages=["bastet"],
        summary="Evil/classic falling-block Tetris",
        description="Ultra-lightweight crisp Tetris game inside terminal that stays instant and legible at 320x240.",
        icon="tetris",
        featured=True,
        detect_bin="bastet",
        script_name="Bastet_Tetris.sh",
        script_body=_term_script("bastet", "Bastet Tetris"),
    ),
    StoreApp(
        app_id="ninvaders",
        name="nInvaders Arcade",
        category="Games",
        packages=["ninvaders"],
        summary="Retro Space Invaders in crisp terminal",
        description="Classic arcade wave shooter with zero bloat and fast keypad response.",
        icon="invader",
        detect_bin="ninvaders",
        script_name="nInvaders_Arcade.sh",
        script_body=_term_script("ninvaders", "nInvaders"),
    ),
    StoreApp(
        app_id="nsnake",
        name="nSnake Classic",
        category="Games",
        packages=["nsnake"],
        summary="Retro Snake arcade with high scores",
        description="Classic snake game playable smoothly on the calculator D-Pad arrows.",
        icon="snake",
        detect_bin="nsnake",
        script_name="nSnake_Game.sh",
        script_body=_term_script("nsnake", "nSnake"),
    ),
    StoreApp(
        app_id="frozenbubble",
        name="Frozen Bubble",
        category="Games",
        packages=["frozen-bubble"],
        summary="Colorful puzzle bubble shooter",
        description="Beloved Linux arcade puzzle shooter with penguins, color matching bubbles, and music.",
        icon="invader",
        detect_bin="frozen-bubble",
        script_name="Frozen_Bubble.sh",
        script_body=_x11_script("exec frozen-bubble", res_tag="192x144"),
    ),
    StoreApp(
        app_id="lbreakout2",
        name="LBreakout2",
        category="Games",
        packages=["lbreakout2"],
        summary="Fast brick-breaker with powerups",
        description="Classic Arkanoid-style brick breaker with dozens of level sets and visual effects.",
        icon="tetris",
        detect_bin="lbreakout2",
        script_name="LBreakout2.sh",
        script_body=_x11_script("exec lbreakout2", res_tag="192x144"),
    ),
    StoreApp(
        app_id="gnuchess",
        name="GNU Chess",
        category="Games",
        packages=["gnuchess"],
        summary="Classic chess engine in terminal",
        description="Play chess directly against GNU Chess right inside your handheld calculator terminal.",
        icon="chess",
        detect_bin="gnuchess",
        script_name="GNU_Chess.sh",
        script_body=_term_script("gnuchess", "GNU Chess"),
    ),
    StoreApp(
        app_id="openttd",
        name="OpenTTD Tycoon",
        category="Games",
        packages=["openttd"],
        summary="Transport Tycoon Deluxe simulation",
        description="Build rail, road, and air networks across huge maps using [MODE] MOUSE mode.",
        icon="tetris",
        detect_bin="openttd",
        script_name="OpenTTD_Sim.sh",
        script_body=_x11_script("exec openttd -r 320x240"),
    ),
    StoreApp(
        app_id="vlc",
        name="VLC Media Player",
        category="Media",
        packages=["vlc"],
        summary="Play MP3, MP4, streams & playlists",
        description="Full VLC multimedia player for Pi audio jack/Bluetooth and X11 playback.",
        icon="vlc",
        featured=True,
        detect_bin="vlc",
        script_name="VLC_Player.sh",
        script_body=_x11_script("exec vlc"),
    ),
    StoreApp(
        app_id="mtpaint",
        name="mtPaint Pixel Art",
        category="Media",
        packages=["mtpaint"],
        summary="Lightweight 320x240 pixel art editor",
        description="Draw sprites, pixel art, and edit images cleanly on your calculator screen using MOUSE cursor mode.",
        icon="paint",
        featured=True,
        detect_bin="mtpaint",
        script_name="mtPaint_Art.sh",
        script_body=_x11_script("exec mtpaint"),
    ),
    StoreApp(
        app_id="audacious",
        name="Audacious Music",
        category="Media",
        packages=["audacious"],
        summary="Light Winamp-style audio player",
        description="Fast Winamp-inspired music player outputting crisp audio over the Pi 3.5mm jack or Bluetooth.",
        icon="music",
        detect_bin="audacious",
        script_name="Audacious_Music.sh",
        script_body=_x11_script("exec audacious"),
    ),
    StoreApp(
        app_id="netsurf",
        name="NetSurf Web Browser",
        category="Internet",
        packages=["netsurf-gtk"],
        summary="Lightweight graphical web browser",
        description="Fast graphical HTML/CSS browser designed specifically for low-RAM devices and 320x240 screens.",
        icon="browser",
        featured=True,
        detect_bin="netsurf-gtk",
        builtin_kind="browser",
    ),
    StoreApp(
        app_id="lynx",
        name="Lynx Text Browser",
        category="Internet",
        packages=["lynx"],
        summary="Blazing-fast text web browser",
        description="Browse Wikipedia, docs, and news instantly over Wi-Fi inside terminal without heavy graphics.",
        icon="browser",
        detect_bin="lynx",
        script_name="Lynx_Web.sh",
        script_body=_term_script("lynx https://lite.duckduckgo.com", "Lynx Browser"),
    ),
    StoreApp(
        app_id="irssi",
        name="Irssi IRC Chat",
        category="Internet",
        packages=["irssi"],
        summary="Classic terminal IRC chat client",
        description="Connect to Libera.chat and classic IRC channels straight from your TI-83 keypad.",
        icon="browser",
        detect_bin="irssi",
        script_name="Irssi_Chat.sh",
        script_body=_term_script("irssi", "Irssi IRC"),
    ),
    StoreApp(
        app_id="htop",
        name="htop System Monitor",
        category="Tools",
        packages=["htop"],
        summary="Live CPU, RAM & process monitor",
        description="Inspect Pi 3B CPU cores, temperature, Wi-Fi daemons, and active tasks in real time.",
        icon="terminal",
        featured=True,
        detect_bin="htop",
        script_name="htop_Monitor.sh",
        script_body=_term_script("htop", "htop"),
    ),
    StoreApp(
        app_id="mc",
        name="Midnight Commander",
        category="Tools",
        packages=["mc"],
        summary="Visual dual-pane SD file manager",
        description="Browse folders, edit scripts, copy ROMs, and manage microSD files cleanly in terminal.",
        icon="files",
        featured=True,
        detect_bin="mc",
        script_name="Midnight_Commander.sh",
        script_body=_term_script("mc", "Midnight Commander"),
    ),
    StoreApp(
        app_id="pcmanfm",
        name="PCManFM Files GUI",
        category="Tools",
        packages=["pcmanfm"],
        summary="Graphical Linux file manager",
        description="Lightweight X11 file manager with folders, thumbnails, and drag/click via MOUSE mode.",
        icon="files",
        detect_bin="pcmanfm",
        script_name="PCManFM_Files.sh",
        script_body=_x11_script("exec pcmanfm"),
    ),
    StoreApp(
        app_id="micro",
        name="Micro Code Editor",
        category="Tools",
        packages=["micro"],
        summary="Modern intuitive terminal editor",
        description="Friendly terminal editor with intuitive shortcuts and syntax highlighting.",
        icon="terminal",
        detect_bin="micro",
        script_name="Micro_Editor.sh",
        script_body=_term_script("micro", "Micro Editor"),
    ),
    StoreApp(
        app_id="devpack",
        name="Git + Vim + TMux",
        category="Tools",
        packages=["git", "vim", "tmux"],
        summary="Developer CLI essentials bundle",
        description="Clone GitHub repositories directly onto your Raspberry Pi and develop right from X11 Terminal.",
        icon="terminal",
        detect_bin="git",
        builtin_kind="desktop",
    ),
]


class StoreBackend:
    """Queries APT/dpkg and spawns privileged apt-install/remove/update tasks."""

    def installed_packages(self) -> Set[str]:
        if os.name == "nt":
            return set()
        try:
            res = subprocess.run(
                ["dpkg-query", "-W", "-f=${Package}\t${db:Status-Abbrev}\n"],
                capture_output=True,
                text=True,
                timeout=6.0,
                check=False,
            )
            pkgs: Set[str] = set()
            for ln in res.stdout.splitlines():
                parts = ln.split("\t")
                if len(parts) >= 2 and parts[1].startswith("ii"):
                    pkgs.add(parts[0].strip())
            return pkgs
        except Exception:
            return set()

    def is_installed(self, app: StoreApp, inst_set: Set[str]) -> bool:
        if app.packages and all(p in inst_set for p in app.packages):
            return True
        if app.detect_bin and shutil.which(app.detect_bin):
            return True
        return False

    def package_info(self, pkgs: Sequence[str]) -> Dict[str, str]:
        if os.name == "nt" or not pkgs or shutil.which("apt-cache") is None:
            return {}
        try:
            res = subprocess.run(
                ["apt-cache", "show", pkgs[0]],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            info: Dict[str, str] = {}
            desc_lines: List[str] = []
            in_desc = False
            for ln in res.stdout.splitlines():
                if not ln.strip():
                    if info:
                        break
                    continue
                if in_desc:
                    if ln.startswith(" ") or ln.startswith("\t"):
                        clean = ln.strip()
                        desc_lines.append(" " if clean == "." else clean)
                        continue
                    in_desc = False
                if ":" in ln:
                    k, v = ln.split(":", 1)
                    kl = k.strip().lower()
                    if kl in ("version", "installed-size", "size", "maintainer", "homepage"):
                        info[kl] = v.strip()
                    elif kl == "description" or kl.startswith("description-"):
                        desc_lines = [v.strip()]
                        in_desc = True
            if desc_lines:
                info["description"] = " ".join(desc_lines)
            return info
        except Exception:
            return {}

    def search_apt(self, query: str, inst_set: Set[str], limit: int = 28) -> List[StoreApp]:
        q = query.strip()
        if not q or os.name == "nt" or shutil.which("apt-cache") is None:
            return []
        terms = [t for t in re.split(r"\s+", q) if t]
        try:
            res = subprocess.run(
                ["apt-cache", "search", "--", *terms],
                capture_output=True,
                text=True,
                timeout=10.0,
                check=False,
            )
            found: List[StoreApp] = []
            for ln in res.stdout.splitlines():
                if " - " not in ln:
                    continue
                pkg, summ = ln.split(" - ", 1)
                pkg = pkg.strip()
                if not pkg or pkg.endswith("-dbg") or pkg.endswith("-dbgsym"):
                    continue
                is_inst = pkg in inst_set
                found.append(
                    StoreApp(
                        app_id=f"apt:{pkg}",
                        name=pkg,
                        category="APT Search",
                        packages=[pkg],
                        summary=summ.strip(),
                        description=summ.strip(),
                        icon="pkg",
                        detect_bin=pkg,
                        extra_meta={"installed": "1" if is_inst else "0"},
                    )
                )
                if len(found) >= limit:
                    break
            return found
        except Exception:
            return []

    def spawn_apt(self, action: str, pkgs: Sequence[str]) -> subprocess.Popen[str]:
        if action == "update":
            return spawn_admin_stream(["apt-update"])
        if action == "remove":
            return spawn_admin_stream(["apt-remove", *pkgs])
        return spawn_admin_stream(["apt-install", *pkgs])


def _draw_app_icon(d: ImageDraw.ImageDraw, x0: int, y0: int, size: int, icon: str) -> None:
    """Draw colorful Ubuntu Software style pixel-art badges cleanly at 18px or 28px."""
    palette = {
        "doom": ((150, 28, 28), (245, 195, 70)),
        "arena": ((185, 72, 22), (255, 225, 130)),
        "retro": ((74, 46, 138), (150, 235, 255)),
        "tetris": ((34, 118, 165), (255, 210, 80)),
        "invader": ((28, 128, 72), (160, 255, 175)),
        "snake": ((36, 140, 80), (205, 255, 130)),
        "chess": ((64, 72, 92), (245, 245, 250)),
        "vlc": ((225, 92, 24), (255, 245, 230)),
        "paint": ((170, 48, 128), (120, 245, 225)),
        "music": ((125, 42, 165), (240, 175, 255)),
        "browser": ((32, 108, 185), (145, 235, 255)),
        "terminal": ((32, 38, 52), (105, 245, 155)),
        "files": ((195, 130, 36), (255, 235, 175)),
        "pkg": ((118, 52, 82), (255, 175, 125)),
    }
    bg, fg = palette.get(icon, palette["pkg"])
    x1, y1 = x0 + size - 1, y0 + size - 1
    d.rectangle([x0, y0, x1, y1], fill=bg, outline=fg)
    m = size // 2
    q = max(2, size // 4)
    if icon in ("doom", "arena"):
        d.polygon([(x0 + m, y0 + 3), (x1 - 3, y0 + m), (x0 + m, y1 - 3), (x0 + 3, y0 + m)], fill=fg)
    elif icon == "vlc":
        d.polygon([(x0 + m, y0 + 3), (x1 - 3, y1 - 3), (x0 + 3, y1 - 3)], fill=fg)
        d.line([x0 + 4, y0 + m + 1, x1 - 4, y0 + m + 1], fill=bg, width=max(1, size // 9))
    elif icon in ("tetris", "invader", "snake", "retro"):
        d.rectangle([x0 + q, y0 + q, x0 + q + 4, y0 + q + 4], fill=fg)
        d.rectangle([x1 - q - 4, y0 + q, x1 - q, y0 + q + 4], fill=fg)
        d.rectangle([x0 + q, y1 - q - 4, x1 - q, y1 - q], fill=fg)
    elif icon == "browser":
        d.ellipse([x0 + 3, y0 + 3, x1 - 3, y1 - 3], outline=fg, width=max(1, size // 10))
        d.line([x0 + 4, y0 + m, x1 - 4, y0 + m], fill=fg, width=1)
    elif icon == "terminal":
        d.line([x0 + 4, y0 + 5, x0 + m, y0 + m, x0 + 4, y1 - 5], fill=fg, width=max(1, size // 10))
        d.rectangle([x0 + m + 1, y1 - 6, x1 - 4, y1 - 4], fill=fg)
    else:
        d.rectangle([x0 + q, y0 + q, x1 - q, y1 - q], outline=fg, width=max(1, size // 10))


def _ensure_store_shortcut(app: StoreApp, user_games_dir: str) -> Optional[str]:
    if not app.script_name or not app.script_body:
        return None
    os.makedirs(user_games_dir, exist_ok=True)
    dst = os.path.join(user_games_dir, app.script_name)
    with open(dst, "w", encoding="utf-8", newline="\n") as fp:
        fp.write(app.script_body)
    try:
        os.chmod(dst, 0o755)
    except OSError:
        pass
    return dst


def _remove_store_shortcut(app: StoreApp, user_games_dir: str) -> None:
    if not app.script_name:
        return
    dst = os.path.join(user_games_dir, app.script_name)
    try:
        if os.path.isfile(dst):
            os.remove(dst)
    except OSError:
        pass


def render_store_list(
    cat_name: str,
    cat_idx: int,
    apps: List[StoreApp],
    selected: int,
    scroll: int,
    inst_set: Set[str],
    backend: StoreBackend,
    free_gb: float,
    notice: str,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), UB_BG, dtype=np.uint8)
        arr[:7, :] = UB_HDR
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"STORE:{cat_name}"[:mc], (255, 200, 160))
        draw_tiny_text(arr, 1, 9, f"< {cat_name.upper()} > {len(apps)}"[:mc], (235, 165, 130))
        top_y = 16
        vis = max(1, (th - top_y - 8) // 7)
        first = max(0, min(max(0, len(apps) - vis), selected - vis // 2))
        for slot in range(vis):
            idx = first + slot
            if idx >= len(apps):
                break
            ap = apps[idx]
            ry = top_y + slot * 7
            is_sel = idx == selected
            inst = backend.is_installed(ap, inst_set)
            if is_sel:
                arr[ry : ry + 6, :] = UB_SEL
            mark = "*" if inst else (">" if is_sel else " ")
            col = (125, 245, 175) if inst else ((255, 255, 255) if is_sel else (230, 215, 230))
            draw_tiny_text(arr, 1, ry + 1, f"{mark}{ap.name}"[:mc], col)
        arr[th - 7 :, :] = (32, 14, 28)
        ftr = notice if notice else "[L/R]CAT [ENT]INFO"
        draw_tiny_text(arr, 1, th - 6, ftr[:mc], (255, 225, 140))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), UB_BG)
    d = ImageDraw.Draw(img)

    # PIBos App Store Header + Live Clock
    clk = current_clock_str()
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=UB_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=UB_ORANGE, width=2)
    d.ellipse([6, 4, 20, 18], fill=UB_ORANGE)
    d.text((10, 6), "P", font=FONT_SM, fill=(255, 255, 255))
    d.text((25, 5), "PIBos APP STORE", font=FONT_LG, fill=(255, 242, 245))
    d.text((196, 7), f"{free_gb:.1f}GB | {clk}", font=FONT_SM, fill=(255, 224, 200))

    # Category Tab Strip (3 visible around current)
    d.rectangle([0, 26, LCD_WIDTH - 1, 45], fill=(38, 18, 34))
    prev_c = CATEGORIES[(cat_idx - 1) % len(CATEGORIES)]
    next_c = CATEGORIES[(cat_idx + 1) % len(CATEGORIES)]
    d.text((8, 30), f"< {prev_c[:10]}", font=FONT_SM, fill=(175, 145, 170))
    d.rectangle([104, 28, 216, 43], fill=UB_ORANGE)
    d.text((112, 30), cat_name[:14], font=FONT_SM, fill=(255, 255, 255))
    d.text((224, 30), f"{next_c[:10]} >", font=FONT_SM, fill=(175, 145, 170))

    if not apps:
        d.rectangle([14, 72, LCD_WIDTH - 15, 152], fill=UB_CARD, outline=UB_BORDER)
        msg = "Press [Y=] or [ALPHA] to search Debian/Ubuntu APT!" if cat_name == "APT Search" else "No apps in this category yet."
        d.text((22, 104), msg[:46], font=FONT_SM, fill=(240, 215, 225))
    else:
        list_top = 50
        row_h = 31
        for slot in range(5):
            idx = scroll + slot
            if idx >= len(apps):
                break
            ap = apps[idx]
            y0 = list_top + slot * row_h
            y1 = y0 + row_h - 3
            is_sel = idx == selected
            inst = backend.is_installed(ap, inst_set)
            d.rectangle(
                [8, y0, LCD_WIDTH - 9, y1],
                fill=UB_SEL if is_sel else UB_CARD,
                outline=UB_ORANGE if is_sel else UB_BORDER,
            )
            _draw_app_icon(d, 13, y0 + 5, 18, ap.icon)
            d.text((37, y0 + 2), ap.name[:24], font=FONT_MD, fill=(255, 255, 255))
            d.text((37, y0 + 15), ap.summary[:34], font=FONT_SM, fill=(210, 190, 210))

            badge_txt = "INSTALLED" if inst else "GET"
            badge_col = UB_GREEN if inst else UB_ORANGE
            bx0 = 250 if inst else 274
            d.rectangle([bx0, y0 + 6, LCD_WIDTH - 14, y0 + 21], fill=badge_col)
            d.text((bx0 + 4, y0 + 8), badge_txt, font=FONT_SM, fill=(255, 255, 255))

    d.rectangle([0, 212, LCD_WIDTH - 1, 239], fill=(32, 14, 28))
    d.line([0, 212, LCD_WIDTH - 1, 212], fill=UB_BORDER, width=1)
    foot = notice if notice else "[L/R]Tab [ENT]Open [Y=]Search APT [GRAPH]Update [CLR]Exit"
    d.text((6, 220), foot[:54], font=FONT_SM, fill=(255, 225, 140) if notice else (220, 195, 215))

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def render_store_details(
    app: StoreApp,
    installed: bool,
    pkg_info: Dict[str, str],
    btn_idx: int,
    buttons: List[Tuple[str, str]],
    res_mode: str = RES_FULL,
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), UB_BG, dtype=np.uint8)
        arr[:7, :] = UB_HDR
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, app.name[:mc], UB_ORANGE_LT)
        draw_tiny_text(arr, 1, 9, ("INSTALLED" if installed else "AVAILABLE")[:mc], (125, 245, 175) if installed else (255, 190, 120))
        y = 17
        for ln in textwrap.wrap(app.summary, width=mc)[:2]:
            draw_tiny_text(arr, 1, y, ln, (235, 220, 235))
            y += 6
        btn_str = " ".join((f"[{lbl}]" if i == btn_idx else lbl) for i, (_, lbl) in enumerate(buttons))
        draw_tiny_text(arr, 1, th - 7, btn_str[:mc], (255, 255, 255))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), UB_BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=UB_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=UB_ORANGE, width=2)
    d.text((8, 5), app.name[:28], font=FONT_LG, fill=(255, 245, 245))
    d.rectangle([238, 4, 312, 20], fill=UB_GREEN if installed else UB_ORANGE)
    d.text((244, 6), "INSTALLED" if installed else "AVAILABLE", font=FONT_SM, fill=(255, 255, 255))

    # Info Hero Box
    d.rectangle([8, 30, LCD_WIDTH - 9, 76], fill=UB_CARD, outline=UB_BORDER)
    _draw_app_icon(d, 15, 39, 28, app.icon)
    pkgs_lbl = ", ".join(app.packages)[:32]
    ver = pkg_info.get("version", "")[:14]
    sz_kb = pkg_info.get("installed-size", "")
    sz_str = f" | ~{int(sz_kb)//1024 or 1}MB" if sz_kb.isdigit() else ""
    d.text((52, 34), f"Category: {app.category}{sz_str}", font=FONT_MD, fill=UB_ORANGE_LT)
    d.text((52, 49), f"Pkg: {pkgs_lbl}", font=FONT_SM, fill=(220, 200, 220))
    if ver:
        d.text((52, 62), f"Version: {ver}", font=FONT_SM, fill=(180, 165, 185))

    # Description Box
    d.rectangle([8, 82, LCD_WIDTH - 9, 164], fill=(28, 18, 30), outline=UB_BORDER)
    desc_text = pkg_info.get("description") or app.description or app.summary
    y_d = 88
    for ln in textwrap.wrap(desc_text, width=46)[:5]:
        d.text((14, y_d), ln, font=FONT_SM, fill=(240, 232, 242))
        y_d += 14

    # Action Buttons
    bw = 94
    gap = 10
    total_w = len(buttons) * bw + max(0, len(buttons) - 1) * gap
    bx = (LCD_WIDTH - total_w) // 2
    for idx, (act, lbl) in enumerate(buttons):
        is_sel = idx == btn_idx
        if act == "install":
            fill_c = UB_ORANGE if is_sel else (120, 46, 28)
        elif act == "launch":
            fill_c = UB_GREEN if is_sel else (24, 86, 52)
        elif act == "remove":
            fill_c = (175, 42, 52) if is_sel else (86, 26, 36)
        else:
            fill_c = (78, 52, 82) if is_sel else (44, 28, 48)
        d.rectangle([bx, 174, bx + bw, 202], fill=fill_c, outline=(255, 255, 255) if is_sel else UB_BORDER)
        d.text((bx + 12, 182), lbl[:11], font=FONT_MD, fill=(255, 255, 255))
        bx += bw + gap

    d.rectangle([0, 212, LCD_WIDTH - 1, 239], fill=(32, 14, 28))
    d.text((10, 220), "[LEFT/RIGHT] Choose Button   [ENTER] Confirm   [CLR] Back", font=FONT_SM, fill=(225, 200, 220))
    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def render_apt_progress(
    title: str,
    pct: int,
    logs: List[str],
    done: bool,
    ok: bool,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), UB_BG, dtype=np.uint8)
        arr[:7, :] = UB_HDR
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"{title[:mc - 4]} {pct}%"[:mc], UB_ORANGE_LT)
        bw = max(8, ((tw - 4) * max(2, min(100, pct))) // 100)
        arr[10:15, 2 : 2 + bw] = UB_GREEN if (done and ok) else UB_ORANGE
        y = 18
        for ln in logs[-3:]:
            if y + 5 > th - 7:
                break
            draw_tiny_text(arr, 1, y, ln[:mc], (235, 225, 235))
            y += 6
        if done:
            draw_tiny_text(arr, 1, th - 6, "[ENT/CLR] DONE"[:mc], (255, 230, 130))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), UB_BG)
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=UB_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=UB_ORANGE, width=2)
    d.text((8, 5), title[:30], font=FONT_LG, fill=(255, 245, 245))

    # Progress bar
    d.rectangle([12, 34, LCD_WIDTH - 13, 54], fill=(22, 14, 24), outline=UB_BORDER)
    fill_w = int((LCD_WIDTH - 27) * max(2, min(100, pct)) / 100.0)
    bar_col = UB_GREEN if (done and ok) else ((200, 48, 56) if (done and not ok) else UB_ORANGE)
    d.rectangle([14, 36, 14 + fill_w, 52], fill=bar_col)
    d.text((146, 38), f"{pct}%", font=FONT_SM, fill=(255, 255, 255))

    # Terminal output log card
    d.rectangle([12, 62, LCD_WIDTH - 13, 202], fill=(18, 12, 20), outline=UB_BORDER)
    y = 70
    for ln in logs[-8:]:
        d.text((18, y), ln[:46], font=FONT_SM, fill=(220, 228, 225))
        y += 16

    d.rectangle([0, 212, LCD_WIDTH - 1, 239], fill=(32, 14, 28))
    foot = (
        "Complete! Press [ENTER] or [ANNUL/CLEAR] to continue"
        if done
        else "Working via APT... (Do not unplug Pi during install)"
    )
    d.text((10, 220), foot[:54], font=FONT_SM, fill=(130, 245, 180) if (done and ok) else (255, 220, 140))

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _estimate_apt_progress(line: str, cur_pct: int) -> int:
    low = line.lower()
    if "reading package lists" in low:
        return max(cur_pct, 15)
    if "building dependency tree" in low or "hit:" in low:
        return max(cur_pct, 25)
    if "get:" in low or "fetched" in low:
        return max(cur_pct, 45)
    if "selecting previously unselected" in low or "preparing to unpack" in low:
        return max(cur_pct, 60)
    if "unpacking" in low or "removing" in low:
        return min(85, max(cur_pct + 4, 68))
    if "setting up" in low:
        return min(95, max(cur_pct + 4, 86))
    if "processing triggers" in low:
        return max(cur_pct, 96)
    return min(95, cur_pct + 1)


def _run_apt_modal(
    link: CalcLink,
    backend: StoreBackend,
    title: str,
    action: str,
    pkgs: Sequence[str],
) -> bool:
    logs: List[str] = [f"Starting {action}: {' '.join(pkgs)}..."]
    state: Dict[str, Any] = {"pct": 8, "done": False, "ok": False}
    lock = threading.Lock()

    def _worker() -> None:
        try:
            proc = backend.spawn_apt(action, pkgs)
            assert proc.stdout is not None
            for raw_ln in proc.stdout:
                clean = raw_ln.strip()
                if not clean:
                    continue
                with lock:
                    logs.append(clean)
                    if len(logs) > 24:
                        del logs[:-24]
                    state["pct"] = _estimate_apt_progress(clean, int(state["pct"]))
            rc = proc.wait()
            with lock:
                state["pct"] = 100
                state["ok"] = rc == 0
                state["done"] = True
                logs.append("Done! Installed cleanly." if rc == 0 else f"Failed (apt exit {rc})")
        except Exception as exc:
            with lock:
                state["pct"] = 100
                state["ok"] = False
                state["done"] = True
                logs.append(f"Error: {str(exc)[:60]}")

    threading.Thread(target=_worker, daemon=True).start()

    last_draw = 0.0
    last_sig = None
    while link.connected:
        with lock:
            pct = int(state["pct"])
            done = bool(state["done"])
            ok = bool(state["ok"])
            snap_logs = list(logs)
        sig = (pct, done, len(snap_logs), snap_logs[-1] if snap_logs else "")
        now = time.monotonic()
        if sig != last_sig or (now - last_draw) >= 0.4:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_apt_progress(title, pct, snap_logs, done, ok, res_mode=ui_res)
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=(last_sig is None), for_ui=True):
                return ok
            last_sig = sig
            last_draw = now
        else:
            if not link.poll_input() and not link.connected:
                return ok

        kp = link.keypad
        if done and (
            kp.debounced_press("ENTER", 0.14, now)
            or kp.debounced_press("2ND", 0.14, now)
            or kp.debounced_press("CLEAR", 0.14, now)
        ):
            kp.consume_edges()
            return ok
        kp.consume_edges()
        time.sleep(0.03)
    return False


def run_app_store(
    link: CalcLink,
    user_games_dir: str,
    backend: Optional[StoreBackend] = None,
    on_launch_app: Optional[Callable[[StoreApp], None]] = None,
) -> None:
    """Interactive Ubuntu-style Pi-Brain App Store."""
    be = backend or StoreBackend()
    link.keypad.consume_edges()

    inst_set = be.installed_packages()
    cat_idx = 0
    search_results: List[StoreApp] = []
    search_query = ""
    selected = 0
    scroll = 0
    notice = ""
    dirty = True
    force_next = True

    def current_apps() -> List[StoreApp]:
        cname = CATEGORIES[cat_idx]
        if cname == "Featured":
            return [a for a in STORE_CATALOG if a.featured]
        if cname == "Installed":
            return [a for a in STORE_CATALOG if be.is_installed(a, inst_set)]
        if cname == "APT Search":
            return search_results
        return [a for a in STORE_CATALOG if a.category == cname]

    def open_details(app: StoreApp) -> None:
        nonlocal inst_set, notice, dirty, force_next
        pkg_info = be.package_info(app.packages)
        btn_idx = 0
        d_dirty = True
        d_force = True

        while link.connected:
            is_inst = be.is_installed(app, inst_set)
            can_launch = is_inst and (bool(app.script_name) or bool(app.builtin_kind) or (on_launch_app is not None and bool(app.detect_bin)))
            buttons: List[Tuple[str, str]] = []
            if is_inst:
                if can_launch:
                    buttons.append(("launch", "LAUNCH"))
                else:
                    buttons.append(("install", "REINSTALL"))
                buttons.append(("remove", "REMOVE"))
            else:
                buttons.append(("install", "INSTALL"))
            buttons.append(("back", "BACK"))
            btn_idx = min(btn_idx, len(buttons) - 1)

            if d_dirty:
                ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
                frame = render_store_details(app, is_inst, pkg_info, btn_idx, buttons, res_mode=ui_res)
                if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=d_force, for_ui=True):
                    return
                d_dirty = False
                d_force = False
            else:
                if not link.poll_input() and not link.connected:
                    return

            now = time.monotonic()
            kp = link.keypad
            if kp.debounced_press("CLEAR", 0.12, now):
                kp.consume_edges()
                return
            if kp.debounced_press("LEFT", 0.1, now):
                btn_idx = (btn_idx - 1) % len(buttons)
                d_dirty = True
            elif kp.debounced_press("RIGHT", 0.1, now):
                btn_idx = (btn_idx + 1) % len(buttons)
                d_dirty = True
            elif kp.debounced_press("ENTER", 0.14, now) or kp.debounced_press("2ND", 0.14, now):
                act = buttons[btn_idx][0]
                kp.consume_edges()
                if act == "back":
                    return
                if act == "install":
                    ok = _run_apt_modal(link, be, f"Installing {app.name}", "install", app.packages)
                    inst_set = be.installed_packages()
                    if ok:
                        _ensure_store_shortcut(app, user_games_dir)
                        notice = f"Installed {app.name}!"
                    else:
                        notice = f"Install failed ({app.name})"
                    d_dirty = True
                    d_force = True
                elif act == "remove":
                    ok = _run_apt_modal(link, be, f"Removing {app.name}", "remove", app.packages)
                    inst_set = be.installed_packages()
                    if ok:
                        _remove_store_shortcut(app, user_games_dir)
                        notice = f"Removed {app.name}"
                    else:
                        notice = f"Remove failed ({app.name})"
                    d_dirty = True
                    d_force = True
                elif act == "launch":
                    _ensure_store_shortcut(app, user_games_dir)
                    if on_launch_app is not None:
                        on_launch_app(app)
                        link.prev_frame = None
                        d_dirty = True
                        d_force = True
                    else:
                        return
            kp.consume_edges()
            time.sleep(0.015)

    def _free_gb() -> float:
        try:
            chk = user_games_dir if os.path.exists(user_games_dir) else os.path.expanduser("~")
            return shutil.disk_usage(chk).free / (1024 ** 3)
        except Exception:
            return 0.0

    while link.connected:
        apps = current_apps()
        selected = min(selected, max(0, len(apps) - 1)) if apps else 0
        if selected < scroll:
            scroll = selected
        elif selected >= scroll + 5:
            scroll = selected - 4

        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_store_list(
                CATEGORIES[cat_idx],
                cat_idx,
                apps,
                selected,
                scroll,
                inst_set,
                be,
                _free_gb(),
                notice,
                res_mode=ui_res,
            )
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=force_next, for_ui=True):
                break
            dirty = False
            force_next = False
        else:
            if not link.poll_input() and not link.connected:
                break

        now = time.monotonic()
        kp = link.keypad
        if kp.debounced_press("CLEAR", 0.12, now):
            kp.consume_edges()
            break
        elif kp.debounced_press("RIGHT", 0.1, now):
            cat_idx = (cat_idx + 1) % len(CATEGORIES)
            selected = 0
            scroll = 0
            notice = ""
            dirty = True
        elif kp.debounced_press("LEFT", 0.1, now):
            cat_idx = (cat_idx - 1) % len(CATEGORIES)
            selected = 0
            scroll = 0
            notice = ""
            dirty = True
        elif kp.debounced_press("DOWN", 0.08, now) and apps:
            selected = (selected + 1) % len(apps)
            notice = ""
            dirty = True
        elif kp.debounced_press("UP", 0.08, now) and apps:
            selected = (selected - 1) % len(apps)
            notice = ""
            dirty = True
        elif kp.debounced_press("GRAPH", 0.2, now):
            kp.consume_edges()
            ok = _run_apt_modal(link, be, "Updating APT Package Lists", "update", [])
            inst_set = be.installed_packages()
            notice = "APT package lists updated!" if ok else "APT update failed (check Wi-Fi)"
            dirty = True
            force_next = True
        elif kp.debounced_press("YEQ", 0.14, now) or kp.debounced_press("ALPHA", 0.14, now):
            kp.consume_edges()
            q = run_text_prompt(
                link,
                "SEARCH UBUNTU/PI APT",
                "Type app name ([ALPHA] switches abc/ABC/123/SYM)",
                initial=search_query,
                max_len=40,
                accent=UB_ORANGE,
            )
            if q and q.strip():
                search_query = q.strip()
                search_results = be.search_apt(search_query, inst_set)
                cat_idx = CATEGORIES.index("APT Search")
                selected = 0
                scroll = 0
                notice = f"Found {len(search_results)} pkgs for '{search_query[:14]}'"
            dirty = True
            force_next = True
        elif (kp.debounced_press("ENTER", 0.14, now) or kp.debounced_press("2ND", 0.14, now)) and apps:
            chosen = apps[selected]
            kp.consume_edges()
            open_details(chosen)
            dirty = True
            force_next = True

        kp.consume_edges()
        time.sleep(0.015)
