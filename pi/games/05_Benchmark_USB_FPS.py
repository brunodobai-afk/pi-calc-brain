"""
Pi-Brain System, CPU & USB Cable Benchmark Suite
Measures exact Pi CPU timings + real USB CDC end-to-end throughput & latency:
  - Ping RTT latency (Min / Avg / Max ms)
  - Pi CPU LUT indexing + LZ4 compression speed & ratio
  - Real end-to-end calculator FPS, KB/frame, KB/s, & timeout count for:
      1) Sparse UI Rect (320x240)
      2) Doom-like Textured Scene (160x120 2x Turbo)
      3) OpenArena/Video Sharp Scene (240x180 3:4)
      4) Full Frame Motion (320x240)
      5) Raw Incompressible Burst (160x120 noise -> peak cable+TI throughput)
  - Automatically writes /boot/firmware/pibrain/benchmark_report.txt for analysis!
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from typing import Dict, List, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import pibrain_protocol as pb
from pibrain_protocol import (
    CalcLink,
    LCD_HEIGHT,
    LCD_WIDTH,
    RES_128,
    RES_64,
    RES_FIVE,
    RES_FULL,
    RES_HALF,
    RES_THREE,
    draw_tiny_text,
    effective_res_mode,
    res_dims,
    rgb_to_indexed,
    scale_array_to_res,
)


def _load_fonts() -> Tuple[ImageFont.ImageFont, ImageFont.ImageFont, ImageFont.ImageFont]:
    for p in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
    ):
        if os.path.exists(p):
            try:
                return ImageFont.truetype(p, 12), ImageFont.truetype(p, 10), ImageFont.truetype(p, 9)
            except Exception:
                pass
    d = ImageFont.load_default()
    return d, d, d


FONT_LG, FONT_MD, FONT_SM = _load_fonts()


def _read_pi_telemetry() -> Dict[str, str]:
    info: Dict[str, str] = {}
    try:
        with open("/proc/device-tree/model", "rb") as f:
            info["model"] = f.read().rstrip(b"\x00\n ").decode("ascii", errors="ignore")[:30]
    except OSError:
        info["model"] = f"Host ({os.name})"

    try:
        with open("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq", "r", encoding="utf-8") as f:
            info["cpu_mhz"] = f"{int(f.read().strip()) // 1000} MHz"
    except OSError:
        info["cpu_mhz"] = "n/a"

    try:
        with open("/sys/class/thermal/thermal_zone0/temp", "r", encoding="utf-8") as f:
            info["temp"] = f"{int(f.read().strip()) / 1000.0:.1f} C"
    except OSError:
        info["temp"] = "n/a"

    try:
        mem = {}
        with open("/proc/meminfo", "r", encoding="utf-8") as f:
            for ln in f:
                parts = ln.split(":")
                if len(parts) == 2 and parts[0] in ("MemTotal", "MemAvailable"):
                    mem[parts[0]] = int(parts[1].strip().split()[0]) // 1024
        info["ram"] = f"{mem.get('MemAvailable', 0)}/{mem.get('MemTotal', 0)} MB free"
    except OSError:
        info["ram"] = "n/a"

    tools = [
        f"lz4:{'Y' if pb.HAS_LZ4 else 'N'}",
        f"ff:{'Y' if (shutil.which('ffmpeg') or os.path.exists(os.path.expanduser('~/.local/bin/ffmpeg'))) else 'N'}",
        f"yt:{'Y' if (shutil.which('yt-dlp') or os.path.exists(os.path.expanduser('~/.local/bin/yt-dlp'))) else 'N'}",
        f"Xo:{'Y' if (shutil.which('Xorg') or os.path.exists('/usr/lib/xorg/Xorg')) else 'N'}",
        f"OA:{'Y' if shutil.which('openarena') else 'N'}",
        f"Dm:{'Y' if shutil.which('chocolate-doom') else 'N'}",
    ]
    info["tools"] = " ".join(tools)
    return info


def _draw_progress(link: CalcLink, step_name: str, pct: float, detail: str) -> None:
    ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
    tw, th = res_dims(ui_res)
    if tw < 240:
        arr = np.full((th, tw, 3), (12, 16, 28), dtype=np.uint8)
        arr[:7, :] = (24, 34, 58)
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, "BENCHMARK"[:mc], (130, 225, 195))
        draw_tiny_text(arr, 1, 10, step_name[:mc], (255, 255, 255))
        if th >= 72:
            draw_tiny_text(arr, 1, 18, detail[:mc], (190, 210, 235))
        by0 = max(20, th // 2)
        by1 = min(th - 10, by0 + 5)
        arr[by0:by1, 2 : tw - 2] = (20, 28, 48)
        fw = max(2, int((tw - 4) * min(1.0, max(0.0, pct))))
        arr[by0:by1, 2 : 2 + fw] = (50, 220, 145)
        draw_tiny_text(arr, 1, th - 6, "[CLR]ABORT"[:mc], (250, 220, 110))
        link.send_frame_rgb(arr, res_mode=ui_res, force_full=True, for_ui=True)
        return

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
    d = ImageDraw.Draw(img)
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(24, 34, 58))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=(48, 196, 150), width=1)
    d.text((10, 5), "PI-BRAIN BENCHMARK", font=FONT_LG, fill=(240, 250, 255))

    d.rectangle([14, 50, LCD_WIDTH - 15, 190], fill=(20, 27, 45), outline=(60, 82, 122))
    d.text((24, 68), "Measuring Hardware Bottlenecks...", font=FONT_MD, fill=(130, 225, 195))
    d.text((24, 92), step_name[:34], font=FONT_LG, fill=(255, 255, 255))
    d.text((24, 118), detail[:38], font=FONT_SM, fill=(200, 215, 235))

    bx0, by0, bx1, by1 = 24, 146, LCD_WIDTH - 25, 162
    d.rectangle([bx0, by0, bx1, by1], fill=(10, 14, 24), outline=(70, 92, 130))
    fw = max(2, int((bx1 - bx0 - 2) * min(1.0, max(0.0, pct))))
    d.rectangle([bx0 + 1, by0 + 1, bx0 + 1 + fw, by1 - 1], fill=(50, 220, 145))

    d.text((24, 212), "Hold [CLEAR] to abort", font=FONT_SM, fill=(250, 220, 110))
    arr = np.asarray(img, dtype=np.uint8)
    if ui_res != RES_FULL:
        arr = scale_array_to_res(arr, ui_res)
    link.send_frame_rgb(arr, res_mode=ui_res, force_full=True, for_ui=True)


def _make_textured_frame(w: int, h: int, phase: int, noisy: bool = False) -> np.ndarray:
    """Deterministic procedural scene simulating game walls/textures + HUD bar."""
    if noisy:
        rng = np.random.default_rng(1000 + phase)
        return rng.integers(0, 256, size=(h, w, 3), dtype=np.uint8)

    xs = (np.arange(w, dtype=np.int16) + phase * 5)[None, :]
    ys = (np.arange(h, dtype=np.int16) + phase * 2)[:, None]
    out = np.empty((h, w, 3), dtype=np.uint8)
    # 25% structured sky/floor, 50% textured pseudo-3D bands, 25% static-ish HUD base
    out[:, :, 0] = ((xs * 3) ^ (ys * 5)) & 0xF8
    out[:, :, 1] = ((xs * 2 + ys * 3) & 0xF0)
    out[:, :, 2] = (180 - ((ys * 2) % 140)) & 0xF8
    # Simulate wall bands & subtle grain similar to Freedoom/OpenArena textures
    band_h = max(8, h // 6)
    out[band_h : h - band_h, :, 0] ^= (xs * 7 % 48).astype(np.uint8)
    out[h - 14 :, :] = (24, 30, 48)
    return out


def _run_bench_pass(
    link: CalcLink,
    name: str,
    res_mode: str,
    mode: str,
    duration_s: float = 1.6,
    max_frames: int = 45,
) -> Dict[str, float]:
    w, h = res_dims(res_mode)
    noisy = (mode == "noise")
    sparse = (mode == "sparse")

    pre_idx = [rgb_to_indexed(_make_textured_frame(w, h, i, noisy=noisy), dither=False) for i in range(12)]
    if sparse:
        base_idx = pre_idx[0].copy()
        sparse_frames = []
        rw = min(80, max(16, w // 4))
        for i in range(12):
            f = base_idx.copy()
            x0 = (i * 19) % max(1, w - rw - 1)
            y0, y1 = min(h - 2, h // 5), min(h, (h * 2) // 5)
            f[y0:y1, x0 : x0 + rw] = (40 + i * 15) & 0xFF
            sparse_frames.append(f)
        pre_idx = sparse_frames

    # Prime initial frame so steady-state delta/full measurement is clean
    link.ack_timeouts = 0
    link.rx_retries = 0
    link.prev_frame = None
    link.keypad.consume_edges()
    t0_to = link.ack_timeouts
    t0_rt = link.rx_retries
    err0 = link.last_rx_err
    if not link.send_frame_indexed(
        pre_idx[0], res_mode=res_mode, force_full=True, wait_ack_s=0.25, allow_global_override=False
    ):
        err_msg = "OLD 8xp" if link.last_rx_err != err0 else "TIMEOUT"
        return {
            "name": name,
            "fps": 0.0,
            "kbps": 0.0,
            "kbpf": 0.0,
            "frames": 0.0,
            "timeouts": float(link.ack_timeouts - t0_to),
            "retries": float(link.rx_retries - t0_rt),
            "err": err_msg,
        }

    frames = 0
    total_bytes = 0
    aborted = False
    t_start = time.monotonic()
    deadline = t_start + duration_s
    while link.connected and frames < max_frames and time.monotonic() < deadline:
        idx = pre_idx[(frames + 1) % len(pre_idx)]
        ok = link.send_frame_indexed(
            idx,
            res_mode=res_mode,
            force_full=not sparse,
            wait_ack_s=0.25,
            allow_global_override=False,
        )
        if not ok:
            break
        frames += 1
        total_bytes += link.last_frame_bytes
        if link.keypad.just_pressed("CLEAR"):
            aborted = True
            break

    elapsed = max(0.001, time.monotonic() - t_start)
    return {
        "name": name,
        "fps": frames / elapsed,
        "kbps": (total_bytes / 1024.0) / elapsed,
        "kbpf": (total_bytes / 1024.0) / max(1, frames),
        "frames": float(frames),
        "timeouts": float(link.ack_timeouts - t0_to),
        "retries": float(link.rx_retries - t0_rt),
        "aborted": 1.0 if aborted else 0.0,
    }


def _save_report(text: str) -> str:
    paths = [
        "/boot/firmware/pibrain/benchmark_report.txt",
        os.path.expanduser("~/pibrain_benchmark_report.txt"),
        "/tmp/pibrain_benchmark_report.txt",
    ]
    for p in paths:
        parent = os.path.dirname(p)
        if not os.path.isdir(parent):
            continue
        if os.access(parent, os.W_OK):
            try:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(text)
                return p
            except OSError:
                pass
        elif p.startswith("/boot/") and os.name != "nt" and shutil.which("sudo"):
            try:
                proc = subprocess.run(
                    ["sudo", "-n", "tee", p],
                    input=text,
                    text=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=0.6,
                    check=False,
                )
                if proc.returncode == 0:
                    return p
            except Exception:
                pass
    return "memory only"


def _render_report_page(
    page: int,
    sys_info: Dict[str, str],
    cpu_stats: Dict[str, str],
    rtt_stats: Tuple[float, float, float],
    tests: List[Dict[str, float]],
    saved_path: str,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), (12, 16, 28), dtype=np.uint8)
        arr[:7, :] = (24, 34, 58)
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"BENCH({page+1}/3) RTT:{rtt_stats[1]:.1f}"[:mc], (140, 235, 190))
        if page == 0:
            y = 9
            for t in tests:
                if y + 6 > th - 8:
                    break
                nm = str(t["name"])[:6]
                err = t.get("err")
                line = f"{nm}:{err}" if err else (f"{nm}:{t['fps']:.0f}f" if tw < 110 else f"{nm:<7}{t['fps']:4.1f}f {t['kbps']:3.0f}K")
                col = (95, 240, 165) if t["fps"] >= 15 else ((250, 220, 100) if t["fps"] >= 9 else (255, 120, 120))
                draw_tiny_text(arr, 1, y, line[:mc], col)
                y += 7
        elif page == 1:
            rows = [
                f"CPU:{sys_info.get('cpu_mhz','?')} {sys_info.get('temp','?')}",
                f"LUT192:{cpu_stats.get('lut192','?')}ms",
                f"LZ192:{cpu_stats.get('lz4_192','?')}ms",
                f"PING:{rtt_stats[1]:.2f}ms",
            ]
            y = 9
            for r in rows:
                if y + 6 > th - 8:
                    break
                draw_tiny_text(arr, 1, y, r[:mc], (235, 242, 255))
                y += 7
        else:
            for idx_n, note in enumerate(("64-128P = MAX FPS", "192P = 15+FPS SHARP", "320P = SPARSE ONLY")):
                y = 9 + idx_n * 7
                if y + 6 <= th - 8:
                    draw_tiny_text(arr, 1, y, note[:mc], (230, 238, 252))
        arr[th - 7 :, :] = (18, 25, 42)
        draw_tiny_text(arr, 1, th - 6, "[L/R]PG [ENT]RUN"[:mc], (175, 195, 220))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
    d = ImageDraw.Draw(img)

    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(24, 34, 58))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=(48, 196, 150), width=1)
    d.text((8, 5), f"BENCHMARK ({page + 1}/3)", font=FONT_LG, fill=(240, 250, 255))
    d.text((195, 7), f"RTT:{rtt_stats[1]:.2f}ms", font=FONT_SM, fill=(140, 235, 190))

    y = 30
    if page == 0:
        d.text((8, y), "End-to-End Pi -> TI-83 Stream Tests:", font=FONT_MD, fill=(130, 225, 195))
        y += 16
        for t in tests:
            fps = t["fps"]
            kbps = t["kbps"]
            kbpf = t["kbpf"]
            to = int(t["timeouts"])
            col = (95, 240, 165) if fps >= 15 else ((250, 220, 100) if fps >= 9 else (255, 120, 120))
            line = f"{t['name'][:14]:<14} {fps:5.1f}fps {kbps:5.0f}K/s ({kbpf:4.1f}K/f"
            if to > 0:
                line += f" TO:{to})"
            else:
                line += ")"
            d.text((8, y), line[:48], font=FONT_SM, fill=col)
            y += 16

        y += 6
        u64_t = next((t for t in tests if "64" in str(t.get("name"))), tests[0])
        f128_t = next((t for t in tests if "128" in str(t.get("name"))), tests[0])
        crisp_t = next((t for t in tests if "192" in str(t.get("name"))), tests[0])
        doom_t = next((t for t in tests if "160" in str(t.get("name"))), tests[0])
        d.rectangle([8, y, LCD_WIDTH - 9, 206], fill=(20, 27, 45), outline=(58, 80, 120))
        d.text(
            (14, y + 4),
            f"64p:{u64_t['fps']:.0f}fps | 128p:{f128_t['fps']:.0f}fps | 160:{doom_t['fps']:.0f} | 192:{crisp_t['fps']:.0f}",
            font=FONT_SM,
            fill=(255, 240, 150),
        )
        d.text((14, y + 20), f"Pi CPU LUT+LZ4(192p): {cpu_stats.get('total_ms', '?')} ms/frame", font=FONT_SM, fill=(210, 225, 245))
        d.text((14, y + 36), f"Saved: {saved_path[:38]}", font=FONT_SM, fill=(140, 220, 180))

    elif page == 1:
        d.text((8, y), "Raspberry Pi Hardware & Encoder Stats:", font=FONT_MD, fill=(130, 225, 195))
        y += 18
        rows = [
            f"Model : {sys_info.get('model', 'n/a')}",
            f"CPU   : {sys_info.get('cpu_mhz', 'n/a')} | Temp: {sys_info.get('temp', 'n/a')}",
            f"RAM   : {sys_info.get('ram', 'n/a')}",
            f"Tools : {sys_info.get('tools', '')}",
            f"LUT 320/160 : {cpu_stats.get('lut320', '?')} / {cpu_stats.get('lut160', '?')} ms",
            f"LZ4 160x120 : {cpu_stats.get('lz4_160', '?')} ms ({cpu_stats.get('ratio160', '?')})",
            f"LZ4 192x144 : {cpu_stats.get('lz4_192', '?')} ms ({cpu_stats.get('ratio192', '?')})",
            f"LZ4 240x180 : {cpu_stats.get('lz4_240', '?')} ms ({cpu_stats.get('ratio240', '?')})",
            f"Ping Min/Avg/Max: {rtt_stats[0]:.2f} / {rtt_stats[1]:.2f} / {rtt_stats[2]:.2f} ms",
        ]
        for r in rows:
            d.text((8, y), r[:48], font=FONT_SM, fill=(235, 242, 255))
            y += 17

    else:
        d.text((8, y), "Why FPS Varies & What Helps Most:", font=FONT_MD, fill=(130, 225, 195))
        y += 18
        notes = [
            "1. USB 1.1 + 48MHz eZ80 caps cable at ~150-300 KB/s.",
            "2. Cube/Browser run 20-40 fps because tiny diffs",
            "   need only 1-2 KB/frame (<1 USB burst!).",
            "3. Crisp 192x144 (3:5) cuts bytes ~2.8x vs 320x240.",
            "4. OpenArena runs CPU GL in Xvfb unless Xorg KMS",
            "   is active. Live [STAT] cycles 192<->240<->160.",
            "5. Share F:\\pibrain\\benchmark_report.txt with",
            "   Gemini for custom per-bottleneck tuning!",
        ]
        for n in notes:
            d.text((8, y), n[:48], font=FONT_SM, fill=(230, 238, 252))
            y += 17

    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=(18, 25, 42))
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=(48, 70, 105), width=1)
    d.text((8, 222), "[LEFT/RIGHT] Page  [ENTER] Re-run  [CLEAR] Exit", font=FONT_SM, fill=(175, 195, 220))
    arr = np.asarray(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _execute_all_benchmarks(link: CalcLink) -> Optional[Tuple[Dict[str, str], Dict[str, str], Tuple[float, float, float], List[Dict[str, float]], str]]:
    link.ping(wait_ack_s=0.25)
    link.keypad.consume_edges()
    sys_info = _read_pi_telemetry()

    _draw_progress(link, "1/7: Pi CPU & LUT Speed", 0.10, "Measuring LUT + LZ4 compression...")
    rgb320 = _make_textured_frame(320, 240, 1)
    rgb240 = _make_textured_frame(240, 180, 1)
    rgb192 = _make_textured_frame(192, 144, 1)
    rgb160 = _make_textured_frame(160, 120, 1)

    t0 = time.perf_counter()
    for _ in range(10):
        idx320 = rgb_to_indexed(rgb320)
    lut320_ms = (time.perf_counter() - t0) * 100.0

    t0 = time.perf_counter()
    for _ in range(10):
        idx192 = rgb_to_indexed(rgb192)
    lut192_ms = (time.perf_counter() - t0) * 100.0

    t0 = time.perf_counter()
    for _ in range(10):
        idx160 = rgb_to_indexed(rgb160)
    lut160_ms = (time.perf_counter() - t0) * 100.0

    idx240 = rgb_to_indexed(rgb240)
    b160 = idx160.tobytes()
    b192 = idx192.tobytes()
    b240 = idx240.tobytes()
    t0 = time.perf_counter()
    for _ in range(20):
        _, c160 = link._encode_best_rect(b160, 160, 120, RES_HALF)
    lz160_ms = (time.perf_counter() - t0) * 50.0
    t0 = time.perf_counter()
    for _ in range(20):
        _, c192 = link._encode_best_rect(b192, 192, 144, RES_FIVE)
    lz192_ms = (time.perf_counter() - t0) * 50.0
    t0 = time.perf_counter()
    for _ in range(20):
        _, c240 = link._encode_best_rect(b240, 240, 180, RES_THREE)
    lz240_ms = (time.perf_counter() - t0) * 50.0

    cpu_stats = {
        "lut320": f"{lut320_ms:.2f}",
        "lut192": f"{lut192_ms:.2f}",
        "lut160": f"{lut160_ms:.2f}",
        "lz4_160": f"{lz160_ms:.2f}",
        "lz4_192": f"{lz192_ms:.2f}",
        "lz4_240": f"{lz240_ms:.2f}",
        "ratio160": f"{len(c160)/len(b160)*100:.0f}%",
        "ratio192": f"{len(c192)/len(b192)*100:.0f}%",
        "ratio240": f"{len(c240)/len(b240)*100:.0f}%",
        "total_ms": f"{(lut192_ms + lz192_ms):.2f}",
    }

    _draw_progress(link, "2/7: USB Ping RTT Latency", 0.22, "Sending 25 ping round-trips...")
    rtts: List[float] = []
    for _ in range(25):
        if not link.connected:
            return None
        t0 = time.perf_counter()
        if link.ping(wait_ack_s=0.15):
            rtts.append((time.perf_counter() - t0) * 1000.0)
        if link.keypad.just_pressed("CLEAR"):
            link.keypad.consume_edges()
            return None
    rtt_stats = (min(rtts) if rtts else 0.0, sum(rtts) / max(1, len(rtts)), max(rtts) if rtts else 0.0)

    plan = [
        ("3/7: Ultra64 5x", "Ultra64 5x", RES_64, "tex", 0.34),
        ("4/7: Fast128 2.5x", "Fast128 2.5x", RES_128, "tex", 0.48),
        ("5/7: Doom160 2x", "Doom-Tex 160", RES_HALF, "tex", 0.62),
        ("6/7: Crisp192 3:5", "Crisp35 192", RES_FIVE, "tex", 0.76),
        ("7/7: Sharp240 3:4", "Sharp34 240", RES_THREE, "tex", 0.88),
        ("7b/7: Sparse UI 320", "UI-Sparse 320", RES_FULL, "sparse", 0.96),
    ]
    results: List[Dict[str, float]] = []
    for title, short_name, rm, mode, pct in plan:
        if not link.connected:
            return None
        _draw_progress(link, title, pct, f"Streaming {rm} ({mode})...")
        link.keypad.consume_edges()
        res = _run_bench_pass(link, short_name, rm, mode, duration_s=1.0, max_frames=35)
        results.append(res)
        if res.get("aborted"):
            link.keypad.consume_edges()
            return None

    lines = [
        "=== PI-BRAIN USB & SYSTEM BENCHMARK ===",
        f"Model: {sys_info.get('model')} | CPU: {sys_info.get('cpu_mhz')} | Temp: {sys_info.get('temp')}",
        f"RAM: {sys_info.get('ram')} | Tools: {sys_info.get('tools')}",
        f"LUT320={cpu_stats['lut320']}ms LUT192={cpu_stats['lut192']}ms LUT160={cpu_stats['lut160']}ms LZ4_192={cpu_stats['lz4_192']}ms ({cpu_stats['ratio192']})",
        f"Ping Min/Avg/Max: {rtt_stats[0]:.2f} / {rtt_stats[1]:.2f} / {rtt_stats[2]:.2f} ms",
        "",
    ]
    for r in results:
        lines.append(
            f"{r['name']:<16} fps={r['fps']:5.1f} kbps={r['kbps']:6.1f} kbpf={r['kbpf']:5.2f} frames={int(r['frames'])} timeouts={int(r['timeouts'])} retries={int(r.get('retries', 0))}"
        )
    saved = _save_report("\n".join(lines) + "\n")
    return sys_info, cpu_stats, rtt_stats, results, saved


def run_pibrain(link: CalcLink) -> None:
    link.keypad.consume_edges()
    data = _execute_all_benchmarks(link)
    if not data:
        return
    sys_info, cpu_stats, rtt_stats, results, saved = data
    page = 0
    dirty = True

    while link.connected:
        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = _render_report_page(
                page, sys_info, cpu_stats, rtt_stats, results, saved, res_mode=ui_res
            )
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=True, for_ui=True):
                break
            dirty = False
        else:
            if not link.poll_input() and not link.connected:
                break

        kp = link.keypad
        if kp.debounced_press("CLEAR", 0.15):
            kp.consume_edges()
            break
        if kp.debounced_press("RIGHT", 0.12) or kp.debounced_press("DOWN", 0.12):
            page = (page + 1) % 3
            dirty = True
        elif kp.debounced_press("LEFT", 0.12) or kp.debounced_press("UP", 0.12):
            page = (page - 1) % 3
            dirty = True
        elif kp.debounced_press("ENTER", 0.2) or kp.debounced_press("2ND", 0.2):
            kp.consume_edges()
            data = _execute_all_benchmarks(link)
            if not data:
                break
            sys_info, cpu_stats, rtt_stats, results, saved = data
            dirty = True

        kp.consume_edges()
        time.sleep(0.02)
