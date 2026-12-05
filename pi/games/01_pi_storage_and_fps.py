"""
Pi-Brain SysInfo, Controller Test & 3D USB Framerate Benchmark
Demonstrates native Pi-to-CE high-speed rendering in both 160x120 (2x) and 320x240.
"""

from __future__ import annotations

import math
import os
import platform
import shutil
import time
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw

from pibrain_protocol import (
    CalcLink,
    RES_HALF,
    RES_ORDER,
    RES_SPECS,
    effective_res_mode,
    res_dims,
)

CUBE_VERTS: List[Tuple[float, float, float]] = [
    (-1, -1, -1),
    (1, -1, -1),
    (1, 1, -1),
    (-1, 1, -1),
    (-1, -1, 1),
    (1, -1, 1),
    (1, 1, 1),
    (-1, 1, 1),
]
CUBE_EDGES: List[Tuple[int, int]] = [
    (0, 1), (1, 2), (2, 3), (3, 0),
    (4, 5), (5, 6), (6, 7), (7, 4),
    (0, 4), (1, 5), (2, 6), (3, 7),
]


def _read_mem_mb() -> Tuple[int, int]:
    path = "/proc/meminfo"
    if not os.path.exists(path):
        return 0, 0
    total_kb = avail_kb = 0
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemTotal:"):
                total_kb = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                avail_kb = int(line.split()[1])
    return (total_kb - avail_kb) // 1024, total_kb // 1024


def run_pibrain(link: CalcLink) -> None:
    modes = [(*res_dims(rm), rm, RES_SPECS[rm][9]) for rm in RES_ORDER]
    start_rm = effective_res_mode(link, RES_HALF)
    mode_idx = next((i for i, m in enumerate(modes) if m[2] == start_rm), 0)
    angle = 0.0
    usage = shutil.disk_usage(os.path.expanduser("~"))
    free_gb = usage.free / (1024 ** 3)
    total_gb = usage.total / (1024 ** 3)
    arch = platform.machine()
    cpus = os.cpu_count() or 1
    used_mb, total_mb = _read_mem_mb()
    last_mem_t = time.monotonic()

    while link.connected:
        now = time.monotonic()
        if now - last_mem_t > 2.0:
            used_mb, total_mb = _read_mem_mb()
            last_mem_t = now

        w, h, res_mode, tag_lbl = modes[mode_idx]
        img = Image.new("RGB", (w, h), (10, 14, 24))
        d = ImageDraw.Draw(img)

        if w >= 128:
            d.text((4, 3), f"PI {res_mode} {link.fps:.0f}FPS", fill=(80, 245, 185))
            d.text((4, 15), f"CPU:{cpus}x {arch} SD:{free_gb:.0f}/{total_gb:.0f}G", fill=(220, 235, 255))
            if total_mb > 0 and h >= 96:
                d.text((4, 27), f"RAM:{used_mb}/{total_mb}MB", fill=(185, 210, 245))
        else:
            d.text((2, 1), f"{tag_lbl} {link.fps:.0f}F", fill=(80, 245, 185))

        # Project 3D spinning cube
        cx = int(w * (0.72 if w >= 128 else 0.50))
        cy = int(h * (0.62 if w >= 128 else 0.54))
        scale = w * (0.2125 if w >= 128 else 0.30)
        ca, sa = math.cos(angle), math.sin(angle)
        cb, sb = math.cos(angle * 0.7), math.sin(angle * 0.7)

        pts: List[Tuple[int, int]] = []
        for vx, vy, vz in CUBE_VERTS:
            rx = vx * ca - vz * sa
            rz = vx * sa + vz * ca
            ry = vy * cb - rz * sb
            rz2 = vy * sb + rz * cb + 3.4
            px = int(cx + (rx / rz2) * scale)
            py = int(cy + (ry / rz2) * scale)
            pts.append((px, py))

        edge_w = 1 if w <= 192 else 2
        for i0, i1 in CUBE_EDGES:
            d.line([pts[i0], pts[i1]], fill=(60, 225, 255), width=edge_w)

        if w >= 128:
            keys = sorted(link.keypad.active_names())
            key_txt = ",".join(keys[:4]) if keys else "None"
            d.text((4, h - 22), f"Keys:{key_txt}", fill=(255, 220, 110))
            d.text((4, h - 11), "[2ND]Res [CLEAR]Exit", fill=(160, 185, 210))

        if not link.send_frame_rgb(
            np.asarray(img, dtype=np.uint8),
            res_mode=res_mode,
            wait_ack_s=0.14,
            allow_global_override=False,
        ):
            break

        if link.keypad.just_pressed("2ND"):
            mode_idx = (mode_idx + 1) % len(modes)
            link.prev_frame = None
        if link.keypad.just_pressed("CLEAR"):
            link.keypad.consume_edges()
            break

        link.keypad.consume_edges()
        angle += 0.09
