"""
Easy Interactive Wi-Fi Configuration Tool for Pi-Brain OS.
Features:
  - Live nearby SSID scan with signal meter, security badge, and saved status
  - Seamless password & hidden SSID input via abc / ABC / 123 / SYM keypad + visibility toggle
  - Uses pibrain-admin-helper cleanly with NetworkManager + power_save off hardening
  - Non-blocking background scan/connect so USB link never freezes
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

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
    run_text_prompt,
)


class WifiBackend:
    """Backend adapter delegating privileged Wi-Fi commands to pibrain-admin-helper."""

    def status(self) -> Dict[str, Any]:
        return run_admin_json(["wifi-status"], timeout=6.0)

    def scan(self) -> Dict[str, Any]:
        return run_admin_json(["wifi-scan"], timeout=18.0)

    def connect(self, ssid: str, password: Optional[str] = None, hidden: bool = False) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"ssid": ssid, "hidden": bool(hidden)}
        if password is not None:
            payload["password"] = password
        return run_admin_json(["wifi-connect"], payload=payload, timeout=30.0)

    def forget(self, ssid: str, uuid: str = "") -> Dict[str, Any]:
        return run_admin_json(["wifi-forget"], payload={"ssid": ssid, "uuid": uuid}, timeout=10.0)

    def toggle_radio(self, turn_on: bool) -> Dict[str, Any]:
        return run_admin_json(["wifi-toggle", "on" if turn_on else "off"], timeout=8.0)

    def quickfix(self) -> Dict[str, Any]:
        return run_admin_json(["wifi-quickfix"], timeout=22.0)


def _draw_signal_bars(d: ImageDraw.ImageDraw, x0: int, y_bottom: int, signal: int) -> None:
    level = 4 if signal >= 75 else (3 if signal >= 52 else (2 if signal >= 30 else (1 if signal > 0 else 0)))
    col_on = (85, 235, 145) if level >= 3 else ((245, 200, 70) if level == 2 else (240, 85, 85))
    for i in range(4):
        bx = x0 + i * 4
        bh = 3 + i * 3
        d.rectangle([bx, y_bottom - bh, bx + 2, y_bottom], fill=col_on if i < level else (45, 55, 78))


def _build_rows(status: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    nets = list(status.get("networks") or ())
    seen = set()
    for net in nets:
        ssid = str(net.get("ssid") or "").strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        rows.append(
            {
                "kind": "net",
                "ssid": ssid,
                "signal": int(net.get("signal") or 0),
                "security": str(net.get("security") or "OPEN"),
                "in_use": bool(net.get("in_use")),
                "saved": bool(net.get("saved")),
                "uuid": str(net.get("uuid") or ""),
            }
        )

    for prof in status.get("saved_profiles") or ():
        ssid = str(prof.get("ssid") or prof.get("name") or "").strip()
        if not ssid or ssid in seen:
            continue
        seen.add(ssid)
        rows.append(
            {
                "kind": "net",
                "ssid": ssid,
                "signal": 0,
                "security": "SAVED",
                "in_use": bool(prof.get("active")),
                "saved": True,
                "uuid": str(prof.get("uuid") or ""),
            }
        )

    radio_on = status.get("radio", "on") != "off"
    rows.append({"kind": "hidden", "ssid": "+ Hidden / Manual SSID"})
    rows.append({"kind": "quickfix", "ssid": "Quick-Fix & Reconnect Wi-Fi"})
    rows.append({"kind": "toggle", "ssid": f"Wi-Fi Radio: {'Turn OFF' if radio_on else 'Turn ON'}"})
    return rows


def render_wifi_screen(
    status: Dict[str, Any],
    rows: List[Dict[str, Any]],
    selected: int,
    scroll: int,
    busy_msg: str,
    notice: str,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    conn_ssid = str(status.get("connected_ssid") or "")
    ip_str = str(status.get("ip") or "")
    radio = str(status.get("radio") or "unknown")
    ps = str(status.get("power_save") or "?")
    sig = int(status.get("signal") or 0)

    clk = current_clock_str()
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = pibos_backdrop(tw, th).copy()
        arr[:7, :] = PIBOS_HDR
        mc = max(10, (tw - 2) // 4)
        hdr = f"WIFI:{conn_ssid[:8] if conn_ssid else clk}"
        draw_tiny_text(arr, 1, 1, hdr[:mc], PIBOS_ACCENT)
        st_ln = busy_msg if busy_msg else (f"IP:{ip_str or 'none'} PS:{ps}")
        draw_tiny_text(arr, 1, 9, st_ln[:mc], (255, 225, 130) if busy_msg else PIBOS_MUTED)
        top_y = 16
        vis = max(1, (th - top_y - 8) // 7)
        first = max(0, min(max(0, len(rows) - vis), selected - vis // 2))
        for slot in range(vis):
            idx = first + slot
            if idx >= len(rows):
                break
            r = rows[idx]
            ry = top_y + slot * 7
            is_sel = idx == selected
            if is_sel:
                arr[ry : ry + 6, :] = PIBOS_CARD_SEL
            prefix = "*" if r.get("in_use") else (">" if is_sel else " ")
            lbl = f"{prefix}{r['ssid']}"
            col = PIBOS_GLOW if r.get("in_use") else ((248, 255, 250) if is_sel else PIBOS_MUTED)
            draw_tiny_text(arr, 1, ry + 1, lbl[:mc], col)
        arr[th - 7 :, :] = PIBOS_HDR
        ftr = notice if notice else "[ENT]SEL [ALPHA]SCAN"
        draw_tiny_text(arr, 1, th - 6, ftr[:mc], (250, 225, 130) if notice else PIBOS_ACCENT)
        return arr

    img = Image.fromarray(pibos_backdrop(LCD_WIDTH, LCD_HEIGHT).copy(), mode="RGB")
    d = ImageDraw.Draw(img)

    # Header + Clock
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=PIBOS_HDR)
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=PIBOS_ACCENT, width=1)
    d.text((8, 5), "PIBos WI-FI", font=FONT_LG, fill=PIBOS_GLOW)

    if busy_msg:
        pill_col, pill_txt = (145, 95, 26), "BUSY..."
    elif radio == "off":
        pill_col, pill_txt = (145, 42, 42), "OFF"
    elif conn_ssid and ip_str:
        pill_col, pill_txt = (24, 118, 70), "ONLINE"
    elif conn_ssid:
        pill_col, pill_txt = (128, 95, 28), "LINKING"
    else:
        pill_col, pill_txt = (90, 52, 42), "OFFLINE"
    d.rectangle([188, 4, 266, 20], fill=pill_col)
    d.text((195, 6), pill_txt[:10], font=FONT_SM, fill=(255, 255, 255))
    d.text((274, 6), clk, font=FONT_MD, fill=PIBOS_GLOW)

    # Status Card
    d.rounded_rectangle([8, 29, LCD_WIDTH - 9, 60], radius=4, fill=PIBOS_CARD, outline=PIBOS_BORDER)
    if busy_msg:
        d.text((14, 38), busy_msg[:44], font=FONT_MD, fill=(255, 226, 130))
    elif conn_ssid:
        d.text((14, 32), f"SSID: {conn_ssid[:24]} ({sig}%)", font=FONT_MD, fill=PIBOS_ACCENT)
        d.text((14, 46), f"IP: {ip_str or 'DHCP...'}   |   PowerSave: {ps}", font=FONT_SM, fill=PIBOS_MUTED)
    else:
        d.text((14, 32), f"Not Connected  |  Radio: {radio.upper()}", font=FONT_MD, fill=(255, 200, 150))
        d.text((14, 46), "Select Wi-Fi below or press [ALPHA] to Rescan", font=FONT_SM, fill=PIBOS_MUTED)

    # List rows
    list_top = 66
    row_h = 28
    for slot in range(5):
        idx = scroll + slot
        if idx >= len(rows):
            break
        r = rows[idx]
        y0 = list_top + slot * row_h
        y1 = y0 + row_h - 3
        is_sel = idx == selected
        in_use = bool(r.get("in_use"))
        bg = PIBOS_CARD_SEL if is_sel else ((14, 46, 32) if in_use else PIBOS_CARD)
        outline = PIBOS_GLOW if is_sel else (PIBOS_ACCENT if in_use else PIBOS_BORDER)
        d.rounded_rectangle([8, y0, LCD_WIDTH - 9, y1], radius=3, fill=bg, outline=outline)

        if r["kind"] == "net":
            _draw_signal_bars(d, 14, y0 + 18, int(r["signal"]))
            mark = "*" if in_use else ("+" if r.get("saved") else " ")
            d.text((34, y0 + 2), f"{mark} {r['ssid'][:22]}", font=FONT_MD, fill=(248, 255, 250))
            sec = str(r.get("security") or "OPEN").replace("WPA1 ", "")[:10]
            tag = "ACTIVE" if in_use else ("SAVED" if r.get("saved") else sec)
            tag_col = PIBOS_GLOW if in_use else (PIBOS_ACCENT if r.get("saved") else PIBOS_MUTED)
            d.text((228, y0 + 6), f"{tag[:9]} {r['signal']:>2}%", font=FONT_SM, fill=tag_col)
        else:
            d.text((16, y0 + 6), r["ssid"][:36], font=FONT_MD, fill=(245, 228, 175))

    d.rectangle([0, 214, LCD_WIDTH - 1, 239], fill=PIBOS_HDR)
    d.line([0, 214, LCD_WIDTH - 1, 214], fill=PIBOS_BORDER, width=1)
    foot = notice if notice else "[ENTER]Connect  [ALPHA/Y=]Scan  [DEL]Forget  [CLR]Back"
    d.text((6, 222), foot[:54], font=FONT_SM, fill=(255, 225, 125) if notice else PIBOS_MUTED)

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _render_saved_action_modal(ssid: str, in_use: bool, cursor: int, res_mode: str = RES_FULL) -> np.ndarray:
    opts = (
        ["Reconnect Now", "Enter New Password", "Forget Network", "Cancel"]
        if in_use
        else ["Connect (Saved Pass)", "Enter New Password", "Forget Network", "Cancel"]
    )
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), (12, 16, 28), dtype=np.uint8)
        arr[:7, :] = (24, 42, 72)
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, ssid[:mc], (130, 240, 200))
        for idx, opt in enumerate(opts):
            ry = 9 + idx * 7
            if ry + 5 > th - 7:
                break
            if idx == cursor:
                arr[ry : ry + 6, :] = (40, 96, 132)
            draw_tiny_text(arr, 1, ry + 1, f"{'>' if idx == cursor else ' '}{opt}"[:mc], (255, 255, 255))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
    d = ImageDraw.Draw(img)
    d.rectangle([16, 24, LCD_WIDTH - 17, LCD_HEIGHT - 25], fill=(20, 28, 48), outline=(72, 185, 245))
    d.text((26, 34), f"Network: {ssid[:24]}", font=FONT_LG, fill=(130, 235, 255))
    for idx, opt in enumerate(opts):
        ry = 68 + idx * 30
        is_sel = idx == cursor
        d.rectangle(
            [28, ry, LCD_WIDTH - 29, ry + 24],
            fill=(40, 94, 130) if is_sel else (24, 33, 54),
            outline=(110, 230, 255) if is_sel else (46, 60, 88),
        )
        d.text((38, ry + 6), f"{'>' if is_sel else ' '} {opt}", font=FONT_MD, fill=(255, 255, 255))
    d.text((28, 196), "[ENTER] Confirm   [ANNUL/CLEAR] Back", font=FONT_SM, fill=(235, 215, 130))
    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _choose_saved_action(link: CalcLink, ssid: str, in_use: bool) -> str:
    cursor = 0
    actions = ["connect", "password", "forget", "cancel"]
    dirty = True
    while link.connected:
        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = _render_saved_action_modal(ssid, in_use, cursor, res_mode=ui_res)
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=True, for_ui=True):
                return "cancel"
            dirty = False
        else:
            if not link.poll_input() and not link.connected:
                return "cancel"
        kp = link.keypad
        now = time.monotonic()
        if kp.debounced_press("CLEAR", 0.12, now):
            kp.consume_edges()
            return "cancel"
        if kp.debounced_press("UP", 0.08, now):
            cursor = (cursor - 1) % len(actions)
            dirty = True
        elif kp.debounced_press("DOWN", 0.08, now):
            cursor = (cursor + 1) % len(actions)
            dirty = True
        elif kp.debounced_press("ENTER", 0.14, now) or kp.debounced_press("2ND", 0.14, now):
            kp.consume_edges()
            return actions[cursor]
        kp.consume_edges()
        time.sleep(0.015)
    return "cancel"


def run_wifi_app(link: CalcLink, backend: Optional[WifiBackend] = None) -> None:
    """Interactive Wi-Fi configuration tool supporting full abc/ABC/123/SYM entry."""
    be = backend or WifiBackend()
    link.keypad.consume_edges()

    status: Dict[str, Any] = be.status()
    rows = _build_rows(status)
    selected = 0
    scroll = 0
    notice = str(status.get("error") or "")
    busy_msg = ""
    dirty = True
    force_next = True

    worker_lock = threading.Lock()
    worker_busy = False
    worker_result: Optional[Tuple[str, Dict[str, Any]]] = None

    def start_async(label: str, fn: Callable[[], Dict[str, Any]], tag: str) -> None:
        nonlocal worker_busy, busy_msg, notice, dirty
        if worker_busy:
            return
        worker_busy = True
        busy_msg = label
        notice = ""
        dirty = True

        def _bg() -> None:
            nonlocal worker_busy, worker_result
            try:
                res = fn()
            except Exception as exc:
                res = {"ok": False, "error": str(exc)[:140]}
            with worker_lock:
                worker_result = (tag, res)
                worker_busy = False

        threading.Thread(target=_bg, daemon=True).start()

    # Kick off immediate live Wi-Fi scan on open
    start_async("Scanning nearby Wi-Fi...", be.scan, "scan")

    while link.connected:
        done_res: Optional[Tuple[str, Dict[str, Any]]] = None
        with worker_lock:
            if worker_result is not None:
                done_res = worker_result
                worker_result = None

        if done_res is not None:
            tag, res = done_res
            busy_msg = ""
            if res.get("networks") is not None or res.get("radio") is not None:
                # Merge cleanly while retaining scanned network list across status updates
                prev_nets = status.get("networks")
                status = dict(res)
                if "networks" not in status and prev_nets is not None:
                    status["networks"] = prev_nets
                rows = _build_rows(status)
                selected = min(selected, max(0, len(rows) - 1))
            if not res.get("ok", True):
                notice = str(res.get("error") or f"{tag} failed")
            elif res.get("message"):
                notice = str(res["message"])
            elif tag == "scan":
                cnt = len(status.get("networks") or ())
                notice = f"Found {cnt} Wi-Fi network(s)"
            dirty = True

        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_wifi_screen(status, rows, selected, scroll, busy_msg, notice, res_mode=ui_res)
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

        if not worker_busy:
            if kp.debounced_press("DOWN", 0.08, now):
                selected = (selected + 1) % max(1, len(rows))
                notice = ""
                dirty = True
            elif kp.debounced_press("UP", 0.08, now):
                selected = (selected - 1) % max(1, len(rows))
                notice = ""
                dirty = True
            elif kp.debounced_press("ALPHA", 0.15, now) or kp.debounced_press("YEQ", 0.15, now):
                start_async("Scanning nearby Wi-Fi...", be.scan, "scan")
            elif kp.debounced_press("DEL", 0.15, now) and rows:
                cur = rows[selected]
                if cur["kind"] == "net" and cur.get("saved"):
                    ssid_f = cur["ssid"]
                    uuid_f = cur.get("uuid", "")
                    start_async(
                        f"Forgetting {ssid_f[:18]}...",
                        lambda s=ssid_f, u=uuid_f: {**be.forget(s, u), **be.scan()},
                        "forget",
                    )
            elif (kp.debounced_press("ENTER", 0.15, now) or kp.debounced_press("2ND", 0.15, now)) and rows:
                cur = rows[selected]
                kp.consume_edges()
                kind = cur["kind"]
                if kind == "toggle":
                    turn_on = status.get("radio", "on") == "off"
                    start_async(
                        f"Turning Wi-Fi {'ON' if turn_on else 'OFF'}...",
                        lambda on=turn_on: (be.toggle_radio(on) if not on else be.scan()),
                        "toggle",
                    )
                elif kind == "quickfix":
                    start_async("Fixing & reconnecting Wi-Fi...", be.quickfix, "quickfix")
                elif kind == "hidden":
                    ssid_in = run_text_prompt(
                        link,
                        "HIDDEN WI-FI SSID",
                        "Enter exact Wi-Fi name ([ALPHA] abc/ABC/123/SYM)",
                        max_len=32,
                        accent=(64, 175, 245),
                    )
                    if ssid_in and ssid_in.strip():
                        pwd_in = run_text_prompt(
                            link,
                            "WI-FI PASSWORD",
                            f"SSID: {ssid_in.strip()} (empty = Open)",
                            max_len=63,
                            allow_mask=True,
                            initial_masked=False,
                            accent=(64, 175, 245),
                        )
                        if pwd_in is not None:
                            s_val, p_val = ssid_in.strip(), pwd_in
                            start_async(
                                f"Connecting to {s_val[:18]}...",
                                lambda s=s_val, p=p_val: be.connect(s, password=p, hidden=True),
                                "connect",
                            )
                    dirty = True
                    force_next = True
                elif kind == "net":
                    ssid = cur["ssid"]
                    sec = str(cur.get("security") or "OPEN").upper()
                    is_open = sec in ("OPEN", "--", "NONE", "")
                    if cur.get("saved") or cur.get("in_use"):
                        act = _choose_saved_action(link, ssid, bool(cur.get("in_use")))
                        if act == "connect":
                            start_async(f"Connecting to {ssid[:18]}...", lambda s=ssid: be.connect(s), "connect")
                        elif act == "forget":
                            u_val = cur.get("uuid", "")
                            start_async(
                                f"Forgetting {ssid[:18]}...",
                                lambda s=ssid, u=u_val: {**be.forget(s, u), **be.scan()},
                                "forget",
                            )
                        elif act == "password":
                            pwd_in = run_text_prompt(
                                link,
                                "WI-FI PASSWORD",
                                f"Network: {ssid} ([ALPHA] 123/SYM, [MODE] Hide)",
                                max_len=63,
                                allow_mask=True,
                                initial_masked=False,
                                accent=(64, 175, 245),
                            )
                            if pwd_in is not None:
                                start_async(
                                    f"Connecting to {ssid[:18]}...",
                                    lambda s=ssid, p=pwd_in: be.connect(s, password=p),
                                    "connect",
                                )
                    elif is_open:
                        start_async(f"Connecting to {ssid[:18]}...", lambda s=ssid: be.connect(s, password=""), "connect")
                    else:
                        pwd_in = run_text_prompt(
                            link,
                            "WI-FI PASSWORD",
                            f"Network: {ssid} ([ALPHA] 123/SYM, [MODE] Hide)",
                            max_len=63,
                            allow_mask=True,
                            initial_masked=False,
                            accent=(64, 175, 245),
                        )
                        if pwd_in is not None:
                            start_async(
                                f"Connecting to {ssid[:18]}...",
                                lambda s=ssid, p=pwd_in: be.connect(s, password=p),
                                "connect",
                            )
                    dirty = True
                    force_next = True

        if selected < scroll:
            scroll = selected
        elif selected >= scroll + 5:
            scroll = selected - 4

        kp.consume_edges()
        time.sleep(0.015)
