#!/usr/bin/env bash
set -euo pipefail

# PIBos Setup, Custom Daemons, Strip & Auto-Login Installer
# Run manually:    bash /boot/firmware/pibos/setup_pi.sh
# Unattended boot: bash /boot/firmware/pibos/setup_pi.sh --auto

AUTO_MODE=0
if [[ "${1:-}" == "--auto" ]]; then
  AUTO_MODE=1
fi

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="${SRC_DIR}/last_install.log"
: > "${LOG_FILE}" 2>/dev/null || LOG_FILE="/tmp/pibos_install.log"

log_msg() {
  echo "$*" | tee -a "${LOG_FILE}" >/dev/null || true
  if [[ "${AUTO_MODE}" -eq 1 && -w /dev/tty1 ]]; then
    echo "$*" > /dev/tty1 2>/dev/null || true
  else
    echo "$*"
  fi
}

if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  TARGET_USER="${SUDO_USER}"
elif [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
  TARGET_USER="$(awk -F: '$3 >= 1000 && $3 < 60000 {print $1; exit}' /etc/passwd)"
  TARGET_USER="${TARGET_USER:-pibos}"
else
  TARGET_USER="${USER}"
fi

HOME_DIR="$(eval echo "~${TARGET_USER}")"
INSTALL_DIR="/opt/pibos"
GAMES_DIR="${HOME_DIR}/pibos_games"
export DEBIAN_FRONTEND=noninteractive
export PATH="/usr/games:${PATH}"

log_msg "========================================"
log_msg "  Installing PIBos (user=${TARGET_USER})..."
log_msg "========================================"

sudo usermod -aG dialout,input,audio,video,render,tty,netdev "${TARGET_USER}" || true
sudo mkdir -p /etc/X11
printf 'allowed_users=anybody\nneeds_root_rights=yes\n' | sudo tee /etc/X11/Xwrapper.config >/dev/null || true

sudo mkdir -p /etc/systemd/system/getty@tty1.service.d
cat <<EOF | sudo tee /etc/systemd/system/getty@tty1.service.d/autologin.conf >/dev/null
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin ${TARGET_USER} --noclear %I 38400 linux
EOF

sudo mkdir -p /etc/cloud
sudo touch /etc/cloud/cloud-init.disabled

if [[ -f /boot/firmware/cmdline.txt ]]; then
  CMD_CUR="$(tr -d '\r\n' < /boot/firmware/cmdline.txt)"
  CMD_NEW="${CMD_CUR}"
  grep -q "cloud-init=disabled" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} cloud-init=disabled"
  grep -q "logo.nologo" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} logo.nologo"
  grep -qw "quiet" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} quiet"
  grep -qw "splash" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} splash"
  grep -q "vt.global_cursor_default=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} vt.global_cursor_default=0"
  grep -q "loglevel=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} loglevel=3"
  grep -q "video=HDMI-A-1:" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} video=HDMI-A-1:640x480@60D"
  grep -q "brcmfmac.roamoff=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} brcmfmac.roamoff=1"
  grep -q "brcmfmac.feature_disable=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} brcmfmac.feature_disable=0x82000"
  if [[ "${CMD_NEW}" != "${CMD_CUR}" ]]; then
    printf '%s\n' "${CMD_NEW}" | sudo tee /boot/firmware/cmdline.txt >/dev/null
  fi
fi
printf 'options brcmfmac roamoff=1 feature_disable=0x82000\n' | sudo tee /etc/modprobe.d/pibos-brcmfmac.conf >/dev/null || true

sudo mkdir -p "${INSTALL_DIR}/games" "${INSTALL_DIR}/media" "${GAMES_DIR}"
sudo cp -f "${SRC_DIR}/"*.py "${INSTALL_DIR}/"
for shf in "${SRC_DIR}/"*.sh; do
  [[ -f "${shf}" ]] || continue
  sudo cp -f "${shf}" "${INSTALL_DIR}/"
  sudo chmod +x "${INSTALL_DIR}/$(basename "${shf}")" || true
done
sudo cp -f "${SRC_DIR}/games/"* "${INSTALL_DIR}/games/"
if compgen -G "${SRC_DIR}/media/*" >/dev/null; then
  sudo cp -f "${SRC_DIR}/media/"* "${INSTALL_DIR}/media/"
fi
sudo touch "${INSTALL_DIR}/.just_updated"
sudo chown -R "${TARGET_USER}:${TARGET_USER}" "${INSTALL_DIR}" "${GAMES_DIR}"

if command -v python3 >/dev/null 2>&1; then
  timeout 3 python3 "${INSTALL_DIR}/pibrain_launcher.py" --banner "Installing PIBos..." >/dev/null 2>&1 || true
fi

