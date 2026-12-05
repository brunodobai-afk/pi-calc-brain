"""
Native Pi-Brain Video & YouTube Streamer (yt-dlp + Invidious + Archive.org + ffmpeg -> CalcLink)
Features:
  - Opens immediately with Quick Picks & search bar (never exits silently on missing tools)
  - Avoids apt lock collisions: waits cleanly for pibrain-tools-install or fetches static arm64 ffmpeg
  - Multi-provider search ([MODE] cycles AUTO -> YOUTUBE -> ARCHIVE.ORG):
      1) YouTube via yt-dlp + dynamic healthy Invidious mirrors
      2) Internet Archive (archive.org MP4s - zero anti-bot blocking!)
  - Live [STAT] resolution cycling across 64x48..320x240 (192x144 default, or Global Res)
  - Live [TAN] smooth Floyd-Steinberg dither toggle (OFF by default: crystal-clear adaptive palette)
"""

from __future__ import annotations

import bisect
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import textwrap
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pibrain_protocol import (
    AdaptivePaletteSession,
    CalcLink,
    LCD_HEIGHT,
    LCD_WIDTH,
    RES_FIVE,
    RES_FULL,
    RES_ORDER,
    TI_ALPHA_CHAR_MAP,
    draw_tiny_text,
    effective_res_mode,
    res_dims,
    res_short_tag,
    scale_array_to_res,
)

YTDLP_ZIPAPP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"
FFMPEG_ARM64_STATIC_URL = "https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-arm64-static.tar.xz"
STATIC_INVIDIOUS_MIRRORS = (
    "https://inv.nadeko.net",
    "https://invidious.nerdvpn.de",
    "https://invidious.tiekoetter.com",
    "https://yewtu.be",
)

SOURCE_MODES = ("AUTO", "YT", "ARCHIVE")

QUICK_PICKS: List[Tuple[str, str, str]] = [
    ("Bad Apple (YouTube)", "bad apple", "YT"),
    ("Doom Gameplay (YouTube)", "doom gameplay", "YT"),
    ("Big Buck Bunny (Archive)", "big buck bunny", "ARCHIVE"),
    ("NASA Moon Landing (Archive)", "apollo 11 moon walk", "ARCHIVE"),
    ("Classic Cartoon (Archive)", "fleischer superman", "ARCHIVE"),
    ("Lofi Beats (YouTube)", "lofi hip hop", "YT"),
    ("Retro 80s Arcade (Archive)", "arcade classic", "ARCHIVE"),
    ("Funny Cats (YouTube)", "funny cats short", "YT"),
]


