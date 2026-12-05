"""
Pi-Brain USB Protocol v3.2 & Wide-Resolution Zero-Artifact Display Encoder
Features:
  - Perceptual 256-color static palette + fast 15-bit 1D lookup table
  - Scene-adaptive 256-color FASTOCTREE encoder (AdaptivePaletteSession) for video &
    3D games: eliminates 6x6x6 banding and moire while cutting USB payload ~4x
  - 8 clean 4:3 resolutions scaled via hardware eZ80 ASM kernels:
      64x48 (5x), 80x60 (4x), 96x72 (3:10), 128x96 (2:5),
      160x120 (2x), 192x144 (3:5), 240x180 (3:4), 320x240 (1x)
  - Persistent Global Display Override (optionally scales EVERY app/UI screen!)
  - 16-byte sequence-tagged header + Fletcher-16 payload guard + 14-byte ack_seq/rx_err
"""

from __future__ import annotations

import glob
import json
import os
import select
import struct
import time
from typing import Dict, Iterable, List, Optional, Set, Tuple

import numpy as np

try:
    from PIL import Image

    HAS_PIL = True
except ImportError:
    Image = None  # type: ignore
    HAS_PIL = False

try:
    import serial
    import serial.tools.list_ports

    HAS_SERIAL = True
    _SERIAL_EXC = serial.SerialException
except ImportError:
    serial = None  # type: ignore
    HAS_SERIAL = False
    _SERIAL_EXC = OSError

try:
    import lz4.block as _lz4_block  # type: ignore

    HAS_LZ4 = True
except ImportError:
    _lz4_block = None
    HAS_LZ4 = False


LCD_WIDTH = 320
LCD_HEIGHT = 240
THREE_WIDTH = 240
THREE_HEIGHT = 180
FIVE_WIDTH = 192
FIVE_HEIGHT = 144
HALF_WIDTH = 160
HALF_HEIGHT = 120
TWO5_WIDTH = 128
TWO5_HEIGHT = 96
THREE10_WIDTH = 96
THREE10_HEIGHT = 72
FOUR_WIDTH = 80
FOUR_HEIGHT = 60
UX5_WIDTH = 64
UX5_HEIGHT = 48

RES_AUTO = "auto"
RES_FULL = "320x240"
RES_THREE = "240x180"
RES_FIVE = "192x144"
RES_HALF = "160x120"
RES_128 = "128x96"
RES_96 = "96x72"
RES_80 = "80x60"
RES_64 = "64x48"

RES_ORDER: Tuple[str, ...] = (
    RES_64,
    RES_80,
    RES_96,
    RES_128,
    RES_HALF,
    RES_FIVE,
    RES_THREE,
    RES_FULL,
)

MAX_UNCOMPRESSED_CHUNK = 7680
MAX_PKT_PAYLOAD = 10240
USB_BATCH_WINDOW = 6144  # Fits Linux cdc-acm URB pool & TI 12.2 KB RX ring cleanly

PB_MAGIC = b"PB"
TI_MAGIC = b"TI"

PB_CMD_PING = 0x01
PB_CMD_SET_PALETTE = 0x02
PB_CMD_CLEAR = 0x03
PB_CMD_RECT_RAW = 0x10
PB_CMD_RECT_RLE = 0x11
PB_CMD_RECT_LZ4 = 0x12
PB_CMD_HALF_RAW = 0x13
PB_CMD_HALF_RLE = 0x14
PB_CMD_HALF_LZ4 = 0x15
PB_CMD_THREE_RAW = 0x16
PB_CMD_THREE_RLE = 0x17
PB_CMD_THREE_LZ4 = 0x18
PB_CMD_FIVE_RAW = 0x19
PB_CMD_FIVE_RLE = 0x1A
PB_CMD_FIVE_LZ4 = 0x1B
PB_CMD_TWO5_RAW = 0x1C
PB_CMD_TWO5_RLE = 0x1D
PB_CMD_TWO5_LZ4 = 0x1E
PB_CMD_THREE10_RAW = 0x1F
PB_CMD_THREE10_RLE = 0x20
PB_CMD_THREE10_LZ4 = 0x21
PB_CMD_FOUR_RAW = 0x22
PB_CMD_FOUR_RLE = 0x23
PB_CMD_FOUR_LZ4 = 0x24
PB_CMD_UX5_RAW = 0x25
PB_CMD_UX5_RLE = 0x26
PB_CMD_UX5_LZ4 = 0x27
PB_CMD_SYNC = 0xFF

# Spec fields: (w, h, tile_w, tile_h, max_rows, align, cmd_raw, cmd_rle, cmd_lz4, short_tag, label)
RES_SPECS: Dict[str, Tuple[int, int, int, int, int, int, int, int, int, str, str]] = {
    RES_64:    (64,  48,  16, 12, 48, 1, PB_CMD_UX5_RAW,     PB_CMD_UX5_RLE,     PB_CMD_UX5_LZ4,     "64",  "64x48  (5x MaxFPS)"),
    RES_80:    (80,  60,  20, 15, 60, 1, PB_CMD_FOUR_RAW,    PB_CMD_FOUR_RLE,    PB_CMD_FOUR_LZ4,    "80",  "80x60  (4x Hyper)"),
    RES_96:    (96,  72,  24, 18, 72, 3, PB_CMD_THREE10_RAW, PB_CMD_THREE10_RLE, PB_CMD_THREE10_LZ4, "96",  "96x72  (3:10 Fast)"),
    RES_128:   (128, 96,  16, 16, 48, 2, PB_CMD_TWO5_RAW,    PB_CMD_TWO5_RLE,    PB_CMD_TWO5_LZ4,    "128", "128x96 (2:5 Game)"),
    RES_HALF:  (160, 120, 32, 24, 48, 1, PB_CMD_HALF_RAW,    PB_CMD_HALF_RLE,    PB_CMD_HALF_LZ4,    "2x",  "160x120 (2x Smooth)"),
    RES_FIVE:  (192, 144, 24, 18, 36, 3, PB_CMD_FIVE_RAW,    PB_CMD_FIVE_RLE,    PB_CMD_FIVE_LZ4,    "35",  "192x144 (3:5 Crisp)"),
    RES_THREE: (240, 180, 24, 18, 30, 3, PB_CMD_THREE_RAW,   PB_CMD_THREE_RLE,   PB_CMD_THREE_LZ4,   "34",  "240x180 (3:4 Sharp)"),
    RES_FULL:  (320, 240, 32, 24, 24, 1, PB_CMD_RECT_RAW,    PB_CMD_RECT_RLE,    PB_CMD_RECT_LZ4,    "1x",  "320x240 (1x 240p)"),
}

DISPLAY_CFG_PATHS = (
    "/opt/pibos/display_cfg.json",
    os.path.expanduser("~/.pibos_display.json"),
    "/opt/pibrain/display_cfg.json",
    os.path.expanduser("~/.pibrain_display.json"),
)
PERF_CFG_PATHS = (
    "/opt/pibos/perf_cfg.json",
    os.path.expanduser("~/.pibos_perf.json"),
    "/opt/pibrain/perf_cfg.json",
    os.path.expanduser("~/.pibrain_perf.json"),
)
DLSS_MODES: Tuple[str, ...] = ("off", "quality", "balanced", "ultra")
FRAMEGEN_MODES: Tuple[str, ...] = ("off", "auto", "always")

PB_FLAG_SYNC = 0x01

_HDR_BODY_STRUCT = struct.Struct("<2sBBBHBBHH")
_HDR_CHK_STRUCT = struct.Struct("<BH")
_IN_STRUCT = struct.Struct("<2sBBBB7sB")

TI_KEY_BITS: Dict[str, Tuple[int, int]] = {
    "GRAPH": (0, 0),
    "TRACE": (0, 1),
    "ZOOM": (0, 2),
    "WINDOW": (0, 3),
    "YEQ": (0, 4),
    "2ND": (0, 5),
    "MODE": (0, 6),
    "DEL": (0, 7),
    "STO": (1, 1),
    "LN": (1, 2),
    "LOG": (1, 3),
    "SQ": (1, 4),
    "RECIP": (1, 5),
    "MATH": (1, 6),
    "ALPHA": (1, 7),
    "0": (2, 0),
    "1": (2, 1),
    "4": (2, 2),
    "7": (2, 3),
    "COMMA": (2, 4),
    "SIN": (2, 5),
    "APPS": (2, 6),
    "XT0N": (2, 7),
    "DOT": (3, 0),
    "2": (3, 1),
    "5": (3, 2),
    "8": (3, 3),
    "LPAREN": (3, 4),
    "COS": (3, 5),
    "PRGM": (3, 6),
    "STAT": (3, 7),
    "NEG": (4, 0),
    "3": (4, 1),
    "6": (4, 2),
    "9": (4, 3),
    "RPAREN": (4, 4),
    "TAN": (4, 5),
    "VARS": (4, 6),
    "ENTER": (5, 0),
    "ADD": (5, 1),
    "SUB": (5, 2),
    "MUL": (5, 3),
    "DIV": (5, 4),
    "POW": (5, 5),
    "CLEAR": (5, 6),
    "DOWN": (6, 0),
    "LEFT": (6, 1),
    "RIGHT": (6, 2),
    "UP": (6, 3),
}

