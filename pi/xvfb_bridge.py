"""
Xvfb Virtual Display + Pipelined XTest Streamer for Pi-Brain v2.5
Features:
  - Dedicated background Capture+LUT thread overlapping cleanly with USB transmission
  - Zero-copy XWD memory-map short-circuit (0% CPU when unchanged)
  - 3 live streaming resolutions via [STAT]: 320x240 (1x) -> 240x180 (3x4) -> 160x120 (2x)
  - Native 240x180 Xvfb mode for OpenArena (sharp 3:4 menus + 44% less CPU OpenGL work!)
  - Live [TAN] dithering toggle, Browser [ENTER]-to-search, and Terminal [ANNUL]=Cancel
"""

from __future__ import annotations

import ctypes
import ctypes.util
import glob
import mmap
import os
import shutil
import signal
import struct
import subprocess
import threading
import time
from typing import Dict, List, Optional, Tuple

import numpy as np

from pibrain_protocol import (
    AdaptivePaletteSession,
    CalcLink,
    LCD_HEIGHT,
    LCD_WIDTH,
    RES_FIVE,
    RES_FULL,
    RES_HALF,
    RES_ORDER,
    RES_SPECS,
    RES_THREE,
    TI_ALPHA_CHAR_MAP,
    TI_NUM_CHAR_MAP,
    effective_res_mode,
    res_dims,
    res_short_tag,
    rgb_to_indexed,
    scale_array_to_res,
)

try:
    from Xlib import X, XK  # type: ignore
    from Xlib.display import Display  # type: ignore
    from Xlib.ext.xtest import fake_input  # type: ignore

    HAS_XLIB = True
except Exception:
    X = None
    XK = None
    Display = None
    fake_input = None
    HAS_XLIB = False


_CHAR_KEYSYM_NAMES: Dict[str, str] = {
    " ": "space",
    ".": "period",
    ",": "comma",
    "/": "slash",
    "?": "question",
    "-": "minus",
    "_": "underscore",
    "=": "equal",
    ":": "colon",
    "!": "exclam",
    "@": "at",
    "#": "numbersign",
}

_ESSENTIAL_KEY_PAIRS: List[Tuple[str, str]] = [
    ("a", "A"), ("b", "B"), ("c", "C"), ("d", "D"), ("e", "E"), ("f", "F"),
    ("g", "G"), ("h", "H"), ("i", "I"), ("j", "J"), ("k", "K"), ("l", "L"),
    ("m", "M"), ("n", "N"), ("o", "O"), ("p", "P"), ("q", "Q"), ("r", "R"),
    ("s", "S"), ("t", "T"), ("u", "U"), ("v", "V"), ("w", "W"), ("x", "X"),
    ("y", "Y"), ("z", "Z"),
    ("0", "0"), ("1", "exclam"), ("2", "at"), ("3", "numbersign"), ("4", "4"),
    ("5", "5"), ("6", "6"), ("7", "7"), ("8", "8"), ("9", "9"),
    ("space", "space"), ("period", "comma"), ("slash", "question"),
    ("minus", "underscore"), ("equal", "equal"), ("colon", "colon"),
    ("Return", "Return"), ("Escape", "Escape"), ("BackSpace", "BackSpace"), ("Tab", "Tab"),
    ("Up", "Up"), ("Down", "Down"), ("Left", "Left"), ("Right", "Right"),
    ("F1", "F1"), ("F2", "F2"),
]

_MODES = ("GAME", "ABC", "123", "MOUSE")
_RES_CYCLE = tuple(reversed(RES_ORDER))


