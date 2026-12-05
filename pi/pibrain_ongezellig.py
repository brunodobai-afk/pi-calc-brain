"""
Dedicated Ongezellig Menu & 320x240 @ 60 FPS Player for Pi-Brain OS.
Reads pre-encoded 320x240 @ 60fps MP4, chapters, and subtitle tracks from microSD/bootfs.
"""

from __future__ import annotations

import json
import os
import time
from typing import Dict, List, Optional, Tuple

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
from pibrain_youtube import (
    FONT_LG,
    FONT_MD,
    FONT_SM,
    VideoItem,
    _draw_status,
    _fmt_time,
    ensure_ffmpeg_for_playback,
    find_ytdlp,
    play_video_stream,
    search_videos,
)

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
MEDIA_FILENAME = "ongezellig_320x240_60fps.mp4"
CHAPTERS_FILENAME = "ongezellig_chapters.json"
SUBS_FILENAME = "ongezellig_subs.json"

DEFAULT_CHAPTERS: List[Dict[str, object]] = [
    {"title": "Full Ongezellig (All Parts)", "start_s": 0.0, "dur_s": 0},
]


def _media_search_dirs() -> List[str]:
    home = os.path.expanduser("~")
    return [
        os.path.join(SCRIPT_DIR, "media"),
        "/opt/pibos/media",
        "/boot/firmware/pibos/media",
        "/opt/pibrain/media",
        "/boot/firmware/pibrain/media",
        os.path.join(home, "pibos_games"),
        os.path.join(home, "pi_videos"),
        os.path.join(home, "pi_games"),
    ]


def find_ongezellig_media() -> Tuple[Optional[str], Optional[str], Optional[str]]:
    """Returns (mp4_path, chapters_path, subs_path) if present on Pi/bootfs."""
    mp4_path: Optional[str] = None
    chap_path: Optional[str] = None
    subs_path: Optional[str] = None
    for d in _media_search_dirs():
        cand_mp4 = os.path.join(d, MEDIA_FILENAME)
        if mp4_path is None and os.path.isfile(cand_mp4):
            mp4_path = cand_mp4
        cand_chap = os.path.join(d, CHAPTERS_FILENAME)
        if chap_path is None and os.path.isfile(cand_chap):
            chap_path = cand_chap
        cand_subs = os.path.join(d, SUBS_FILENAME)
        if subs_path is None and os.path.isfile(cand_subs):
            subs_path = cand_subs
    return mp4_path, chap_path, subs_path


