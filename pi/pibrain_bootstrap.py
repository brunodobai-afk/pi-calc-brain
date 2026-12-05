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
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import urllib.request

ADMIN_HELPER_DST = "/usr/local/sbin/pibos-admin-helper"
LEGACY_HELPER_DST = "/usr/local/sbin/pibrain-admin-helper"
_USER_RE = re.compile(r"^[a-z_][a-z0-9_\-]{0,31}$")

PIBOS_DIR = "/opt/pibos"
LEGACY_DIR = "/opt/pibrain"
STAMP_PATH = "/opt/pibos/.tools_v32"
LEGACY_STAMP_PATH = "/opt/pibrain/.tools_v32"
WIFI_STAMP_PATH = "/opt/pibos/.wifi_v33"
MIGRATE_STAMP_PATH = "/opt/pibos/.pibos_migrated_v1"
JUST_UPDATED_PATH = "/opt/pibos/.just_updated"
BOOT_LOG_PATH = "/opt/pibos/bootstrap.log"
XWRAPPER_PATH = "/etc/X11/Xwrapper.config"
CMDLINE_PATH = "/boot/firmware/cmdline.txt"
YTDLP_DST = "/usr/local/bin/yt-dlp"
YTDLP_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"

BRCMFMAC_MODPROBE_CONF = "options brcmfmac roamoff=1 feature_disable=0x82000\n"
NM_WIFI_CONF = (
    "[connection]\n"
    "wifi.powersave = 2\n"
    "connection.autoconnect-retries = 0\n\n"
    "[device]\n"
    "wifi.scan-rand-mac-address = no\n"
)
NM_DISPATCHER_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "case \"${1:-}:${2:-}\" in\n"
    "  wlan0:up|wlan0:dhcp4-change|wlan0:connectivity-change)\n"
    "    command -v iw >/dev/null 2>&1 && iw dev wlan0 set power_save off >/dev/null 2>&1 || true\n"
    "    ;;\n"
    "esac\n"
)
KEEPALIVE_SCRIPT = (
    "#!/usr/bin/env bash\n"
    "set -u\n"
    "command -v rfkill >/dev/null 2>&1 && rfkill unblock wifi >/dev/null 2>&1 || true\n"
    "command -v iw >/dev/null 2>&1 && iw dev wlan0 set power_save off >/dev/null 2>&1 || true\n"
    "ip link show wlan0 >/dev/null 2>&1 || exit 0\n"
    "if ip -4 route show default 2>/dev/null | grep -q 'dev wlan0'; then\n"
    "  exit 0\n"
    "fi\n"
    "if ip -4 addr show dev eth0 2>/dev/null | grep -q 'inet '; then\n"
    "  exit 0\n"
    "fi\n"
    "if command -v nmcli >/dev/null 2>&1; then\n"
    "  state=\"$(nmcli -t -f DEVICE,STATE device 2>/dev/null | awk -F: '$1==\"wlan0\"{print $2; exit}')\"\n"
    "  if [[ \"${state}\" == \"disconnected\" ]]; then\n"
    "    nmcli -w 10 device connect wlan0 >/dev/null 2>&1 || true\n"
    "  fi\n"
    "elif command -v wpa_cli >/dev/null 2>&1; then\n"
    "  wpa_cli -i wlan0 reconnect >/dev/null 2>&1 || true\n"
    "fi\n"
)
KEEPALIVE_SERVICE = (
    "[Unit]\n"
    "Description=Pi-Brain Wi-Fi Power-Save Off & Auto-Reconnect Check\n"
    "After=network.target NetworkManager.service\n\n"
    "[Service]\n"
    "Type=oneshot\n"
    "ExecStart=/usr/local/sbin/pibrain-wifi-keepalive.sh\n"
)
KEEPALIVE_TIMER = (
    "[Unit]\n"
    "Description=Run Pi-Brain Wi-Fi keepalive periodically\n\n"
    "[Timer]\n"
    "OnBootSec=20s\n"
    "OnUnitActiveSec=45s\n"
    "AccuracySec=5s\n\n"
    "[Install]\n"
    "WantedBy=timers.target\n"
)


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