class XTestInputBridge:
    """Injects keyboard & mouse events into Xvfb via X11 XTest."""

    def __init__(
        self,
        display_str: str,
        fb_width: int,
        fb_height: int,
        app_profile: str = "game",
    ) -> None:
        self.display_str = display_str
        self.fb_width = fb_width
        self.fb_height = fb_height
        self.app_profile = app_profile
        self.mode_idx = 0
        self.num_mode = False
        self.cursor_x = fb_width // 2
        self.cursor_y = fb_height // 2
        self.cursor_moved = False

        self.dpy = None
        self.shift_kc = 0
        self.ctrl_kc = 0
        self._injected_map: Dict[str, Tuple[int, bool]] = {}

        if HAS_XLIB:
            try:
                self.dpy = Display(display_str)
                self._init_x11_keymap()
            except Exception:
                self.dpy = None

        self.has_xdotool = shutil.which("xdotool") is not None
        self._held_keycodes: set[int] = set()
        self._held_xdotool: set[str] = set()
        self._left_down = False
        self._right_down = False
        self._repeat_key: Optional[str] = None
        self._repeat_next_t: float = 0.0

    def _init_x11_keymap(self) -> None:
        if self.dpy is None:
            return
        mods = self.dpy.get_modifier_mapping()
        if mods and len(mods[X.ShiftMapIndex]) > 0 and mods[X.ShiftMapIndex][0]:
            self.shift_kc = int(mods[X.ShiftMapIndex][0])
        else:
            self.shift_kc = int(self.dpy.keysym_to_keycode(XK.XK_Shift_L) or 50)

        if mods and len(mods[X.ControlMapIndex]) > 0 and mods[X.ControlMapIndex][0]:
            self.ctrl_kc = int(mods[X.ControlMapIndex][0])
        else:
            self.ctrl_kc = int(self.dpy.keysym_to_keycode(XK.XK_Control_L) or 37)

        need_inject = (
            self.dpy.keysym_to_keycode(XK.XK_a) == 0
            or self.dpy.keysym_to_keycode(XK.XK_Return) == 0
            or self.dpy.keysym_to_keycode(XK.XK_space) == 0
        )
        if not need_inject:
            return

        min_kc = max(80, int(self.dpy.display.info.min_keycode))
        max_kc = int(self.dpy.display.info.max_keycode)
        pairs: List[Tuple[int, int]] = []
        next_kc = min_kc

        for base_name, shift_name in _ESSENTIAL_KEY_PAIRS:
            if next_kc > max_kc:
                break
            b_sym = XK.string_to_keysym(base_name) or 0
            s_sym = XK.string_to_keysym(shift_name) or b_sym
            pairs.append((b_sym, s_sym))
            self._injected_map[base_name] = (next_kc, False)
            if shift_name != base_name:
                self._injected_map[shift_name] = (next_kc, True)
            next_kc += 1

        if pairs:
            self.dpy.change_keyboard_mapping(first_keycode=min_kc, keysyms=pairs)
            self.dpy.sync()
            try:
                self.dpy.refresh_keyboard_mapping(None)
            except Exception:
                pass

    @property
    def mode(self) -> str:
        return _MODES[self.mode_idx]

    def close(self) -> None:
        if self.dpy is not None:
            try:
                for kc in list(self._held_keycodes):
                    fake_input(self.dpy, X.KeyRelease, kc)
                if self._left_down:
                    fake_input(self.dpy, X.ButtonRelease, 1)
                if self._right_down:
                    fake_input(self.dpy, X.ButtonRelease, 3)
                self.dpy.sync()
                self.dpy.close()
            except Exception:
                pass
            self.dpy = None
        elif self.has_xdotool:
            for kname in list(self._held_xdotool):
                self._run_xdotool("keyup", kname)
            self._held_xdotool.clear()

    def _run_xdotool(self, *args: str) -> None:
        if not self.has_xdotool:
            return
        env = os.environ.copy()
        env["DISPLAY"] = self.display_str
        try:
            subprocess.Popen(
                ["xdotool", *args],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except Exception:
            pass

    def focus_top_window(self, move_origin: bool = False) -> Optional[int]:
        if self.dpy is None:
            return None
        try:
            root = self.dpy.screen().root
            for child in reversed(root.query_tree().children):
                attrs = child.get_attributes()
                if attrs.map_state != X.IsViewable:
                    continue
                geom = child.get_geometry()
                if geom.width >= 48 and geom.height >= 40:
                    if move_origin and (geom.x != 0 or geom.y != 0):
                        try:
                            child.configure(x=0, y=0)
                        except Exception:
                            pass
                    child.set_input_focus(X.RevertToParent, X.CurrentTime)
                    self.dpy.sync()
                    return int(child.id)
        except Exception:
            pass
        return None

    def _keysym_and_shift(self, keysym_name: str) -> Tuple[int, bool]:
        if keysym_name in self._injected_map:
            return self._injected_map[keysym_name]
        if self.dpy is None:
            return 0, False
        ksym = XK.string_to_keysym(keysym_name)
        if not ksym:
            return 0, False
        codes = list(self.dpy.keysym_to_keycodes(ksym))
        if not codes:
            return 0, False
        for kc, idx in codes:
            if (idx & 1) == 0:
                return int(kc), False
        kc, idx = codes[0]
        return int(kc), bool(idx & 1)

    def _tap_keysym(self, keysym_name: str) -> None:
        if self.dpy is not None:
            kc, need_shift = self._keysym_and_shift(keysym_name)
            if kc:
                if need_shift and self.shift_kc:
                    fake_input(self.dpy, X.KeyPress, self.shift_kc)
                fake_input(self.dpy, X.KeyPress, kc)
                fake_input(self.dpy, X.KeyRelease, kc)
                if need_shift and self.shift_kc:
                    fake_input(self.dpy, X.KeyRelease, self.shift_kc)
                self.dpy.sync()
                return
        self._run_xdotool("key", "--clearmodifiers", keysym_name)

    def _tap_ctrl_char(self, keysym_name: str) -> None:
        if self.dpy is not None and self.ctrl_kc:
            kc, _ = self._keysym_and_shift(keysym_name)
            if kc:
                fake_input(self.dpy, X.KeyPress, self.ctrl_kc)
                fake_input(self.dpy, X.KeyPress, kc)
                fake_input(self.dpy, X.KeyRelease, kc)
                fake_input(self.dpy, X.KeyRelease, self.ctrl_kc)
                self.dpy.sync()
                return
        self._run_xdotool("key", f"ctrl+{keysym_name}")

    def _tap_char(self, ch: str) -> None:
        ksym_name = _CHAR_KEYSYM_NAMES.get(ch, ch)
        self._tap_keysym(ksym_name)

    def _sync_held_keysyms(self, desired_names: List[str]) -> None:
        if self.dpy is not None:
            desired_kcs: set[int] = set()
            for name in desired_names:
                kc, _ = self._keysym_and_shift(name)
                if kc:
                    desired_kcs.add(kc)
            for kc in desired_kcs - self._held_keycodes:
                fake_input(self.dpy, X.KeyPress, kc)
            for kc in self._held_keycodes - desired_kcs:
                fake_input(self.dpy, X.KeyRelease, kc)
            if desired_kcs != self._held_keycodes:
                self._held_keycodes = desired_kcs
                self.dpy.sync()
            return

        desired_set = set(desired_names)
        for name in desired_set - self._held_xdotool:
            self._run_xdotool("keydown", name)
        for name in self._held_xdotool - desired_set:
            self._run_xdotool("keyup", name)
        self._held_xdotool = desired_set

    def _release_all_held(self) -> None:
        self._sync_held_keysyms([])
        if self.dpy is not None:
            changed = False
            if self._left_down:
                fake_input(self.dpy, X.ButtonRelease, 1)
                self._left_down = False
                changed = True
            if self._right_down:
                fake_input(self.dpy, X.ButtonRelease, 3)
                self._right_down = False
                changed = True
            if changed:
                self.dpy.sync()

    def move_pointer_and_sync(self, x: int, y: int) -> None:
        self.cursor_x = max(0, min(self.fb_width - 1, x))
        self.cursor_y = max(0, min(self.fb_height - 1, y))
        if self.dpy is not None:
            fake_input(self.dpy, X.MotionNotify, x=self.cursor_x, y=self.cursor_y)
            self.dpy.sync()
        else:
            self._run_xdotool("mousemove", str(self.cursor_x), str(self.cursor_y))

    def _click_button(self, btn: int) -> None:
        if self.dpy is not None:
            fake_input(self.dpy, X.ButtonPress, btn)
            fake_input(self.dpy, X.ButtonRelease, btn)
            self.dpy.sync()
        else:
            self._run_xdotool("click", str(btn))

    def update(self, link: CalcLink) -> None:
        kp = link.keypad
        now = time.monotonic()
        if kp.debounced_press("MODE", 0.12, now):
            self._release_all_held()
            self._repeat_key = None
            self.mode_idx = (self.mode_idx + 1) % len(_MODES)
            self.num_mode = self.mode == "123"

        if self.mode == "MOUSE":
            step = 6 if kp.is_down("VARS") else 3
            dx = (step if kp.is_down("RIGHT") else 0) - (step if kp.is_down("LEFT") else 0)
            dy = (step if kp.is_down("DOWN") else 0) - (step if kp.is_down("UP") else 0)
            if dx or dy:
                self.cursor_moved = True
                self.move_pointer_and_sync(self.cursor_x + dx, self.cursor_y + dy)

            if self.app_profile == "browser":
                if kp.debounced_press("ENTER", 0.12, now):
                    if self.cursor_moved:
                        self._click_button(1)
                    self._release_all_held()
                    self._repeat_key = None
                    self.mode_idx = _MODES.index("ABC")
                    return
                if kp.debounced_press("YEQ", 0.12, now):
                    self._tap_ctrl_char("l")
                    self._release_all_held()
                    self._repeat_key = None
                    self.mode_idx = _MODES.index("ABC")
                    return

            left_now = kp.is_down("2ND")
            right_now = kp.is_down("ALPHA")
            if self.dpy is not None:
                changed = False
                if left_now != self._left_down:
                    fake_input(self.dpy, X.ButtonPress if left_now else X.ButtonRelease, 1)
                    self._left_down = left_now
                    changed = True
                if right_now != self._right_down:
                    fake_input(self.dpy, X.ButtonPress if right_now else X.ButtonRelease, 3)
                    self._right_down = right_now
                    changed = True
                if kp.just_pressed("ADD"):
                    fake_input(self.dpy, X.ButtonPress, 4)
                    fake_input(self.dpy, X.ButtonRelease, 4)
                    changed = True
                if kp.just_pressed("SUB"):
                    fake_input(self.dpy, X.ButtonPress, 5)
                    fake_input(self.dpy, X.ButtonRelease, 5)
                    changed = True
                if changed:
                    self.dpy.sync()
            else:
                if left_now and not self._left_down:
                    self._run_xdotool("mousedown", "1")
                    self._left_down = True
                elif not left_now and self._left_down:
                    self._run_xdotool("mouseup", "1")
                    self._left_down = False
                if kp.just_pressed("ADD"):
                    self._run_xdotool("click", "4")
                if kp.just_pressed("SUB"):
                    self._run_xdotool("click", "5")

            held: List[str] = []
            if self.app_profile != "browser" and kp.is_down("ENTER"):
                held.append("Return")
            if kp.is_down("CLEAR"):
                held.append("Escape")
            if kp.is_down("DEL"):
                held.append("BackSpace")
            self._sync_held_keysyms(held)
            return

        if self.mode in ("ABC", "123"):
            shifted = kp.is_down("2ND")
            if kp.debounced_press("ALPHA", 0.12, now):
                self.mode_idx = _MODES.index("123" if self.mode == "ABC" else "ABC")
                self.num_mode = self.mode == "123"
                self._repeat_key = None
            cmap = TI_NUM_CHAR_MAP if (self.mode == "123" or self.num_mode) else TI_ALPHA_CHAR_MAP

            if kp.debounced_press("CLEAR", 0.12, now):
                if self.app_profile == "terminal":
                    self._tap_ctrl_char("c")
                else:
                    self._tap_keysym("Escape")
                    if self.app_profile == "browser":
                        self.mode_idx = _MODES.index("MOUSE")
                return

            if self.app_profile == "browser" and kp.debounced_press("ENTER", 0.12, now):
                self._tap_keysym("Return")
                self._repeat_key = None
                self.mode_idx = _MODES.index("MOUSE")
                return

            special_taps = [
                ("ENTER", "Return"),
                ("DEL", "BackSpace"),
                ("WINDOW", "Tab"),
                ("UP", "Up"),
                ("DOWN", "Down"),
                ("LEFT", "Left"),
                ("RIGHT", "Right"),
            ]
            for ti_name, ksym_name in special_taps:
                if kp.debounced_press(ti_name, 0.075, now):
                    self._tap_keysym(ksym_name)
                    self._repeat_key = f"K:{ksym_name}"
                    self._repeat_next_t = now + 0.35

            for ti_name, (low_ch, hi_ch) in cmap.items():
                if kp.debounced_press(ti_name, 0.075, now):
                    ch = hi_ch if shifted else low_ch
                    self._tap_char(ch)
                    self._repeat_key = f"C:{ti_name}"
                    self._repeat_next_t = now + 0.35

            if self._repeat_key:
                tag, val = self._repeat_key.split(":", 1)
                still_held = False
                if tag == "K":
                    ti_match = next((t for t, ks in special_taps if ks == val), None)
                    still_held = ti_match is not None and kp.is_down(ti_match)
                    if still_held and now >= self._repeat_next_t:
                        self._tap_keysym(val)
                        self._repeat_next_t = now + 0.08
                elif tag == "C":
                    still_held = kp.is_down(val) and (val in cmap)
                    if still_held and now >= self._repeat_next_t:
                        low_ch, hi_ch = cmap[val]
                        self._tap_char(hi_ch if shifted else low_ch)
                        self._repeat_next_t = now + 0.08
                if not still_held:
                    self._repeat_key = None
            return

        desired: List[str] = []
        game_map = [
            ("UP", "Up"),
            ("DOWN", "Down"),
            ("LEFT", "Left"),
            ("RIGHT", "Right"),
            ("ENTER", "Return"),
            ("CLEAR", "Escape"),
            ("DEL", "BackSpace"),
            ("WINDOW", "Tab"),
            ("YEQ", "Control_L"),
            ("ZOOM", "space"),
            ("TRACE", "y"),
            ("2ND", "z"),
            ("ALPHA", "x"),
            ("STO", "F1"),
            ("LN", "F2"),
            ("LOG", "c"),
            ("0", "0"),
            ("1", "1"),
            ("2", "2"),
            ("3", "3"),
            ("4", "4"),
            ("5", "5"),
            ("6", "6"),
            ("7", "7"),
            ("8", "8"),
            ("9", "9"),
        ]
        for ti_name, ksym_name in game_map:
            if kp.is_down(ti_name):
                desired.append(ksym_name)
        self._sync_held_keysyms(desired)


def _hdmi_kms_connected() -> bool:
    for p in glob.glob("/sys/class/drm/card*-*/status"):
        try:
            with open(p, "r", encoding="utf-8", errors="ignore") as fp:
                if fp.read().strip() == "connected":
                    return True
        except OSError:
            pass
    return False


def _xwrapper_allows_nonroot() -> bool:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        return True
    try:
        with open("/etc/X11/Xwrapper.config", "r", encoding="utf-8", errors="ignore") as fp:
            txt = fp.read().replace(" ", "")
        return "allowed_users=anybody" in txt
    except OSError:
        return False


def _can_use_gpu_xorg() -> bool:
    has_xorg = shutil.which("Xorg") is not None or os.path.exists("/usr/lib/xorg/Xorg")
    return has_xorg and _hdmi_kms_connected() and _xwrapper_allows_nonroot()


def _mask_byte_idx(mask: int, default: int) -> int:
    if mask == 0xFF0000:
        return 2
    if mask == 0x00FF00:
        return 1
    if mask == 0x0000FF:
        return 0
    if mask == 0xFF000000:
        return 3
    return default


def _extract_scaled_rgb(
    px: np.ndarray,
    src_w: int,
    src_h: int,
    r_idx: int,
    g_idx: int,
    b_idx: int,
    res_mode: str,
    buf_cache: Dict[Tuple[int, int], np.ndarray],
) -> np.ndarray:
    target_w, target_h = res_dims(res_mode)
    px_src = px if (src_w, src_h) == (target_w, target_h) else scale_array_to_res(px, res_mode)

    out = buf_cache.get((target_h, target_w))
    if out is None:
        out = np.empty((target_h, target_w, 3), dtype=np.uint8)
        buf_cache[(target_h, target_w)] = out
    out[:, :, 0] = px_src[:, :, r_idx]
    out[:, :, 1] = px_src[:, :, g_idx]
    out[:, :, 2] = px_src[:, :, b_idx]
    return out


class _XImage(ctypes.Structure):
    _fields_ = [
        ("width", ctypes.c_int),
        ("height", ctypes.c_int),
        ("xoffset", ctypes.c_int),
        ("format", ctypes.c_int),
        ("data", ctypes.c_void_p),
        ("byte_order", ctypes.c_int),
        ("bitmap_unit", ctypes.c_int),
        ("bitmap_bit_order", ctypes.c_int),
        ("bitmap_pad", ctypes.c_int),
        ("depth", ctypes.c_int),
        ("bytes_per_line", ctypes.c_int),
        ("bits_per_pixel", ctypes.c_int),
        ("red_mask", ctypes.c_ulong),
        ("green_mask", ctypes.c_ulong),
        ("blue_mask", ctypes.c_ulong),
    ]


class _XShmSegmentInfo(ctypes.Structure):
    _fields_ = [
        ("shmseg", ctypes.c_ulong),
        ("shmid", ctypes.c_int),
        ("shmaddr", ctypes.c_void_p),
        ("readOnly", ctypes.c_int),
    ]


_XERR_FUNC = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
_XERR_CB = _XERR_FUNC(lambda dpy, ev: 0)


class X11FastReader:
    """Thread-dedicated ctypes MIT-SHM / XGetImage capture for KMS Xorg sessions."""

    def __init__(self, display_str: str, width: int, height: int) -> None:
        lib_path = ctypes.util.find_library("X11") or "libX11.so.6"
        self._x11 = ctypes.CDLL(lib_path)
        self._x11.XInitThreads.argtypes = []
        self._x11.XInitThreads.restype = ctypes.c_int
        self._x11.XInitThreads()
        self._x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self._x11.XOpenDisplay.restype = ctypes.c_void_p
        self._x11.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        self._x11.XDefaultRootWindow.restype = ctypes.c_ulong
        self._x11.XDefaultVisual.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._x11.XDefaultVisual.restype = ctypes.c_void_p
        self._x11.XDefaultDepth.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._x11.XDefaultDepth.restype = ctypes.c_int
        self._x11.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        self._x11.XSync.restype = ctypes.c_int
        self._x11.XGetImage.argtypes = [
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.c_ulong,
            ctypes.c_int,
        ]
        self._x11.XGetImage.restype = ctypes.POINTER(_XImage)
        self._x11.XDestroyImage.argtypes = [ctypes.POINTER(_XImage)]
        self._x11.XDestroyImage.restype = ctypes.c_int
        self._x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self._x11.XCloseDisplay.restype = ctypes.c_int
        self._x11.XSetErrorHandler.argtypes = [_XERR_FUNC]
        self._x11.XSetErrorHandler.restype = ctypes.c_void_p
        self._x11.XSetErrorHandler(_XERR_CB)

        self.dpy = self._x11.XOpenDisplay(display_str.encode("ascii"))
        if not self.dpy:
            raise RuntimeError(f"XOpenDisplay({display_str}) failed")
        self.root = int(self._x11.XDefaultRootWindow(self.dpy))
        self.width = width
        self.height = height
        self._target_win: Optional[int] = None
        self._prev_bytes = b""
        self._buf_cache: Dict[Tuple[int, int], np.ndarray] = {}

        self._shm_ok = False
        self._shm_fails = 0
        self._xext = None
        self._libc = None
        self._shminfo: Optional[_XShmSegmentInfo] = None
        self._shm_img = None
        self._shm_sz = 0
        self._init_shm()

    def _init_shm(self) -> None:
        try:
            xext_path = ctypes.util.find_library("Xext") or "libXext.so.6"
            xext = ctypes.CDLL(xext_path)
            libc = ctypes.CDLL(None)
            xext.XShmQueryExtension.argtypes = [ctypes.c_void_p]
            xext.XShmQueryExtension.restype = ctypes.c_int
            if not xext.XShmQueryExtension(self.dpy):
                return

            xext.XShmCreateImage.argtypes = [
                ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_int,
                ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo), ctypes.c_uint, ctypes.c_uint,
            ]
            xext.XShmCreateImage.restype = ctypes.POINTER(_XImage)
            xext.XShmAttach.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)]
            xext.XShmAttach.restype = ctypes.c_int
            xext.XShmDetach.argtypes = [ctypes.c_void_p, ctypes.POINTER(_XShmSegmentInfo)]
            xext.XShmDetach.restype = ctypes.c_int
            xext.XShmGetImage.argtypes = [
                ctypes.c_void_p, ctypes.c_ulong, ctypes.POINTER(_XImage),
                ctypes.c_int, ctypes.c_int, ctypes.c_ulong,
            ]
            xext.XShmGetImage.restype = ctypes.c_int

            libc.shmget.argtypes = [ctypes.c_int, ctypes.c_size_t, ctypes.c_int]
            libc.shmget.restype = ctypes.c_int
            libc.shmat.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_int]
            libc.shmat.restype = ctypes.c_void_p
            libc.shmdt.argtypes = [ctypes.c_void_p]
            libc.shmdt.restype = ctypes.c_int
            libc.shmctl.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_void_p]
            libc.shmctl.restype = ctypes.c_int

            shminfo = _XShmSegmentInfo()
            visual = self._x11.XDefaultVisual(self.dpy, 0)
            depth = self._x11.XDefaultDepth(self.dpy, 0)
            ximg = xext.XShmCreateImage(
                self.dpy, visual, depth, 2, None, ctypes.byref(shminfo), self.width, self.height
            )
            if not ximg:
                return
            sz = int(ximg.contents.bytes_per_line) * int(ximg.contents.height)
            if sz <= 0:
                self._x11.XDestroyImage(ximg)
                return
            shmid = libc.shmget(0, sz, 0o600 | 0o1000)
            if shmid < 0:
                self._x11.XDestroyImage(ximg)
                return
            addr = libc.shmat(shmid, None, 0)
            if not addr or addr == ctypes.c_void_p(-1).value:
                libc.shmctl(shmid, 0, None)
                self._x11.XDestroyImage(ximg)
                return
            shminfo.shmid = shmid
            shminfo.shmaddr = addr
            shminfo.readOnly = 0
            ximg.contents.data = addr
            if not xext.XShmAttach(self.dpy, ctypes.byref(shminfo)):
                libc.shmdt(addr)
                libc.shmctl(shmid, 0, None)
                ximg.contents.data = None
                self._x11.XDestroyImage(ximg)
                return
            self._x11.XSync(self.dpy, 0)
            libc.shmctl(shmid, 0, None)
            self._xext = xext
            self._libc = libc
            self._shminfo = shminfo
            self._shm_img = ximg
            self._shm_sz = sz
            self._shm_ok = True
        except Exception:
            self._shm_ok = False

    def set_target_window(self, win_id: Optional[int]) -> None:
        self._target_win = win_id

    def _decode_ximage(self, img: _XImage, raw: bytes, res_mode: str) -> Optional[np.ndarray]:
        stride = int(img.bytes_per_line)
        bpp = int(img.bits_per_pixel)
        if bpp == 32 and stride >= self.width * 4:
            r_idx = _mask_byte_idx(img.red_mask, default=2)
            g_idx = _mask_byte_idx(img.green_mask, default=1)
            b_idx = _mask_byte_idx(img.blue_mask, default=0)
            buf = np.frombuffer(raw, dtype=np.uint8).reshape(self.height, stride)
            px = buf[:, : self.width * 4].reshape(self.height, self.width, 4)
            return _extract_scaled_rgb(
                px, self.width, self.height, r_idx, g_idx, b_idx, res_mode, self._buf_cache
            )
        if bpp == 16 and stride >= self.width * 2:
            buf16 = np.frombuffer(raw, dtype=np.uint8).reshape(self.height, stride)
            words = buf16[:, : self.width * 2].view(np.uint16).reshape(self.height, self.width)
            rgba = np.empty((self.height, self.width, 4), dtype=np.uint8)
            rgba[:, :, 0] = ((words >> 11) & 0x1F).astype(np.uint8) << 3
            rgba[:, :, 1] = ((words >> 5) & 0x3F).astype(np.uint8) << 2
            rgba[:, :, 2] = (words & 0x1F).astype(np.uint8) << 3
            return _extract_scaled_rgb(
                rgba, self.width, self.height, 0, 1, 2, res_mode, self._buf_cache
            )
        return None

    def read_rgb(
        self,
        res_mode: str = RES_FULL,
        downsample_2x: bool = False,
        force: bool = False,
    ) -> Optional[np.ndarray]:
        if downsample_2x:
            res_mode = RES_HALF
        if not self.dpy:
            return None

        if self._shm_ok and self._shm_img is not None and self._xext is not None:
            if self._xext.XShmGetImage(self.dpy, self.root, self._shm_img, 0, 0, 0xFFFFFFFF):
                img = self._shm_img.contents
                if img.data and int(img.height) >= self.height:
                    total_bytes = int(img.bytes_per_line) * self.height
                    raw = ctypes.string_at(img.data, total_bytes)
                    if not force and raw == self._prev_bytes:
                        return None
                    self._prev_bytes = raw
                    return self._decode_ximage(img, raw, res_mode)
            else:
                self._shm_fails += 1
                if self._shm_fails >= 3:
                    self._shm_ok = False

        ximg_ptr = self._x11.XGetImage(
            self.dpy, self.root, 0, 0, self.width, self.height, 0xFFFFFFFF, 2
        )
        if not ximg_ptr and self._target_win:
            ximg_ptr = self._x11.XGetImage(
                self.dpy, self._target_win, 0, 0, self.width, self.height, 0xFFFFFFFF, 2
            )
        if not ximg_ptr:
            return None

        try:
            img = ximg_ptr.contents
            if not img.data or int(img.height) < self.height:
                return None
            total_bytes = int(img.bytes_per_line) * self.height
            raw = ctypes.string_at(img.data, total_bytes)
            img_copy = _XImage(
                width=img.width, height=img.height, xoffset=img.xoffset, format=img.format,
                data=None, byte_order=img.byte_order, bitmap_unit=img.bitmap_unit,
                bitmap_bit_order=img.bitmap_bit_order, bitmap_pad=img.bitmap_pad,
                depth=img.depth, bytes_per_line=img.bytes_per_line, bits_per_pixel=img.bits_per_pixel,
                red_mask=img.red_mask, green_mask=img.green_mask, blue_mask=img.blue_mask,
            )
        finally:
            self._x11.XDestroyImage(ximg_ptr)

        if not force and raw == self._prev_bytes:
            return None
        self._prev_bytes = raw
        return self._decode_ximage(img_copy, raw, res_mode)

    def close(self) -> None:
        if getattr(self, "_shm_img", None) is not None:
            try:
                if self._xext is not None and self._shminfo is not None and self.dpy:
                    self._xext.XShmDetach(self.dpy, ctypes.byref(self._shminfo))
                if self._libc is not None and self._shminfo is not None and self._shminfo.shmaddr:
                    self._libc.shmdt(self._shminfo.shmaddr)
                self._shm_img.contents.data = None
                if self._x11 is not None:
                    self._x11.XDestroyImage(self._shm_img)
            except Exception:
                pass
            self._shm_img = None
            self._shm_ok = False
        if getattr(self, "dpy", None):
            try:
                self._x11.XCloseDisplay(self.dpy)
            except Exception:
                pass
            self.dpy = None