def _load_fonts() -> Tuple[ImageFont.ImageFont, ImageFont.ImageFont, ImageFont.ImageFont]:
    for path in (
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf",
        "C:/Windows/Fonts/consola.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ):
        if os.path.exists(path):
            try:
                return (
                    ImageFont.truetype(path, 13),
                    ImageFont.truetype(path, 11),
                    ImageFont.truetype(path, 9),
                )
            except Exception:
                pass
    d = ImageFont.load_default()
    return d, d, d


FONT_LG, FONT_MD, FONT_SM = _load_fonts()


@dataclass
class VideoItem:
    title: str
    channel: str
    duration_s: int
    provider: str = "YT"  # "YT" or "ARCHIVE"
    video_id: str = ""
    search_query: str = ""


def _fmt_time(sec: float) -> str:
    s = max(0, int(sec))
    m, r = divmod(s, 60)
    h, m = divmod(m, 60)
    if h > 0:
        return f"{h}:{m:02d}:{r:02d}"
    return f"{m}:{r:02d}"


def find_ytdlp() -> Optional[str]:
    for cand in (
        shutil.which("yt-dlp"),
        os.path.expanduser("~/.local/bin/yt-dlp"),
        "/usr/local/bin/yt-dlp",
        "/usr/bin/yt-dlp",
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def find_ffmpeg() -> Optional[str]:
    for cand in (
        shutil.which("ffmpeg"),
        os.path.expanduser("~/.local/bin/ffmpeg"),
        "/usr/bin/ffmpeg",
        "/usr/local/bin/ffmpeg",
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _bg_installer_active() -> bool:
    if os.name == "nt" or shutil.which("systemctl") is None:
        return False
    try:
        rc = subprocess.run(
            ["systemctl", "is-active", "--quiet", "pibrain-tools-install"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=1.5,
            check=False,
        ).returncode
        return rc == 0
    except Exception:
        return False


def _draw_status(link: CalcLink, title: str, lines: List[str], wait_key: bool = False) -> None:
    ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
    tw, th = res_dims(ui_res)
    if tw < 240:
        arr = np.full((th, tw, 3), (12, 16, 28), dtype=np.uint8)
        arr[:7, :] = (42, 18, 28)
        mc = max(10, (tw - 2) // 4)
        draw_tiny_text(arr, 1, 1, title[:mc], (255, 130, 145))
        y = 9
        for ln in lines:
            wrapped = textwrap.wrap(ln, width=mc) if ln else [""]
            for sub in wrapped:
                if y + 6 > th - 8:
                    break
                draw_tiny_text(arr, 1, y, sub, (235, 242, 255))
                y += 6
        if wait_key:
            arr[th - 7 :, :] = (20, 26, 42)
            draw_tiny_text(arr, 1, th - 6, "[ENT/CLR] BACK"[:mc], (255, 225, 120))
        link.keypad.consume_edges()
        link.send_frame_rgb(arr, res_mode=ui_res, force_full=True, for_ui=True)
    else:
        img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 28))
        d = ImageDraw.Draw(img)
        d.rectangle([8, 10, LCD_WIDTH - 9, LCD_HEIGHT - 11], fill=(22, 28, 46), outline=(235, 70, 90))
        d.text((18, 20), title[:28], font=FONT_LG, fill=(255, 110, 125))
        y = 48
        for ln in lines:
            wrapped = textwrap.wrap(ln, width=44) if ln else [""]
            for sub in wrapped:
                if y > 195:
                    break
                d.text((18, y), sub, font=FONT_SM, fill=(235, 242, 255))
                y += 15
        if wait_key:
            d.text((18, 210), "Press [ENTER] or [ANNUL/CLEAR] to go back", font=FONT_SM, fill=(255, 225, 120))
        link.keypad.consume_edges()
        arr = np.asarray(img, dtype=np.uint8)
        if ui_res != RES_FULL:
            arr = scale_array_to_res(arr, ui_res)
        link.send_frame_rgb(arr, res_mode=ui_res, force_full=True, for_ui=True)

    if wait_key:
        while link.connected:
            link.poll_input()
            kp = link.keypad
            if kp.debounced_press("CLEAR", 0.15) or kp.debounced_press("ENTER", 0.15) or kp.debounced_press("2ND", 0.15):
                kp.consume_edges()
                break
            kp.consume_edges()
            time.sleep(0.02)


def _download_ytdlp_user() -> Optional[str]:
    target = os.path.expanduser("~/.local/bin/yt-dlp")
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        req = urllib.request.Request(YTDLP_ZIPAPP_URL, headers={"User-Agent": "PiBrain/2.8"})
        with urllib.request.urlopen(req, timeout=25) as resp:
            data = resp.read()
        if len(data) > 100000:
            with open(target, "wb") as fp:
                fp.write(data)
            os.chmod(target, 0o755)
            return target
    except Exception:
        pass
    return None


def _download_static_ffmpeg_arm64() -> Optional[str]:
    arch = platform.machine().lower()
    if arch not in ("aarch64", "arm64"):
        return None
    target = os.path.expanduser("~/.local/bin/ffmpeg")
    try:
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with tempfile.TemporaryDirectory() as tmpd:
            arc = os.path.join(tmpd, "ffmpeg.tar.xz")
            req = urllib.request.Request(FFMPEG_ARM64_STATIC_URL, headers={"User-Agent": "PiBrain/2.8"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(arc, "wb") as out:
                shutil.copyfileobj(resp, out)
            with tarfile.open(arc, "r:xz") as tf:
                for mem in tf.getmembers():
                    if mem.isfile() and mem.name.endswith("/ffmpeg"):
                        src_f = tf.extractfile(mem)
                        if src_f is not None:
                            with src_f, open(target, "wb") as dst_f:
                                shutil.copyfileobj(src_f, dst_f)
                            os.chmod(target, 0o755)
                            return target
    except Exception:
        pass
    return None


def ensure_ffmpeg_for_playback(link: CalcLink) -> Optional[str]:
    """Ensure ffmpeg exists without apt-lock failures; never closes silently."""
    ff = find_ffmpeg()
    if ff:
        return ff

    if os.name == "nt":
        _draw_status(
            link,
            "FFmpeg Missing (Windows)",
            ["Run Pi-Brain on your Raspberry Pi 3B to play streams!"],
            wait_key=True,
        )
        return None

    # 1. If boot background installer is already running apt, wait cleanly up to 90s!
    if _bg_installer_active():
        _draw_status(
            link,
            "Installing Video Engine...",
            [
                "Background Pi setup is installing FFmpeg.",
                "Usually finishes in 20-60s on first boot.",
                "",
                "Press [ANNUL/CLEAR] to cancel.",
            ],
            wait_key=False,
        )
        deadline = time.monotonic() + 90.0
        while link.connected and time.monotonic() < deadline:
            ff = find_ffmpeg()
            if ff:
                return ff
            link.poll_input()
            if link.keypad.debounced_press("CLEAR", 0.15):
                link.keypad.consume_edges()
                return None
            link.keypad.consume_edges()
            if not _bg_installer_active():
                break
            time.sleep(0.35)

    ff = find_ffmpeg()
    if ff:
        return ff

    _draw_status(
        link,
        "Setting Up FFmpeg...",
        [
            "Installing FFmpeg for 24fps USB video...",
            "Requires Pi Wi-Fi connection (one-time).",
        ],
        wait_key=False,
    )

    try:
        if subprocess.run(["sudo", "-n", "true"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            subprocess.run(["sudo", "-n", "apt-get", "update"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=30, check=False)
            subprocess.run(
                ["sudo", "-n", "apt-get", "install", "-y", "--no-install-recommends", "ffmpeg"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=90,
                check=False,
            )
            ff = find_ffmpeg()
    except Exception:
        pass

    if not ff:
        ff = _download_static_ffmpeg_arm64()

    if not ff:
        _draw_status(
            link,
            "FFmpeg Install Needed",
            [
                "Could not auto-install ffmpeg yet.",
                "Check Pi Wi-Fi, reboot once, or run in X11 Terminal:",
                "  sudo apt install -y ffmpeg",
            ],
            wait_key=True,
        )
        return None
    return ff


def _http_get_json(url: str, timeout: float = 6.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 PiBrain/2.8"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="replace"))


def _get_invidious_mirrors() -> List[str]:
    mirrors = list(STATIC_INVIDIOUS_MIRRORS)
    try:
        arr = _http_get_json("https://api.invidious.io/instances.json?sort_by=health", timeout=3.5)
        if isinstance(arr, list):
            for entry in arr[:10]:
                if isinstance(entry, list) and len(entry) >= 2 and isinstance(entry[1], dict):
                    info = entry[1]
                    uri = info.get("uri")
                    if uri and info.get("type") == "https" and info.get("api") is True and uri not in mirrors:
                        mirrors.append(uri)
    except Exception:
        pass
    return mirrors


def _search_youtube(query: str, ytdlp: Optional[str], max_results: int = 8) -> Tuple[List[VideoItem], str]:
    q = query.strip()
    if "youtube.com/watch" in q or "youtu.be/" in q:
        return [VideoItem(title=q[:36], channel="Direct URL", duration_s=0, provider="YT", video_id=q)], ""

    if not ytdlp:
        ytdlp = _download_ytdlp_user()

    if ytdlp:
        for extra in ([], ["--extractor-args", "youtube:player_client=android,tv_embedded,web"]):
            try:
                cmd = [
                    ytdlp,
                    "--flat-playlist",
                    "--dump-single-json",
                    "--no-warnings",
                    "--quiet",
                    *extra,
                    f"ytsearch{max_results}:{q}",
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=16, check=False)
                if proc.returncode == 0 and proc.stdout.strip():
                    data = json.loads(proc.stdout)
                    items: List[VideoItem] = []
                    for ent in data.get("entries") or []:
                        vid = ent.get("id") or ent.get("url") or ""
                        if not vid:
                            continue
                        items.append(
                            VideoItem(
                                title=(ent.get("title") or "Untitled").strip(),
                                channel=(ent.get("channel") or ent.get("uploader") or "YouTube").strip(),
                                duration_s=int(ent.get("duration") or 0),
                                provider="YT",
                                video_id=str(vid),
                            )
                        )
                    if items:
                        return items, ""
            except Exception:
                pass

    enc = urllib.parse.quote_plus(q)
    for mirror in _get_invidious_mirrors():
        try:
            arr = _http_get_json(f"{mirror}/api/v1/search?q={enc}&type=video", timeout=5.5)
            items = []
            for ent in arr[:max_results]:
                vid = ent.get("videoId")
                if not vid:
                    continue
                items.append(
                    VideoItem(
                        title=(ent.get("title") or "Untitled").strip(),
                        channel=(ent.get("author") or "Invidious").strip(),
                        duration_s=int(ent.get("lengthSeconds") or 0),
                        provider="YT",
                        video_id=str(vid),
                    )
                )
            if items:
                return items, ""
        except Exception:
            continue

    return [], "YouTube unavailable (try Archive source via [MODE])"


def _search_archive(query: str, max_results: int = 8) -> Tuple[List[VideoItem], str]:
    q = query.strip()
    params = urllib.parse.urlencode(
        {
            "q": f"mediatype:movies AND ({q})",
            "fl[]": ["identifier", "title", "creator"],
            "rows": str(max_results),
            "output": "json",
        },
        doseq=True,
    )
    try:
        data = _http_get_json(f"https://archive.org/advancedsearch.php?{params}", timeout=8.0)
        docs = data.get("response", {}).get("docs") or []
        items: List[VideoItem] = []
        for doc in docs:
            ident = doc.get("identifier")
            if not ident:
                continue
            title = doc.get("title") or ident
            if isinstance(title, list):
                title = title[0] if title else ident
            creator = doc.get("creator") or "Archive.org"
            if isinstance(creator, list):
                creator = creator[0] if creator else "Archive.org"
            items.append(
                VideoItem(
                    title=str(title).strip(),
                    channel=str(creator).strip(),
                    duration_s=0,
                    provider="ARCHIVE",
                    video_id=str(ident),
                )
            )
        if items:
            return items, ""
        return [], "No Archive.org movies matched."
    except Exception:
        return [], "Archive.org offline or unreachable."


def search_videos(
    query: str, ytdlp: Optional[str], source_mode: str = "AUTO", max_results: int = 8
) -> Tuple[List[VideoItem], str]:
    q = query.strip()
    if not q:
        return [], "Empty search query"
    if source_mode == "ARCHIVE":
        return _search_archive(q, max_results=max_results)
    if source_mode == "YT":
        return _search_youtube(q, ytdlp, max_results=max_results)

    items, err = _search_youtube(q, ytdlp, max_results=max_results)
    if items:
        return items, ""
    arc_items, arc_err = _search_archive(q, max_results=max_results)
    if arc_items:
        return arc_items, "YouTube blocked -> showing Archive.org results"
    return [], err or arc_err or "Search failed (check Pi Wi-Fi)."


def _resolve_archive_mp4(identifier: str) -> Tuple[Optional[str], int, str]:
    try:
        files = _http_get_json(f"https://archive.org/metadata/{urllib.parse.quote(identifier)}/files", timeout=8.0)
        if isinstance(files, dict):
            files = files.get("result") or []
        cands: List[Tuple[int, int, str, int]] = []
        for f in files:
            name = str(f.get("name") or "")
            fmt = str(f.get("format") or "")
            if not name.lower().endswith(".mp4") and fmt not in ("MPEG4", "512Kb MPEG4", "H.264", "VBR MP4"):
                continue
            if not name.lower().endswith((".mp4", ".m4v")):
                continue
            size = int(f.get("size") or 999999999)
            dur = int(float(f.get("length") or 0))
            prio = 0 if "512Kb" in fmt else (1 if fmt == "MPEG4" else 2)
            cands.append((prio, size, name, dur))
        if cands:
            cands.sort()
            _, _, fname, dur = cands[0]
            enc_id = urllib.parse.quote(identifier)
            enc_file = urllib.parse.quote(fname, safe="/")
            return f"https://archive.org/download/{enc_id}/{enc_file}", dur, ""
        return None, 0, "No MP4 stream in this Archive item."
    except Exception:
        return None, 0, "Archive metadata failed."


def resolve_stream_url(
    item: VideoItem, ytdlp: Optional[str]
) -> Tuple[Optional[str], int, str]:
    """Resolve a direct low-res progressive stream URL for Local MP4, YouTube, or Archive.org."""
    if item.provider == "LOCAL" or (item.video_id and os.path.isfile(item.video_id)):
        if os.path.isfile(item.video_id):
            return item.video_id, item.duration_s, ""
        return None, 0, "Local video file not found."
    if item.provider == "ARCHIVE":
        return _resolve_archive_mp4(item.video_id)

    video_id = item.video_id
    target = video_id if "://" in video_id else f"https://www.youtube.com/watch?v={video_id}"
    fmt = "18/best[height<=360][vcodec!=none][acodec!=none]/best[height<=480][ext=mp4]/worst[vcodec!=none]/best"

    if not ytdlp:
        ytdlp = find_ytdlp() or _download_ytdlp_user()

    if ytdlp:
        for extra in ([], ["--extractor-args", "youtube:player_client=android,tv_embedded,web"]):
            try:
                cmd = [ytdlp, "-f", fmt, "-g", "--no-playlist", "--no-warnings", *extra, target]
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=16, check=False)
                lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip().startswith("http")]
                if lines:
                    return lines[0], item.duration_s, ""
            except Exception:
                pass

    if "://" not in video_id:
        for mirror in _get_invidious_mirrors():
            try:
                data = _http_get_json(f"{mirror}/api/v1/videos/{video_id}", timeout=6.0)
                streams = data.get("formatStreams") or []
                streams_sorted = sorted(streams, key=lambda s: int((s.get("resolution") or "999").rstrip("p") or 999))
                for st in streams_sorted:
                    if st.get("url"):
                        return str(st["url"]), int(data.get("lengthSeconds") or item.duration_s or 0), ""
            except Exception:
                continue

    return None, 0, "Stream blocked by YouTube (try Archive picks!)"


def build_ffmpeg_command(
    ffmpeg_bin: str,
    stream_url: str,
    width: int,
    height: int,
    start_s: float,
    target_fps: int = 24,
) -> List[str]:
    fps_val = max(1, int(target_fps))
    vf = (
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:flags=fast_bilinear,"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black,fps={fps_val}"
    )
    cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "error", "-nostdin", "-fflags", "nobuffer", "-flags", "low_delay"]
    if "://" in stream_url:
        cmd.extend(["-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_delay_max", "2"])
    if start_s > 0.5:
        cmd.extend(["-ss", f"{start_s:.2f}"])
    cmd.extend(["-re", "-i", stream_url, "-an", "-sn", "-dn", "-vf", vf, "-pix_fmt", "rgb24", "-f", "rawvideo", "pipe:1"])
    return cmd


def _find_ffplay() -> Optional[str]:
    for cand in (
        shutil.which("ffplay"),
        "/usr/bin/ffplay",
        "/usr/local/bin/ffplay",
    ):
        if cand and os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _start_audio_pipeline(
    ffmpeg_bin: str, stream_url: str, start_s: float
) -> List[subprocess.Popen[bytes]]:
    """Best-effort non-blocking audio playback (ALSA/Pulse/ffplay); silently no-ops if unavailable."""
    ffplay_bin = _find_ffplay()
    if ffplay_bin:
        cmd = [ffplay_bin, "-nodisp", "-autoexit", "-loglevel", "quiet", "-vn", "-sn"]
        if start_s > 0.5:
            cmd.extend(["-ss", f"{start_s:.2f}"])
        cmd.append(stream_url)
        try:
            p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return [p]
        except OSError:
            pass

    aplay_bin = shutil.which("aplay")
    pw_play = shutil.which("pw-play")
    player = pw_play or aplay_bin
    if not player:
        return []

    ff_cmd = [ffmpeg_bin, "-hide_banner", "-loglevel", "quiet", "-nostdin"]
    if start_s > 0.5:
        ff_cmd.extend(["-ss", f"{start_s:.2f}"])
    ff_cmd.extend(["-i", stream_url, "-vn", "-sn", "-dn", "-f", "wav", "-ar", "44100", "-ac", "2", "pipe:1"])
    play_cmd = [player, "-"] if player == pw_play else [player, "-q", "-t", "wav", "-"]
    try:
        dec = subprocess.Popen(ff_cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        sink = subprocess.Popen(play_cmd, stdin=dec.stdout, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if dec.stdout is not None:
            dec.stdout.close()
        return [sink, dec]
    except OSError:
        return []


def _stop_procs(procs: List[subprocess.Popen[bytes]]) -> None:
    for p in procs:
        try:
            if p.poll() is None:
                p.terminate()
                p.wait(timeout=0.5)
        except Exception:
            try:
                p.kill()
            except Exception:
                pass


def _lookup_subtitle(
    pos_s: float,
    starts: List[float],
    events: Sequence[Tuple[float, float, str]],
) -> str:
    if not starts:
        return ""
    idx = bisect.bisect_right(starts, pos_s) - 1
    if idx < 0:
        return ""
    st, en, txt = events[idx]
    if st <= pos_s <= en:
        return txt
    return ""


def _draw_video_subtitles(rgb: np.ndarray, text: str) -> None:
    if not text:
        return
    h, w, _ = rgb.shape
    if w < 120:
        mc = max(8, (w - 2) // 4)
        lines = textwrap.wrap(text.replace("\n", " "), width=mc)[:2]
        if not lines:
            return
        bh = len(lines) * 6 + 2
        y0 = max(0, h - bh - 4)
        rgb[y0 : min(h, y0 + bh), :] = (10, 12, 18)
        for li, ln in enumerate(lines):
            draw_tiny_text(rgb, 1, y0 + 1 + li * 6, ln, (255, 240, 140))
        return

    img = Image.fromarray(rgb, mode="RGB")
    d = ImageDraw.Draw(img)
    font = FONT_MD if w >= 240 else FONT_SM
    max_chars = max(18, (w - 14) // (7 if w >= 240 else 6))
    lines = textwrap.wrap(text.replace("\n", " "), width=max_chars)[:2]
    if not lines:
        return
    line_h = 13 if w >= 240 else 10
    box_h = len(lines) * line_h + 4
    y0 = max(4, h - box_h - (22 if h >= 144 else 14))
    d.rectangle([4, y0, w - 5, y0 + box_h], fill=(8, 10, 16))
    for li, ln in enumerate(lines):
        ly = y0 + 2 + li * line_h
        d.text((8, ly), ln, font=font, fill=(255, 244, 150))
    np.copyto(rgb, np.asarray(img, dtype=np.uint8))


def _res_dims(res_mode: str) -> Tuple[int, int]:
    return res_dims(res_mode)


def _draw_video_osd(
    rgb: np.ndarray,
    pos_s: float,
    dur_s: int,
    paused: bool,
    res_mode: str,
    dither: bool,
    fps: float,
    notice: str,
) -> None:
    h, w, _ = rgb.shape
    if w < 120:
        # Compact bottom progress stripe for 64x48 / 80x60 / 96x72 so text doesn't hide video
        rgb[h - 3 :, :] = (16, 20, 32)
        if dur_s > 0:
            fw = max(1, int(w * min(1.0, max(0.0, pos_s / float(dur_s)))))
            rgb[h - 2 :, :fw] = (235, 65, 85)
        return

    img = Image.fromarray(rgb, mode="RGB")
    d = ImageDraw.Draw(img)

    bar_h = 20 if h >= 144 else 16
    d.rectangle([0, h - bar_h, w - 1, h - 1], fill=(12, 16, 26))
    py = h - bar_h + 2
    d.rectangle([4, py, w - 5, py + 3], fill=(45, 55, 78))
    if dur_s > 0:
        frac = min(1.0, max(0.0, pos_s / float(dur_s)))
        fw = int((w - 9) * frac)
        if fw > 0:
            d.rectangle([4, py, 4 + fw, py + 3], fill=(235, 65, 85))

    state = "P" if w < 160 and paused else (">" if w < 160 else ("PAUSE" if paused else "PLAY"))
    tag = res_short_tag(res_mode)
    dith = "D" if dither else "-"
    t_str = f"{_fmt_time(pos_s)}/{_fmt_time(dur_s)}" if dur_s > 0 else _fmt_time(pos_s)
    msg = notice if notice else f"{state} {t_str} [{tag}/{dith}] {fps:.0f}f"
    font = FONT_MD if w >= 240 else FONT_SM
    d.text((4, py + 4), msg[:36], font=font, fill=(245, 248, 255))
    np.copyto(rgb, np.asarray(img, dtype=np.uint8))


def play_video_stream(
    link: CalcLink,
    item: VideoItem,
    ytdlp: Optional[str],
    ffmpeg_bin: str,
    default_res: str = RES_FIVE,
    target_fps: int = 24,
    initial_seek_s: float = 0.0,
    subtitle_events: Optional[Sequence[Tuple[float, float, str]]] = None,
    show_subs: bool = False,
    enable_audio: bool = False,
) -> None:
    _draw_status(
        link,
        "Loading Video...",
        [item.title[:40], f"Source: {item.provider} ({item.channel[:24]})", "", "Opening media stream..."],
        wait_key=False,
    )
    stream_url, resolved_dur, err = resolve_stream_url(item, ytdlp)
    if not stream_url:
        _draw_status(link, "Stream Error", [err or "Could not open stream."], wait_key=True)
        return
    if resolved_dur > 0:
        item.duration_s = resolved_dur

    sub_list = list(subtitle_events or ())
    sub_starts = [float(s[0]) for s in sub_list]

    res_cycle = tuple(reversed(RES_ORDER))
    res_mode = effective_res_mode(link, default_res)
    res_idx = res_cycle.index(res_mode) if res_mode in res_cycle else 0
    res_mode = res_cycle[res_idx]
    use_dither = False
    use_subs = bool(show_subs and sub_list)
    pal_session = AdaptivePaletteSession()
    paused = False
    play_pos_s = max(0.0, float(initial_seek_s))
    osd_until = time.monotonic() + 3.0
    notice = ""

    proc: Optional[subprocess.Popen[bytes]] = None
    audio_procs: List[subprocess.Popen[bytes]] = []
    reader_stop = threading.Event()
    reader_thread: Optional[threading.Thread] = None
    lock = threading.Lock()
    frame_ready = threading.Event()
    shared: Dict[str, object] = {
        "indexed": None,
        "res_mode": res_mode,
        "pending_pal": None,
        "force_full": True,
        "last_raw": None,
        "eof": False,
        "start_t": time.monotonic(),
        "base_s": play_pos_s,
        "dither": use_dither,
        "subs": use_subs,
        "osd_until": osd_until,
        "notice": notice,
        "fps": 0.0,
    }
    last_frame_rgb: Optional[np.ndarray] = None

    def stop_ffmpeg() -> None:
        nonlocal proc, audio_procs, reader_thread
        reader_stop.set()
        _stop_procs(audio_procs)
        audio_procs = []
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            proc = None
        if reader_thread is not None:
            reader_thread.join(timeout=0.8)
            reader_thread = None

    def start_ffmpeg(seek_s: float, mode_str: str) -> None:
        nonlocal proc, audio_procs, reader_thread
        stop_ffmpeg()
        w, h = _res_dims(mode_str)
        frame_bytes = w * h * 3
        cmd = build_ffmpeg_command(ffmpeg_bin, stream_url, w, h, seek_s, target_fps=target_fps)
        reader_stop.clear()
        frame_ready.clear()
        with lock:
            shared["indexed"] = None
            shared["res_mode"] = mode_str
            shared["pending_pal"] = None
            shared["force_full"] = True
            shared["eof"] = False
            shared["base_s"] = seek_s
            shared["start_t"] = time.monotonic()

        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=frame_bytes * 4,
        )
        if enable_audio:
            audio_procs = _start_audio_pipeline(ffmpeg_bin, stream_url, seek_s)

        def _read_exact(stream, nbytes: int) -> Optional[bytes]:
            chunks = []
            rem = nbytes
            while rem > 0:
                chunk = stream.read(rem)
                if not chunk:
                    return None
                chunks.append(chunk)
                rem -= len(chunk)
            return chunks[0] if len(chunks) == 1 else b"".join(chunks)

        def _reader(p: subprocess.Popen[bytes], nbytes: int, fw: int, fh: int, rm: str) -> None:
            assert p.stdout is not None
            worker_pal = AdaptivePaletteSession()
            worker_pal.epoch = link.session_epoch
            first_frame = True
            prev_composed: Optional[np.ndarray] = None
            prev_dith: Optional[bool] = None
            while not reader_stop.is_set():
                buf = _read_exact(p.stdout, nbytes)
                if not buf:
                    with lock:
                        shared["eof"] = True
                    frame_ready.set()
                    break
                raw_arr = np.frombuffer(buf, dtype=np.uint8).reshape(fh, fw, 3).copy()
                now_r = time.monotonic()
                with lock:
                    pos_r = float(shared["base_s"]) + (now_r - float(shared["start_t"]))
                    osd_u = float(shared["osd_until"])
                    note_r = str(shared["notice"])
                    dith_r = bool(shared["dither"])
                    subs_r = bool(shared["subs"])
                    fps_r = float(shared["fps"])
                frame = raw_arr
                sub_txt = _lookup_subtitle(pos_r, sub_starts, sub_list) if subs_r and sub_list else ""
                if sub_txt or now_r < osd_u:
                    frame = raw_arr.copy()
                    if sub_txt:
                        _draw_video_subtitles(frame, sub_txt)
                    if now_r < osd_u:
                        _draw_video_osd(frame, pos_r, item.duration_s, False, rm, dith_r, fps_r, note_r)
                if (
                    not first_frame
                    and prev_composed is not None
                    and prev_dith == dith_r
                    and np.array_equal(frame, prev_composed)
                ):
                    continue
                prev_composed = frame if frame is not raw_arr else raw_arr.copy()
                prev_dith = dith_r
                indexed, new_pal = worker_pal.quantize(frame, dither=dith_r, force_fresh=first_frame)
                first_frame = False
                if new_pal is not None:
                    worker_pal.palette_sent = True
                with lock:
                    shared["last_raw"] = raw_arr
                    shared["indexed"] = indexed
                    shared["res_mode"] = rm
                    if new_pal is not None:
                        shared["pending_pal"] = new_pal
                        shared["force_full"] = True
                frame_ready.set()

        reader_thread = threading.Thread(
            target=_reader, args=(proc, frame_bytes, w, h, mode_str), daemon=True
        )
        reader_thread.start()

    try:
        start_ffmpeg(play_pos_s, res_mode)
        force_next = True

        while link.connected:
            now = time.monotonic()
            eof = False
            if paused:
                link.poll_input()
            else:
                got = frame_ready.wait(timeout=0.012)
                with lock:
                    shared["dither"] = use_dither
                    shared["subs"] = use_subs
                    shared["osd_until"] = osd_until
                    shared["notice"] = notice
                    shared["fps"] = link.fps
                    play_pos_s = float(shared["base_s"]) + (now - float(shared["start_t"]))
                    idx_fr = shared["indexed"]
                    send_rm = str(shared["res_mode"])
                    pend_pal = shared["pending_pal"]
                    send_force = bool(shared["force_full"]) or force_next
                    if shared["last_raw"] is not None:
                        last_frame_rgb = shared["last_raw"]
                    shared["indexed"] = None
                    shared["pending_pal"] = None
                    shared["force_full"] = False
                    eof = bool(shared["eof"])
                if got or idx_fr is not None:
                    frame_ready.clear()
                if idx_fr is not None:
                    if not link.send_prequantized(
                        idx_fr,  # type: ignore[arg-type]
                        palette_rgb=pend_pal,  # type: ignore[arg-type]
                        res_mode=send_rm,
                        force_full=send_force,
                        manage_fixed_palette=False,
                        allow_global_override=False,
                    ):
                        break
                    force_next = False
                elif eof:
                    break
                else:
                    link.poll_input()
            if not paused and eof:
                break

            kp = link.keypad
            if kp.debounced_press("CLEAR", 0.12, now):
                kp.consume_edges()
                break

            if kp.debounced_press("ENTER", 0.15, now) or kp.debounced_press("ZOOM", 0.15, now):
                paused = not paused
                notice = "PAUSED" if paused else "PLAYING"
                osd_until = now + 2.5
                if paused:
                    stop_ffmpeg()
                    if last_frame_rgb is not None:
                        rgb = last_frame_rgb.copy()
                        if use_subs and sub_list:
                            _draw_video_subtitles(rgb, _lookup_subtitle(play_pos_s, sub_starts, sub_list))
                        _draw_video_osd(
                            rgb, play_pos_s, item.duration_s,
                            True, res_mode, use_dither, link.fps, notice,
                        )
                        link.send_frame_adaptive(
                            rgb,
                            pal_session,
                            res_mode=res_mode,
                            dither=use_dither,
                            force_full=True,
                            allow_global_override=False,
                        )
                else:
                    start_ffmpeg(play_pos_s, res_mode)
                    force_next = True

            elif kp.debounced_press("LEFT", 0.15, now):
                play_pos_s = max(0.0, play_pos_s - 15.0)
                notice = "<< -15s"
                osd_until = now + 2.2
                if not paused:
                    start_ffmpeg(play_pos_s, res_mode)
                    force_next = True

            elif kp.debounced_press("RIGHT", 0.15, now):
                play_pos_s = play_pos_s + 15.0
                if item.duration_s > 0:
                    play_pos_s = min(float(max(0, item.duration_s - 2)), play_pos_s)
                notice = ">> +15s"
                osd_until = now + 2.2
                if not paused:
                    start_ffmpeg(play_pos_s, res_mode)
                    force_next = True

            elif kp.debounced_press("STAT", 0.18, now):
                res_idx = (res_idx + 1) % len(res_cycle)
                res_mode = res_cycle[res_idx]
                notice = f"RES {res_mode}"
                osd_until = now + 2.5
                if not paused:
                    start_ffmpeg(play_pos_s, res_mode)
                force_next = True

            elif kp.debounced_press("COS", 0.18, now) and sub_list:
                use_subs = not use_subs
                notice = f"SUBS {'ON' if use_subs else 'OFF'}"
                osd_until = now + 2.0
                force_next = True

            elif kp.debounced_press("TAN", 0.18, now):
                use_dither = not use_dither
                notice = f"FS-DITHER {'ON' if use_dither else 'OFF'}"
                osd_until = now + 2.0
                force_next = True

            elif now >= osd_until and notice:
                notice = ""

            kp.consume_edges()
            if paused:
                time.sleep(0.025)
    finally:
        stop_ffmpeg()


def _render_youtube_menu(
    query: str,
    typing: bool,
    shifted: bool,
    items: List[VideoItem],
    selected: int,
    scroll: int,
    status_msg: str,
    source_mode: str,
    tools_ok: bool,
    res_mode: str = RES_FULL,
) -> np.ndarray:
    tw, th = res_dims(res_mode)
    if tw < 240:
        arr = np.full((th, tw, 3), (12, 16, 26), dtype=np.uint8)
        arr[:7, :] = (42, 16, 26)
        mc = max(10, (tw - 2) // 4)
        m_lbl = ("ABC" if shifted else "abc") if typing else source_mode
        draw_tiny_text(arr, 1, 1, f"VIDEO {m_lbl}"[:mc], (255, 235, 235))
        q_txt = (">" + query + "_") if typing else ("FIND:" + (query if query else "[Y=]"))
        draw_tiny_text(arr, 1, 9, q_txt[:mc], (130, 245, 195) if typing else (180, 200, 230))
        top_y = 16
        vis = max(1, (th - top_y - 8) // 7)
        first = max(0, min(len(items) - vis, selected - vis // 2))
        for slot in range(vis):
            idx = first + slot
            if idx >= len(items):
                break
            it = items[idx]
            ry = top_y + slot * 7
            is_sel = (not typing) and (idx == selected)
            if is_sel:
                arr[ry : ry + 6, :] = (55, 30, 48)
            mark = ">" if is_sel else " "
            draw_tiny_text(arr, 1, ry + 1, f"{mark}{it.title}"[:mc], (255, 255, 255) if is_sel else (200, 215, 235))
        arr[th - 7 :, :] = (18, 24, 38)
        ftr = status_msg if status_msg else "[Y=]SRC [ENT]PLAY"
        draw_tiny_text(arr, 1, th - 6, ftr[:mc], (255, 230, 130) if status_msg else (180, 198, 225))
        return arr

    img = Image.new("RGB", (LCD_WIDTH, LCD_HEIGHT), (12, 16, 26))
    d = ImageDraw.Draw(img)

    # Header bar
    d.rectangle([0, 0, LCD_WIDTH - 1, 24], fill=(42, 16, 26))
    d.line([0, 24, LCD_WIDTH - 1, 24], fill=(235, 65, 85), width=1)
    d.text((8, 5), "PI-BRAIN VIDEO", font=FONT_LG, fill=(255, 245, 245))

    src_badge = f"SRC:{source_mode}"
    d.rectangle([150, 4, 232, 20], fill=(35, 58, 95))
    d.text((155, 6), src_badge[:11], font=FONT_SM, fill=(180, 230, 255))

    mode_tag = ("ABC" if shifted else "abc") if typing else ("READY" if tools_ok else "SETUP")
    badge_col = (25, 115, 75) if typing else ((28, 105, 65) if tools_ok else (130, 80, 25))
    d.rectangle([238, 4, 312, 20], fill=badge_col)
    d.text((246, 6), mode_tag, font=FONT_SM, fill=(255, 255, 255))

    # Search Bar
    box_outline = (90, 240, 175) if typing else (70, 90, 130)
    d.rectangle([8, 29, LCD_WIDTH - 9, 51], fill=(20, 26, 44), outline=box_outline)
    if typing:
        shown = (query + "_")[-34:]
        d.text((14, 34), f"Find: {shown}", font=FONT_MD, fill=(255, 255, 255))
    else:
        shown = query[:32] if query else "Press [Y=] or [ALPHA] to search..."
        col = (240, 245, 255) if query else (145, 170, 205)
        d.text((14, 34), shown, font=FONT_MD, fill=col)

    # 5 visible rows
    list_top = 56
    row_h = 30
    for slot in range(5):
        idx = scroll + slot
        if idx >= len(items):
            break
        it = items[idx]
        y0 = list_top + slot * row_h
        y1 = y0 + row_h - 3
        is_sel = (not typing) and (idx == selected)
        d.rectangle(
            [8, y0, LCD_WIDTH - 9, y1],
            fill=(55, 30, 48) if is_sel else (18, 24, 38),
            outline=(240, 95, 115) if is_sel else (38, 48, 70),
        )
        prefix = ">" if is_sel else " "
        d.text((12, y0 + 2), f"{prefix} {it.title[:37]}", font=FONT_MD, fill=(255, 255, 255))
        if it.search_query:
            sub = f"{it.provider} Search: {it.search_query}"
        else:
            dur = _fmt_time(it.duration_s) if it.duration_s > 0 else "MP4"
            sub = f"[{it.provider}] {it.channel[:20]} | {dur}"
        d.text((22, y0 + 15), sub[:42], font=FONT_SM, fill=(180, 210, 235))

    # Footer
    d.rectangle([0, 212, LCD_WIDTH - 1, 239], fill=(18, 24, 38))
    d.line([0, 212, LCD_WIDTH - 1, 212], fill=(48, 65, 98), width=1)
    foot = status_msg if status_msg else (
        "Green keys=Type  [0]=Space  [ENTER]=Search  [ANNUL]=Done"
        if typing
        else "[ENTER]Watch  [Y=]Search  [MODE]Src  [ANNUL]Exit"
    )
    d.text((8, 220), foot[:48], font=FONT_SM, fill=(255, 230, 130) if status_msg else (180, 198, 225))
    arr = np.asarray(img, dtype=np.uint8)
    return arr if res_mode == RES_FULL else scale_array_to_res(arr, res_mode)


def _preset_items() -> List[VideoItem]:
    return [
        VideoItem(title=label, channel="Preset Search", duration_s=0, provider=prov, search_query=q)
        for label, q, prov in QUICK_PICKS
    ]


def run_youtube_app(link: CalcLink) -> None:
    """Interactive Video & YouTube browser launched cleanly from Pi-Brain OS."""
    link.keypad.consume_edges()
    ytdlp = find_ytdlp()
    ffmpeg_bin = find_ffmpeg()

    items = _preset_items()
    in_search_results = False
    selected = 0
    scroll = 0
    query = ""
    typing = False
    src_idx = 0
    status_msg = ""
    repeat_key: Optional[str] = None
    repeat_next_t = 0.0
    dirty = True
    force_next = True

    def perform_search(q: str, src_override: Optional[str] = None) -> None:
        nonlocal items, in_search_results, selected, scroll, status_msg, dirty, force_next, ytdlp
        src = src_override or SOURCE_MODES[src_idx]
        _draw_status(link, "Searching Videos...", [f"Source: {src}", f"Query: {q}", "", "Fetching matches via Wi-Fi..."])
        if not ytdlp:
            ytdlp = find_ytdlp()
        found, err = search_videos(q, ytdlp, source_mode=src)
        if found:
            items = found
            in_search_results = True
            selected = 0
            scroll = 0
            status_msg = err if err else f"Found {len(found)} videos"
        else:
            status_msg = err or "No results found"
        dirty = True
        force_next = True

    while link.connected:
        now = time.monotonic()
        shifted = link.keypad.is_down("2ND")
        tools_ok = (find_ffmpeg() is not None)
        if dirty:
            ui_res = effective_res_mode(link, RES_FULL, for_ui=True)
            frame = _render_youtube_menu(
                query, typing, shifted, items, selected, scroll, status_msg, SOURCE_MODES[src_idx], tools_ok,
                res_mode=ui_res,
            )
            if not link.send_frame_rgb(frame, res_mode=ui_res, force_full=force_next, for_ui=True):
                break
            dirty = False
            force_next = False
        else:
            if not link.poll_input() and not link.connected:
                break

        kp = link.keypad
        if typing:
            if kp.debounced_press("CLEAR", 0.12, now):
                typing = False
                repeat_key = None
                dirty = True
            elif kp.debounced_press("ENTER", 0.15, now):
                typing = False
                repeat_key = None
                if query.strip():
                    perform_search(query.strip())
                else:
                    dirty = True
            elif kp.debounced_press("DEL", 0.075, now):
                query = query[:-1]
                repeat_key = "DEL"
                repeat_next_t = now + 0.35
                dirty = True
            else:
                for ti_name, (low_ch, hi_ch) in TI_ALPHA_CHAR_MAP.items():
                    if kp.debounced_press(ti_name, 0.075, now):
                        query = (query + (hi_ch if shifted else low_ch))[:48]
                        repeat_key = ti_name
                        repeat_next_t = now + 0.35
                        dirty = True

                if repeat_key:
                    if not kp.is_down(repeat_key):
                        repeat_key = None
                    elif now >= repeat_next_t:
                        if repeat_key == "DEL":
                            query = query[:-1]
                        elif repeat_key in TI_ALPHA_CHAR_MAP:
                            low_ch, hi_ch = TI_ALPHA_CHAR_MAP[repeat_key]
                            query = (query + (hi_ch if shifted else low_ch))[:48]
                        repeat_next_t = now + 0.08
                        dirty = True
        else:
            if kp.debounced_press("CLEAR", 0.12, now):
                if in_search_results:
                    items = _preset_items()
                    in_search_results = False
                    selected = 0
                    scroll = 0
                    status_msg = ""
                    dirty = True
                else:
                    kp.consume_edges()
                    break
            elif kp.debounced_press("MODE", 0.15, now):
                src_idx = (src_idx + 1) % len(SOURCE_MODES)
                status_msg = f"Source: {SOURCE_MODES[src_idx]}"
                dirty = True
            elif kp.debounced_press("YEQ", 0.12, now) or kp.debounced_press("ALPHA", 0.12, now):
                typing = True
                status_msg = ""
                dirty = True
            elif kp.debounced_press("DOWN", 0.08, now):
                selected = (selected + 1) % len(items)
                dirty = True
            elif kp.debounced_press("UP", 0.08, now):
                selected = (selected - 1) % len(items)
                dirty = True
            elif kp.debounced_press("ENTER", 0.15, now) or kp.debounced_press("2ND", 0.15, now):
                chosen = items[selected]
                if chosen.search_query:
                    query = chosen.search_query
                    perform_search(chosen.search_query, src_override=chosen.provider)
                else:
                    kp.consume_edges()
                    ffmpeg_bin = ensure_ffmpeg_for_playback(link)
                    if ffmpeg_bin:
                        play_video_stream(link, chosen, ytdlp, ffmpeg_bin)
                    dirty = True
                    force_next = True

        if selected < scroll:
            scroll = selected
        elif selected >= scroll + 5:
            scroll = selected - 4

        kp.consume_edges()
        time.sleep(0.015)