def _write_if_changed(path: str, content: str, mode: int = 0o644) -> bool:
    """Atomically writes UTF-8 text if absent or different; returns True if updated."""
    raw = content.encode("utf-8")
    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
        if os.path.isfile(path):
            with open(path, "rb") as fp:
                if fp.read() == raw:
                    return False
        with open(path, "wb") as fp:
            fp.write(raw)
        os.chmod(path, mode)
        return True
    except OSError:
        return False


def _ensure_cmdline_flags(flags: tuple[str, ...], path: str = CMDLINE_PATH) -> bool:
    """Appends missing kernel parameters to cmdline.txt cleanly without duplicates."""
    if not os.path.isfile(path):
        return False
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fp:
            cur = fp.read().replace("\r", "").replace("\n", " ").strip()
    except OSError:
        return False
    tokens = cur.split()
    changed = False
    for flag in flags:
        key = flag.split("=", 1)[0]
        if key == "video" and flag.startswith("video=HDMI-A-1:"):
            present = any(t.startswith("video=HDMI-A-1:") for t in tokens)
        else:
            present = any(t == flag or t.startswith(key + "=") for t in tokens)
        if not present:
            tokens.append(flag)
            changed = True
    if not changed:
        return False
    try:
        with open(path, "w", encoding="utf-8", newline="\n") as fp:
            fp.write(" ".join(tokens) + "\n")
        return True
    except OSError:
        return False


def _ensure_gai_ipv4_first(path: str = "/etc/gai.conf") -> bool:
    """Prefers IPv4 A records over IPv6 AAAA in getaddrinfo() while keeping IPv6 usable."""
    target_line = "precedence ::ffff:0:0/96  100"
    try:
        lines = []
        if os.path.isfile(path):
            with open(path, "r", encoding="utf-8", errors="ignore") as fp:
                lines = fp.read().splitlines()
        out = []
        found_active = False
        uncommented = False
        for ln in lines:
            st = ln.strip()
            if st and not st.startswith("#") and st.split() == target_line.split():
                found_active = True
            if not uncommented and st.startswith("#") and st.lstrip("#").strip().split() == target_line.split():
                out.append(target_line)
                found_active = True
                uncommented = True
            else:
                out.append(ln)
        if found_active and not uncommented:
            return False
        if not found_active:
            out.append(target_line)
        return _write_if_changed(path, "\n".join(out) + "\n", 0o644)
    except OSError:
        return False


def _run_quiet(cmd: list[str], timeout: float = 3.0) -> int:
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=timeout,
            check=False,
        )
        return res.returncode
    except Exception:
        return -1


def _copy_if_changed(src: str, dst: str, mode: int = 0o755) -> bool:
    """Copies binary file if missing or different; returns True if updated."""
    if not os.path.isfile(src):
        return False
    try:
        with open(src, "rb") as sf:
            raw = sf.read()
        if os.path.isfile(dst):
            with open(dst, "rb") as df:
                if df.read() == raw:
                    return False
        parent = os.path.dirname(dst)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(dst, "wb") as df:
            df.write(raw)
        os.chmod(dst, mode)
        return True
    except OSError:
        return False


def _ensure_admin_privileges(
    user: str,
    sudoers_dir: str = "/etc/sudoers.d",
    polkit_dir: str = "/etc/polkit-1/rules.d",
    helper_dst: str = ADMIN_HELPER_DST,
) -> bool:
    """Grants non-root Pi-Brain user safe passwordless access to NetworkManager & pibrain-admin-helper."""
    if not _USER_RE.fullmatch(user):
        return False

    changed = False
    if os.path.isdir(polkit_dir) or polkit_dir != "/etc/polkit-1/rules.d":
        polkit_rule = (
            'polkit.addRule(function(action, subject) {\n'
            f'  if ((subject.user == "{user}" || subject.isInGroup("netdev")) &&\n'
            '      action.id.indexOf("org.freedesktop.NetworkManager.") === 0) {\n'
            '    return polkit.Result.YES;\n'
            '  }\n'
            '});\n'
        )
        changed |= _write_if_changed(
            os.path.join(polkit_dir, "49-pibrain-networkmanager.rules"),
            polkit_rule,
            0o644,
        )

    if os.path.isdir(sudoers_dir):
        sudo_path = os.path.join(sudoers_dir, "090-pibos-admin")
        allowed = helper_dst if helper_dst != ADMIN_HELPER_DST else f"{ADMIN_HELPER_DST}, {LEGACY_HELPER_DST}"
        sudo_line = f"{user} ALL=(root) NOPASSWD: {allowed}\n"
        try:
            cur = b""
            if os.path.isfile(sudo_path):
                with open(sudo_path, "rb") as fp:
                    cur = fp.read()
            if cur != sudo_line.encode("utf-8"):
                fd, tmp_path = tempfile.mkstemp(prefix="pibrain_sudo_", dir=sudoers_dir)
                try:
                    os.write(fd, sudo_line.encode("utf-8"))
                    os.close(fd)
                    os.chmod(tmp_path, 0o440)
                    visudo = shutil.which("visudo") or "/usr/sbin/visudo"
                    ok_syntax = True
                    if os.path.exists(visudo):
                        ok_syntax = _run_quiet([visudo, "-c", "-f", tmp_path], timeout=3.0) == 0
                    if ok_syntax:
                        os.replace(tmp_path, sudo_path)
                        changed = True
                    else:
                        os.unlink(tmp_path)
                except Exception:
                    try:
                        os.close(fd)
                    except Exception:
                        pass
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
        except OSError:
            pass
    return changed