class XwdFramebufferReader:
    """Fast memory-mapped XWD reader supporting 320x240, 240x180, and 160x120 output."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.f = open(path, "rb")
        self.size = os.fstat(self.f.fileno()).st_size
        self.mm = mmap.mmap(self.f.fileno(), self.size, access=mmap.ACCESS_READ)

        fields = struct.unpack(">20I", self.mm[:80])
        header_size = fields[0]
        self.width = fields[4]
        self.height = fields[5]
        self.bpp = fields[11]
        self.bytes_per_line = fields[12]
        self.red_mask = fields[14]
        self.green_mask = fields[15]
        self.blue_mask = fields[16]
        ncolors = fields[19]

        expected_offset = header_size + (ncolors * 12)
        payload_bytes = self.height * self.bytes_per_line
        self.pixel_offset = (self.size - payload_bytes) if self.size >= payload_bytes else expected_offset
        self._payload_end = self.pixel_offset + payload_bytes

        self.r_idx = _mask_byte_idx(self.red_mask, default=2)
        self.g_idx = _mask_byte_idx(self.green_mask, default=1)
        self.b_idx = _mask_byte_idx(self.blue_mask, default=0)
        self._fb_u8: Optional[np.ndarray] = np.frombuffer(
            self.mm, dtype=np.uint8, count=payload_bytes, offset=self.pixel_offset
        )
        self._px_view = (
            self._fb_u8.reshape(self.height, self.bytes_per_line)[:, : self.width * 4]
            .reshape(self.height, self.width, 4)
        )
        self._prev_u8 = np.empty_like(self._fb_u8)
        self._has_prev = False
        self._buf_cache: Dict[Tuple[int, int], np.ndarray] = {}

    def read_rgb(
        self,
        res_mode: str = RES_FULL,
        downsample_2x: bool = False,
        force: bool = False,
    ) -> Optional[np.ndarray]:
        if downsample_2x:
            res_mode = RES_HALF

        if self._fb_u8 is None:
            return None
        if not force and self._has_prev and np.array_equal(self._fb_u8, self._prev_u8):
            return None
        np.copyto(self._prev_u8, self._fb_u8)
        self._has_prev = True

        return _extract_scaled_rgb(
            self._px_view,
            self.width,
            self.height,
            self.r_idx,
            self.g_idx,
            self.b_idx,
            res_mode,
            self._buf_cache,
        )

    def close(self) -> None:
        self._px_view = None
        self._fb_u8 = None
        try:
            self.mm.close()
        except Exception:
            pass
        try:
            self.f.close()
        except Exception:
            pass


def _overlay_cursor(rgb: np.ndarray, x: int, y: int) -> None:
    pattern = [
        "X.......",
        "XX......",
        "XOX.....",
        "XOOX....",
        "XOOOX...",
        "XOOOOX..",
        "XOOXXX..",
        "XOX.....",
        "XX......",
    ]
    h, w, _ = rgb.shape
    for dy, row in enumerate(pattern):
        py = y + dy
        if py >= h:
            break
        for dx, ch in enumerate(row):
            px = x + dx
            if px >= w:
                break
            if ch == "X":
                rgb[py, px] = (0, 0, 0)
            elif ch == "O":
                rgb[py, px] = (255, 255, 255)


_TINY_GLYPHS: Dict[str, Tuple[str, ...]] = {
    "G": ("0111", "1000", "1011", "1001", "0111"),
    "A": ("0110", "1001", "1111", "1001", "1001"),
    "M": ("1001", "1111", "1111", "1001", "1001"),
    "E": ("1111", "1000", "1110", "1000", "1111"),
    "B": ("1110", "1001", "1110", "1001", "1110"),
    "C": ("0111", "1000", "1000", "1000", "0111"),
    "a": ("0000", "0110", "0011", "1011", "0111"),
    "b": ("1000", "1110", "1001", "1001", "1110"),
    "c": ("0000", "0111", "1000", "1000", "0111"),
    "O": ("0110", "1001", "1001", "1001", "0110"),
    "U": ("1001", "1001", "1001", "1001", "0110"),
    "S": ("0111", "1000", "0110", "0001", "1110"),
    "0": ("0110", "1001", "1001", "1001", "0110"),
    "1": ("0100", "1100", "0100", "0100", "1110"),
    "2": ("1110", "0001", "0110", "1000", "1111"),
    "3": ("1110", "0001", "0110", "0001", "1110"),
    "4": ("1001", "1001", "1111", "0001", "0001"),
    "5": ("1111", "1000", "1110", "0001", "1110"),
    "6": ("0111", "1000", "1111", "1001", "0110"),
    "7": ("1111", "0001", "0010", "0100", "0100"),
    "8": ("0110", "1001", "0110", "1001", "0110"),
    "9": ("0110", "1001", "0111", "0001", "1110"),
    "x": ("0000", "1001", "0110", "0110", "1001"),
}


def _overlay_mode_badge(
    rgb: np.ndarray, mode: str, shifted: bool, res_mode: str, num_mode: bool = False
) -> None:
    h, w, _ = rgb.shape
    is_num = mode == "123" or (mode == "ABC" and num_mode)
    if w < 120:
        if mode in ("ABC", "123"):
            mchar = "1" if is_num else ("A" if shifted else "a")
        else:
            mchar = "M" if mode == "MOUSE" else "G"
        label = mchar + res_short_tag(res_mode)
    else:
        if mode in ("ABC", "123"):
            label = "123" if is_num else ("ABC" if shifted else "abc")
        else:
            label = mode
        if res_mode != RES_FULL:
            label = label + res_short_tag(res_mode)
    box_w = len(label) * 5 + 4
    box_h = 9
    x0 = w - box_w - 2
    y0 = h - box_h - 2
    if x0 < 0 or y0 < 0:
        return
    bg = (38, 96, 155) if is_num else ((25, 115, 75) if mode == "ABC" else ((45, 95, 165) if mode == "MOUSE" else (35, 42, 62)))
    rgb[y0 : y0 + box_h, x0 : x0 + box_w] = bg
    cx = x0 + 2
    cy = y0 + 2
    for ch in label:
        glyph = _TINY_GLYPHS.get(ch)
        if glyph:
            for ry, rbits in enumerate(glyph):
                for rx, bit in enumerate(rbits):
                    if bit == "1":
                        rgb[cy + ry, cx + rx] = (255, 255, 255)
        cx += 5


def _capture_worker(
    stop_ev: threading.Event,
    reader: object,
    state_lock: threading.Lock,
    state_dict: dict,
    frame_ready: threading.Event,
) -> None:
    """Continuously samples X11 + quantizes (adaptive or LUT) while USB sends previous frame."""
    pal_session: Optional[AdaptivePaletteSession] = (
        AdaptivePaletteSession() if state_dict.get("adaptive_palette") else None
    )
    while not stop_ev.is_set():
        with state_lock:
            res_mode = state_dict["res_mode"]
            use_dither = state_dict["dither"]
            force = state_dict["force_capture"]
            overlay_sig = state_dict["overlay_sig"]
            mode = state_dict["mode"]
            shifted = state_dict["shifted"]
            num_mode = bool(state_dict.get("num_mode", False))
            cx = state_dict["cx"]
            cy = state_dict["cy"]
            fb_w = state_dict["fb_w"]
            fb_h = state_dict["fb_h"]
            state_dict["force_capture"] = False

        rgb = reader.read_rgb(res_mode=res_mode, force=force)
        if rgb is not None:
            frame = rgb.copy()
            out_h, out_w, _ = frame.shape
            if mode == "MOUSE":
                sx = (cx * out_w) // fb_w
                sy = (cy * out_h) // fb_h
                _overlay_cursor(frame, sx, sy)
            _overlay_mode_badge(frame, mode, shifted, res_mode, num_mode=num_mode)
            new_pal = None
            if pal_session is not None:
                indexed, new_pal = pal_session.quantize(frame, dither=use_dither, force_fresh=force)
            else:
                indexed = rgb_to_indexed(frame, dither=use_dither)

            with state_lock:
                state_dict["latest_indexed"] = indexed
                state_dict["latest_res_mode"] = res_mode
                state_dict["latest_force"] = state_dict["latest_force"] or force or (new_pal is not None)
                if new_pal is not None:
                    state_dict["pending_pal"] = new_pal
                if pal_session is not None and (new_pal is not None or state_dict["pending_pal"] is not None):
                    pal_session.palette_sent = True
                state_dict["last_pushed_sig"] = overlay_sig
                state_dict["has_frame"] = True
            frame_ready.set()
            time.sleep(0.001)
        else:
            time.sleep(0.004)


def _try_start_gpu_xorg(
    fb_width: int, fb_height: int
) -> Optional[Tuple[str, subprocess.Popen[bytes], X11FastReader]]:
    """Try launching KMS hardware-accelerated Xorg + libX11 capture; None if unavailable."""
    if not _can_use_gpu_xorg():
        return None
    xorg_bin = shutil.which("Xorg") or "/usr/lib/xorg/Xorg"
    dnum = next((n for n in range(1, 8) if not os.path.exists(f"/tmp/.X11-unix/X{n}")), 1)
    dstr = f":{dnum}"
    sock = f"/tmp/.X11-unix/X{dnum}"

    candidates: List[List[str]] = [
        [xorg_bin, dstr, "vt7", "-keeptty", "-nolisten", "tcp", "-noreset"],
    ]
    if shutil.which("sudo") is not None:
        candidates.append(
            ["sudo", "-n", xorg_bin, dstr, "vt7", "-keeptty", "-nolisten", "tcp", "-noreset"]
        )

    for cmd in candidates:
        xorg_log = None
        proc = None
        try:
            xorg_log = open("/tmp/pibrain_xorg.log", "w", encoding="utf-8", errors="replace")
            proc = subprocess.Popen(cmd, stdout=xorg_log, stderr=subprocess.STDOUT)
            for _ in range(30):
                if proc.poll() is not None:
                    break
                if os.path.exists(sock):
                    reader = X11FastReader(dstr, fb_width, fb_height)
                    if reader.read_rgb(force=True) is not None:
                        return dstr, proc, reader
                    reader.close()
                    break
                time.sleep(0.1)
        except Exception:
            pass
        finally:
            if xorg_log is not None:
                try:
                    xorg_log.close()
                except Exception:
                    pass
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
    return None


class _GpuRetryRequired(RuntimeError):
    """Raised when GPU Xorg or GL app fails early so session falls back cleanly to Xvfb."""


def _run_display_session(
    link: CalcLink,
    command: List[str],
    display_num: int,
    half_res: bool,
    res_mode: Optional[str],
    fb_res: Tuple[int, int],
    dither: bool,
    with_openbox: bool,
    start_mode: str,
    app_profile: str,
    prefer_gpu: bool,
    adaptive_palette: bool,
    extra_env: Optional[Dict[str, str]] = None,
) -> None:
    fb_width, fb_height = fb_res
    fb_dir = f"/tmp/pibrain_fb_{display_num}"
    screen_file = os.path.join(fb_dir, "Xvfb_screen0")
    log_file = "/tmp/pibrain_app.log"

    if res_mode is None:
        res_mode = RES_HALF if half_res else RES_FULL

    wm_proc: Optional[subprocess.Popen[bytes]] = None
    app_proc: Optional[subprocess.Popen[bytes]] = None
    display_proc: Optional[subprocess.Popen[bytes]] = None
    reader: Optional[object] = None
    input_bridge: Optional[XTestInputBridge] = None
    log_fp = None
    stop_ev = threading.Event()
    cap_thread: Optional[threading.Thread] = None
    using_gpu = False

    try:
        gpu_res = _try_start_gpu_xorg(fb_width, fb_height) if prefer_gpu else None
        if gpu_res is not None:
            display_str, display_proc, reader = gpu_res
            using_gpu = True
        else:
            if shutil.which("Xvfb") is None:
                raise RuntimeError("Xvfb is not installed. Run bash /boot/firmware/pibrain/setup_pi.sh.")
            os.makedirs(fb_dir, exist_ok=True)
            if os.path.exists(screen_file):
                try:
                    os.remove(screen_file)
                except OSError:
                    pass
            display_str = f":{display_num}"
            display_proc = subprocess.Popen(
                [
                    "Xvfb",
                    display_str,
                    "-screen",
                    "0",
                    f"{fb_width}x{fb_height}x24",
                    "-fbdir",
                    fb_dir,
                    "-nolisten",
                    "tcp",
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            for _ in range(50):
                if os.path.exists(screen_file) and os.path.getsize(screen_file) > 1000:
                    break
                if display_proc.poll() is not None:
                    raise RuntimeError("Xvfb exited unexpectedly.")
                time.sleep(0.05)

        if shutil.which("setxkbmap"):
            subprocess.run(
                ["setxkbmap", "-display", display_str, "-layout", "us"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )

        env = os.environ.copy()
        env["DISPLAY"] = display_str
        env["PATH"] = f"/usr/games:{env.get('PATH', '/usr/bin:/bin')}"

        if with_openbox and shutil.which("openbox"):
            wm_proc = subprocess.Popen(
                ["openbox"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            time.sleep(0.3)

        app_env = env.copy()
        if extra_env:
            app_env.update(extra_env)
        app_env.setdefault("SDL_VIDEODRIVER", "x11")
        if using_gpu:
            app_env["PIBRAIN_GPU_ACTIVE"] = "1"
            app_env.pop("LIBGL_ALWAYS_SOFTWARE", None)
        else:
            app_env.setdefault("SDL_RENDER_DRIVER", "software")
            app_env.setdefault("LIBGL_ALWAYS_SOFTWARE", "1")

        log_fp = open(log_file, "w", encoding="utf-8", errors="replace")
        log_fp.write(f"[pi-brain] display={display_str} using_gpu={using_gpu} fb={fb_width}x{fb_height} res={res_mode}\n")
        log_fp.flush()
        app_proc = subprocess.Popen(
            command,
            env=app_env,
            stdout=log_fp,
            stderr=subprocess.STDOUT,
            preexec_fn=os.setsid if hasattr(os, "setsid") else None,
        )

        input_bridge = XTestInputBridge(
            display_str, fb_width, fb_height, app_profile=app_profile
        )
        if start_mode in _MODES:
            input_bridge.mode_idx = _MODES.index(start_mode)

        if reader is None:
            reader = XwdFramebufferReader(screen_file)
        link.prev_frame = None
        cur_res = res_mode if res_mode in _RES_CYCLE else RES_FULL
        use_dither = dither

        res_choices = [
            m for m in _RES_CYCLE if res_dims(m)[0] <= fb_width and res_dims(m)[1] <= fb_height
        ] or [RES_HALF]
        if cur_res not in res_choices:
            cur_res = res_choices[0]

        state_lock = threading.Lock()
        frame_ready = threading.Event()
        shared = {
            "res_mode": cur_res,
            "dither": use_dither,
            "adaptive_palette": adaptive_palette,
            "force_capture": True,
            "overlay_sig": (-1, -1, input_bridge.mode, False, cur_res),
            "mode": input_bridge.mode,
            "shifted": False,
            "cx": input_bridge.cursor_x,
            "cy": input_bridge.cursor_y,
            "fb_w": fb_width,
            "fb_h": fb_height,
            "latest_indexed": None,
            "latest_res_mode": cur_res,
            "latest_force": True,
            "pending_pal": None,
            "last_pushed_sig": None,
            "has_frame": False,
        }
        cap_thread = threading.Thread(
            target=_capture_worker,
            args=(stop_ev, reader, state_lock, shared, frame_ready),
            daemon=True,
        )
        cap_thread.start()

        exit_hold_start: Optional[float] = None
        start_t = time.monotonic()
        focused_once = False
        next_win_check = 1.6

        while link.connected:
            if using_gpu and display_proc is not None and display_proc.poll() is not None:
                raise _GpuRetryRequired("Xorg exited")

            rc = app_proc.poll()
            if rc is not None:
                if rc != 0 and (time.monotonic() - start_t) < 6.0:
                    log_fp.flush()
                    tail = ""
                    try:
                        with open(log_file, "r", encoding="utf-8", errors="replace") as rf:
                            lines = [ln.strip() for ln in rf.readlines() if ln.strip()]
                            tail = lines[-1] if lines else ""
                    except OSError:
                        pass
                    if using_gpu:
                        raise _GpuRetryRequired(tail or f"GPU app exit {rc}")
                    raise RuntimeError(f"Exit code {rc}: {tail or 'App failed to start'}")
                break

            elapsed = time.monotonic() - start_t
            if using_gpu and elapsed >= 15.0:
                with state_lock:
                    got_first = shared["has_frame"]
                if not got_first:
                    raise _GpuRetryRequired("No GPU frames captured")
            if not focused_once and elapsed >= 0.4:
                win_id = input_bridge.focus_top_window(move_origin=(using_gpu or not with_openbox))
                if using_gpu and win_id and hasattr(reader, "set_target_window"):
                    reader.set_target_window(win_id)
                focused_once = True
            elif using_gpu and elapsed >= next_win_check:
                win_id = input_bridge.focus_top_window(move_origin=True)
                if win_id and hasattr(reader, "set_target_window"):
                    reader.set_target_window(win_id)
                next_win_check += 1.0 if elapsed < 8.0 else 3.0

            if input_bridge.mode not in ("ABC", "123"):
                if link.keypad.just_pressed("STAT"):
                    cur_res = res_choices[(res_choices.index(cur_res) + 1) % len(res_choices)]
                    with state_lock:
                        shared["res_mode"] = cur_res
                        shared["force_capture"] = True
                        shared["latest_force"] = True
                if link.keypad.just_pressed("TAN"):
                    use_dither = not use_dither
                    with state_lock:
                        shared["dither"] = use_dither
                        shared["force_capture"] = True

            overlay_sig = (
                input_bridge.cursor_x if input_bridge.mode == "MOUSE" else -1,
                input_bridge.cursor_y if input_bridge.mode == "MOUSE" else -1,
                input_bridge.mode,
                link.keypad.is_down("2ND"),
                input_bridge.num_mode,
                cur_res,
            )
            with state_lock:
                shared["overlay_sig"] = overlay_sig
                shared["mode"] = input_bridge.mode
                shared["shifted"] = link.keypad.is_down("2ND")
                shared["num_mode"] = input_bridge.num_mode
                shared["cx"] = input_bridge.cursor_x
                shared["cy"] = input_bridge.cursor_y
                if overlay_sig != shared["last_pushed_sig"]:
                    shared["force_capture"] = True

            if frame_ready.wait(timeout=0.012):
                frame_ready.clear()
                with state_lock:
                    idx_img = shared["latest_indexed"]
                    send_mode = shared["latest_res_mode"]
                    send_force = shared["latest_force"]
                    pending_pal = shared["pending_pal"]
                    shared["latest_indexed"] = None
                    shared["latest_force"] = False
                    shared["pending_pal"] = None
                if idx_img is not None:
                    if not link.send_prequantized(
                        idx_img,
                        palette_rgb=pending_pal,
                        res_mode=send_mode,
                        force_full=send_force,
                        manage_fixed_palette=not adaptive_palette,
                        allow_global_override=False,
                    ):
                        if pending_pal is not None:
                            with state_lock:
                                if shared["pending_pal"] is None:
                                    shared["pending_pal"] = pending_pal
                                shared["latest_force"] = True
                        break
            else:
                link.poll_input()

            input_bridge.update(link)
            link.keypad.consume_edges()

            if link.keypad.is_down("GRAPH") and link.keypad.is_down("CLEAR"):
                if exit_hold_start is None:
                    exit_hold_start = time.monotonic()
                elif time.monotonic() - exit_hold_start >= 0.45:
                    break
            else:
                exit_hold_start = None
    finally:
        stop_ev.set()
        if cap_thread is not None:
            cap_thread.join(timeout=1.0)
        if input_bridge is not None:
            input_bridge.close()
        if reader is not None:
            reader.close()
        if log_fp is not None:
            try:
                log_fp.close()
            except Exception:
                pass
        for proc in (app_proc, wm_proc, display_proc):
            if proc is not None and proc.poll() is None:
                try:
                    if hasattr(os, "killpg") and proc is app_proc:
                        os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                    else:
                        proc.terminate()
                    proc.wait(timeout=1.5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass


def run_in_xvfb(
    link: CalcLink,
    command: List[str],
    display_num: int = 99,
    half_res: bool = False,
    res_mode: Optional[str] = None,
    fb_res: Tuple[int, int] = (LCD_WIDTH, LCD_HEIGHT),
    dither: bool = False,
    with_openbox: bool = False,
    start_mode: str = "GAME",
    app_profile: str = "game",
    prefer_gpu: bool = False,
    adaptive_palette: Optional[bool] = None,
    extra_env: Optional[Dict[str, str]] = None,
) -> None:
    """
    Launch GPU Xorg (if prefer_gpu=True & ready, auto-falling back to Xvfb on failure)
    and overlap framebuffer capture + quantization with USB transmission.
    """
    if adaptive_palette is None:
        adaptive_palette = (app_profile == "game")
    eff_res = effective_res_mode(link, res_mode or (RES_HALF if half_res else RES_FULL))

    if prefer_gpu:
        try:
            _run_display_session(
                link=link,
                command=command,
                display_num=display_num,
                half_res=half_res,
                res_mode=eff_res,
                fb_res=fb_res,
                dither=dither,
                with_openbox=with_openbox,
                start_mode=start_mode,
                app_profile=app_profile,
                prefer_gpu=True,
                adaptive_palette=adaptive_palette,
                extra_env=extra_env,
            )
            return
        except _GpuRetryRequired as exc:
            print(f"[pi-brain] GPU session fallback -> Xvfb ({exc})")
            link.prev_frame = None
            link.keypad.consume_edges()

    _run_display_session(
        link=link,
        command=command,
        display_num=display_num,
        half_res=half_res,
        res_mode=eff_res,
        fb_res=fb_res,
        dither=dither,
        with_openbox=with_openbox,
        start_mode=start_mode,
        app_profile=app_profile,
        prefer_gpu=False,
        adaptive_palette=adaptive_palette,
        extra_env=extra_env,
    )