sudo mkdir -p /usr/local/bin /usr/local/sbin
sudo cp -f "${SRC_DIR}/pibos-update.sh" /usr/local/bin/pibos-update.sh
sudo chmod +x /usr/local/bin/pibos-update.sh
sudo cp -f "${SRC_DIR}/pibos_perf_daemon.sh" /usr/local/sbin/pibos-perf-daemon.sh
sudo cp -f "${SRC_DIR}/pibos_zram.sh" /usr/local/sbin/pibos-zram.sh
sudo chmod +x /usr/local/sbin/pibos-perf-daemon.sh /usr/local/sbin/pibos-zram.sh

if [[ -f "${INSTALL_DIR}/pibrain_admin_helper.py" ]]; then
  sudo cp -f "${INSTALL_DIR}/pibrain_admin_helper.py" /usr/local/sbin/pibos-admin-helper
  sudo chmod +x /usr/local/sbin/pibos-admin-helper
  sudo ln -sf /usr/local/sbin/pibos-admin-helper /usr/local/sbin/pibrain-admin-helper
fi

for unit_name in pibos.service pibos-update.service pibos-splash.service pibos-perf.service pibos-zram.service; do
  if [[ -f "${SRC_DIR}/${unit_name}" ]]; then
    sed \
      -e "s|__USER__|${TARGET_USER}|g" \
      -e "s|__GAMES_DIR__|${GAMES_DIR}|g" \
      "${SRC_DIR}/${unit_name}" | sudo tee "/etc/systemd/system/${unit_name}" >/dev/null
  fi
done

sudo systemctl daemon-reload
sudo systemctl disable pibrain.service pibrain-update.service >/dev/null 2>&1 || true
sudo systemctl enable pibos-update.service pibos-perf.service pibos-zram.service pibos-splash.service pibos.service >> "${LOG_FILE}" 2>&1 || true
sudo systemctl start --no-block pibos-zram.service pibos-perf.service >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block pibos.service >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block getty@tty1.service >> "${LOG_FILE}" 2>&1 || true

# Apply stripping & nodoc config first so all APT installs stay razor-thin
log_msg "[2/4] Stripping bloat & waiting for network..."
sudo bash "${INSTALL_DIR}/pibos_strip.sh" >> "${LOG_FILE}" 2>&1 || true
for _ in $(seq 1 15); do
  if ping -c1 -W1 1.1.1.1 >/dev/null 2>&1 || ping -c1 -W1 8.8.8.8 >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

sudo apt-get update >> "${LOG_FILE}" 2>&1 || true
sudo apt-get install -y --no-install-recommends \
  python3-serial python3-pil python3-numpy python3-pygame \
  python3-xlib python3-evdev python3-lz4 xdotool xvfb openbox xterm \
  ffmpeg curl alsa-utils avahi-daemon netsurf-gtk \
  xserver-xorg xserver-xorg-legacy libgl1-mesa-dri mesa-utils >> "${LOG_FILE}" 2>&1 || true
sudo curl -fsSL https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp >> "${LOG_FILE}" 2>&1 && sudo chmod a+rx /usr/local/bin/yt-dlp || true

# Export static PNG copies of PIBos logo & icon
if python3 -c "import PIL, numpy" >/dev/null 2>&1; then
  sudo python3 "${INSTALL_DIR}/pibos_splash.py" --export-png "${INSTALL_DIR}/pibos_logo.png" --width 640 --height 480 >/dev/null 2>&1 || true
  sudo python3 "${INSTALL_DIR}/pibos_splash.py" --export-icon "${INSTALL_DIR}/pibos_icon.png" --size 128 >/dev/null 2>&1 || true
fi

log_msg "[3/4] Installing Freedoom (DOOM) & OpenArena..."
sudo apt-get install -y --no-install-recommends chocolate-doom freedoom openarena >> "${LOG_FILE}" 2>&1 || true
for gsh in Freedoom_3D.sh OpenArena_3D.sh; do
  if [[ -f "${SRC_DIR}/drop_games/${gsh}" ]]; then
    cp -f "${SRC_DIR}/drop_games/${gsh}" "${GAMES_DIR}/${gsh}"
    chmod +x "${GAMES_DIR}/${gsh}"
  fi
done

sudo apt-get clean >> "${LOG_FILE}" 2>&1 || true
sudo chown -R "${TARGET_USER}:${TARGET_USER}" "${GAMES_DIR}" "${INSTALL_DIR}"
sudo /usr/local/bin/pibos-update.sh "${TARGET_USER}" "${GAMES_DIR}" >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block pibos.service >> "${LOG_FILE}" 2>&1 || true

log_msg "========================================"
log_msg "  PIBos Setup Complete! Active=$(systemctl is-active pibos.service || true)"
log_msg "========================================"
