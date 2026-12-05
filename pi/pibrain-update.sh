#!/usr/bin/env bash
set -euo pipefail

# Syncs Pi-Brain Python code, built-in games, drop_games, and pibrain.service
# from /boot/firmware/pibrain (Windows-writable FAT32 bootfs) on boot if changed.
# Usage: pibrain-update.sh <target_user> <games_dir>

TARGET_USER="${1:-pi}"
GAMES_DIR="${2:-/home/${TARGET_USER}/pi_games}"
SRC_DIR="/boot/firmware/pibrain"
INSTALL_DIR="/opt/pibrain"
STAMP_FILE="${INSTALL_DIR}/.bootfs_sync_hash"

if [[ ! -d "${SRC_DIR}" ]]; then
  exit 0
fi

# Compute combined checksum of tracked bootfs payload files
NEW_HASH="$(
  {
    sha256sum "${SRC_DIR}"/*.py 2>/dev/null || true
    sha256sum "${SRC_DIR}/pibrain.service" 2>/dev/null || true
    sha256sum "${SRC_DIR}/pibrain-update.sh" 2>/dev/null || true
    sha256sum "${SRC_DIR}/games/"* 2>/dev/null || true
    sha256sum "${SRC_DIR}/drop_games/"* 2>/dev/null || true
    stat -c '%n:%s:%Y' "${SRC_DIR}/media/"* 2>/dev/null || true
  } | sha256sum | awk '{print $1}'
)"

OLD_HASH=""
if [[ -f "${STAMP_FILE}" ]]; then
  OLD_HASH="$(cat "${STAMP_FILE}" 2>/dev/null || true)"
fi

if [[ "${NEW_HASH}" == "${OLD_HASH}" && -n "${NEW_HASH}" ]]; then
  exit 0
fi

echo "========================================"
echo "  Updating Pi-Brain..."
echo "========================================"

if [[ -f "${INSTALL_DIR}/pibrain_launcher.py" ]]; then
  timeout 3 /usr/bin/python3 "${INSTALL_DIR}/pibrain_launcher.py" --banner "Updating Pi-Brain..." >/dev/null 2>&1 || true
fi

mkdir -p "${INSTALL_DIR}/games" "${GAMES_DIR}"

cp -f "${SRC_DIR}"/*.py "${INSTALL_DIR}/"
if compgen -G "${SRC_DIR}/games/*" >/dev/null; then
  cp -f "${SRC_DIR}/games/"* "${INSTALL_DIR}/games/"
fi
if compgen -G "${SRC_DIR}/media/*" >/dev/null; then
  mkdir -p "${INSTALL_DIR}/media"
  for mfile in "${SRC_DIR}/media/"*; do
    mbase="$(basename "${mfile}")"
    [[ "${mbase}" == .* ]] && continue
    if [[ ! -f "${INSTALL_DIR}/media/${mbase}" ]] || ! cmp -s "${mfile}" "${INSTALL_DIR}/media/${mbase}"; then
      cp -f "${mfile}" "${INSTALL_DIR}/media/${mbase}"
    fi
  done
fi
touch "${INSTALL_DIR}/.just_updated"
chown -R "${TARGET_USER}:${TARGET_USER}" "${INSTALL_DIR}"

if compgen -G "${SRC_DIR}/drop_games/*" >/dev/null; then
  for item in "${SRC_DIR}/drop_games/"*; do
    base="$(basename "${item}")"
    [[ "${base}" == ".keep" || "${base}" == ".gitkeep" || "${base}" == "README.txt" ]] && continue
    cp -rf "${item}" "${GAMES_DIR}/"
  done
  find "${GAMES_DIR}" -maxdepth 2 -name "*.sh" -exec chmod +x {} +
  chown -R "${TARGET_USER}:${TARGET_USER}" "${GAMES_DIR}"
fi

if [[ -f "${SRC_DIR}/pibrain.service" ]]; then
  TMP_UNIT="$(mktemp)"
  sed \
    -e "s|__USER__|${TARGET_USER}|g" \
    -e "s|__GAMES_DIR__|${GAMES_DIR}|g" \
    "${SRC_DIR}/pibrain.service" > "${TMP_UNIT}"
  if ! cmp -s "${TMP_UNIT}" /etc/systemd/system/pibrain.service 2>/dev/null; then
    cp -f "${TMP_UNIT}" /etc/systemd/system/pibrain.service
    systemctl daemon-reload
  fi
  rm -f "${TMP_UNIT}"
fi

# Ensure headless HDMI KMS output & non-root Xorg wrapper for Pi 3B GPU acceleration
if [[ -f "${SRC_DIR}/pibrain-update.sh" ]] && ! cmp -s "${SRC_DIR}/pibrain-update.sh" /usr/local/bin/pibrain-update.sh 2>/dev/null; then
  cp -f "${SRC_DIR}/pibrain-update.sh" /usr/local/bin/pibrain-update.sh 2>/dev/null || true
  chmod +x /usr/local/bin/pibrain-update.sh 2>/dev/null || true
fi
if [[ -f "${INSTALL_DIR}/pibrain_admin_helper.py" ]] && ! cmp -s "${INSTALL_DIR}/pibrain_admin_helper.py" /usr/local/sbin/pibrain-admin-helper 2>/dev/null; then
  mkdir -p /usr/local/sbin
  cp -f "${INSTALL_DIR}/pibrain_admin_helper.py" /usr/local/sbin/pibrain-admin-helper 2>/dev/null || true
  chmod +x /usr/local/sbin/pibrain-admin-helper 2>/dev/null || true
fi
usermod -aG dialout,input,audio,video,render,tty,netdev "${TARGET_USER}" >/dev/null 2>&1 || true
mkdir -p /etc/X11
printf 'allowed_users=anybody\nneeds_root_rights=yes\n' > /etc/X11/Xwrapper.config 2>/dev/null || true
if [[ -f /boot/firmware/cmdline.txt ]]; then
  CMD_CUR="$(tr -d '\r\n' < /boot/firmware/cmdline.txt)"
  CMD_NEW="${CMD_CUR}"
  grep -q "video=HDMI-A-1:" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} video=HDMI-A-1:640x480@60D"
  grep -q "brcmfmac.roamoff=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} brcmfmac.roamoff=1"
  grep -q "brcmfmac.feature_disable=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} brcmfmac.feature_disable=0x82000"
  if [[ "${CMD_NEW}" != "${CMD_CUR}" ]]; then
    printf '%s\n' "${CMD_NEW}" > /boot/firmware/cmdline.txt 2>/dev/null || true
  fi
fi
printf 'options brcmfmac roamoff=1 feature_disable=0x82000\n' > /etc/modprobe.d/pibrain-brcmfmac.conf 2>/dev/null || true
command -v iw >/dev/null 2>&1 && iw dev wlan0 set power_save off >/dev/null 2>&1 || true

printf '%s\n' "${NEW_HASH}" > "${STAMP_FILE}"
echo "  Pi-Brain update complete!"
