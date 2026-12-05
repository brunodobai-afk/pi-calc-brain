#!/usr/bin/env bash
set -euo pipefail

# Pi-Brain Setup & Auto-Login Installer
# Run manually:    bash /boot/firmware/pibrain/setup_pi.sh
# Unattended boot: bash /boot/firmware/pibrain/setup_pi.sh --auto

AUTO_MODE=0
if [[ "${1:-}" == "--auto" ]]; then
  AUTO_MODE=1
fi

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_FILE="${SRC_DIR}/last_install.log"
: > "${LOG_FILE}" 2>/dev/null || LOG_FILE="/tmp/pibrain_install.log"

log_msg() {
  echo "$*" | tee -a "${LOG_FILE}" >/dev/null || true
  if [[ "${AUTO_MODE}" -eq 1 && -w /dev/tty1 ]]; then
    echo "$*" > /dev/tty1 2>/dev/null || true
  else
    echo "$*"
  fi
}

# Detect actual non-root Pi user even when invoked by cloud-init as root
if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
  TARGET_USER="${SUDO_USER}"
elif [[ "${EUID:-$(id -u)}" -eq 0 ]]; then
  TARGET_USER="$(awk -F: '$3 >= 1000 && $3 < 60000 {print $1; exit}' /etc/passwd)"
  TARGET_USER="${TARGET_USER:-pi}"
else
  TARGET_USER="${USER}"
fi

HOME_DIR="$(eval echo "~${TARGET_USER}")"
INSTALL_DIR="/opt/pibrain"
GAMES_DIR="${HOME_DIR}/pi_games"
export DEBIAN_FRONTEND=noninteractive
export PATH="/usr/games:${PATH}"

log_msg "========================================"
log_msg "  Updating Pi-Brain (user=${TARGET_USER})..."
log_msg "========================================"

# Step 1: Offline priority config (autologin + services) so it NEVER depends on network
sudo usermod -aG dialout,input,audio,video,render "${TARGET_USER}" || true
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

# Re-disable cloud-init in cmdline.txt and enable headless HDMI KMS + stable BCM43438 Wi-Fi
if [[ -f /boot/firmware/cmdline.txt ]]; then
  CMD_CUR="$(tr -d '\r\n' < /boot/firmware/cmdline.txt)"
  CMD_NEW="${CMD_CUR}"
  grep -q "cloud-init=disabled" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} cloud-init=disabled"
  grep -q "video=HDMI-A-1:" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} video=HDMI-A-1:640x480@60D"
  grep -q "brcmfmac.roamoff=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} brcmfmac.roamoff=1"
  grep -q "brcmfmac.feature_disable=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} brcmfmac.feature_disable=0x82000"
  if [[ "${CMD_NEW}" != "${CMD_CUR}" ]]; then
    printf '%s\n' "${CMD_NEW}" | sudo tee /boot/firmware/cmdline.txt >/dev/null
  fi
fi
printf 'options brcmfmac roamoff=1 feature_disable=0x82000\n' | sudo tee /etc/modprobe.d/pibrain-brcmfmac.conf >/dev/null || true

sudo mkdir -p "${INSTALL_DIR}/games" "${INSTALL_DIR}/media"
sudo cp -f "${SRC_DIR}/"*.py "${INSTALL_DIR}/"
sudo cp -f "${SRC_DIR}/games/"* "${INSTALL_DIR}/games/"
if compgen -G "${SRC_DIR}/media/*" >/dev/null; then
  sudo cp -f "${SRC_DIR}/media/"* "${INSTALL_DIR}/media/"
fi
sudo touch "${INSTALL_DIR}/.just_updated"
sudo chown -R "${TARGET_USER}:${TARGET_USER}" "${INSTALL_DIR}"

mkdir -p "${GAMES_DIR}"
chown -R "${TARGET_USER}:${TARGET_USER}" "${GAMES_DIR}"

# Show banner on calculator if already connected over USB
if command -v python3 >/dev/null 2>&1; then
  timeout 3 python3 "${INSTALL_DIR}/pibrain_launcher.py" --banner "Updating Pi-Brain..." >/dev/null 2>&1 || true
fi

sudo cp -f "${SRC_DIR}/pibrain-update.sh" /usr/local/bin/pibrain-update.sh
sudo chmod +x /usr/local/bin/pibrain-update.sh
if [[ -f "${INSTALL_DIR}/pibrain_admin_helper.py" ]]; then
  sudo mkdir -p /usr/local/sbin
  sudo cp -f "${INSTALL_DIR}/pibrain_admin_helper.py" /usr/local/sbin/pibrain-admin-helper
  sudo chmod +x /usr/local/sbin/pibrain-admin-helper
fi