def load_chapters(chap_path: Optional[str]) -> List[Dict[str, object]]:
    if chap_path and os.path.isfile(chap_path):
        try:
            with open(chap_path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
            if isinstance(data, list) and data:
                return [c for c in data if isinstance(c, dict) and "title" in c]
        except Exception:
            pass
    return list(DEFAULT_CHAPTERS)


def load_subtitles(subs_path: Optional[str]) -> Dict[str, List[Tuple[float, float, str]]]:
    tracks: Dict[str, List[Tuple[float, float, str]]] = {}
    if subs_path and os.path.isfile(subs_path):
        try:
            with open(subs_path, "r", encoding="utf-8") as fp:
                raw = json.load(fp)
            if isinstance(raw, dict):
                for lang, items in raw.items():
                    if not isinstance(items, list):
                        continue
                    parsed: List[Tuple[float, float, str]] = []
                    for row in items:
                        if isinstance(row, (list, tuple)) and len(row) >= 3:
                            parsed.append((float(row[0]), float(row[1]), str(row[2])))
                    if parsed:
                        tracks[str(lang).upper()] = parsed
        except Exception:
            pass
    return tracks


def render_ongezellig_menu(
    chapters: List[Dict[str, object]],
    selected: int,
    scroll: int,
    sub_lang: str,
    target_fps: int,
    audio_on: bool,
    media_ok: bool,
    status_msg: str,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), (18, 16, 24), dtype=np.uint8)
        arr[:7, :] = (66, 34, 18)
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, f"ONGEZELLIG {target_fps}F"[:mc], (255, 225, 175))
        info = f"SUB:{sub_lang} AUD:{'ON' if audio_on else 'OFF'}"
        draw_tiny_text(arr, 1, 9, info[:mc], (155, 235, 195))
        top_y = 16
        vis = max(1, (th - top_y - 8) // 7)
        first = max(0, min(len(chapters) - vis, selected - vis // 2))
        for slot in range(vis):
            idx = first + slot
            if idx >= len(chapters):
                break
            ch = chapters[idx]
            ry = top_y + slot * 7
            is_sel = idx == selected
            if is_sel:
                arr[ry : ry + 6, :] = (92, 48, 22)
            mark = ">" if is_sel else " "
            draw_tiny_text(arr, 1, ry + 1, f"{mark}{ch['title']}"[:mc], (255, 255, 255) if is_sel else (225, 215, 200))
        arr[th - 7 :, :] = (24, 22, 32)
        ftr = status_msg if status_msg else "[ENT]PLAY [MODE]SUB"
        draw_tiny_text(arr, 1, th - 6, ftr[:mc], (255, 220, 120))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (18, 16, 24))
    d = ImageDraw.Draw(img)

    # Dedicated Studio Massa warm orange header + Live Clock
    clk = current_clock_str()
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(62, 30, 16))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=(245, 145, 55), width=1)
    d.text((8, 5), "ONGEZELLIG", font=FONT_LG, fill=(255, 238, 210))

    d.rectangle([114, 4, 198, 20], fill=(38, 56, 86))
    d.text((119, 6), f"320x240 {target_fps}F", font=FONT_SM, fill=(175, 235, 255))

    badge_col = (28, 108, 66) if media_ok else (130, 72, 24)
    d.rectangle([203, 4, 266, 20], fill=badge_col)
    d.text((208, 6), "SD OK" if media_ok else "STREAM", font=FONT_SM, fill=(255, 255, 255))
    d.text((274, 6), clk, font=FONT_MD, fill=(255, 238, 210))

    # Quick settings bar
    d.rectangle([8, 29, LCD_WIDTH - 9, 51], fill=(28, 24, 36), outline=(115, 72, 42))
    aud_txt = "AUDIO:ON" if audio_on else "AUDIO:OFF"
    d.text((14, 34), f"SUBS: {sub_lang:<4}  |  {aud_txt}  |  FPS: {target_fps}", font=FONT_MD, fill=(255, 226, 175))

    list_top = 56
    row_h = 30
    for slot in range(5):
        idx = scroll + slot
        if idx >= len(chapters):
            break
        ch = chapters[idx]
        y0 = list_top + slot * row_h
        y1 = y0 + row_h - 3
        is_sel = idx == selected
        d.rectangle(
            [8, y0, LCD_WIDTH - 9, y1],
            fill=(82, 42, 22) if is_sel else (24, 22, 32),
            outline=(245, 150, 62) if is_sel else (50, 44, 62),
        )
        prefix = ">" if is_sel else " "
        title = str(ch.get("title", "Episode"))
        d.text((12, y0 + 2), f"{prefix} {title[:36]}", font=FONT_MD, fill=(255, 255, 255))
        st_s = float(ch.get("start_s", 0.0) or 0.0)
        dur_s = int(ch.get("dur_s", 0) or 0)
        sub = f"Start {_fmt_time(st_s)} | Length {_fmt_time(dur_s)}" if dur_s > 0 else "320x240 @ 60 FPS MP4"
        d.text((22, y0 + 15), sub[:42], font=FONT_SM, fill=(230, 205, 175))

    d.rectangle([0, 212, LCD_WIDTH - 1, 239], fill=(22, 20, 30))
    d.line([0, 212, LCD_WIDTH - 1, 212], fill=(78, 56, 44), width=1)
    foot = status_msg if status_msg else "[ENT]Play [MODE]Subs [Y=]Audio [STAT]FPS [ANNUL]Back"
    d.text((6, 220), foot[:52], font=FONT_SM, fill=(255, 220, 120) if status_msg else (200, 195, 210))

    arr = np.array(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def run_ongezellig_menu(link: CalcLink) -> None:
    """Interactive dedicated Ongezellig menu launching 320x240 @ 60 FPS playback."""
    link.keypad.consume_edges()
    mp4_path, chap_path, subs_path = find_ongezellig_media()
    chapters = load_chapters(chap_path)
    sub_tracks = load_subtitles(subs_path)

    sub_choices = [lang for lang in ("EN", "IT", "NL") if lang in sub_tracks]
    for extra_lang in sorted(sub_tracks.keys()):
        if extra_lang not in sub_choices:
            sub_choices.append(extra_lang)
    sub_choices.append("OFF")

    sub_idx = 0
    target_fps = 60
    audio_on = True
    selected = 0
    scroll = 0
    status_msg = ""
    dirty = True
    force_next = True

    while link.connected:
        media_ok = bool(mp4_path and os.path.isfile(mp4_path))
        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = render_ongezellig_menu(
                chapters=chapters,
                selected=selected,
                scroll=scroll,
                sub_lang=sub_choices[sub_idx],
                target_fps=target_fps,
                audio_on=audio_on,
                media_ok=media_ok,
                status_msg=status_msg,
                res_mode=ui_res,
            )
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
        elif kp.debounced_press("DOWN", 0.08, now):
            selected = (selected + 1) % len(chapters)
            status_msg = ""
            dirty = True
        elif kp.debounced_press("UP", 0.08, now):
            selected = (selected - 1) % len(chapters)
            status_msg = ""
            dirty = True
        elif kp.debounced_press("MODE", 0.15, now) or kp.debounced_press("ALPHA", 0.15, now):
            sub_idx = (sub_idx + 1) % len(sub_choices)
            status_msg = f"Subtitles: {sub_choices[sub_idx]}"
            dirty = True
        elif kp.debounced_press("YEQ", 0.15, now):
            audio_on = not audio_on
            status_msg = f"Pi Audio: {'ON' if audio_on else 'OFF'}"
            dirty = True
        elif kp.debounced_press("STAT", 0.15, now):
            target_fps = 30 if target_fps == 60 else 60
            status_msg = f"Target FPS: {target_fps}"
            dirty = True
        elif kp.debounced_press("ENTER", 0.15, now) or kp.debounced_press("2ND", 0.15, now):
            kp.consume_edges()
            ffmpeg_bin = ensure_ffmpeg_for_playback(link)
            if not ffmpeg_bin:
                dirty = True
                force_next = True
                continue
            if media_ok and mp4_path is not None:
                ch = chapters[selected]
                total_dur = int(chapters[0].get("dur_s", 0) or ch.get("dur_s", 0) or 0)
                st_s = float(ch.get("start_s", 0.0) or 0.0)
                lang_key = sub_choices[sub_idx]
                events = sub_tracks.get(lang_key, []) if lang_key != "OFF" else []
                item = VideoItem(
                    title=str(ch.get("title", "Ongezellig")),
                    channel="Studio Massa (SD)",
                    duration_s=total_dur,
                    provider="LOCAL",
                    video_id=mp4_path,
                )
                play_video_stream(
                    link,
                    item,
                    ytdlp=None,
                    ffmpeg_bin=ffmpeg_bin,
                    default_res=RES_FULL,
                    target_fps=target_fps,
                    initial_seek_s=st_s,
                    subtitle_events=events,
                    show_subs=(lang_key != "OFF"),
                    enable_audio=audio_on,
                )
            else:
                _draw_status(
                    link,
                    "Offline File Missing",
                    [
                        f"{MEDIA_FILENAME} not on SD.",
                        "Searching YouTube for Ongezellig...",
                    ],
                    wait_key=False,
                )
                ytdlp = find_ytdlp()
                found, err = search_videos("Ongezellig Studio Massa", ytdlp, source_mode="YT", max_results=4)
                if found:
                    play_video_stream(
                        link,
                        found[0],
                        ytdlp=ytdlp,
                        ffmpeg_bin=ffmpeg_bin,
                        default_res=RES_FULL,
                        target_fps=target_fps,
                        enable_audio=audio_on,
                    )
                else:
                    status_msg = err or "Missing local MP4 & offline"
            dirty = True
            force_next = True

        if selected < scroll:
            scroll = selected
        elif selected >= scroll + 5:
            scroll = selected - 4

        kp.consume_edges()
        time.sleep(0.015)