def _sync_root_helpers(user: str = "pibos") -> bool:
    boot_src = "/boot/firmware/pibos" if os.path.isdir("/boot/firmware/pibos") else "/boot/firmware/pibrain"
    _copy_if_changed(os.path.join(boot_src, "pibos-update.sh"), "/usr/local/bin/pibos-update.sh", 0o755)
    _copy_if_changed("/boot/firmware/pibrain/pibrain-update.sh", "/usr/local/bin/pibrain-update.sh", 0o755)

    for src_sh, dst_sh in (
        ("pibos_perf_daemon.sh", "/usr/local/sbin/pibos-perf-daemon.sh"),
        ("pibos_zram.sh", "/usr/local/sbin/pibos-zram.sh"),
    ):
        cand = os.path.join(PIBOS_DIR, src_sh)
        if not os.path.isfile(cand):
            cand = os.path.join(boot_src, src_sh)
        _copy_if_changed(cand, dst_sh, 0o755)

    src_helper = os.path.join(PIBOS_DIR, "pibrain_admin_helper.py")
    if not os.path.isfile(src_helper):
        src_helper = os.path.join(LEGACY_DIR, "pibrain_admin_helper.py")
    if not os.path.isfile(src_helper):
        src_helper = os.path.join(boot_src, "pibrain_admin_helper.py")
    _copy_if_changed(src_helper, ADMIN_HELPER_DST, 0o755)
    _copy_if_changed(src_helper, LEGACY_HELPER_DST, 0o755)

    changed = False
    changed |= _write_if_changed("/etc/modprobe.d/pibos-brcmfmac.conf", BRCMFMAC_MODPROBE_CONF, 0o644)
    changed |= _ensure_cmdline_flags(
        (
            "cloud-init=disabled",
            "logo.nologo",
            "quiet",
            "splash",
            "vt.global_cursor_default=0",
            "loglevel=3",
            "brcmfmac.roamoff=1",
            "brcmfmac.feature_disable=0x82000",
            "video=HDMI-A-1:640x480@60D",
        )
    )
    if os.path.isdir("/etc/NetworkManager/conf.d"):
        changed |= _write_if_changed(
            "/etc/NetworkManager/conf.d/pibos-wifi-powersave-off.conf", NM_WIFI_CONF, 0o644
        )
        changed |= _write_if_changed(
            "/etc/NetworkManager/dispatcher.d/99-pibos-wifi", NM_DISPATCHER_SCRIPT, 0o755
        )
    _ensure_gai_ipv4_first()
    changed |= _write_if_changed("/usr/local/sbin/pibrain-wifi-keepalive.sh", KEEPALIVE_SCRIPT, 0o755)
    changed |= _write_if_changed("/etc/systemd/system/pibrain-wifi-keepalive.service", KEEPALIVE_SERVICE, 0o644)
    changed |= _write_if_changed("/etc/systemd/system/pibrain-wifi-keepalive.timer", KEEPALIVE_TIMER, 0o644)

    # Sync PIBos service units cleanly
    games_dir = f"/home/{user}/pibos_games" if _USER_RE.fullmatch(user) else "/home/pibos/pibos_games"
    for uname in ("pibos.service", "pibos-update.service", "pibos-splash.service", "pibos-perf.service", "pibos-zram.service"):
        usrc = os.path.join(boot_src, uname)
        if os.path.isfile(usrc):
            try:
                with open(usrc, "r", encoding="utf-8", errors="ignore") as uf:
                    txt = uf.read().replace("__USER__", user).replace("__GAMES_DIR__", games_dir)
                changed |= _write_if_changed(f"/etc/systemd/system/{uname}", txt, 0o644)
            except OSError:
                pass

    iw_bin = shutil.which("iw")
    if iw_bin:
        _run_quiet([iw_bin, "dev", "wlan0", "set", "power_save", "off"], timeout=1.5)
    return changed