sed \
  -e "s|__USER__|${TARGET_USER}|g" \
  -e "s|__GAMES_DIR__|${GAMES_DIR}|g" \
  "${SRC_DIR}/pibrain-update.service" | sudo tee /etc/systemd/system/pibrain-update.service >/dev/null

sed \
  -e "s|__USER__|${TARGET_USER}|g" \
  -e "s|__GAMES_DIR__|${GAMES_DIR}|g" \
  "${SRC_DIR}/pibrain.service" | sudo tee /etc/systemd/system/pibrain.service >/dev/null

sudo systemctl daemon-reload
sudo systemctl enable pibrain-update.service pibrain.service >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block pibrain.service >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block getty@tty1.service >> "${LOG_FILE}" 2>&1 || true

# Step 2: Wait briefly for Wi-Fi on boot, then install core + X11 typing + Browser
log_msg "[2/4] Waiting for network & installing X11/Browser packages..."
for _ in $(seq 1 15); do
  if ping -c1 -W1 1.1.1.1 >/dev/null 2>&1 || ping -c1 -W1 8.8.8.8 >/dev/null 2>&1; then
    break
  fi
  sleep 2
done

sudo apt-get update >> "${LOG_FILE}" 2>&1 || true
sudo apt-get install -y --no-install-recommends \
  python3-serial python3-pil python3-numpy python3-pygame \
  python3-xlib xdotool python3-lz4 xvfb openbox xterm ffmpeg curl >> "${LOG_FILE}" 2>&1 || true
sudo apt-get install -y --no-install-recommends \
  xserver-xorg xserver-xorg-legacy libgl1-mesa-dri mesa-utils >> "${LOG_FILE}" 2>&1 || true
sudo apt-get install -y netsurf-gtk >> "${LOG_FILE}" 2>&1 || true
sudo apt-get install -y python3-evdev >> "${LOG_FILE}" 2>&1 || true
sudo curl -fsSL https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp >> "${LOG_FILE}" 2>&1 && sudo chmod a+rx /usr/local/bin/yt-dlp || true

# Restart Pi-Brain immediately so X11 typing & Browser work right away
sudo /usr/local/bin/pibrain-update.sh "${TARGET_USER}" "${GAMES_DIR}" >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block pibrain.service >> "${LOG_FILE}" 2>&1 || true

# Step 3: Install Freedoom (DOOM) & OpenArena cleanly
log_msg "[3/4] Installing Freedoom (DOOM engine)..."
sudo apt-get install -y chocolate-doom freedoom >> "${LOG_FILE}" 2>&1 || true
if command -v chocolate-doom >/dev/null 2>&1; then
  IWAD=""
  for cand in /usr/share/games/doom/freedoom1.wad /usr/share/doom/freedoom1.wad /usr/share/games/doom/freedoom2.wad /usr/share/doom/freedoom2.wad; do
    if [[ -f "${cand}" ]]; then
      IWAD="${cand}"
      break
    fi
  done
  if [[ -n "${IWAD}" ]]; then
    cp -f "${SRC_DIR}/drop_games/Freedoom_3D.sh" "${GAMES_DIR}/Freedoom_3D.sh"
    chmod +x "${GAMES_DIR}/Freedoom_3D.sh"
    log_msg "Configured Freedoom_3D.sh (${IWAD}, 160x120 fast)"
  fi
fi

INSTALL_OA="y"
if [[ "${AUTO_MODE}" -eq 0 ]]; then
  read -rp "Install/Update OpenArena (~500MB)? [Y/n] " INSTALL_OA
fi
if [[ -z "${INSTALL_OA}" || "${INSTALL_OA}" =~ ^[Yy]$ ]]; then
  log_msg "[4/4] Installing OpenArena (may take a few minutes)..."
  sudo apt-get install -y openarena >> "${LOG_FILE}" 2>&1 || true
  if command -v openarena >/dev/null 2>&1; then
    cp -f "${SRC_DIR}/drop_games/OpenArena_3D.sh" "${GAMES_DIR}/OpenArena_3D.sh"
    chmod +x "${GAMES_DIR}/OpenArena_3D.sh"
    log_msg "Configured OpenArena_3D.sh (GPU + 240x180)"
  fi
fi

chown -R "${TARGET_USER}:${TARGET_USER}" "${GAMES_DIR}" "${INSTALL_DIR}"
sudo /usr/local/bin/pibrain-update.sh "${TARGET_USER}" "${GAMES_DIR}" >> "${LOG_FILE}" 2>&1 || true
sudo systemctl restart --no-block pibrain.service >> "${LOG_FILE}" 2>&1 || true

log_msg "========================================"
log_msg "  Pi-Brain Setup Complete! Active=$(systemctl is-active pibrain.service || true)"
log_msg "========================================"
