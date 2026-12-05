"""
Pi-Powered Neon Space Dodger (runs on Raspberry Pi, streams live to TI-83 CE)
High score persists on the Raspberry Pi microSD card!
"""

from __future__ import annotations

import json
import os
import random
import time
from typing import List

import numpy as np
from PIL import Image, ImageDraw

from pibrain_protocol import CalcLink, HALF_HEIGHT, HALF_WIDTH

SCORE_FILE = os.path.expanduser("~/.pibrain_dodger_score.json")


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
    rng = random.Random()
    stars = [[rng.randint(0, HALF_WIDTH - 1), rng.randint(14, HALF_HEIGHT - 1), rng.randint(1, 3)] for _ in range(28)]

    def reset_game() -> dict:
        return {
            "px": float(HALF_WIDTH // 2),
            "py": float(HALF_HEIGHT - 16),
            "rocks": [],
            "score": 0,
            "alive": True,
            "spawn_cd": 10,
            "best": _load_best(),
        }

    st = reset_game()

    while link.connected:
        kp = link.keypad
        if kp.just_pressed("CLEAR"):
            break

        if st["alive"]:
            if kp.is_down("LEFT"):
                st["px"] = max(8.0, st["px"] - 3.2)
            if kp.is_down("RIGHT"):
                st["px"] = min(HALF_WIDTH - 9.0, st["px"] + 3.2)
            if kp.is_down("UP"):
                st["py"] = max(24.0, st["py"] - 2.4)
            if kp.is_down("DOWN"):
                st["py"] = min(HALF_HEIGHT - 8.0, st["py"] + 2.4)

            st["spawn_cd"] -= 1
            if st["spawn_cd"] <= 0:
                speed = 1.4 + min(3.2, st["score"] * 0.012)
                st["rocks"].append([
                    float(rng.randint(6, HALF_WIDTH - 10)),
                    14.0,
                    speed + rng.random() * 0.9,
                    rng.randint(4, 9),
                ])
                st["spawn_cd"] = max(4, 14 - st["score"] // 40)

            new_rocks: List[list] = []
            for rx, ry, spd, rad in st["rocks"]:
                ry += spd
                if abs(rx - st["px"]) < (rad + 4) and abs(ry - st["py"]) < (rad + 4):
                    st["alive"] = False
                    if st["score"] > st["best"]:
                        st["best"] = st["score"]
                        _save_best(st["best"])
                if ry < HALF_HEIGHT + 10:
                    new_rocks.append([rx, ry, spd, rad])
            st["rocks"] = new_rocks
            if st["alive"]:
                st["score"] += 1
        else:
            if kp.just_pressed("ENTER") or kp.just_pressed("2ND"):
                st = reset_game()

        for s in stars:
            s[1] = 14 if s[1] + s[2] >= HALF_HEIGHT else s[1] + s[2]

        img = Image.new("RGB", (HALF_WIDTH, HALF_HEIGHT), (8, 10, 22))
        d = ImageDraw.Draw(img)

        for sx, sy, spd in stars:
            c = 100 + spd * 45
            d.point((sx, sy), fill=(c, c, 255))

        for rx, ry, _, rad in st["rocks"]:
            d.rectangle([rx - rad, ry - rad, rx + rad, ry + rad], fill=(235, 65, 90), outline=(255, 195, 110))

        px, py = int(st["px"]), int(st["py"])
        d.polygon([(px, py - 6), (px - 6, py + 5), (px + 6, py + 5)], fill=(70, 240, 195), outline=(255, 255, 255))

        d.rectangle([0, 0, HALF_WIDTH - 1, 13], fill=(20, 28, 48))
        d.text((3, 2), f"SCR:{st['score']} BEST:{st['best']}", fill=(255, 240, 120))

        if not st["alive"]:
            d.rectangle([22, 42, HALF_WIDTH - 22, 82], fill=(25, 20, 42), outline=(255, 90, 110))
            d.text((44, 48), "GAME OVER!", fill=(255, 110, 120))
            d.text((30, 62), "[ENTER] Retry [CLEAR] Quit", fill=(230, 240, 255))

        kp.consume_edges()
        if not link.send_frame_rgb(np.asarray(img, dtype=np.uint8), half_res=True, wait_ack_s=0.06):
            break
