#!/usr/bin/env bash
set -u

# PIBos Custom Performance & Low-Latency USB Daemon
# Tunes Pi 3B VM/network/USB scheduling, CPU governor ramp, and Wi-Fi power saving.

SYSCTL_CONF="/etc/sysctl.d/99-pibos-perf.conf"
cat <<'EOF' > "${SYSCTL_CONF}" 2>/dev/null || true
# PIBos low-latency ZRAM + USB-serial streaming tuning
vm.swappiness = 100
vm.page-cluster = 0
vm.vfs_cache_pressure = 75
vm.dirty_ratio = 15
vm.dirty_background_ratio = 5
net.core.rmem_default = 262144
net.core.rmem_max = 4194304
net.core.wmem_default = 262144
net.core.wmem_max = 4194304
net.ipv4.tcp_fastopen = 3
kernel.sched_autogroup_enabled = 0
EOF

sysctl --system >/dev/null 2>&1 || sysctl -p "${SYSCTL_CONF}" >/dev/null 2>&1 || true

# Disable USB selective autosuspend so TI-83 Premium CE never resets mid-frame
if [[ -w /sys/module/usbcore/parameters/autosuspend ]]; then
  echo -1 > /sys/module/usbcore/parameters/autosuspend 2>/dev/null || true
fi
for pctrl in /sys/bus/usb/devices/*/power/control; do
  [[ -w "${pctrl}" ]] && echo "on" > "${pctrl}" 2>/dev/null || true
done

# CPU frequency scaling: snappy ramp for smooth 60fps Xorg / FFmpeg / Doom / OpenArena
for gov in /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor; do
  [[ -w "${gov}" ]] && echo "ondemand" > "${gov}" 2>/dev/null || true
done
if [[ -w /sys/devices/system/cpu/cpufreq/ondemand/up_threshold ]]; then
  echo 35 > /sys/devices/system/cpu/cpufreq/ondemand/up_threshold 2>/dev/null || true
fi
if [[ -w /sys/devices/system/cpu/cpufreq/ondemand/sampling_down_factor ]]; then
  echo 25 > /sys/devices/system/cpu/cpufreq/ondemand/sampling_down_factor 2>/dev/null || true
fi

# Prevent console screen blanking on HDMI
if command -v setterm >/dev/null 2>&1 && [[ -w /dev/tty1 ]]; then
  setterm -blank 0 -powerdown 0 -cursor off >/dev/tty1 2>/dev/null || true
fi

# Keep Pi 3B BCM43438 Wi-Fi responsive (zero packet-drop power saving)
command -v rfkill >/dev/null 2>&1 && rfkill unblock wifi >/dev/null 2>&1 || true
command -v iw >/dev/null 2>&1 && iw dev wlan0 set power_save off >/dev/null 2>&1 || true

# I/O scheduler tuning on microSD: mq-deadline / kyber lowers frame hitches
for sched in /sys/block/mmcblk*/queue/scheduler; do
  if [[ -w "${sched}" ]]; then
    if grep -q "mq-deadline" "${sched}" 2>/dev/null; then
      echo "mq-deadline" > "${sched}" 2>/dev/null || true
    fi
  fi
done

exit 0
