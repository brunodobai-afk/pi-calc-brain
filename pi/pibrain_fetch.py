"""
pibfetch - PS4-Styled System Telemetry, Live USB Bandwidth Meter,
and Interactive Performance Suite (PiB-DLSS + PiB-FrameGen) for Pi-Brain OS.
"""

from __future__ import annotations

import os
import platform
import shutil
import socket
import time
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw

from pibrain_protocol import (
    CalcLink,
    DLSS_MODES,
    FRAMEGEN_MODES,
    LCD_HEIGHT,
    LCD_WIDTH,
    RES_FULL,
    RES_ORDER,
    RES_SPECS,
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
)
try:
    from pibos_splash import draw_calculator_logo
except Exception:
    draw_calculator_logo = None


class SysTelemetryReader:
    """Zero-bloat pure-stdlib Linux/Windows telemetry reader (/proc/stat, /proc/meminfo, thermal)."""

    def __init__(self) -> None:
        self._prev_total: Optional[int] = None
        self._prev_idle: Optional[int] = None
        self.cpu_pct: float = 0.0

    def sample_cpu_pct(self) -> float:
        stat_path = "/proc/stat"
        if not os.path.isfile(stat_path):
            return 0.0
        try:
            with open(stat_path, "r", encoding="utf-8") as fp:
                line = fp.readline()
            parts = line.split()
            if len(parts) < 5 or parts[0] != "cpu":
                return self.cpu_pct
            vals = [int(v) for v in parts[1:]]
            idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
            total = sum(vals)
            if self._prev_total is not None and total > self._prev_total:
                dt = total - self._prev_total
                di = idle - (self._prev_idle or 0)
                self.cpu_pct = max(0.0, min(100.0, 100.0 * (dt - di) / float(dt)))
            self._prev_total = total
            self._prev_idle = idle
        except Exception:
            pass
        return self.cpu_pct

    @staticmethod
    def read_mem_mb() -> Tuple[int, int, float]:
        path = "/proc/meminfo"
        if not os.path.isfile(path):
            return 0, 0, 0.0
        try:
            info: Dict[str, int] = {}
            with open(path, "r", encoding="utf-8") as fp:
                for ln in fp:
                    if ":" not in ln:
                        continue
                    k, v = ln.split(":", 1)
                    num = v.strip().split()[0]
                    if num.isdigit():
                        info[k] = int(num)
            tot_kb = info.get("MemTotal", 0)
            avail_kb = info.get("MemAvailable", info.get("MemFree", 0))
            used_kb = max(0, tot_kb - avail_kb)
            pct = (100.0 * used_kb / tot_kb) if tot_kb else 0.0
            return used_kb // 1024, tot_kb // 1024, pct
        except Exception:
            return 0, 0, 0.0

    @staticmethod
    def read_temp_c() -> Optional[float]:
        path = "/sys/class/thermal/thermal_zone0/temp"
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    return int(fp.read().strip()) / 1000.0
            except Exception:
                pass
        return None

    @staticmethod
    def read_uptime_str() -> str:
        path = "/proc/uptime"
        if os.path.isfile(path):
            try:
                with open(path, "r", encoding="utf-8") as fp:
                    secs = int(float(fp.read().split()[0]))
                h, r = divmod(secs, 3600)
                m = r // 60
                return f"{h}h{m:02d}m" if h else f"{m}m"
            except Exception:
                pass
        return "live"

    @staticmethod
    def read_ip() -> str:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.08)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            s.close()
            return ip
        except Exception:
            return "offline"

    def snapshot(self, link: CalcLink, storage_path: str) -> Dict[str, Any]:
        cpu = self.sample_cpu_pct()
        mem_used, mem_tot, mem_pct = self.read_mem_mb()
        temp_c = self.read_temp_c()
        try:
            chk = storage_path if os.path.exists(storage_path) else os.path.expanduser("~")
            du = shutil.disk_usage(chk)
            disk_free_gb = du.free / (1024 ** 3)
            disk_tot_gb = du.total / (1024 ** 3)
        except Exception:
            disk_free_gb, disk_tot_gb = 0.0, 0.0

        return {
            "host": socket.gethostname()[:14],
            "arch": platform.machine()[:10],
            "uptime": self.read_uptime_str(),
            "ip": self.read_ip(),
            "cpu_pct": cpu,
            "temp_c": temp_c,
            "mem_used_mb": mem_used,
            "mem_tot_mb": mem_tot,
            "mem_pct": mem_pct,
            "disk_free_gb": disk_free_gb,
            "disk_tot_gb": disk_tot_gb,
            "usb_kbps": link.usb_kbps,
            "peak_kbps": link.peak_usb_kbps,
            "fps": link.fps,
            "rtt_ms": link.last_rtt_ms,
            "tx_ms": link.last_tx_ms,
            "gen_frames": link.gen_frames_sent,
            "dlss_frames": link.dlss_frames,
            "dlss_mode": link.dlss_mode,
            "framegen_mode": link.framegen_mode,
            "global_res": link.global_res_override or "auto",
            "clock": current_clock_str(with_seconds=True),
        }


