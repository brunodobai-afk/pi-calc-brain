"""
PIBos Overclock Suite (pi/pibrain_oc.py).
Provides real silicon overclocking on Raspberry Pi 3B via /boot/firmware/config.txt
(arm_freq, core_freq, sdram_freq, over_voltage, force_turbo) with live vcgencmd
clock/voltage/throttle telemetry, plus guidance for TI-83 CE hardware tuning via PIBOC.8xp.
"""

from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional, Tuple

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
from pibrain_ui import (
    FONT_LG,
    FONT_MD,
    FONT_SM,
    PIBOS_ACCENT,
    PIBOS_BORDER,
    PIBOS_CARD,
    PIBOS_CARD_SEL,
    PIBOS_GLOW,
    PIBOS_HDR,
    PIBOS_MUTED,
    pibos_backdrop,
    run_admin_json,
)

OC_PRESETS: Tuple[Tuple[str, Dict[str, int]], ...] = (
    ("Stock (Safe)", {"arm_freq": 1200, "core_freq": 400, "sdram_freq": 450, "over_voltage": 0, "force_turbo": 0, "temp_limit": 80}),
    ("PIBos Boost", {"arm_freq": 1350, "core_freq": 500, "sdram_freq": 500, "over_voltage": 4, "force_turbo": 0, "temp_limit": 80}),
    ("PIBos Ultra", {"arm_freq": 1400, "core_freq": 525, "sdram_freq": 525, "over_voltage": 6, "force_turbo": 0, "temp_limit": 82}),
)


def _read_temp_c() -> Optional[float]:
    path = "/sys/class/thermal/thermal_zone0/temp"
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as fp:
                return int(fp.read().strip()) / 1000.0
        except Exception:
            pass
    return None


def _decode_throttled(hex_str: str) -> Tuple[str, Tuple[int, int, int]]:
    try:
        val = int(hex_str, 16)
    except ValueError:
        return "N/A", PIBOS_MUTED
    if val == 0:
        return "PWR:OK", PIBOS_ACCENT
    flags = []
    if val & 0x1:
        flags.append("UNDERVOLT")
    if val & 0x2:
        flags.append("CAP")
    if val & 0x4:
        flags.append("THROTTLE")
    if not flags and (val & 0x70000):
        return "HIST-WARN", (255, 200, 95)
    return "!".join(flags)[:13] if flags else "WARN", (255, 110, 95)


def _match_preset_idx(cfg: Dict[str, int]) -> int:
    for idx, (_, p) in enumerate(OC_PRESETS):
        if (
            cfg.get("arm_freq") == p["arm_freq"]
            and cfg.get("core_freq") == p["core_freq"]
            and cfg.get("sdram_freq") == p["sdram_freq"]
            and cfg.get("over_voltage") == p["over_voltage"]
            and cfg.get("force_turbo") == p["force_turbo"]
        ):
            return idx
    return -1


