"""
Non-blocking Pi-Brain GPU & Media Tools Bootstrapper
Invoked on boot by pibrain.service (ExecStartPre=+) so media/GPU tools
(ffmpeg, yt-dlp, Xorg + KMS wrapper) install cleanly in background as root
without blocking USB startup or causing apt lock errors.
"""

from __future__ import annotations

import argparse
import glob
import os
import shutil
import socket
import subprocess
import sys
import urllib.request

STAMP_PATH = "/opt/pibrain/.tools_v32"
JUST_UPDATED_PATH = "/opt/pibrain/.just_updated"
BOOT_LOG_PATH = "/opt/pibrain/bootstrap.log"
XWRAPPER_PATH = "/etc/X11/Xwrapper.config"
YTDLP_DST = "/usr/local/bin/yt-dlp"
YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"


def _xwrapper_ok() -> bool:
    try:
        with open(XWRAPPER_PATH, "r", encoding="utf-8", errors="ignore") as f:
            txt = f.read().replace(" ", "")
        return "allowed_users=anybody" in txt and "needs_root_rights=yes" in txt
    except OSError:
        return False


def _ensure_xwrapper() -> None:
    try:
        os.makedirs(os.path.dirname(XWRAPPER_PATH), exist_ok=True)
        with open(XWRAPPER_PATH, "w", encoding="utf-8") as f:
            f.write("allowed_users=anybody\nneeds_root_rights=yes\n")
    except OSError:
        pass


def _tools_ready() -> bool:
    has_xorg = shutil.which("Xorg") is not None or os.path.exists("/usr/lib/xorg/Xorg")
    has_dri = bool(
        glob.glob("/usr/lib/*/dri/vc4_dri.so") or os.path.exists("/usr/lib/dri/vc4_dri.so")
    )
    has_ffmpeg = shutil.which("ffmpeg") is not None
    has_ytdlp = shutil.which("yt-dlp") is not None or os.path.exists(YTDLP_DST)
    return has_xorg and has_dri and has_ffmpeg and has_ytdlp and _xwrapper_ok()


def _wait_network(timeout_s: int = 30) -> bool:
    import time

    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        for host, port in (("deb.debian.org", 80), ("1.1.1.1", 53)):
            try:
                with socket.create_connection((host, port), timeout=1.5):
                    return True
            except OSError:
                pass
        time.sleep(2.0)
    return False


def _log(msg: str) -> None:
    try:
        os.makedirs(os.path.dirname(BOOT_LOG_PATH), exist_ok=True)
        with open(BOOT_LOG_PATH, "a", encoding="utf-8") as fp:
            fp.write(msg + "\n")
    except OSError:
        pass


def _sync_root_helpers() -> None:
    src_upd = "/boot/firmware/pibrain/pibrain-update.sh"
    dst_upd = "/usr/local/bin/pibrain-update.sh"
    if os.path.isfile(src_upd):
        try:
            with open(src_upd, "rb") as sf:
                raw = sf.read()
            cur = b""
            if os.path.isfile(dst_upd):
                with open(dst_upd, "rb") as df:
                    cur = df.read()
            if raw != cur:
                with open(dst_upd, "wb") as df:
                    df.write(raw)
                os.chmod(dst_upd, 0o755)
        except OSError:
            pass
    nm_conf = "/etc/NetworkManager/conf.d/pibrain-wifi-powersave-off.conf"
    if os.path.isdir("/etc/NetworkManager/conf.d") and not os.path.exists(nm_conf):
        try:
            with open(nm_conf, "w", encoding="utf-8") as fp:
                fp.write("[connection]\nwifi.powersave = 2\n")
        except OSError:
            pass
    iw_bin = shutil.which("iw")
    if iw_bin:
        try:
            subprocess.run(
                [iw_bin, "dev", "wlan0", "set", "power_save", "off"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
        except Exception:
            pass


def enqueue(user: str) -> None:
    """Fast root pre-start check (<50ms): ensure perms and spawn background installer if needed."""
    try:
        subprocess.run(
            ["usermod", "-aG", "dialout,input,audio,video,render,tty", user],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
            check=False,
        )
    except Exception:
        pass
    if os.path.isdir("/etc/X11") and not _xwrapper_ok():
        _ensure_xwrapper()
    _sync_root_helpers()

    if os.path.exists(STAMP_PATH) and _tools_ready():
        return

    if shutil.which("systemd-run"):
        try:
            subprocess.run(
                [
                    "systemd-run",
                    "--no-block",
                    "--collect",
                    "--unit=pibrain-tools-install",
                    sys.executable,
                    os.path.abspath(__file__),
                    "--install",
                    user,
                ],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=3.0,
                check=False,
            )
        except Exception:
            pass


def install_all(user: str) -> None:
    """Background root installer: sets up FFmpeg + yt-dlp first, then KMS Xorg."""
    subprocess.run(
        ["usermod", "-aG", "dialout,input,audio,video,render", user],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )

    if not _wait_network(timeout_s=30):
        _log("Offline; skipping tool install until next boot.")
        return

    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    subprocess.run(["apt-get", "update"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)

    # 1. Prioritize FFmpeg + curl independently so Xorg packages never block video!
    if shutil.which("ffmpeg") is None or shutil.which("curl") is None:
        r1 = subprocess.run(
            ["apt-get", "install", "-y", "--no-install-recommends", "ffmpeg", "curl"],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        _log(f"ffmpeg+curl rc={r1.returncode}")

    # 2. Download universal Python zipapp yt-dlp (works cleanly on both arm64 & armhf)
    if not os.path.exists(YTDLP_DST):
        try:
            os.makedirs(os.path.dirname(YTDLP_DST), exist_ok=True)
            req = urllib.request.Request(YTDLP_URL, headers={"User-Agent": "PiBrain/2.8"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read()
            if len(data) > 100000:
                with open(YTDLP_DST, "wb") as fp:
                    fp.write(data)
                os.chmod(YTDLP_DST, 0o755)
                _log(f"yt-dlp downloaded ({len(data)}B)")
        except Exception as exc:
            _log(f"yt-dlp download failed: {exc}")

    # 3. Install native Mesa Xorg + DRI packages separately (no broken libgl4es0 preload)
    has_dri = bool(
        glob.glob("/usr/lib/*/dri/vc4_dri.so") or os.path.exists("/usr/lib/dri/vc4_dri.so")
    )
    if (shutil.which("Xorg") is None and not os.path.exists("/usr/lib/xorg/Xorg")) or not has_dri:
        r2 = subprocess.run(
            [
                "apt-get", "install", "-y", "--no-install-recommends",
                "xserver-xorg", "xserver-xorg-legacy", "libgl1-mesa-dri", "mesa-utils",
            ],
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        _log(f"xorg rc={r2.returncode}")

    _ensure_xwrapper()

    if _tools_ready():
        try:
            with open(STAMP_PATH, "w", encoding="utf-8") as fp:
                fp.write("ok\n")
            with open(JUST_UPDATED_PATH, "w", encoding="utf-8") as fp:
                fp.write("1\n")
            subprocess.run(["chown", "-R", f"{user}:{user}", "/opt/pibrain"], check=False)
        except OSError:
            pass
        _log("All v2.8 tools ready!")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--enqueue", metavar="USER", help="Fast pre-start trigger")
    parser.add_argument("--install", metavar="USER", help="Run background install as root")
    args = parser.parse_args()
    if args.enqueue:
        enqueue(args.enqueue)
    elif args.install:
        install_all(args.install)


if __name__ == "__main__":
    main()