def _draw_pib_badge(d: ImageDraw.ImageDraw, x0: int, y0: int) -> None:
    """Draw compact PIBos Calculator + Matrix hardware emblem (28x28)."""
    if draw_calculator_logo is not None:
        d.rounded_rectangle([x0, y0, x0 + 27, y0 + 27], radius=4, fill=(8, 22, 16), outline=PIBOS_ACCENT)
        draw_calculator_logo(d, x0 + 2, y0 + 2, 24, bg=(12, 24, 18), accent=PIBOS_ACCENT)
        return
    d.rectangle([x0, y0, x0 + 27, y0 + 27], fill=PIBOS_CARD, outline=PIBOS_ACCENT)
    d.rectangle([x0 + 6, y0 + 4, x0 + 21, y0 + 13], fill=(6, 20, 14), outline=PIBOS_ACCENT)
    d.rectangle([x0 + 7, y0 + 16, x0 + 20, y0 + 23], fill=PIBOS_CARD_SEL)


def _draw_meter_bar(
    d: ImageDraw.ImageDraw, x0: int, y0: int, w: int, h: int, pct: float, col: Tuple[int, int, int]
) -> None:
    d.rectangle([x0, y0, x0 + w, y0 + h], fill=(6, 16, 12), outline=PIBOS_BORDER)
    fw = max(1, int((w - 2) * max(0.0, min(100.0, pct)) / 100.0))
    d.rectangle([x0 + 1, y0 + 1, x0 + 1 + fw, y0 + h - 1], fill=col)