def render_oc_screen(
    cfg: Dict[str, int],
    live: Dict[str, Any],
    temp_c: Optional[float],
    cursor: int,
    notice: str,
    show_ce_help: bool = False,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    p_idx = _match_preset_idx(cfg)
    preset_lbl = OC_PRESETS[p_idx][0] if p_idx >= 0 else "Custom"
    clk = current_clock_str(with_seconds=True)
    arm_live = int(live.get("arm_mhz") or 0)
    arm_max = int(live.get("arm_max_mhz") or cfg.get("arm_freq") or 1200)
    core_live = int(live.get("core_mhz") or 0)
    volts = str(live.get("volts") or "1.20V")
    throt_lbl, throt_col = _decode_throttled(str(live.get("throttled") or "0x0"))
    t_str = f"{temp_c:.1f}C" if temp_c is not None else "--C"

    rows = [
        ("Preset", preset_lbl),
        ("ARM CPU", f"{cfg['arm_freq']} MHz"),
        ("Core/GPU", f"{cfg['core_freq']} MHz"),
        ("SDRAM", f"{cfg['sdram_freq']} MHz"),
        ("OverVolt", f"+{cfg['over_voltage']} (max 6)"),
        ("ForceTurbo", "ON" if cfg["force_turbo"] else "OFF (Safe)"),
    ]

    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = pibos_backdrop(tw, th).copy()
        arr[:7, :] = PIBOS_HDR
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"OC:{arm_live or cfg['arm_freq']}M {clk[:5]}"[:mc], PIBOS_ACCENT)
        draw_tiny_text(arr, 1, 9, f"{t_str} {volts} {throt_lbl}"[:mc], throt_col)
        top_y = 17
        vis = max(1, (th - top_y - 8) // 7)
        first = max(0, min(len(rows) - vis, cursor - vis // 2))
        for slot in range(vis):
            idx = first + slot
            if idx >= len(rows):
                break
            ry = top_y + slot * 7
            is_sel = idx == cursor
            if is_sel:
                arr[ry : ry + 6, :] = PIBOS_CARD_SEL
            k, v = rows[idx]
            draw_tiny_text(arr, 1, ry + 1, f"{'>' if is_sel else ' '}{k[:7]}:{v}"[:mc], (248, 255, 250) if is_sel else PIBOS_MUTED)
        arr[th - 7 :, :] = PIBOS_HDR
        draw_tiny_text(arr, 1, th - 6, (notice or "[ENT]SAVE [Y=]RBT")[:mc], PIBOS_ACCENT)
        return arr

    img = Image.fromarray(pibos_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
    d = ImageDraw.Draw(img)

    # Header
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=PIBOS_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=PIBOS_ACCENT, width=1)
    d.text((8, 5), "PIBos OVERCLOCK (Pi 3B)", font=FONT_LG, fill=PIBOS_GLOW)
    d.text((254, 6), clk, font=FONT_MD, fill=PIBOS_ACCENT)

    if show_ce_help:
        d.rounded_rectangle([10, 30, LCD_WIDTH - 11, 206], radius=5, fill=PIBOS_CARD, outline=PIBOS_GLOW)
        lines = [
            ("TI-83 CE HARDWARE CLOCK REALITY", PIBOS_ACCENT),
            ("eZ80 CPU Core: 48 MHz ASIC cap (no >48MHz PLL)", (235, 255, 244)),
            ("USB Controller: 12 Mbps Full-Speed fixed PHY", (235, 255, 244)),
            ("", PIBOS_MUTED),
            ("Real CE Tuning App: SEND_TO_CALC/PIBOC.8xp", PIBOS_GLOW),
            ("- Lowers Flash Wait States (4->3->2->1*)", PIBOS_MUTED),
            ("- Overclocks LCD (~48Hz BusBoost..105Hz VSYNC)", PIBOS_MUTED),
            ("- Sets USB ASST=0 + 1024B Burst for PIBRAIN", PIBOS_MUTED),
            ("", PIBOS_MUTED),
            ("Pi 3B ARM/GPU/RAM here IS real silicon OC!", (255, 226, 130)),
        ]
        y = 38
        for txt, col in lines:
            if txt:
                d.text((18, y), txt[:46], font=FONT_SM, fill=col)
            y += 16
        d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=PIBOS_HDR)
        d.text((12, 222), "Press [STAT] or [CLR] to return to Pi Overclock", font=FONT_SM, fill=PIBOS_MUTED)
        arr = np.array(img, dtype=np.uint8)
        return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)

    # Telemetry Card
    d.rounded_rectangle([8, 28, LCD_WIDTH - 9, 76], radius=4, fill=PIBOS_CARD, outline=PIBOS_BORDER)
    arm_txt = f"{arm_live}->{arm_max}" if arm_live else f"{arm_max}"
    d.text(
        (14, 33),
        f"ARM:{arm_txt}MHz  CORE:{core_live or '--'}M  {volts}",
        font=FONT_MD,
        fill=PIBOS_GLOW,
    )
    d.text((14, 52), f"TEMP:{t_str}   STATUS:{throt_lbl}", font=FONT_SM, fill=throt_col)
    d.text((196, 52), "CE Guide:[STAT]", font=FONT_SM, fill=PIBOS_MUTED)

    # Tuner List (6 compact rows)
    y0 = 81
    row_h = 21
    for idx, (lbl, val) in enumerate(rows):
        ry = y0 + idx * row_h
        is_sel = idx == cursor
        d.rounded_rectangle(
            [8, ry, LCD_WIDTH - 9, ry + row_h - 2],
            radius=3,
            fill=PIBOS_CARD_SEL if is_sel else PIBOS_CARD,
            outline=PIBOS_GLOW if is_sel else PIBOS_BORDER,
        )
        mark = ">" if is_sel else " "
        d.text((13, ry + 4), f"{mark} {lbl:<11}", font=FONT_SM, fill=(248, 255, 250))
        d.text((146, ry + 4), f"< {val} >", font=FONT_SM, fill=PIBOS_ACCENT if is_sel else (220, 245, 232))

    # Footer
    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=PIBOS_HDR)
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=PIBOS_BORDER, width=1)
    foot = notice if notice else "[L/R]Edit  [ENT]Save config.txt  [Y=]Reboot  [CLR]Back"
    d.text((6, 222), foot[:54], font=FONT_SM, fill=(255, 226, 130) if notice else PIBOS_MUTED)

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _step_value(cfg: Dict[str, int], cursor: int, delta: int) -> None:
    if cursor == 0:
        cur = _match_preset_idx(cfg)
        nxt = (0 if cur < 0 else (cur + delta)) % len(OC_PRESETS)
        cfg.update(OC_PRESETS[nxt][1])
    elif cursor == 1:
        cfg["arm_freq"] = max(1200, min(1450, int(cfg["arm_freq"]) + delta * 25))
    elif cursor == 2:
        cfg["core_freq"] = max(400, min(550, int(cfg["core_freq"]) + delta * 25))
    elif cursor == 3:
        cfg["sdram_freq"] = max(450, min(550, int(cfg["sdram_freq"]) + delta * 25))
    elif cursor == 4:
        cfg["over_voltage"] = max(0, min(6, int(cfg["over_voltage"]) + delta))
    elif cursor == 5:
        cfg["force_turbo"] = 0 if cfg.get("force_turbo") else 1