def apply_wifi_fix(user: str = "pibos") -> None:
    """Applies live Wi-Fi stability rules cleanly in background without blocking USB boot."""
    _sync_root_helpers(user)
    _run_quiet(["rfkill", "unblock", "wifi"], timeout=2.0)
    _run_quiet(["iw", "dev", "wlan0", "set", "power_save", "off"], timeout=2.0)
    _run_quiet(["systemctl", "daemon-reload"], timeout=8.0)
    _run_quiet(["systemctl", "enable", "--now", "pibrain-wifi-keepalive.timer"], timeout=8.0)
    if shutil.which("nmcli"):
        _run_quiet(["nmcli", "general", "reload"], timeout=5.0)
        try:
            res = subprocess.run(
                ["nmcli", "-t", "-f", "UUID,TYPE", "connection", "show"],
                capture_output=True,
                text=True,
                timeout=4.0,
                check=False,
            )
            for ln in res.stdout.splitlines():
                parts = ln.split(":", 1)
                if len(parts) == 2 and parts[1] == "802-11-wireless" and parts[0]:
                    _run_quiet(
                        [
                            "nmcli",
                            "connection",
                            "modify",
                            parts[0],
                            "802-11-wireless.powersave",
                            "2",
                            "connection.autoconnect",
                            "yes",
                            "connection.autoconnect-retries",
                            "0",
                        ],
                        timeout=4.0,
                    )
        except Exception:
            pass
    _run_quiet(["/usr/local/sbin/pibrain-wifi-keepalive.sh"], timeout=12.0)
    _write_if_changed(WIFI_STAMP_PATH, "ok\n", 0o644)


