"""
Pi-Brain Neon Brick Breaker (Arcade game running on Raspberry Pi SD)
High score persists on the Raspberry Pi microSD card.
"""

from __future__ import annotations

import json
import os
import time
from typing import List

import numpy as np
from PIL import Image, ImageDraw

from pibrain_protocol import CalcLink, HALF_HEIGHT, HALF_WIDTH

SCORE_FILE = os.path.expanduser("~/.pibrain_bricks_score.json")


def _load_best() -> int:
    try:
        with open(SCORE_FILE, "r", encoding="utf-8") as f:
            return int(json.load(f).get("best", 0))
    except Exception:
        return 0


def _save_best(val: int) -> None:
    try:
        with open(SCORE_FILE, "w", encoding="utf-8") as f:
            json.dump({"best": val}, f)
    except Exception:
        pass


def run_pibrain(link: CalcLink) -> None:
    def make_state() -> dict:
        bricks: List[List[int]] = []
        colors = [
            (245, 70, 95),
            (250, 165, 55),
            (70, 225, 145),
            (65, 195, 250),
        ]
        for row in range(4):
            for col in range(10):
                bx = 4 + col * 15
                by = 18 + row * 9
                bricks.append([bx, by, bx + 13, by + 6, *colors[row], 1])
        return {
            "pad_x": HALF_WIDTH // 2,
            "bx": float(HALF_WIDTH // 2),
            "by": float(HALF_HEIGHT - 16),
            "vx": 1.8,
            "vy": -1.9,
            "bricks": bricks,
            "score": 0,
            "lives": 3,
            "best": _load_best(),
        }

    st = make_state()

    while link.connected:
        kp = link.keypad
        if kp.just_pressed("CLEAR"):
            break

        if st["lives"] <= 0 or all(b[7] == 0 for b in st["bricks"]):
            win = st["lives"] > 0
            img = Image.new("RGB", (HALF_WIDTH, HALF_HEIGHT), (12, 16, 30))
            d = ImageDraw.Draw(img)
            d.text((40, 36), "STAGE CLEAR!" if win else "GAME OVER!", fill=(90, 245, 180) if win else (255, 95, 110))
            d.text((40, 52), f"SCORE: {st['score']}", fill=(255, 240, 120))
            d.text((20, 74), "[ENTER] Again  [CLEAR] Quit", fill=(230, 240, 255))
            if not link.send_frame_rgb(np.asarray(img, dtype=np.uint8), half_res=True):
                break
            if kp.just_pressed("ENTER") or kp.just_pressed("2ND"):
                st = make_state()
            kp.consume_edges()
            time.sleep(0.03)
            continue

        if kp.is_down("LEFT"):
            st["pad_x"] = max(16, st["pad_x"] - 4)
        if kp.is_down("RIGHT"):
            st["pad_x"] = min(HALF_WIDTH - 16, st["pad_x"] + 4)

        st["bx"] += st["vx"]
        st["by"] += st["vy"]

        if st["bx"] <= 2 or st["bx"] >= HALF_WIDTH - 3:
            st["vx"] = -st["vx"]
            st["bx"] = max(2.0, min(HALF_WIDTH - 3.0, st["bx"]))
        if st["by"] <= 14:
            st["vy"] = abs(st["vy"])

        # Paddle collision
        if HALF_HEIGHT - 13 <= st["by"] <= HALF_HEIGHT - 8 and st["vy"] > 0:
            if abs(st["bx"] - st["pad_x"]) <= 16:
                offset = (st["bx"] - st["pad_x"]) / 16.0
                st["vx"] = offset * 2.5
                st["vy"] = -abs(st["vy"])

        # Bricks collision
        for b in st["bricks"]:
            if b[7] == 0:
                continue
            if b[0] - 2 <= st["bx"] <= b[2] + 2 and b[1] - 2 <= st["by"] <= b[3] + 2:
                b[7] = 0
                st["vy"] = -st["vy"]
                st["score"] += 10
                if st["score"] > st["best"]:
                    st["best"] = st["score"]
                    _save_best(st["best"])
                break

        if st["by"] >= HALF_HEIGHT:
            st["lives"] -= 1
            st["bx"] = float(st["pad_x"])
            st["by"] = float(HALF_HEIGHT - 16)
            st["vy"] = -1.9

        img = Image.new("RGB", (HALF_WIDTH, HALF_HEIGHT), (10, 12, 24))
        d = ImageDraw.Draw(img)
        d.rectangle([0, 0, HALF_WIDTH - 1, 12], fill=(22, 28, 46))
        d.text((3, 1), f"SCR:{st['score']} BST:{st['best']} L:{st['lives']}", fill=(255, 235, 115))

        for b in st["bricks"]:
            if b[7]:
                d.rectangle([b[0], b[1], b[2], b[3]], fill=(b[4], b[5], b[6]))

        px = st["pad_x"]
        d.rectangle([px - 15, HALF_HEIGHT - 10, px + 15, HALF_HEIGHT - 6], fill=(90, 240, 195), outline=(255, 255, 255))
        bx, by = int(st["bx"]), int(st["by"])
        d.ellipse([bx - 2, by - 2, bx + 2, by + 2], fill=(255, 255, 255))

        kp.consume_edges()
        if not link.send_frame_rgb(np.asarray(img, dtype=np.uint8), half_res=True, wait_ack_s=0.06):
            break