# Physical green [ALPHA] layout printed on TI-83 Premium CE keypad -> (lower, UPPER)
TI_ALPHA_CHAR_MAP: Dict[str, Tuple[str, str]] = {
    "MATH": ("a", "A"),
    "APPS": ("b", "B"),
    "PRGM": ("c", "C"),
    "RECIP": ("d", "D"),
    "SIN": ("e", "E"),
    "COS": ("f", "F"),
    "TAN": ("g", "G"),
    "POW": ("h", "H"),
    "SQ": ("i", "I"),
    "COMMA": ("j", "J"),
    "LPAREN": ("k", "K"),
    "RPAREN": ("l", "L"),
    "DIV": ("m", "M"),
    "LOG": ("n", "N"),
    "7": ("o", "O"),
    "8": ("p", "P"),
    "9": ("q", "Q"),
    "MUL": ("r", "R"),
    "LN": ("s", "S"),
    "4": ("t", "T"),
    "5": ("u", "U"),
    "6": ("v", "V"),
    "SUB": ("w", "W"),
    "STO": ("x", "X"),
    "1": ("y", "Y"),
    "2": ("z", "Z"),
    "0": (" ", " "),
    "3": (".", ","),
    "DOT": (".", "!"),
    "NEG": ("/", "?"),
    "ADD": ("-", "="),
    "XT0N": (":", "_"),
    "STAT": ("@", "#"),
}

# Physical numeric & Wi-Fi symbol layout when [ALPHA] is in [123] mode -> (normal, 2nd_shift)
TI_NUM_CHAR_MAP: Dict[str, Tuple[str, str]] = {
    "0": ("0", ")"),
    "1": ("1", "!"),
    "2": ("2", "@"),
    "3": ("3", "#"),
    "4": ("4", "$"),
    "5": ("5", "%"),
    "6": ("6", "^"),
    "7": ("7", "&"),
    "8": ("8", "*"),
    "9": ("9", "("),
    "DOT": (".", ","),
    "NEG": ("-", "_"),
    "ADD": ("+", "="),
    "SUB": ("-", "_"),
    "MUL": ("*", "&"),
    "DIV": ("/", "\\"),
    "POW": ("^", "~"),
    "LPAREN": ("(", "["),
    "RPAREN": (")", "]"),
    "COMMA": (",", ";"),
    "XT0N": ("_", ":"),
    "STAT": ("@", "#"),
    "MATH": ("!", "?"),
    "APPS": ("#", "$"),
    "PRGM": ("$", "%"),
    "SIN": ("%", "^"),
    "COS": ("&", "'"),
    "TAN": ("?", '"'),
    "LOG": ("=", "+"),
    "LN": (":", ";"),
    "SQ": ("~", "|"),
    "RECIP": ("/", "\\"),
    "STO": (" ", " "),
}

TI_SYM_CHOICES: Tuple[str, ...] = (
    "!", "@", "#", "$", "%", "^", "&", "*",
    "(", ")", "-", "_", "=", "+", "[", "]",
    "{", "}", "/", "\\", "|", ";", ":", "'",
    '"', ",", ".", "<", ">", "?", "~", " ",
)

TEXT_INPUT_MODES: Tuple[str, ...] = ("abc", "ABC", "123", "SYM")


def _build_perceptual_palette_and_lut() -> Tuple[List[Tuple[int, int, int]], np.ndarray]:
    pal: List[Tuple[int, int, int]] = []
    levels = (0, 51, 102, 153, 204, 255)
    for r in levels:
        for g in levels:
            for b in levels:
                pal.append((r, g, b))
    existing = set(pal)
    for v in range(8, 255, 7):
        if (v, v, v) not in existing and len(pal) < 248:
            pal.append((v, v, v))
            existing.add((v, v, v))
    accents = [
        (255, 220, 170), (220, 170, 120), (170, 120, 80), (120, 75, 45),
        (255, 110, 40), (220, 40, 40), (40, 180, 255), (80, 230, 140),
        (160, 160, 160), (90, 90, 90), (40, 40, 40), (240, 240, 240),
    ]
    for a in accents:
        if len(pal) < 256 and a not in existing:
            pal.append(a)
            existing.add(a)
    while len(pal) < 256:
        pal.append((0, 0, 0))

    pal_arr = np.array(pal, dtype=np.int32)
    grid = np.stack(
        np.meshgrid(
            np.arange(32) * 255 // 31,
            np.arange(32) * 255 // 31,
            np.arange(32) * 255 // 31,
            indexing="ij",
        ),
        axis=-1,
    ).reshape(-1, 3)

    lut = np.empty(32768, dtype=np.uint8)
    for s in range(0, 32768, 1024):
        diff = grid[s : s + 1024, None, :] - pal_arr[None, :, :]
        dist = (diff[:, :, 0] ** 2) * 3 + (diff[:, :, 1] ** 2) * 4 + (diff[:, :, 2] ** 2) * 2
        lut[s : s + 1024] = np.argmin(dist, axis=1).astype(np.uint8)
    return pal, lut.reshape(32, 32, 32)


PERCEPTUAL_PALETTE_RGB, _PALETTE_LUT_3D = _build_perceptual_palette_and_lut()
_PALETTE_LUT_15 = _PALETTE_LUT_3D.ravel()