def migrate_to_pibos(user: str) -> None:
    """One-time live Boot-1 migration: copy payload to /opt/pibos, enable daemons, strip bloat."""
    if not _USER_RE.fullmatch(user):
        user = "pibos"
    home_dir = os.path.expanduser(f"~{user}")
    games_dir = os.path.join(home_dir, "pibos_games")
    old_games = os.path.join(home_dir, "pi_games")
    os.makedirs(PIBOS_DIR, exist_ok=True)
    os.makedirs(games_dir, exist_ok=True)
    if os.path.isdir(old_games) and not os.path.islink(old_games):
        for name in os.listdir(old_games):
            src = os.path.join(old_games, name)
            dst = os.path.join(games_dir, name)
            if not os.path.exists(dst):
                try:
                    if os.path.isdir(src):
                        shutil.copytree(src, dst)
                    else:
                        shutil.copy2(src, dst)
                except OSError:
                    pass
    _run_quiet(["chown", "-R", f"{user}:{user}", games_dir, PIBOS_DIR], timeout=10.0)

    upd_bin = "/usr/local/bin/pibos-update.sh"
    if os.path.isfile(upd_bin):
        _run_quiet([upd_bin, user, games_dir], timeout=40.0)

    _sync_root_helpers(user)
    _run_quiet(["systemctl", "daemon-reload"], timeout=8.0)
    _run_quiet(
        [
            "systemctl",
            "enable",
            "pibos.service",
            "pibos-update.service",
            "pibos-splash.service",
            "pibos-perf.service",
            "pibos-zram.service",
        ],
        timeout=10.0,
    )
    _run_quiet(["systemctl", "disable", "pibrain.service", "pibrain-update.service"], timeout=6.0)
    _run_quiet(["systemctl", "start", "pibos-zram.service", "pibos-perf.service"], timeout=15.0)

    strip_sh = os.path.join(PIBOS_DIR, "pibos_strip.sh")
    if os.path.isfile(strip_sh):
        try:
            subprocess.run(["bash", strip_sh], timeout=240, check=False)
        except Exception as exc:
            _log(f"pibos_strip warning: {exc}")

    # Install Freedoom + OpenArena if absent and online
    if _wait_network(timeout_s=12):
        env = os.environ.copy()
        env["DEBIAN_FRONTEND"] = "noninteractive"
        need_pkgs = []
        if shutil.which("chocolate-doom") is None:
            need_pkgs.extend(["chocolate-doom", "freedoom"])
        if shutil.which("openarena") is None:
            need_pkgs.append("openarena")
        if shutil.which("netsurf-gtk") is None:
            need_pkgs.append("netsurf-gtk")
        if need_pkgs:
            subprocess.run(
                ["apt-get", "update"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            subprocess.run(
                ["apt-get", "install", "-y", "--no-install-recommends", *need_pkgs],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        boot_src = "/boot/firmware/pibos" if os.path.isdir("/boot/firmware/pibos") else "/boot/firmware/pibrain"
        for gsh in ("Freedoom_3D.sh", "OpenArena_3D.sh"):
            gsrc = os.path.join(boot_src, "drop_games", gsh)
            gdst = os.path.join(games_dir, gsh)
            if os.path.isfile(gsrc) and not os.path.isfile(gdst):
                _copy_if_changed(gsrc, gdst, 0o755)
        _run_quiet(["chown", "-R", f"{user}:{user}", games_dir], timeout=6.0)
        _run_quiet(["apt-get", "clean"], timeout=10.0)

    _write_if_changed(MIGRATE_STAMP_PATH, "ok\n", 0o644)
    _log("PIBos migration complete!")


def enqueue(user: str) -> None:
    """Fast root pre-start check (<50ms): ensure perms and spawn background setup if needed."""
    _run_quiet(["usermod", "-aG", "dialout,input,audio,video,render,tty,netdev", user], timeout=2.0)
    if os.path.isdir("/etc/X11") and not _xwrapper_ok():
        _ensure_xwrapper()
    wifi_changed = _sync_root_helpers(user)
    _ensure_admin_privileges(user)

    # Ensure PIBos drop-in perf daemons are live cleanly
    if not os.path.exists(MIGRATE_STAMP_PATH) and shutil.which("systemd-run"):
        _run_quiet(
            [
                "systemd-run",
                "--no-block",
                "--collect",
                "--unit=pibos-os-migrate",
                sys.executable,
                os.path.abspath(__file__),
                "--migrate-pibos",
                user,
            ],
            timeout=3.0,
        )

    if (wifi_changed or not os.path.exists(WIFI_STAMP_PATH)) and shutil.which("systemd-run"):
        _run_quiet(
            [
                "systemd-run",
                "--no-block",
                "--collect",
                "--unit=pibrain-wifi-apply",
                sys.executable,
                os.path.abspath(__file__),
                "--wifi-fix",
            ],
            timeout=3.0,
        )

    if (os.path.exists(STAMP_PATH) or os.path.exists(LEGACY_STAMP_PATH)) and _tools_ready():
        return

    if shutil.which("systemd-run"):
        _run_quiet(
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
            timeout=3.0,
        )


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
            for spath in (STAMP_PATH, LEGACY_STAMP_PATH):
                os.makedirs(os.path.dirname(spath), exist_ok=True)
                with open(spath, "w", encoding="utf-8") as fp:
                    fp.write("ok\n")
            with open(JUST_UPDATED_PATH, "w", encoding="utf-8") as fp:
                fp.write("1\n")
            subprocess.run(["chown", "-R", f"{user}:{user}", PIBOS_DIR], check=False)
        except OSError:
            pass
        _log("All PIBos tools ready!")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--enqueue", metavar="USER", help="Fast pre-start trigger")
    parser.add_argument("--install", metavar="USER", help="Run background install as root")
    parser.add_argument("--wifi-fix", action="store_true", help="Apply Wi-Fi stability rules as root")
    parser.add_argument("--migrate-pibos", metavar="USER", help="Migrate & strip OS to PIBos as root")
    args = parser.parse_args()
    if args.enqueue:
        enqueue(args.enqueue)
    elif args.install:
        install_all(args.install)
    elif args.migrate_pibos:
        migrate_to_pibos(args.migrate_pibos)
    elif args.wifi_fix:
        apply_wifi_fix()


if __name__ == "__main__":
    main()