def run_overclock_app(link: CalcLink) -> None:
    """Interactive Raspberry Pi 3B Overclock Manager & TI-83 CE Guide."""
    link.keypad.consume_edges()
    st = run_admin_json(["oc-status"], timeout=5.0)
    cfg = dict(OC_PRESETS[0][1])
    if isinstance(st.get("config"), dict):
        cfg.update(st["config"])
    live = dict(st.get("live") or {})

    cursor = 0
    notice = ""
    notice_until = 0.0
    show_ce_help = False
    dirty = True
    force_next = True
    last_refresh = 0.0

    while link.connected:
        now = time.monotonic()
        if now - last_refresh >= 2.0:
            if not show_ce_help:
                r = run_admin_json(["oc-status"], timeout=4.0)
                if r.get("ok") and isinstance(r.get("live"), dict):
                    live = r["live"]
            last_refresh = now
            dirty = True

        if notice and now > notice_until:
            notice = ""
            dirty = True

        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_oc_screen(
                cfg=cfg,
                live=live,
                temp_c=_read_temp_c(),
                cursor=cursor,
                notice=notice,
                show_ce_help=show_ce_help,
                res_mode=ui_res,
            )
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=force_next, for_ui=True):
                break
            dirty = False
            force_next = False
        else:
            if not link.poll_input() and not link.connected:
                break

        kp = link.keypad
        if kp.just_pressed("CLEAR"):
            kp.consume_edges()
            if show_ce_help:
                show_ce_help = False
                dirty = True
            else:
                break

        if kp.just_pressed("STAT"):
            show_ce_help = not show_ce_help
            dirty = True
        elif not show_ce_help:
            if kp.just_pressed("UP"):
                cursor = (cursor - 1) % 6
                dirty = True
            elif kp.just_pressed("DOWN"):
                cursor = (cursor + 1) % 6
                dirty = True
            elif kp.just_pressed("LEFT"):
                _step_value(cfg, cursor, -1)
                dirty = True
            elif kp.just_pressed("RIGHT"):
                _step_value(cfg, cursor, 1)
                dirty = True
            elif kp.just_pressed("ENTER") or kp.just_pressed("2ND"):
                res = run_admin_json(["oc-apply"], payload=cfg, timeout=8.0)
                notice = str(res.get("message") or res.get("error") or "Done")[:50]
                notice_until = now + 4.0
                dirty = True
            elif kp.just_pressed("YEQ"):
                res = run_admin_json(["system-reboot"], timeout=4.0)
                notice = str(res.get("message") or res.get("error") or "Reboot requested")[:50]
                notice_until = now + 4.0
                dirty = True

        kp.consume_edges()
        time.sleep(0.015)