_BAYER_4X4 = np.array(
    [[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]],
    dtype=np.int16,
)
_BAYER_20_FULL = np.tile(((_BAYER_4X4 - 8) * 2).astype(np.int16), (LCD_HEIGHT // 4, LCD_WIDTH // 4))
_BAYER_BY_DIM: Dict[Tuple[int, int], np.ndarray] = {
    (spec[1], spec[0]): _BAYER_20_FULL[: spec[1], : spec[0]] for spec in RES_SPECS.values()
}
_SCALE_CACHE: Dict[Tuple[int, int, int, int], Tuple[np.ndarray, np.ndarray]] = {}


def res_dims(res_mode: str) -> Tuple[int, int]:
    spec = RES_SPECS.get(res_mode)
    return (spec[0], spec[1]) if spec else (LCD_WIDTH, LCD_HEIGHT)


def res_short_tag(res_mode: str) -> str:
    spec = RES_SPECS.get(res_mode)
    return spec[9] if spec else "1x"


def scale_array_to_res(arr: np.ndarray, res_mode: str) -> np.ndarray:
    """Fast cached nearest-neighbor resample of (H,W) or (H,W,3) array to res_mode."""
    tw, th = res_dims(res_mode)
    sh, sw = arr.shape[:2]
    if (sw, sh) == (tw, th):
        return arr
    key = (sh, sw, th, tw)
    pair = _SCALE_CACHE.get(key)
    if pair is None:
        ix = ((np.arange(tw) * sw) // tw).astype(np.intp)
        iy = ((np.arange(th) * sh) // th).astype(np.intp)[:, None]
        pair = (iy, ix)
        _SCALE_CACHE[key] = pair
    iy, ix = pair
    return arr[iy, ix]


def load_display_config() -> Dict[str, object]:
    cfg: Dict[str, object] = {
        "global_res": RES_AUTO,
        "apply_to_everything": True,
    }
    for path in DISPLAY_CFG_PATHS:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            if isinstance(data, dict):
                gr = str(data.get("global_res", RES_AUTO))
                if gr == RES_AUTO or gr in RES_SPECS:
                    cfg["global_res"] = gr
                cfg["apply_to_everything"] = bool(data.get("apply_to_everything", True))
                return cfg
        except Exception:
            pass
    return cfg


def save_display_config(global_res: str, apply_to_everything: bool = True) -> None:
    if global_res != RES_AUTO and global_res not in RES_SPECS:
        global_res = RES_AUTO
    payload = {
        "global_res": global_res,
        "apply_to_everything": bool(apply_to_everything),
    }
    for path in DISPLAY_CFG_PATHS:
        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fp:
                json.dump(payload, fp)
            return
        except OSError:
            continue


def effective_res_mode(
    link: Optional["CalcLink"],
    app_default: str = RES_FULL,
    *,
    for_ui: bool = False,
) -> str:
    if link is not None and link.global_res_override in RES_SPECS:
        if not for_ui or link.override_everything:
            return link.global_res_override
    return app_default if app_default in RES_SPECS else RES_FULL


def current_clock_str(with_seconds: bool = False) -> str:
    return time.strftime("%H:%M:%S" if with_seconds else "%H:%M")


def load_perf_config() -> Dict[str, str]:
    cfg = {"dlss_mode": "off", "framegen_mode": "off"}
    for path in PERF_CFG_PATHS:
        if not os.path.exists(path):
            continue
        try:
            with open(path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            if isinstance(data, dict):
                dm = str(data.get("dlss_mode", "off")).lower()
                fm = str(data.get("framegen_mode", "off")).lower()
                if dm in DLSS_MODES:
                    cfg["dlss_mode"] = dm
                if fm in FRAMEGEN_MODES:
                    cfg["framegen_mode"] = fm
                return cfg
        except Exception:
            pass
    return cfg


def save_perf_config(dlss_mode: str, framegen_mode: str) -> None:
    dm = dlss_mode if dlss_mode in DLSS_MODES else "off"
    fm = framegen_mode if framegen_mode in FRAMEGEN_MODES else "off"
    payload = {"dlss_mode": dm, "framegen_mode": fm}
    for path in PERF_CFG_PATHS:
        try:
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            with open(path, "w", encoding="utf-8") as fp:
                json.dump(payload, fp)
            return
        except OSError:
            continue


def apply_pib_dlss(
    rgb: np.ndarray,
    prev_rgb: Optional[np.ndarray],
    mode: str = "quality",
) -> np.ndarray:
    """PiB-DLSS: Fast CAS edge sharpening + temporal anti-shimmer deadband in pure int16 NumPy."""
    if mode not in ("quality", "balanced", "ultra") or rgb.shape[0] < 4 or rgb.shape[1] < 4:
        return rgb
    cur = rgb.astype(np.int16)
    out = rgb.copy()
    avg = (cur[:-2, 1:-1] + cur[2:, 1:-1] + cur[1:-1, :-2] + cur[1:-1, 2:]) >> 2
    detail = cur[1:-1, 1:-1] - avg
    if mode == "quality":
        boost = detail >> 2
        deadband = 4
    elif mode == "balanced":
        boost = (detail * 3) >> 3
        deadband = 7
    else:
        boost = detail >> 1
        deadband = 10
    sharpened = np.clip(cur[1:-1, 1:-1] + boost, 0, 255).astype(np.uint8)
    out[1:-1, 1:-1] = sharpened

    if prev_rgb is not None and prev_rgb.shape == out.shape:
        diff = np.abs(out.astype(np.int16) - prev_rgb.astype(np.int16))
        stable = np.max(diff, axis=2) <= deadband
        out[stable] = prev_rgb[stable]
    return out


def _shift_rgb(arr: np.ndarray, dx: int, dy: int) -> np.ndarray:
    if dx == 0 and dy == 0:
        return arr
    h, w, _ = arr.shape
    out = arr.copy()
    sx0 = max(0, -dx)
    sx1 = min(w, w - dx)
    tx0 = max(0, dx)
    tx1 = min(w, w + dx)
    sy0 = max(0, -dy)
    sy1 = min(h, h - dy)
    ty0 = max(0, dy)
    ty1 = min(h, h + dy)
    if sx1 > sx0 and sy1 > sy0:
        out[ty0:ty1, tx0:tx1] = arr[sy0:sy1, sx0:sx1]
    return out


def synthesize_midframe_rgb(
    prev_rgb: np.ndarray,
    curr_rgb: np.ndarray,
    cut_thresh: float = 42.0,
) -> Optional[np.ndarray]:
    """PiB-FrameGen: Fast global-motion-compensated t=0.5 frame synthesis with scene-cut guard."""
    if prev_rgb.shape != curr_rgb.shape or curr_rgb.shape[0] < 16 or curr_rgb.shape[1] < 16:
        return None
    p_sub = prev_rgb[::4, ::4].astype(np.int16)
    c_sub = curr_rgb[::4, ::4].astype(np.int16)
    mae0 = float(np.abs(c_sub - p_sub).mean())
    if mae0 < 0.8 or mae0 > cut_thresh:
        return None

    # Fast 9-vector camera pan estimation on 1/4-res subgrid (step = 4px full-res)
    best_dx, best_dy = 0, 0
    best_err = mae0
    sh, sw, _ = p_sub.shape
    if sh > 6 and sw > 6:
        c_core = c_sub[2:-2, 2:-2]
        for dy_s in (-1, 0, 1):
            for dx_s in (-2, -1, 0, 1, 2):
                if dx_s == 0 and dy_s == 0:
                    continue
                p_win = p_sub[2 - dy_s : sh - 2 - dy_s, 2 - dx_s : sw - 2 - dx_s]
                err = float(np.abs(c_core - p_win).mean())
                if err < best_err * 0.90:
                    best_err = err
                    best_dx = dx_s * 4
                    best_dy = dy_s * 4

    p_half = _shift_rgb(prev_rgb, best_dx // 2, best_dy // 2).astype(np.uint16)
    c_half = _shift_rgb(curr_rgb, -(best_dx // 2), -(best_dy // 2)).astype(np.uint16)
    return ((p_half + c_half) >> 1).astype(np.uint8)


_FONT_3X5: Dict[str, Tuple[str, ...]] = {
    "A": ("010", "101", "111", "101", "101"),
    "B": ("110", "101", "110", "101", "110"),
    "C": ("011", "100", "100", "100", "011"),
    "D": ("110", "101", "101", "101", "110"),
    "E": ("111", "100", "110", "100", "111"),
    "F": ("111", "100", "110", "100", "100"),
    "G": ("011", "100", "101", "101", "011"),
    "H": ("101", "101", "111", "101", "101"),
    "I": ("111", "010", "010", "010", "111"),
    "J": ("001", "001", "001", "101", "010"),
    "K": ("101", "101", "110", "101", "101"),
    "L": ("100", "100", "100", "100", "111"),
    "M": ("101", "111", "101", "101", "101"),
    "N": ("110", "101", "101", "101", "101"),
    "O": ("010", "101", "101", "101", "010"),
    "P": ("110", "101", "110", "100", "100"),
    "Q": ("010", "101", "101", "011", "001"),
    "R": ("110", "101", "110", "101", "101"),
    "S": ("011", "100", "010", "001", "110"),
    "T": ("111", "010", "010", "010", "010"),
    "U": ("101", "101", "101", "101", "111"),
    "V": ("101", "101", "101", "010", "010"),
    "W": ("101", "101", "101", "111", "101"),
    "X": ("101", "101", "010", "101", "101"),
    "Y": ("101", "101", "010", "010", "010"),
    "Z": ("111", "001", "010", "100", "111"),
    "0": ("111", "101", "101", "101", "111"),
    "1": ("010", "110", "010", "010", "111"),
    "2": ("110", "001", "010", "100", "111"),
    "3": ("110", "001", "010", "001", "110"),
    "4": ("101", "101", "111", "001", "001"),
    "5": ("111", "100", "110", "001", "110"),
    "6": ("011", "100", "111", "101", "111"),
    "7": ("111", "001", "010", "010", "010"),
    "8": ("111", "101", "111", "101", "111"),
    "9": ("111", "101", "111", "001", "110"),
    ":": ("000", "010", "000", "010", "000"),
    ".": ("000", "000", "000", "000", "010"),
    ",": ("000", "000", "000", "010", "100"),
    "-": ("000", "000", "111", "000", "000"),
    "+": ("000", "010", "111", "010", "000"),
    "/": ("001", "001", "010", "100", "100"),
    ">": ("100", "010", "001", "010", "100"),
    "<": ("001", "010", "100", "010", "001"),
    "[": ("110", "100", "100", "100", "110"),
    "]": ("011", "001", "001", "001", "011"),
    "(": ("010", "100", "100", "100", "010"),
    ")": ("010", "001", "001", "001", "010"),
    "*": ("101", "010", "111", "010", "101"),
    "!": ("010", "010", "010", "000", "010"),
    "=": ("000", "111", "000", "111", "000"),
    "%": ("101", "001", "010", "100", "101"),
    "_": ("000", "000", "000", "000", "111"),
    "?": ("110", "001", "010", "000", "010"),
    "@": ("010", "101", "111", "100", "011"),
    "#": ("101", "111", "101", "111", "101"),
    "$": ("011", "110", "010", "011", "110"),
    "^": ("010", "101", "000", "000", "000"),
    "&": ("010", "101", "010", "101", "011"),
    "'": ("010", "010", "000", "000", "000"),
    '"': ("101", "101", "000", "000", "000"),
    ";": ("000", "010", "000", "010", "100"),
    "~": ("000", "011", "110", "000", "000"),
    "{": ("011", "010", "100", "010", "011"),
    "}": ("110", "010", "001", "010", "110"),
    "|": ("010", "010", "010", "010", "010"),
    "\\": ("100", "100", "010", "001", "001"),
    " ": ("000", "000", "000", "000", "000"),
}


def draw_tiny_text(
    arr: np.ndarray, x: int, y: int, text: str, color: Tuple[int, int, int]
) -> None:
    """Render pixel-crisp 3x5 bitmap glyphs directly into a uint8 RGB array."""
    h, w, _ = arr.shape
    cx = x
    for ch in text.upper():
        if cx + 3 > w:
            break
        glyph = _FONT_3X5.get(ch, _FONT_3X5[" "])
        for ry, row in enumerate(glyph):
            py = y + ry
            if 0 <= py < h:
                for rx, bit in enumerate(row):
                    if bit == "1" and 0 <= cx + rx < w:
                        arr[py, cx + rx] = color
        cx += 4


class TIKeypadState:
    """Tracks held and newly pressed calculator keys from 7-byte keypad scans."""

    def __init__(self) -> None:
        self.raw = bytes(7)
        self.prev = bytes(7)
        self._pending = bytearray(7)
        self._last_tap_t: Dict[str, float] = {}

    def reset(self) -> None:
        self.raw = bytes(7)
        self.prev = bytes(7)
        self._pending[:] = b"\x00" * 7
        self._last_tap_t.clear()

    def update(self, kb_bytes: bytes) -> None:
        # Latch rising edges so fast press+release taps between USB ACKs are never lost
        for i in range(7):
            self._pending[i] |= kb_bytes[i] & (~self.raw[i] & 0xFF)
        self.prev = self.raw
        self.raw = bytes(kb_bytes)

    def consume_edges(self) -> None:
        """Clear latched rising edges once the current UI/game tick has handled them."""
        self._pending[:] = b"\x00" * 7
        self.prev = self.raw

    def is_down(self, name: str) -> bool:
        grp, bit = TI_KEY_BITS[name]
        return bool(self.raw[grp] & (1 << bit))

    def was_down(self, name: str) -> bool:
        grp, bit = TI_KEY_BITS[name]
        return bool(self.prev[grp] & (1 << bit))

    def just_pressed(self, name: str) -> bool:
        grp, bit = TI_KEY_BITS[name]
        return bool(self._pending[grp] & (1 << bit))

    def debounced_press(
        self, name: str, min_gap: float = 0.075, now: Optional[float] = None
    ) -> bool:
        """Return just_pressed() suppressed if repeated inside switch-bounce window."""
        if not self.just_pressed(name):
            return False
        t = time.monotonic() if now is None else now
        if (t - self._last_tap_t.get(name, 0.0)) < min_gap:
            return False
        self._last_tap_t[name] = t
        return True

    def active_names(self) -> Set[str]:
        active: Set[str] = set()
        for name, (grp, bit) in TI_KEY_BITS.items():
            if self.raw[grp] & (1 << bit):
                active.add(name)
        return active


class PiTextInput:
    """Reusable multi-mode TI-83 CE keypad editor supporting abc / ABC / 123 / SYM picker."""

    def __init__(
        self,
        initial: str = "",
        mode: str = "abc",
        max_len: int = 64,
        masked: bool = False,
    ) -> None:
        self.text: str = initial[:max_len]
        self.mode: str = mode if mode in TEXT_INPUT_MODES else "abc"
        self.max_len: int = max_len
        self.masked: bool = masked
        self.sym_idx: int = 0
        self._repeat_key: Optional[str] = None
        self._repeat_next_t: float = 0.0

    def reset(self, text: str = "", mode: Optional[str] = None) -> None:
        self.text = text[: self.max_len]
        if mode in TEXT_INPUT_MODES:
            self.mode = mode
        self._repeat_key = None

    def active_label(self, kp: Optional[TIKeypadState] = None) -> str:
        shifted = bool(kp and kp.is_down("2ND"))
        if self.mode == "abc":
            return "ABC" if shifted else "abc"
        if self.mode == "ABC":
            return "abc" if shifted else "ABC"
        if self.mode == "123":
            return "123+" if shifted else "123"
        return "SYM"

    def rendered_text(self) -> str:
        return ("*" * len(self.text)) if self.masked else self.text

    def _current_map(self) -> Dict[str, Tuple[str, str]]:
        return TI_NUM_CHAR_MAP if self.mode == "123" else TI_ALPHA_CHAR_MAP

    def _char_for_key(self, ti_name: str, shifted: bool) -> str:
        low_ch, hi_ch = self._current_map()[ti_name]
        if self.mode == "ABC":
            return low_ch if shifted else hi_ch
        return hi_ch if shifted else low_ch

    def handle_keys(self, kp: TIKeypadState, now: Optional[float] = None) -> str:
        """Process keypad state; returns '', 'changed', 'submit', or 'cancel'."""
        t = time.monotonic() if now is None else now
        if kp.debounced_press("CLEAR", 0.12, t):
            self._repeat_key = None
            return "cancel"

        if kp.debounced_press("ALPHA", 0.085, t):
            idx = TEXT_INPUT_MODES.index(self.mode)
            self.mode = TEXT_INPUT_MODES[(idx + 1) % len(TEXT_INPUT_MODES)]
            self._repeat_key = None
            return "changed"

        if self.mode == "SYM":
            cols = 8
            n_syms = len(TI_SYM_CHOICES)
            if kp.debounced_press("LEFT", 0.08, t):
                self.sym_idx = (self.sym_idx - 1) % n_syms
                return "changed"
            if kp.debounced_press("RIGHT", 0.08, t):
                self.sym_idx = (self.sym_idx + 1) % n_syms
                return "changed"
            if kp.debounced_press("UP", 0.08, t):
                self.sym_idx = (self.sym_idx - cols) % n_syms
                return "changed"
            if kp.debounced_press("DOWN", 0.08, t):
                self.sym_idx = (self.sym_idx + cols) % n_syms
                return "changed"
            if kp.debounced_press("YEQ", 0.15, t):
                self._repeat_key = None
                return "submit"
            if kp.debounced_press("ENTER", 0.12, t) or kp.debounced_press("2ND", 0.12, t):
                if len(self.text) < self.max_len:
                    self.text += TI_SYM_CHOICES[self.sym_idx]
                    return "changed"
                return ""
            if kp.debounced_press("DEL", 0.075, t):
                self.text = self.text[:-1]
                self._repeat_key = "DEL"
                self._repeat_next_t = t + 0.35
                return "changed"
            if self._repeat_key == "DEL":
                if not kp.is_down("DEL"):
                    self._repeat_key = None
                elif t >= self._repeat_next_t:
                    self.text = self.text[:-1]
                    self._repeat_next_t = t + 0.08
                    return "changed"
            return ""

        if kp.debounced_press("ENTER", 0.14, t):
            self._repeat_key = None
            return "submit"

        changed = False
        shifted = kp.is_down("2ND")
        if kp.debounced_press("DEL", 0.075, t):
            self.text = self.text[:-1]
            self._repeat_key = "DEL"
            self._repeat_next_t = t + 0.35
            changed = True
        else:
            cmap = self._current_map()
            for ti_name in cmap:
                if kp.debounced_press(ti_name, 0.075, t):
                    if len(self.text) < self.max_len:
                        self.text += self._char_for_key(ti_name, shifted)
                        changed = True
                    self._repeat_key = ti_name
                    self._repeat_next_t = t + 0.35

            if self._repeat_key:
                if not kp.is_down(self._repeat_key):
                    self._repeat_key = None
                elif t >= self._repeat_next_t:
                    if self._repeat_key == "DEL":
                        self.text = self.text[:-1]
                        changed = True
                    elif self._repeat_key in cmap and len(self.text) < self.max_len:
                        self.text += self._char_for_key(self._repeat_key, shifted)
                        changed = True
                    self._repeat_next_t = t + 0.08
        return "changed" if changed else ""


def rgb_to_indexed(rgb: np.ndarray, dither: bool = False) -> np.ndarray:
    """Map (H, W, 3) uint8 RGB image to perceptual 256-color palette indices."""
    if not dither:
        key = (
            ((rgb[:, :, 0].astype(np.uint16) & 0xF8) << 7)
            | ((rgb[:, :, 1].astype(np.uint16) & 0xF8) << 2)
            | (rgb[:, :, 2] >> 3)
        )
        return _PALETTE_LUT_15[key]

    h, w, _ = rgb.shape
    b_tile = _BAYER_BY_DIM.get((h, w))
    if b_tile is None:
        b_tile = np.tile(((_BAYER_4X4 - 8) * 2).astype(np.int16), ((h + 3) // 4, (w + 3) // 4))[:h, :w]

    r = np.clip(rgb[:, :, 0].astype(np.int16) + b_tile, 0, 255).astype(np.uint8) >> 3
    g = np.clip(rgb[:, :, 1].astype(np.int16) + b_tile, 0, 255).astype(np.uint8) >> 3
    b = np.clip(rgb[:, :, 2].astype(np.int16) + b_tile, 0, 255).astype(np.uint8) >> 3
    return _PALETTE_LUT_3D[r, g, b]


# Keep backwards-compatible alias
rgb_to_rgb332 = rgb_to_indexed


class AdaptivePaletteSession:
    """Scene-smart 256-color FASTOCTREE quantizer with shot reuse and zero Bayer moire."""

    def __init__(self, drift_threshold: float = 11.0, cut_threshold: float = 17.0) -> None:
        self.drift_threshold = drift_threshold
        self.cut_threshold = cut_threshold
        self.ref_img: Optional[object] = None
        self.pal_i16: Optional[np.ndarray] = None
        self.pal_rgb: Optional[List[Tuple[int, int, int]]] = None
        self.palette_sent: bool = False
        self.frames_since_swap: int = 0
        self.last_shape: Optional[Tuple[int, int]] = None
        self.pal_swaps: int = 0
        self.epoch: int = -1

    def invalidate(self, drop_palette: bool = False) -> None:
        self.palette_sent = False
        if drop_palette:
            self.ref_img = None
            self.pal_i16 = None
            self.pal_rgb = None
            self.frames_since_swap = 0

    def quantize(
        self, rgb: np.ndarray, dither: bool = False, force_fresh: bool = False
    ) -> Tuple[np.ndarray, Optional[List[Tuple[int, int, int]]]]:
        if not HAS_PIL or Image is None:
            return rgb_to_indexed(rgb, dither=dither), None

        h, w, _ = rgb.shape
        if self.last_shape != (h, w):
            self.last_shape = (h, w)
            force_fresh = True

        im = Image.fromarray(rgb, "RGB")
        if self.ref_img is not None and self.pal_i16 is not None and not force_fresh:
            dith_mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
            q_re = im.quantize(palette=self.ref_img, dither=dith_mode)
            idx = np.asarray(q_re, dtype=np.uint8)
            sub_err = float(
                np.abs(self.pal_i16[idx[::4, ::4]] - rgb[::4, ::4].astype(np.int16)).mean()
            )
            if sub_err <= self.cut_threshold and (
                sub_err <= self.drift_threshold or self.frames_since_swap < 10
            ):
                self.frames_since_swap += 1
                pal_out = self.pal_rgb if not self.palette_sent else None
                return idx, pal_out

        q_fresh = im.quantize(
            colors=256,
            method=Image.Quantize.FASTOCTREE,
            dither=Image.Dither.NONE,
        )
        raw_pal = list(q_fresh.getpalette() or [])[:768]
        if len(raw_pal) < 768:
            raw_pal.extend([0] * (768 - len(raw_pal)))
        pal_arr = np.asarray(raw_pal, dtype=np.uint8).reshape(256, 3)

        dith_mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
        idx = np.asarray(im.quantize(palette=q_fresh, dither=dith_mode), dtype=np.uint8)

        self.ref_img = q_fresh
        self.pal_i16 = pal_arr.astype(np.int16)
        self.pal_rgb = [(int(r), int(g), int(b)) for r, g, b in pal_arr]
        self.palette_sent = False
        self.frames_since_swap = 0
        self.pal_swaps += 1
        return idx, self.pal_rgb


def rle_encode(data: bytes) -> bytes:
    """Fallback PackBits-style encoder (used only if python3-lz4 is absent)."""
    n = len(data)
    if n == 0:
        return b""

    out = bytearray()
    i = 0
    lits = bytearray()

    def flush_lits() -> None:
        nonlocal lits
        if not lits:
            return
        pos = 0
        total = len(lits)
        while pos < total:
            chunk = min(128, total - pos)
            out.append(chunk - 1)
            out.extend(lits[pos : pos + chunk])
            pos += chunk
        lits.clear()

    while i < n:
        b = data[i]
        run = 1
        limit = min(129, n - i)
        while run < limit and data[i + run] == b:
            run += 1

        if run >= 3 or (run == 2 and not lits):
            flush_lits()
            out.append(0x80 | (run - 2))
            out.append(b)
            i += run
        else:
            lits.append(b)
            i += 1
            if len(lits) == 128:
                flush_lits()

    flush_lits()
    return bytes(out)


_FLETCHER_W = (np.arange(MAX_PKT_PAYLOAD, 0, -1, dtype=np.uint32) & 0xFF)


def _payload_checksum(payload: bytes) -> int:
    n = len(payload)
    if n == 0:
        return 0
    arr = np.frombuffer(payload, dtype=np.uint8)
    s1 = (0x5A + int(arr.sum(dtype=np.uint32))) & 0xFF
    s2 = (0xA5 + 0x5A * n + int((arr * _FLETCHER_W[-n:]).sum(dtype=np.uint32))) & 0xFF
    return s1 | (s2 << 8)


def _pack_packet(
    cmd: int, flags: int, seq: int, x: int, y: int, w: int, h: int, payload: bytes
) -> bytes:
    body = _HDR_BODY_STRUCT.pack(PB_MAGIC, cmd, flags, seq & 0xFF, x, y, h, w, len(payload))
    hdr_chk = 0xA5
    for b in body:
        hdr_chk ^= b
    pay_chk = _payload_checksum(payload)
    return body + _HDR_CHK_STRUCT.pack(hdr_chk, pay_chk) + payload


def _encode_palette_payload(colors: Iterable[Tuple[int, int, int]]) -> bytes:
    entries = list(colors)
    payload = bytearray(len(entries) * 2)
    off = 0
    for r, g, b in entries:
        c1555 = (((r & 0xFF) >> 3) << 10) | (((g & 0xFF) >> 3) << 5) | ((b & 0xFF) >> 3)
        struct.pack_into("<H", payload, off, c1555)
        off += 2
    return bytes(payload)


def find_calc_ports() -> List[str]:
    ports: List[str] = []
    for dev in sorted(glob.glob("/dev/ttyACM*")):
        ports.append(dev)

    if HAS_SERIAL:
        for info in serial.tools.list_ports.comports():
            dev = info.device
            desc = (info.description or "").upper()
            hwid = (info.hwid or "").upper()
            if dev not in ports:
                if "ACM" in dev or "CDC" in desc or "0451" in hwid or "TEXAS" in desc or "SERIAL" in desc:
                    ports.insert(0, dev)
                else:
                    ports.append(dev)
    return ports


class CalcLink:
    """Sequence-synchronized high-speed USB CDC link between Pi Brain and PIBRAIN v3.0."""

    def __init__(self, port: Optional[str] = None, baud: int = 115200) -> None:
        self.requested_port = port
        self.baud = baud
        self.ser: Optional[serial.Serial] = None
        self._fd: Optional[int] = None
        self._fd_poll: Optional[object] = None
        self.port_name: str = ""
        self.rx_buf = bytearray()
        self.keypad = TIKeypadState()
        self.prev_frame: Optional[np.ndarray] = None
        self.prev_mode: Optional[str] = None
        self.palette_ready: bool = False
        self._saw_link_active: bool = False
        self.session_epoch: int = 0
        self.last_ack_time: float = 0.0
        self.last_seq: int = -1
        self.last_ack_seq: int = 0
        self.last_rx_err: int = 0
        self._tx_batch_seq: int = 0
        self.frames_sent: int = 0
        self.bytes_sent_window: int = 0
        self.usb_kbps: float = 0.0
        self.peak_usb_kbps: float = 0.0
        self.last_frame_bytes: int = 0
        self.last_rtt_ms: float = 0.0
        self.last_tx_ms: float = 0.0
        self.gen_frames_sent: int = 0
        self.dlss_frames: int = 0
        self.ack_timeouts: int = 0
        self.rx_retries: int = 0
        self.fps: float = 0.0
        self._fps_t0: float = time.monotonic()
        self._fps_frames: int = 0
        self.global_res_override: Optional[str] = None
        self.override_everything: bool = True
        self.dlss_mode: str = "off"
        self.framegen_mode: str = "off"
        self._dlss_prev_rgb: Optional[np.ndarray] = None
        self._dlss_prev_mode: Optional[str] = None
        self._fg_prev_rgb: Optional[np.ndarray] = None
        self._fg_prev_mode: Optional[str] = None
        self._fg_prev_t: float = 0.0
        self.sync_display_config()
        self.sync_perf_config()

    def sync_perf_config(self) -> None:
        cfg = load_perf_config()
        self.dlss_mode = cfg["dlss_mode"]
        self.framegen_mode = cfg["framegen_mode"]

    def set_perf_config(
        self, dlss_mode: str = "off", framegen_mode: str = "off", persist: bool = True
    ) -> None:
        self.dlss_mode = dlss_mode if dlss_mode in DLSS_MODES else "off"
        self.framegen_mode = framegen_mode if framegen_mode in FRAMEGEN_MODES else "off"
        self._dlss_prev_rgb = None
        self._fg_prev_rgb = None
        if persist:
            save_perf_config(self.dlss_mode, self.framegen_mode)

    def sync_display_config(self) -> None:
        cfg = load_display_config()
        gr = str(cfg.get("global_res", RES_AUTO))
        self.global_res_override = gr if gr in RES_SPECS else None
        self.override_everything = bool(cfg.get("apply_to_everything", True))

    def set_display_config(
        self, global_res: str, apply_to_everything: bool = True, persist: bool = True
    ) -> None:
        self.global_res_override = global_res if global_res in RES_SPECS else None
        self.override_everything = bool(apply_to_everything)
        self.prev_frame = None
        self.prev_mode = None
        if persist:
            save_display_config(global_res, apply_to_everything)

    def _resolve_target_mode(
        self,
        res_mode: Optional[str],
        half_res: bool,
        allow_global_override: bool,
        for_ui: bool,
    ) -> str:
        if allow_global_override and self.global_res_override in RES_SPECS:
            if not for_ui or self.override_everything:
                return self.global_res_override
        if res_mode is not None:
            return res_mode if res_mode in RES_SPECS else RES_FULL
        return RES_HALF if half_res else RES_FULL

    def _next_batch_seq(self) -> int:
        self._tx_batch_seq = (self._tx_batch_seq % 255) + 1
        return self._tx_batch_seq

    @property
    def connected(self) -> bool:
        return self.ser is not None and self.ser.is_open

    def connect(self, timeout_s: float = 0.0) -> bool:
        if not HAS_SERIAL:
            raise RuntimeError(
                "pyserial is not installed. Run bash /boot/firmware/pibrain/setup_pi.sh."
            )
        deadline = time.monotonic() + timeout_s
        while True:
            candidates = [self.requested_port] if self.requested_port else find_calc_ports()
            for port in candidates:
                if not port:
                    continue
                try:
                    ser = serial.Serial(
                        port=port,
                        baudrate=self.baud,
                        timeout=0,
                        write_timeout=1.5,
                    )
                    ser.reset_input_buffer()
                    ser.reset_output_buffer()
                    self.ser = ser
                    try:
                        self._fd = ser.fileno() if os.name == "posix" else None
                        if self._fd is not None:
                            os.set_blocking(self._fd, False)
                            if hasattr(select, "poll"):
                                p_obj = select.poll()
                                p_obj.register(
                                    self._fd,
                                    select.POLLERR | select.POLLHUP | select.POLLNVAL,
                                )
                                self._fd_poll = p_obj
                            else:
                                self._fd_poll = None
                        else:
                            self._fd_poll = None
                    except Exception:
                        self._fd = None
                        self._fd_poll = None
                    self.port_name = port
                    self.rx_buf.clear()
                    self.keypad.reset()
                    self.prev_frame = None
                    self.prev_mode = None
                    self.palette_ready = False
                    self._saw_link_active = False
                    self.session_epoch += 1
                    self.last_seq = -1
                    self.last_ack_seq = 0
                    self.last_rx_err = 0
                    self._tx_batch_seq = 0
                    if not self.ping(wait_ack_s=0.30):
                        self.ping(wait_ack_s=0.30)
                    self.ensure_palette(wait_ack_s=0.20)
                    return True
                except (_SERIAL_EXC, OSError):
                    continue
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.15)

    def disconnect(self) -> None:
        if self.ser is not None:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None
        self._fd = None
        self._fd_poll = None
        self.port_name = ""
        self.rx_buf.clear()
        self.keypad.reset()
        self.prev_frame = None
        self.palette_ready = False
        self._saw_link_active = False

    def ensure_palette(self, wait_ack_s: float = 0.0) -> None:
        if not self.connected or self.palette_ready:
            return
        self.set_palette_rgb888(PERCEPTUAL_PALETTE_RGB, start=0, wait_ack_s=wait_ack_s)
        self.palette_ready = True

    def _write_raw(self, data: bytes) -> None:
        assert self.ser is not None
        if self._fd is not None:
            mv = memoryview(data)
            off = 0
            total = len(data)
            deadline = time.monotonic() + 1.2
            while off < total:
                try:
                    n = os.write(self._fd, mv[off:])
                    if n <= 0:
                        raise OSError("short usb write")
                    off += n
                except BlockingIOError:
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise OSError("usb write timeout")
                    select.select([], [self._fd], [], min(0.015, rem))
        else:
            self.ser.write(data)

    def _send_packet(
        self,
        cmd: int,
        flags: int,
        x: int,
        y: int,
        w: int,
        h: int,
        payload: bytes,
        seq: int = 0,
    ) -> None:
        if not self.connected:
            raise _SERIAL_EXC("Not connected")
        if len(payload) > MAX_PKT_PAYLOAD:
            raise ValueError(f"Payload too large: {len(payload)}")
        raw = _pack_packet(cmd, flags, seq, x, y, w, h, payload)
        self._write_raw(raw)
        self.bytes_sent_window += len(raw)

    def _wait_for_ack(
        self, expected_seq: int, err_before: int, wait_ack_s: float
    ) -> bool:
        if wait_ack_s <= 0:
            return True
        t0 = time.monotonic()
        deadline = t0 + wait_ack_s
        fd = self._fd
        while True:
            self.poll_input()
            if not self.connected:
                return False
            if self.last_ack_seq == expected_seq:
                self.last_rtt_ms = (time.monotonic() - t0) * 1000.0
                return True
            if self.last_rx_err != err_before:
                return False
            rem = deadline - time.monotonic()
            if rem <= 0:
                return False
            if fd is not None:
                try:
                    select.select([fd], [], [], min(0.012, rem))
                    continue
                except Exception:
                    fd = None
            time.sleep(min(0.0004, rem))

    def poll_input(self) -> bool:
        if not self.connected:
            return False
        assert self.ser is not None
        try:
            if self._fd is not None:
                try:
                    chunk = os.read(self._fd, 4096)
                except BlockingIOError:
                    chunk = b""
                else:
                    if not chunk:
                        # Linux termios VMIN=0 returns b"" when RX buffer is empty; only fail on real error/hangup.
                        _ = self.ser.in_waiting
                        if self._fd_poll is not None:
                            evs = self._fd_poll.poll(0)  # type: ignore[attr-defined]
                            hup_mask = (
                                getattr(select, "POLLERR", 8)
                                | getattr(select, "POLLHUP", 16)
                                | getattr(select, "POLLNVAL", 32)
                            )
                            if evs and any(ev & hup_mask for _, ev in evs):
                                raise OSError("usb serial hangup")
            else:
                waiting = self.ser.in_waiting
                chunk = self.ser.read(waiting) if waiting > 0 else b""
        except (_SERIAL_EXC, OSError):
            self.disconnect()
            return False

        got_packet = False
        if chunk:
            self.rx_buf.extend(chunk)

        while len(self.rx_buf) >= 14:
            idx = self.rx_buf.find(TI_MAGIC)
            if idx < 0:
                if self.rx_buf.endswith(b"T"):
                    del self.rx_buf[:-1]
                else:
                    self.rx_buf.clear()
                break
            if idx > 0:
                del self.rx_buf[:idx]
            if len(self.rx_buf) < 14:
                break

            pkt = bytes(self.rx_buf[:14])
            magic, seq, flags, ack_seq, rx_err, kb, checksum = _IN_STRUCT.unpack(pkt)
            xor = 0
            for b in pkt[:13]:
                xor ^= b
            if magic == TI_MAGIC and xor == checksum:
                del self.rx_buf[:14]
                self.keypad.update(kb)
                self.last_ack_time = time.monotonic()
                self.last_seq = seq
                self.last_ack_seq = ack_seq
                self.last_rx_err = rx_err
                if flags & 1:
                    self._saw_link_active = True
                elif self._saw_link_active:
                    # Calc restarted PIBRAIN while plugged in; re-sync palette & full frame
                    self._saw_link_active = False
                    self.session_epoch += 1
                    self.palette_ready = False
                    self.prev_frame = None
                got_packet = True
            else:
                del self.rx_buf[:1]
        return got_packet

    def ping(self, wait_ack_s: float = 0.0) -> bool:
        bseq = self._next_batch_seq() if wait_ack_s > 0 else 0
        err_before = self.last_rx_err
        try:
            self._send_packet(PB_CMD_PING, PB_FLAG_SYNC, 0, 0, 0, 0, b"", seq=bseq)
        except (_SERIAL_EXC, OSError):
            self.disconnect()
            return False
        if wait_ack_s <= 0:
            return True
        return self._wait_for_ack(bseq, err_before, wait_ack_s)

    def send_clear(self, color_idx: int = 0) -> None:
        bseq = self._next_batch_seq()
        self._send_packet(PB_CMD_CLEAR, color_idx & 0xFF, 0, 0, 0, 0, b"", seq=bseq)
        self.prev_frame = np.full((LCD_HEIGHT, LCD_WIDTH), color_idx & 0xFF, dtype=np.uint8)
        self.prev_mode = RES_FULL

    def set_palette_rgb888(
        self,
        colors: Iterable[Tuple[int, int, int]],
        start: int = 0,
        wait_ack_s: float = 0.0,
    ) -> None:
        entries = list(colors)
        if not entries:
            return
        payload = _encode_palette_payload(entries)
        bseq = self._next_batch_seq() if wait_ack_s > 0 else 0
        flags = PB_FLAG_SYNC if wait_ack_s > 0 else 0
        err_before = self.last_rx_err
        self._send_packet(PB_CMD_SET_PALETTE, flags, start, 0, len(entries), 0, payload, seq=bseq)
        if wait_ack_s > 0:
            self._wait_for_ack(bseq, err_before, wait_ack_s)

    @staticmethod
    def _cmd_triplet(res_mode: str) -> Tuple[int, int, int]:
        spec = RES_SPECS.get(res_mode, RES_SPECS[RES_FULL])
        return spec[6], spec[7], spec[8]

    def _encode_best_rect(
        self, raw_bytes: bytes, w: int, h: int, res_mode: str
    ) -> Tuple[int, bytes]:
        cmd_raw, cmd_rle, cmd_lz4 = self._cmd_triplet(res_mode)
        best_cmd = cmd_raw
        best_data = raw_bytes

        if HAS_LZ4 and (w * h) <= MAX_UNCOMPRESSED_CHUNK:
            comp = _lz4_block.compress(raw_bytes, mode="fast", acceleration=1, store_size=False)
            if len(comp) < len(best_data):
                best_cmd = cmd_lz4
                best_data = comp
        else:
            rle = rle_encode(raw_bytes)
            if len(rle) < len(best_data):
                best_cmd = cmd_rle
                best_data = rle

        if len(best_data) > MAX_PKT_PAYLOAD:
            return cmd_raw, raw_bytes
        return best_cmd, best_data

    def _extract_dirty_rects(
        self, curr: np.ndarray, prev: Optional[np.ndarray], res_mode: str
    ) -> List[Tuple[int, int, int, int]]:
        h_total, w_total = curr.shape
        spec = RES_SPECS.get(res_mode, RES_SPECS[RES_FULL])
        tile_w, tile_h, max_rows, align = spec[2], spec[3], spec[4], spec[5]

        if prev is None or prev.shape != curr.shape:
            return [
                (0, y, w_total, min(max_rows, h_total - y))
                for y in range(0, h_total, max_rows)
            ]

        diff = curr != prev
        if not np.any(diff):
            return []

        gw = w_total // tile_w
        gh = h_total // tile_h
        tile_dirty = np.any(diff.reshape(gh, tile_h, gw, tile_w), axis=(1, 3))

        band_rects: List[Tuple[int, int, int, int]] = []
        for gy in range(gh):
            row = tile_dirty[gy]
            if not np.any(row):
                continue
            gx = 0
            while gx < gw:
                if not row[gx]:
                    gx += 1
                    continue
                gx_end = gx + 1
                while gx_end < gw and (row[gx_end] or (gx_end + 1 < gw and row[gx_end + 1])):
                    gx_end += 1
                band_rects.append((gx * tile_w, gy * tile_h, (gx_end - gx) * tile_w, tile_h))
                gx = gx_end

        if not band_rects:
            return []

        merged: List[Tuple[int, int, int, int]] = []
        cx, cy, cw, ch = band_rects[0]
        for nx, ny, nw, nh in band_rects[1:]:
            if nx == cx and nw == cw and ny == (cy + ch) and (cw * (ch + nh)) <= MAX_UNCOMPRESSED_CHUNK:
                ch += nh
            else:
                merged.append((cx, cy, cw, ch))
                cx, cy, cw, ch = nx, ny, nw, nh
        merged.append((cx, cy, cw, ch))

        final_rects: List[Tuple[int, int, int, int]] = []
        for rx, ry, rw, rh in merged:
            sub = diff[ry : ry + rh, rx : rx + rw]
            ys = np.flatnonzero(np.any(sub, axis=1))
            xs = np.flatnonzero(np.any(sub, axis=0))
            if ys.size == 0 or xs.size == 0:
                continue
            ty0, ty1 = ry + int(ys[0]), ry + int(ys[-1])
            tx0, tx1 = rx + int(xs[0]), rx + int(xs[-1])

            if align > 1:
                tx0 -= tx0 % align
                tx1 += (align - 1) - (tx1 % align)
                ty0 -= ty0 % align
                ty1 += (align - 1) - (ty1 % align)

            tw = tx1 - tx0 + 1
            step_h = max(align, ((min(max_rows, MAX_UNCOMPRESSED_CHUNK // tw)) // align) * align)
            for sy in range(ty0, ty1 + 1, step_h):
                sh = min(step_h, ty1 - sy + 1)
                final_rects.append((tx0, sy, tw, sh))
        return final_rects

    def send_frame_rgb(
        self,
        rgb: np.ndarray,
        half_res: bool = False,
        res_mode: Optional[str] = None,
        dither: bool = False,
        force_full: bool = False,
        wait_ack_s: float = 0.12,
        allow_global_override: bool = True,
        for_ui: bool = False,
    ) -> bool:
        if not self.connected:
            return False

        requested_mode = res_mode if res_mode is not None else (RES_HALF if half_res else RES_FULL)
        target_mode = self._resolve_target_mode(res_mode, half_res, allow_global_override, for_ui)
        tw, th = res_dims(target_mode)
        if rgb.shape[:2] != (th, tw):
            if target_mode != requested_mode or for_ui:
                rgb = scale_array_to_res(rgb, target_mode)
            else:
                raise ValueError(f"Expected RGB shape {(th, tw, 3)}, got {rgb.shape}")

        if not for_ui:
            if self.dlss_mode != "off":
                prev_d = self._dlss_prev_rgb if self._dlss_prev_mode == target_mode else None
                rgb = apply_pib_dlss(rgb, prev_d, self.dlss_mode)
                self._dlss_prev_rgb = rgb.copy()
                self._dlss_prev_mode = target_mode
                self.dlss_frames += 1

            now_fg = time.monotonic()
            if (
                self.framegen_mode != "off"
                and not force_full
                and self._fg_prev_rgb is not None
                and self._fg_prev_mode == target_mode
                and 0.015 <= (now_fg - self._fg_prev_t) <= 0.160
                and (self.framegen_mode == "always" or self.last_tx_ms < 22.0)
            ):
                mid = synthesize_midframe_rgb(self._fg_prev_rgb, rgb)
                if mid is not None:
                    if not self._transmit_indexed(
                        rgb_to_indexed(mid, dither=dither),
                        res_mode=target_mode,
                        force_full=False,
                        wait_ack_s=wait_ack_s,
                        prefix_packets=None,
                        manage_fixed_palette=True,
                        allow_global_override=False,
                        for_ui=False,
                    ):
                        return False
                    self.gen_frames_sent += 1
            self._fg_prev_rgb = rgb.copy()
            self._fg_prev_mode = target_mode
            self._fg_prev_t = now_fg

        indexed = rgb_to_indexed(rgb, dither=dither)
        return self._transmit_indexed(
            indexed,
            res_mode=target_mode,
            force_full=force_full,
            wait_ack_s=wait_ack_s,
            prefix_packets=None,
            manage_fixed_palette=True,
            allow_global_override=False,
            for_ui=for_ui,
        )

    def send_frame_adaptive(
        self,
        rgb: np.ndarray,
        session: AdaptivePaletteSession,
        res_mode: str = RES_THREE,
        dither: bool = False,
        force_full: bool = False,
        wait_ack_s: float = 0.14,
        allow_global_override: bool = True,
        for_ui: bool = False,
    ) -> bool:
        """Quantize frame with scene-smart FASTOCTREE palette and stream atomically."""
        if not self.connected:
            return False
        target_mode = self._resolve_target_mode(res_mode, False, allow_global_override, for_ui)
        tw, th = res_dims(target_mode)
        if rgb.shape[:2] != (th, tw):
            rgb = scale_array_to_res(rgb, target_mode)
        if session.epoch != self.session_epoch:
            session.invalidate()
            session.epoch = self.session_epoch
            force_full = True

        if not for_ui and self.dlss_mode != "off":
            prev_d = self._dlss_prev_rgb if self._dlss_prev_mode == target_mode else None
            rgb = apply_pib_dlss(rgb, prev_d, self.dlss_mode)
            self._dlss_prev_rgb = rgb.copy()
            self._dlss_prev_mode = target_mode
            self.dlss_frames += 1

        if not for_ui and self.framegen_mode != "off" and not force_full:
            now_fg = time.monotonic()
            if (
                self._fg_prev_rgb is not None
                and self._fg_prev_mode == target_mode
                and 0.015 <= (now_fg - self._fg_prev_t) <= 0.160
                and (self.framegen_mode == "always" or self.last_tx_ms < 22.0)
            ):
                mid = synthesize_midframe_rgb(self._fg_prev_rgb, rgb)
                if mid is not None:
                    mid_idx, mid_pal = session.quantize(mid, dither=dither, force_fresh=False)
                    if not self.send_prequantized(
                        mid_idx,
                        palette_rgb=mid_pal,
                        res_mode=target_mode,
                        force_full=(mid_pal is not None),
                        wait_ack_s=wait_ack_s,
                        manage_fixed_palette=False,
                        allow_global_override=False,
                        for_ui=False,
                    ):
                        return False
                    if mid_pal is not None:
                        session.palette_sent = True
                    self.gen_frames_sent += 1
            self._fg_prev_rgb = rgb.copy()
            self._fg_prev_mode = target_mode
            self._fg_prev_t = now_fg

        indexed, new_pal = session.quantize(rgb, dither=dither, force_fresh=force_full)
        ok = self.send_prequantized(
            indexed,
            palette_rgb=new_pal,
            res_mode=target_mode,
            force_full=force_full,
            wait_ack_s=wait_ack_s,
            manage_fixed_palette=False,
            allow_global_override=False,
            for_ui=for_ui,
        )
        if ok and new_pal is not None:
            session.palette_sent = True
        return ok

    def send_prequantized(
        self,
        indexed: np.ndarray,
        palette_rgb: Optional[List[Tuple[int, int, int]]] = None,
        res_mode: str = RES_FULL,
        force_full: bool = False,
        wait_ack_s: float = 0.14,
        manage_fixed_palette: bool = False,
        allow_global_override: bool = True,
        for_ui: bool = False,
    ) -> bool:
        """Stream an already-quantized frame with optional atomic palette update."""
        if not self.connected:
            return False
        extra: Optional[List[Tuple[int, int, int, int, int, bytes]]] = None
        if palette_rgb is not None:
            extra = [
                (
                    PB_CMD_SET_PALETTE,
                    0,
                    0,
                    len(palette_rgb),
                    0,
                    _encode_palette_payload(palette_rgb),
                )
            ]
            force_full = True
            self.palette_ready = False
        return self._transmit_indexed(
            indexed,
            res_mode=res_mode,
            force_full=force_full,
            wait_ack_s=wait_ack_s,
            prefix_packets=extra,
            manage_fixed_palette=manage_fixed_palette,
            allow_global_override=allow_global_override,
            for_ui=for_ui,
        )

    def send_frame_indexed(
        self,
        indexed: np.ndarray,
        half_res: bool = False,
        res_mode: Optional[str] = None,
        force_full: bool = False,
        wait_ack_s: float = 0.14,
        allow_global_override: bool = True,
        for_ui: bool = False,
    ) -> bool:
        return self._transmit_indexed(
            indexed,
            half_res=half_res,
            res_mode=res_mode,
            force_full=force_full,
            wait_ack_s=wait_ack_s,
            prefix_packets=None,
            manage_fixed_palette=True,
            allow_global_override=allow_global_override,
            for_ui=for_ui,
        )

    def _transmit_indexed(
        self,
        indexed: np.ndarray,
        half_res: bool = False,
        res_mode: Optional[str] = None,
        force_full: bool = False,
        wait_ack_s: float = 0.14,
        prefix_packets: Optional[List[Tuple[int, int, int, int, int, bytes]]] = None,
        manage_fixed_palette: bool = True,
        allow_global_override: bool = True,
        for_ui: bool = False,
    ) -> bool:
        if not self.connected:
            return False
        if manage_fixed_palette:
            self.ensure_palette()

        res_mode = self._resolve_target_mode(res_mode, half_res, allow_global_override, for_ui)
        tw, th = res_dims(res_mode)
        if indexed.shape != (th, tw):
            indexed = scale_array_to_res(indexed, res_mode)

        prev = None if (force_full or self.prev_mode != res_mode) else self.prev_frame
        rects = self._extract_dirty_rects(indexed, prev, res_mode)
        if not rects and not prefix_packets:
            self.last_frame_bytes = 0
            self.poll_input()
            self._tick_fps(count_frame=False)
            return True

        encoded: List[Tuple[int, int, int, int, int, bytes]] = list(prefix_packets or ())
        for x, y, w, h in rects:
            region = np.ascontiguousarray(indexed[y : y + h, x : x + w]).tobytes()
            cmd, payload = self._encode_best_rect(region, w, h, res_mode)
            encoded.append((cmd, x, y, w, h, payload))

        batches: List[List[Tuple[int, int, int, int, int, bytes]]] = []
        cur_batch: List[Tuple[int, int, int, int, int, bytes]] = []
        cur_sz = 0
        for item in encoded:
            pkt_sz = 16 + len(item[5])
            if cur_batch and (cur_sz + pkt_sz > USB_BATCH_WINDOW):
                batches.append(cur_batch)
                cur_batch = [item]
                cur_sz = pkt_sz
            else:
                cur_batch.append(item)
                cur_sz += pkt_sz
        if cur_batch:
            batches.append(cur_batch)

        tx_t0 = time.monotonic()
        frame_bytes = 0
        all_acked = True
        try:
            assert self.ser is not None
            for grp in batches:
                acked = False
                for attempt in range(2):
                    bseq = self._next_batch_seq()
                    raw_grp = bytearray()
                    last_i = len(grp) - 1
                    for gi, (cmd, x, y, w, h, payload) in enumerate(grp):
                        flags = PB_FLAG_SYNC if gi == last_i else 0
                        raw_grp.extend(_pack_packet(cmd, flags, bseq, x, y, w, h, payload))
                    raw_bytes = bytes(raw_grp)
                    err_before = self.last_rx_err
                    self._write_raw(raw_bytes)
                    blen = len(raw_bytes)
                    self.bytes_sent_window += blen
                    frame_bytes += blen
                    if self._wait_for_ack(bseq, err_before, wait_ack_s):
                        acked = True
                        break
                    if not self.connected:
                        return False
                    self.rx_retries += 1
                if not acked:
                    all_acked = False
                    self.ack_timeouts += 1
        except (_SERIAL_EXC, OSError):
            self.disconnect()
            return False

        self.last_tx_ms = (time.monotonic() - tx_t0) * 1000.0
        self.last_frame_bytes = frame_bytes
        if all_acked:
            self.prev_frame = indexed.copy()
            self.prev_mode = res_mode
        else:
            # Burst timed out / dropped: force clean full resync next frame instead of stale tiles
            self.prev_frame = None
            self.prev_mode = None
        self._tick_fps(count_frame=True)
        return True

    def _tick_fps(self, count_frame: bool) -> None:
        if count_frame:
            self.frames_sent += 1
            self._fps_frames += 1
        now = time.monotonic()
        dt = now - self._fps_t0
        if dt >= 1.0:
            self.fps = self._fps_frames / dt
            self.usb_kbps = self.bytes_sent_window / (1024.0 * dt)
            if self.usb_kbps > self.peak_usb_kbps:
                self.peak_usb_kbps = self.usb_kbps
            self._fps_frames = 0
            self._fps_t0 = now
            self.bytes_sent_window = 0
