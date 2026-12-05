"""
Pi-Brain 3D Arena FPS (Vectorized NumPy Raycaster for TI-83 CE)
Runs natively on Raspberry Pi 3B at 160x120 (2x scaled cleanly to 320x240)
with zero GPU/OpenGL overhead.

Controls:
  [UP]/[DOWN]    Move forward / backward
  [LEFT]/[RIGHT] Turn camera
  [2ND]/[ENTER]  Shoot laser blaster
  [ALPHA]        Sprint
  [CLEAR]        Exit to Pi-Brain Launcher
"""

from __future__ import annotations

import math
import random
import time
from typing import List, Tuple

import numpy as np
from PIL import Image, ImageDraw

from pibrain_protocol import CalcLink, HALF_HEIGHT, HALF_WIDTH

# 12x12 Arena Map (0 = empty, 1 = concrete wall, 2 = tech pillar, 3 = energy barrier)
ARENA_MAP = np.array(
    [
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
        [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
        [1, 0, 2, 0, 0, 0, 0, 0, 0, 3, 0, 1],
        [1, 0, 0, 0, 0, 2, 2, 0, 0, 0, 0, 1],
        [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
        [1, 0, 3, 0, 0, 0, 0, 0, 0, 2, 0, 1],
        [1, 0, 3, 0, 0, 0, 0, 0, 0, 2, 0, 1],
        [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
        [1, 0, 0, 0, 0, 2, 2, 0, 0, 0, 0, 1],
        [1, 0, 2, 0, 0, 0, 0, 0, 0, 3, 0, 1],
        [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1],
        [1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1],
    ],
    dtype=np.int8,
)

MAP_H, MAP_W = ARENA_MAP.shape
CAM_XS = np.linspace(-0.66, 0.66, HALF_WIDTH, dtype=np.float32)

# Precompute ceiling & floor shading rows
_CEIL = np.zeros((HALF_HEIGHT // 2, HALF_WIDTH, 3), dtype=np.uint8)
_FLOOR = np.zeros((HALF_HEIGHT // 2, HALF_WIDTH, 3), dtype=np.uint8)
for _r in range(HALF_HEIGHT // 2):
    t = 1.0 - (_r / float(HALF_HEIGHT // 2))
    _CEIL[_r, :] = (int(12 + 10 * t), int(16 + 18 * t), int(28 + 30 * t))
    f = (_r + 1) / float(HALF_HEIGHT // 2)
    _FLOOR[_r, :] = (int(18 + 38 * f), int(22 + 34 * f), int(30 + 38 * f))


def _spawn_bot(px: float, py: float, rng: random.Random) -> List[float]:
    while True:
        bx = rng.uniform(1.5, MAP_W - 1.5)
        by = rng.uniform(1.5, MAP_H - 1.5)
        if ARENA_MAP[int(by), int(bx)] == 0 and math.hypot(bx - px, by - py) > 3.2:
            ang = rng.uniform(0, math.tau)
            return [bx, by, math.cos(ang) * 0.035, math.sin(ang) * 0.035, 1.0]  # x,y,vx,vy,hp


def run_pibrain(link: CalcLink) -> None:
    rng = random.Random(7)
    px, py = 1.8, 1.8
    dir_ang = 0.7
    score = 0
    hp = 100
    flash_t = 0
    bots = [_spawn_bot(px, py, rng) for _ in range(4)]

    while link.connected:
        kp = link.keypad
        if kp.just_pressed("CLEAR"):
            break

        if hp <= 0:
            img = Image.new("RGB", (HALF_WIDTH, HALF_HEIGHT), (20, 8, 14))
            d = ImageDraw.Draw(img)
            d.text((34, 34), "ARENA OVER!", fill=(255, 90, 100))
            d.text((34, 52), f"FRAGS: {score}", fill=(255, 235, 110))
            d.text((16, 76), "[ENTER] Respawn  [CLEAR] Quit", fill=(230, 240, 255))
            if not link.send_frame_rgb(np.asarray(img, dtype=np.uint8), half_res=True):
                break
            if kp.just_pressed("ENTER") or kp.just_pressed("2ND"):
                px, py, dir_ang, score, hp = 1.8, 1.8, 0.7, 0, 100
                bots = [_spawn_bot(px, py, rng) for _ in range(4)]
            kp.consume_edges()
            time.sleep(0.03)
            continue

        turn_spd = 0.11
        move_spd = 0.17 if kp.is_down("ALPHA") else 0.11
        if kp.is_down("LEFT"):
            dir_ang -= turn_spd
        if kp.is_down("RIGHT"):
            dir_ang += turn_spd

        dx = math.cos(dir_ang)
        dy = math.sin(dir_ang)
        if kp.is_down("UP"):
            nx, ny = px + dx * move_spd, py + dy * move_spd
            if ARENA_MAP[int(py), int(nx)] == 0:
                px = nx
            if ARENA_MAP[int(ny), int(px)] == 0:
                py = ny
        if kp.is_down("DOWN"):
            nx, ny = px - dx * move_spd, py - dy * move_spd
            if ARENA_MAP[int(py), int(nx)] == 0:
                px = nx
            if ARENA_MAP[int(ny), int(px)] == 0:
                py = ny

        shoot_now = kp.just_pressed("2ND") or kp.just_pressed("ENTER")
        if shoot_now:
            flash_t = 3

        # Move bots & bounce off walls
        for b in bots:
            nx = b[0] + b[2]
            ny = b[1] + b[3]
            if ARENA_MAP[int(b[1]), int(nx)] != 0:
                b[2] = -b[2]
            else:
                b[0] = nx
            if ARENA_MAP[int(ny), int(b[0])] != 0:
                b[3] = -b[3]
            else:
                b[1] = ny
            if math.hypot(b[0] - px, b[1] - py) < 0.65:
                hp = max(0, hp - 1)

        # Render 3D scene via vectorized 160-column DDA raycast
        frame = np.empty((HALF_HEIGHT, HALF_WIDTH, 3), dtype=np.uint8)
        frame[: HALF_HEIGHT // 2] = _CEIL
        frame[HALF_HEIGHT // 2 :] = _FLOOR

        plane_x = -dy
        plane_y = dx

        rdx = dx + plane_x * CAM_XS
        rdy = dy + plane_y * CAM_XS
        ddx = np.where(rdx != 0.0, np.abs(1.0 / np.where(rdx != 0.0, rdx, 1.0)), np.float32(1e15))
        ddy = np.where(rdy != 0.0, np.abs(1.0 / np.where(rdy != 0.0, rdy, 1.0)), np.float32(1e15))

        map_x = np.full(HALF_WIDTH, int(px), dtype=np.int32)
        map_y = np.full(HALF_WIDTH, int(py), dtype=np.int32)
        step_x = np.where(rdx < 0, -1, 1).astype(np.int32)
        step_y = np.where(rdy < 0, -1, 1).astype(np.int32)
        sdx = np.where(rdx < 0, (px - int(px)) * ddx, (int(px) + 1.0 - px) * ddx).astype(np.float32)
        sdy = np.where(rdy < 0, (py - int(py)) * ddy, (int(py) + 1.0 - py) * ddy).astype(np.float32)

        hit_tile = np.zeros(HALF_WIDTH, dtype=np.int8)
        hit_side = np.zeros(HALF_WIDTH, dtype=np.int8)
        active = np.ones(HALF_WIDTH, dtype=bool)

        for _ in range(22):
            if not np.any(active):
                break
            go_x = active & (sdx < sdy)
            go_y = active & ~go_x
            sdx[go_x] += ddx[go_x]
            map_x[go_x] += step_x[go_x]
            hit_side[go_x] = 0
            sdy[go_y] += ddy[go_y]
            map_y[go_y] += step_y[go_y]
            hit_side[go_y] = 1

            oob = active & ((map_x < 0) | (map_x >= MAP_W) | (map_y < 0) | (map_y >= MAP_H))
            if np.any(oob):
                hit_tile[oob] = 1
                active[oob] = False

            inb = np.flatnonzero(active)
            if inb.size > 0:
                tiles = ARENA_MAP[map_y[inb], map_x[inb]]
                hits = tiles > 0
                if np.any(hits):
                    hidx = inb[hits]
                    hit_tile[hidx] = tiles[hits]
                    active[hidx] = False

        z_buf = np.maximum(0.15, np.where(hit_side == 0, sdx - ddx, sdy - ddy)).astype(np.float32)
        line_hs = (HALF_HEIGHT / z_buf).astype(np.int32)
        shades = np.clip(1.35 / (z_buf + 0.55), 0.22, 1.0) * np.where(hit_side == 1, 0.72, 1.0)

        palette_walls = np.array(
            [[120, 155, 200], [120, 155, 200], [245, 130, 50], [55, 225, 185]],
            dtype=np.float32,
        )
        col_colors = (palette_walls[hit_tile] * shades[:, None]).astype(np.uint8)
        y0s = np.maximum(0, (HALF_HEIGHT - line_hs) // 2)
        y1s = np.minimum(HALF_HEIGHT, (HALF_HEIGHT + line_hs) // 2)
        for col in range(HALF_WIDTH):
            frame[y0s[col] : y1s[col], col] = col_colors[col]

        # Render 3D bots sorted far-to-near + handle hitscan laser
        inv_det = 1.0 / (plane_x * dy - dx * plane_y)
        bot_order: List[Tuple[float, int]] = []
        for idx, b in enumerate(bots):
            d2 = (b[0] - px) ** 2 + (b[1] - py) ** 2
            bot_order.append((d2, idx))
        bot_order.sort(reverse=True)

        hit_idx = -1
        best_hit_dist = 999.0
        for d2, idx in bot_order:
            b = bots[idx]
            sx = b[0] - px
            sy = b[1] - py
            tx = inv_det * (dy * sx - dx * sy)
            ty = inv_det * (-plane_y * sx + plane_x * sy)
            if ty <= 0.2:
                continue
            screen_x = int((HALF_WIDTH / 2) * (1.0 + tx / ty))
            spr_sz = max(4, min(HALF_HEIGHT, int(HALF_HEIGHT / ty * 0.72)))
            x0 = max(0, screen_x - spr_sz // 2)
            x1 = min(HALF_WIDTH, screen_x + spr_sz // 2)
            y0 = max(0, (HALF_HEIGHT - spr_sz) // 2 + spr_sz // 8)
            y1 = min(HALF_HEIGHT, y0 + spr_sz)

            visible = False
            for c in range(x0, x1):
                if ty < z_buf[c]:
                    visible = True
                    # Draw drone body + glowing eye band
                    frame[y0:y1, c] = (230, 45, 75)
                    eye_y0 = y0 + (y1 - y0) // 4
                    eye_y1 = eye_y0 + max(2, (y1 - y0) // 5)
                    frame[eye_y0:eye_y1, c] = (255, 235, 90)

            if shoot_now and visible and x0 <= (HALF_WIDTH // 2) <= x1:
                if ty < best_hit_dist:
                    best_hit_dist = ty
                    hit_idx = idx

        if hit_idx >= 0:
            score += 1
            bots[hit_idx] = _spawn_bot(px, py, rng)

        img = Image.fromarray(frame, mode="RGB")
        d = ImageDraw.Draw(img)

        # Crosshair & laser beam
        cx, cy = HALF_WIDTH // 2, HALF_HEIGHT // 2
        if flash_t > 0:
            d.line([(cx, HALF_HEIGHT - 10), (cx, cy)], fill=(120, 255, 240), width=2)
            flash_t -= 1
        d.line([(cx - 4, cy), (cx + 4, cy)], fill=(255, 255, 255))
        d.line([(cx, cy - 4), (cx, cy + 4)], fill=(255, 255, 255))

        # Mini-gun silhouette bottom center
        d.rectangle([cx - 8, HALF_HEIGHT - 12, cx + 8, HALF_HEIGHT - 1], fill=(70, 82, 102), outline=(160, 185, 210))

        # HUD & Mini-radar
        d.text((3, 2), f"FRAGS:{score} HP:{hp} {link.fps:.0f}fps", fill=(255, 235, 110))
        rx0, ry0 = HALF_WIDTH - 27, 3
        d.rectangle([rx0, ry0, rx0 + 24, ry0 + 24], fill=(10, 14, 22), outline=(90, 220, 175))
        for b in bots:
            d.point((rx0 + int(b[0] * 2), ry0 + int(b[1] * 2)), fill=(255, 60, 80))
        d.point((rx0 + int(px * 2), ry0 + int(py * 2)), fill=(80, 255, 160))

        kp.consume_edges()
        if not link.send_frame_rgb(np.asarray(img, dtype=np.uint8), half_res=True, wait_ack_s=0.07):
            break