def render_pibfetch_screen(
    snap: Dict[str, Any],
    cursor: int,
    notice: str,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    dlss = str(snap["dlss_mode"]).upper()
    fg = str(snap["framegen_mode"]).upper()
    gres = str(snap["global_res"]).upper()
    opts = [
        ("PiB-DLSS", dlss, "CAS Edge+NoShimmer"),
        ("FrameGen", fg, "2X Motion MidFrame"),
        ("Global Res", gres, "Global Display Res"),
        ("USB Probe", "RUN [ENT]", "Live Wire KB/s"),
    ]

    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = pibos_backdrop(tw, th).copy()
        arr[:7, :] = PIBOS_HDR
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"PIBFETCH {snap['clock'][:5]}"[:mc], PIBOS_ACCENT)
        usb_s = f"USB:{snap['usb_kbps']:.0f}K/s {snap['fps']:.0f}F"
        cpu_s = f"CPU:{snap['cpu_pct']:.0f}% RAM:{snap['mem_pct']:.0f}%"
        draw_tiny_text(arr, 1, 9, usb_s[:mc], PIBOS_GLOW)
        draw_tiny_text(arr, 1, 16, cpu_s[:mc], PIBOS_MUTED)
        top_y = 24
        for idx, (k, val, _) in enumerate(opts):
            ry = top_y + idx * 7
            if ry + 5 > th - 7:
                break
            is_sel = idx == cursor
            if is_sel:
                arr[ry : ry + 6, :] = PIBOS_CARD_SEL
            draw_tiny_text(arr, 1, ry + 1, f"{'>' if is_sel else ' '}{k}:{val}"[:mc], (248, 255, 250) if is_sel else PIBOS_MUTED)
        arr[th - 7 :, :] = PIBOS_HDR
        draw_tiny_text(arr, 1, th - 6, (notice or "[ENT]SET [CLR]BK")[:mc], PIBOS_ACCENT)
        return arr

    img = Image.fromarray(pibos_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
    d = ImageDraw.Draw(img)

    # Header + Real Clock
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=PIBOS_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=PIBOS_ACCENT, width=1)
    d.text((8, 5), "PIBFETCH // PIBos", font=FONT_LG, fill=PIBOS_GLOW)
    d.text((254, 6), str(snap["clock"]), font=FONT_MD, fill=PIBOS_ACCENT)

    # Left Fetch Card (System Telemetry)
    d.rounded_rectangle([8, 28, 168, 128], radius=4, fill=PIBOS_CARD, outline=PIBOS_BORDER)
    _draw_pib_badge(d, 13, 33)
    d.text((46, 33), f"{snap['host']}", font=FONT_MD, fill=(245, 255, 248))
    d.text((46, 47), f"{snap['arch']} | UP:{snap['uptime']}", font=FONT_SM, fill=PIBOS_MUTED)

    t_str = f"{snap['temp_c']:.0f}C" if snap["temp_c"] is not None else "--C"
    d.text((13, 66), f"CPU {snap['cpu_pct']:4.0f}% ({t_str})", font=FONT_SM, fill=(235, 255, 244))
    _draw_meter_bar(d, 102, 68, 58, 7, float(snap["cpu_pct"]), PIBOS_ACCENT if snap["cpu_pct"] < 75 else (245, 165, 65))

    mem_u, mem_t, mem_p = snap["mem_used_mb"], snap["mem_tot_mb"], snap["mem_pct"]
    mem_lbl = f"RAM {mem_u}/{mem_t}M" if mem_t else "RAM N/A"
    d.text((13, 81), mem_lbl[:17], font=FONT_SM, fill=(235, 255, 244))
    _draw_meter_bar(d, 102, 83, 58, 7, float(mem_p), (74, 210, 255))

    d.text((13, 97), f"SD: {snap['disk_free_gb']:.1f}/{snap['disk_tot_gb']:.0f}GB Free", font=FONT_SM, fill=PIBOS_MUTED)
    d.text((13, 111), f"NET: {snap['ip'][:17]}", font=FONT_SM, fill=PIBOS_GLOW if snap["ip"] != "offline" else (245, 175, 130))

    # Right Telemetry Card (Live USB Bus & Enhancer Stats)
    d.rounded_rectangle([174, 28, LCD_WIDTH - 9, 128], radius=4, fill=PIBOS_CARD, outline=PIBOS_BORDER)
    d.text((180, 33), "USB LINK TELEMETRY", font=FONT_SM, fill=PIBOS_ACCENT)
    d.text((180, 48), f"Rate: {snap['usb_kbps']:5.1f} KB/s", font=FONT_MD, fill=PIBOS_GLOW)
    d.text((180, 64), f"Peak: {snap['peak_kbps']:5.1f} KB/s", font=FONT_SM, fill=PIBOS_MUTED)
    d.text((180, 79), f"FPS : {snap['fps']:4.1f} (FG:+{snap['gen_frames']})", font=FONT_SM, fill=(235, 255, 244))
    d.text((180, 94), f"RTT : {snap['rtt_ms']:4.1f}ms TX:{snap['tx_ms']:4.1f}ms", font=FONT_SM, fill=PIBOS_MUTED)
    d.text((180, 109), f"DLSS: {snap['dlss_frames']} enhanced", font=FONT_SM, fill=(255, 220, 145))

    # Bottom Interactive Performance Toggles (PiB-DLSS + FrameGen + Global Res + USB Probe)
    y0 = 133
    row_h = 19
    for idx, (k, val, desc) in enumerate(opts):
        ry = y0 + idx * row_h
        is_sel = idx == cursor
        d.rounded_rectangle(
            [8, ry, LCD_WIDTH - 9, ry + row_h - 2],
            radius=3,
            fill=PIBOS_CARD_SEL if is_sel else PIBOS_CARD,
            outline=PIBOS_GLOW if is_sel else PIBOS_BORDER,
        )
        mark = ">" if is_sel else " "
        d.text((13, ry + 3), f"{mark} {k:<10}", font=FONT_SM, fill=(248, 255, 250))
        val_col = PIBOS_GLOW if val not in ("OFF", "AUTO") else PIBOS_MUTED
        d.text((98, ry + 3), f"<{val[:8]}>", font=FONT_SM, fill=val_col)
        d.text((186, ry + 3), desc[:20], font=FONT_SM, fill=PIBOS_MUTED)

    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=PIBOS_HDR)
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=PIBOS_BORDER, width=1)
    foot = notice if notice else "[L/R/ENT] Toggle  [Y=] USB Burst Probe  [CLR] Back"
    d.text((6, 222), foot[:54], font=FONT_SM, fill=(255, 230, 130) if notice else PIBOS_MUTED)

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def run_usb_burst_probe(link: CalcLink) -> Tuple[float, float, float]:
    """Run a quick 12-frame calibrated wire transfer burst to measure live KB/s, FPS, and RTT."""
    target_mode = link.global_res_override if link.global_res_override in RES_SPECS else RES_FULL
    tw, th = res_dims(target_mode)
    t_start = time.monotonic()
    total_b = 0
    sent = 0
    yy, xx = np.mgrid[0:th, 0:tw]
    for step in range(12):
        arr = np.empty((th, tw, 3), dtype=np.uint8)
        phase = step * 21
        arr[:, :, 0] = ((xx * 3 + phase) & 0xFF).astype(np.uint8)
        arr[:, :, 1] = ((yy * 3 + phase // 2) & 0xFF).astype(np.uint8)
        arr[:, :, 2] = (((xx ^ yy) + phase) & 0xFF).astype(np.uint8)
        if not link.send_frame_rgb(arr, res_mode=target_mode, force_full=(step == 0), wait_ack_s=0.14, for_ui=False):
            break
        total_b += link.last_frame_bytes
        sent += 1
        if (time.monotonic() - t_start) > 1.8:
            break
    elapsed = max(0.001, time.monotonic() - t_start)
    kbps = total_b / (1024.0 * elapsed)
    if kbps > link.usb_kbps:
        link.usb_kbps = kbps
    if kbps > link.peak_usb_kbps:
        link.peak_usb_kbps = kbps
    link.prev_frame = None
    return kbps, sent / elapsed, link.last_rtt_ms


def run_pibfetch_app(link: CalcLink, storage_path: str = "~") -> None:
    """Interactive PibFetch monitor + PiB-DLSS / FrameGen configurator."""
    link.keypad.consume_edges()
    reader = SysTelemetryReader()
    cursor = 0
    notice = ""
    notice_until = 0.0
    last_draw = 0.0
    dirty = True
    force_next = True

    res_choices = ["auto"] + list(RES_ORDER)

    while link.connected:
        now = time.monotonic()
        if notice and now >= notice_until:
            notice = ""
            dirty = True

        if dirty or force_next or (now - last_draw) >= 0.9:
            snap = reader.snapshot(link, storage_path)
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_pibfetch_screen(snap, cursor, notice, res_mode=ui_res)
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=force_next, for_ui=True):
                break
            dirty = False
            force_next = False
            last_draw = now
        else:
            if not link.poll_input() and not link.connected:
                break

        kp = link.keypad
        if kp.debounced_press("CLEAR", 0.12, now):
            kp.consume_edges()
            break

        delta = 0
        if kp.debounced_press("DOWN", 0.09, now):
            cursor = (cursor + 1) % 4
            dirty = True
        elif kp.debounced_press("UP", 0.09, now):
            cursor = (cursor - 1) % 4
            dirty = True
        elif kp.debounced_press("RIGHT", 0.12, now) or kp.debounced_press("ENTER", 0.14, now) or kp.debounced_press("2ND", 0.14, now):
            delta = 1
        elif kp.debounced_press("LEFT", 0.12, now):
            delta = -1

        if kp.debounced_press("YEQ", 0.25, now) or (cursor == 3 and delta != 0):
            kp.consume_edges()
            kbps, p_fps, rtt = run_usb_burst_probe(link)
            notice = f"Probe: {kbps:.1f} KB/s | {p_fps:.1f} FPS | {rtt:.1f}ms"
            notice_until = time.monotonic() + 5.0
            dirty = True
            force_next = True
        elif delta != 0:
            if cursor == 0:
                idx = DLSS_MODES.index(link.dlss_mode) if link.dlss_mode in DLSS_MODES else 0
                nxt = DLSS_MODES[(idx + delta) % len(DLSS_MODES)]
                link.set_perf_config(nxt, link.framegen_mode, persist=True)
                notice = f"PiB-DLSS: {nxt.upper()}"
                notice_until = now + 3.0
                dirty = True
            elif cursor == 1:
                idx = FRAMEGEN_MODES.index(link.framegen_mode) if link.framegen_mode in FRAMEGEN_MODES else 0
                nxt = FRAMEGEN_MODES[(idx + delta) % len(FRAMEGEN_MODES)]
                link.set_perf_config(link.dlss_mode, nxt, persist=True)
                notice = f"FrameGen: {nxt.upper()}"
                notice_until = now + 3.0
                dirty = True
            elif cursor == 2:
                cur_g = link.global_res_override if link.global_res_override in RES_SPECS else "auto"
                idx = res_choices.index(cur_g) if cur_g in res_choices else 0
                nxt = res_choices[(idx + delta) % len(res_choices)]
                link.set_display_config(nxt, link.override_everything, persist=True)
                notice = f"Global Res: {nxt.upper()}"
                notice_until = now + 3.0
                dirty = True
                force_next = True

        kp.consume_edges()
        time.sleep(0.02)
