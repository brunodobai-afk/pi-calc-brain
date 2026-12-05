#!/usr/bin/env python3
"""
Pi-Brain Root Admin Helper (/usr/local/sbin/pibrain-admin-helper).
Safely executes allowlisted Wi-Fi (NetworkManager/iw) and APT package tasks
with validated arguments so non-root Pi-Brain launcher users have seamless UI control.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from typing import Any, Dict, List, Optional

_PKG_RE = re.compile(r"^[a-z0-9][a-z0-9+.\-:]{0,127}$")


def is_valid_pkg_name(name: str) -> bool:
    return bool(_PKG_RE.fullmatch(name))


def split_nmcli_terse(line: str) -> List[str]:
    """Split a nmcli -t line honoring backslash-escaped colons."""
    fields: List[str] = []
    cur: List[str] = []
    i = 0
    n = len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n:
            cur.append(line[i + 1])
            i += 2
        elif ch == ":":
            fields.append("".join(cur))
            cur.clear()
            i += 1
        else:
            cur.append(ch)
            i += 1
    fields.append("".join(cur))
    return fields


def _run_cap(cmd: List[str], timeout: float = 15.0) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False)


def _get_wlan0_ip() -> str:
    res = _run_cap(["ip", "-4", "-o", "addr", "show", "dev", "wlan0"], timeout=3.0)
    if res.returncode != 0:
        return ""
    m = re.search(r"\binet\s+(\d+\.\d+\.\d+\.\d+)", res.stdout)
    return m.group(1) if m else ""


def _get_power_save() -> str:
    iw_bin = shutil.which("iw") or "/usr/sbin/iw"
    if not os.path.exists(iw_bin):
        return "unknown"
    res = _run_cap([iw_bin, "dev", "wlan0", "get", "power_save"], timeout=2.0)
    if "off" in res.stdout.lower():
        return "off"
    if "on" in res.stdout.lower():
        return "on"
    return "unknown"


def _set_power_save_off() -> None:
    iw_bin = shutil.which("iw") or "/usr/sbin/iw"
    if os.path.exists(iw_bin):
        _run_cap([iw_bin, "dev", "wlan0", "set", "power_save", "off"], timeout=2.0)


def _saved_wifi_profiles() -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    res = _run_cap(["nmcli", "-t", "-f", "NAME,UUID,TYPE,DEVICE", "connection", "show"], timeout=5.0)
    if res.returncode != 0:
        return out
    for raw in res.stdout.splitlines():
        parts = split_nmcli_terse(raw)
        if len(parts) >= 4 and parts[2] == "802-11-wireless":
            name, uuid, _, dev = parts[0], parts[1], parts[2], parts[3]
            ssid_res = _run_cap(
                ["nmcli", "-g", "802-11-wireless.ssid", "connection", "show", uuid],
                timeout=3.0,
            )
            ssid = ssid_res.stdout.strip() if ssid_res.returncode == 0 else name
            out.append({"name": name, "uuid": uuid, "ssid": ssid or name, "active": dev == "wlan0"})
    return out


def _harden_wifi_profile(uuid: str) -> None:
    if not uuid:
        return
    _run_cap(
        [
            "nmcli",
            "connection",
            "modify",
            uuid,
            "802-11-wireless.powersave",
            "2",
            "connection.autoconnect",
            "yes",
            "connection.autoconnect-retries",
            "0",
            "connection.autoconnect-priority",
            "50",
        ],
        timeout=5.0,
    )


def cmd_wifi_status() -> Dict[str, Any]:
    radio = "unknown"
    r_res = _run_cap(["nmcli", "radio", "wifi"], timeout=3.0)
    if r_res.returncode == 0:
        radio = "on" if "enabled" in r_res.stdout.lower() else "off"

    profiles = _saved_wifi_profiles()
    active_ssid = ""
    for prof in profiles:
        if prof.get("active"):
            active_ssid = prof.get("ssid") or prof.get("name") or ""
            break

    signal = 0
    if active_ssid:
        w_res = _run_cap(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "device", "wifi", "list", "--rescan", "no"], timeout=4.0)
        for ln in w_res.stdout.splitlines():
            cols = split_nmcli_terse(ln)
            if len(cols) >= 3 and cols[0].strip() == "*":
                active_ssid = cols[1] or active_ssid
                try:
                    signal = int(cols[2])
                except ValueError:
                    pass
                break

    return {
        "ok": True,
        "radio": radio,
        "connected_ssid": active_ssid,
        "ip": _get_wlan0_ip(),
        "signal": signal,
        "power_save": _get_power_save(),
        "saved_profiles": profiles,
    }


def cmd_wifi_scan() -> Dict[str, Any]:
    _run_cap(["rfkill", "unblock", "wifi"], timeout=3.0)
    _run_cap(["nmcli", "radio", "wifi", "on"], timeout=4.0)
    _set_power_save_off()

    res = _run_cap(
        ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,CHAN", "device", "wifi", "list", "--rescan", "yes"],
        timeout=14.0,
    )
    if res.returncode != 0:
        res = _run_cap(
            ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,CHAN", "device", "wifi", "list"],
            timeout=10.0,
        )

    status = cmd_wifi_status()
    saved_ssids = {p.get("ssid", ""): p.get("uuid", "") for p in status.get("saved_profiles", [])}
    best_by_ssid: Dict[str, Dict[str, Any]] = {}

    for ln in res.stdout.splitlines():
        cols = split_nmcli_terse(ln)
        if len(cols) < 4:
            continue
        in_use = cols[0].strip() == "*"
        ssid = cols[1].strip()
        if not ssid:
            continue
        try:
            sig = int(cols[2].strip() or "0")
        except ValueError:
            sig = 0
        sec = cols[3].strip() or "OPEN"
        chan = cols[4].strip() if len(cols) >= 5 else ""

        prev = best_by_ssid.get(ssid)
        if prev is None or in_use or (not prev["in_use"] and sig > prev["signal"]):
            best_by_ssid[ssid] = {
                "ssid": ssid,
                "signal": sig,
                "security": sec,
                "chan": chan,
                "in_use": in_use,
                "saved": ssid in saved_ssids,
                "uuid": saved_ssids.get(ssid, ""),
            }

    nets = sorted(
        best_by_ssid.values(),
        key=lambda x: (0 if x["in_use"] else (1 if x["saved"] else 2), -int(x["signal"]), x["ssid"].lower()),
    )
    status["networks"] = nets
    if res.returncode != 0 and not nets:
        status["ok"] = False
        status["error"] = (res.stderr or res.stdout or "Wi-Fi scan failed").strip()
    return status


def cmd_wifi_connect(payload: Dict[str, Any]) -> Dict[str, Any]:
    ssid = str(payload.get("ssid") or "").strip()
    password = payload.get("password")
    hidden = bool(payload.get("hidden", False))
    if not ssid:
        return {"ok": False, "error": "SSID cannot be empty."}

    _run_cap(["rfkill", "unblock", "wifi"], timeout=3.0)
    _run_cap(["nmcli", "radio", "wifi", "on"], timeout=5.0)
    _set_power_save_off()

    profiles = _saved_wifi_profiles()
    matching = [p for p in profiles if p.get("ssid") == ssid or p.get("name") == ssid]

    if password is not None:
        pwd_str = str(password)
        for prof in matching:
            _run_cap(["nmcli", "connection", "delete", prof["uuid"]], timeout=5.0)
        cmd = ["nmcli", "--wait", "22", "device", "wifi", "connect", ssid, "ifname", "wlan0"]
        if pwd_str:
            cmd.extend(["password", pwd_str])
        if hidden:
            cmd.extend(["hidden", "yes"])
        res = _run_cap(cmd, timeout=26.0)
    elif matching:
        res = _run_cap(["nmcli", "--wait", "20", "connection", "up", matching[0]["uuid"], "ifname", "wlan0"], timeout=24.0)
        if res.returncode != 0:
            res = _run_cap(["nmcli", "--wait", "20", "device", "wifi", "connect", ssid, "ifname", "wlan0"], timeout=24.0)
    else:
        cmd = ["nmcli", "--wait", "20", "device", "wifi", "connect", ssid, "ifname", "wlan0"]
        if hidden:
            cmd.extend(["hidden", "yes"])
        res = _run_cap(cmd, timeout=24.0)

    if res.returncode != 0:
        err = (res.stderr or res.stdout or "Failed to connect").strip()
        return {"ok": False, "error": err[:160]}

    for prof in _saved_wifi_profiles():
        if prof.get("active") or prof.get("ssid") == ssid:
            _harden_wifi_profile(prof["uuid"])
    _set_power_save_off()

    st = cmd_wifi_status()
    st["message"] = f"Connected to {ssid} ({st.get('ip') or 'DHCP pending'})"
    return st


def cmd_wifi_forget(payload: Dict[str, Any]) -> Dict[str, Any]:
    ssid = str(payload.get("ssid") or "").strip()
    uuid = str(payload.get("uuid") or "").strip()
    targets: List[str] = [uuid] if uuid else []
    if not targets and ssid:
        targets = [p["uuid"] for p in _saved_wifi_profiles() if p.get("ssid") == ssid or p.get("name") == ssid]
    if not targets:
        return {"ok": False, "error": "Saved Wi-Fi profile not found."}

    ok_any = False
    last_err = ""
    for u in targets:
        r = _run_cap(["nmcli", "connection", "delete", u], timeout=8.0)
        if r.returncode == 0:
            ok_any = True
        else:
            last_err = (r.stderr or r.stdout).strip()
    if not ok_any:
        return {"ok": False, "error": last_err or "Could not forget profile (netplan-managed?)"}
    return {"ok": True, "message": f"Forgot {ssid or uuid}"}


def cmd_wifi_toggle(state: str) -> Dict[str, Any]:
    val = "on" if state == "on" else "off"
    if val == "on":
        _run_cap(["rfkill", "unblock", "wifi"], timeout=3.0)
    r = _run_cap(["nmcli", "radio", "wifi", val], timeout=6.0)
    if val == "on":
        _set_power_save_off()
    if r.returncode != 0:
        return {"ok": False, "error": (r.stderr or r.stdout or "Toggle failed").strip()}
    return cmd_wifi_status()


def cmd_wifi_quickfix() -> Dict[str, Any]:
    _run_cap(["rfkill", "unblock", "wifi"], timeout=3.0)
    _run_cap(["nmcli", "radio", "wifi", "on"], timeout=5.0)
    _set_power_save_off()
    _run_cap(["nmcli", "--wait", "15", "device", "connect", "wlan0"], timeout=18.0)
    _set_power_save_off()
    st = cmd_wifi_status()
    st["message"] = f"Wi-Fi Refresh: {st.get('connected_ssid') or 'idle'} ({st.get('ip') or 'no IP'})"
    return st


def _apt_env() -> Dict[str, str]:
    env = os.environ.copy()
    env["DEBIAN_FRONTEND"] = "noninteractive"
    return env


def _stream_cmd(cmd: List[str]) -> int:
    proc = subprocess.Popen(
        cmd,
        env=_apt_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    assert proc.stdout is not None
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
    return proc.wait()


def cmd_apt_update() -> int:
    return _stream_cmd(["apt-get", "update"])


def cmd_apt_install(pkgs: List[str]) -> int:
    if not pkgs or not all(is_valid_pkg_name(p) for p in pkgs):
        sys.stderr.write("Invalid package name.\n")
        return 2
    lists_dir = "/var/lib/apt/lists"
    has_lists = os.path.isdir(lists_dir) and any(
        fn != "lock" and fn != "partial" for fn in os.listdir(lists_dir)
    )
    if not has_lists:
        rc_upd = _stream_cmd(["apt-get", "update"])
        if rc_upd != 0:
            sys.stdout.write("Warning: apt-get update failed, trying install anyway...\n")
            sys.stdout.flush()
    rc = _stream_cmd(["apt-get", "install", "-y", *pkgs])
    if rc != 0:
        sys.stdout.write("Refreshing apt lists and retrying install...\n")
        sys.stdout.flush()
        _stream_cmd(["apt-get", "update"])
        rc = _stream_cmd(["apt-get", "install", "-y", *pkgs])
    return rc


def cmd_apt_remove(pkgs: List[str]) -> int:
    if not pkgs or not all(is_valid_pkg_name(p) for p in pkgs):
        sys.stderr.write("Invalid package name.\n")
        return 2
    return _stream_cmd(["apt-get", "remove", "-y", *pkgs])


def _read_stdin_json() -> Dict[str, Any]:
    raw = sys.stdin.read().strip()
    if not raw:
        return {}
    data = json.loads(raw)
    return data if isinstance(data, dict) else {}


def main(argv: Optional[List[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        sys.stderr.write("Missing subcommand.\n")
        return 2
    sub = args[0]

    if sub == "wifi-status":
        print(json.dumps(cmd_wifi_status()))
        return 0
    if sub == "wifi-scan":
        print(json.dumps(cmd_wifi_scan()))
        return 0
    if sub == "wifi-connect":
        print(json.dumps(cmd_wifi_connect(_read_stdin_json())))
        return 0
    if sub == "wifi-forget":
        print(json.dumps(cmd_wifi_forget(_read_stdin_json())))
        return 0
    if sub == "wifi-toggle":
        state = args[1] if len(args) > 1 else "on"
        print(json.dumps(cmd_wifi_toggle(state)))
        return 0
    if sub == "wifi-quickfix":
        print(json.dumps(cmd_wifi_quickfix()))
        return 0
    if sub == "apt-update":
        return cmd_apt_update()
    if sub == "apt-install":
        return cmd_apt_install(args[1:])
    if sub == "apt-remove":
        return cmd_apt_remove(args[1:])

    sys.stderr.write(f"Unknown subcommand: {sub}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
