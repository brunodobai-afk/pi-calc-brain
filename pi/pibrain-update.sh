#!/usr/bin/env bash
set -euo pipefail

# Legacy Boot-1 shim for existing Pi-Brain SD cards:
# Syncs /boot/firmware/pibrain OR /boot/firmware/pibos -> BOTH /opt/pibos and /opt/pibrain,
# then delegates seamlessly into PIBos services on subsequent boots!
# Usage: pibrain-update.sh <target_user> <games_dir>

TARGET_USER="${1:-pi}"
GAMES_DIR="${2:-/home/${TARGET_USER}/pi_games}"
SRC_DIR="/boot/firmware/pibos"
[[ -d "${SRC_DIR}" ]] || SRC_DIR="/boot/firmware/pibrain"
INSTALL_DIR="/opt/pibrain"
PIBOS_DIR="/opt/pibos"
STAMP_FILE="${INSTALL_DIR}/.bootfs_sync_hash"

if [[ ! -d "${SRC_DIR}" && ! -d "/boot/firmware/pibrain" ]]; then
  exit 0
fi

NEW_HASH="$(
  {
    sha256sum "${SRC_DIR}"/*.py 2>/dev/null || true
    sha256sum "/boot/firmware/pibrain"/*.py 2>/dev/null || true
    sha256sum "${SRC_DIR}/pibrain.service" 2>/dev/null || true
    sha256sum "${SRC_DIR}/pibos.service" 2>/dev/null || true
    sha256sum "${SRC_DIR}/pibos-update.sh" 2>/dev/null || true
    sha256sum "${SRC_DIR}/games/"* 2>/dev/null || true
    sha256sum "${SRC_DIR}/drop_games/"* 2>/dev/null || true
    stat -c '%n:%s:%Y' "${SRC_DIR}/media/"* 2>/dev/null || true
  } | sha256sum | awk '{print $1}'
)"

OLD_HASH=""
[[ -f "${STAMP_FILE}" ]] && OLD_HASH="$(cat "${STAMP_FILE}" 2>/dev/null || true)"
if [[ "${NEW_HASH}" == "${OLD_HASH}" && -n "${NEW_HASH}" ]]; then
  exit 0
fi

echo "========================================"
echo "  Migrating to PIBos..."
echo "========================================"

mkdir -p "${INSTALL_DIR}/games" "${PIBOS_DIR}/games" "${GAMES_DIR}"

cp -f "${SRC_DIR}"/*.py "${INSTALL_DIR}/" 2>/dev/null || true
cp -f "${SRC_DIR}"/*.py "${PIBOS_DIR}/" 2>/dev/null || true
for shf in "${SRC_DIR}"/*.sh; do
  [[ -f "${shf}" ]] || continue
  cp -f "${shf}" "${PIBOS_DIR}/"
  chmod +x "${PIBOS_DIR}/$(basename "${shf}")" 2>/dev/null || true
done
if compgen -G "${SRC_DIR}/games/*" >/dev/null; then
  cp -f "${SRC_DIR}/games/"* "${INSTALL_DIR}/games/"
  cp -f "${SRC_DIR}/games/"* "${PIBOS_DIR}/games/"
fi
if compgen -G "${SRC_DIR}/media/*" >/dev/null; then
  mkdir -p "${PIBOS_DIR}/media"
  for mfile in "${SRC_DIR}/media/"*; do
    mbase="$(basename "${mfile}")"
    [[ "${mbase}" == .* ]] && continue
    if [[ ! -f "${PIBOS_DIR}/media/${mbase}" ]] || ! cmp -s "${mfile}" "${PIBOS_DIR}/media/${mbase}"; then
      cp -f "${mfile}" "${PIBOS_DIR}/media/${mbase}"
    fi
  done
fi

touch "${INSTALL_DIR}/.just_updated" "${PIBOS_DIR}/.just_updated"
chown -R "${TARGET_USER}:${TARGET_USER}" "${INSTALL_DIR}" "${PIBOS_DIR}"

if [[ -f "${SRC_DIR}/pibos-update.sh" ]]; then
  cp -f "${SRC_DIR}/pibos-update.sh" /usr/local/bin/pibos-update.sh 2>/dev/null || true
  chmod +x /usr/local/bin/pibos-update.sh 2>/dev/null || true
fi
if [[ -f "/boot/firmware/pibrain/pibrain-update.sh" ]]; then
  cp -f "/boot/firmware/pibrain/pibrain-update.sh" /usr/local/bin/pibrain-update.sh 2>/dev/null || true
  chmod +x /usr/local/bin/pibrain-update.sh 2>/dev/null || true
fi

mkdir -p /usr/local/sbin
if [[ -f "${PIBOS_DIR}/pibrain_admin_helper.py" ]]; then
  cp -f "${PIBOS_DIR}/pibrain_admin_helper.py" /usr/local/sbin/pibos-admin-helper 2>/dev/null || true
  chmod +x /usr/local/sbin/pibos-admin-helper 2>/dev/null || true
  ln -sf /usr/local/sbin/pibos-admin-helper /usr/local/sbin/pibrain-admin-helper 2>/dev/null || true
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
  grep -q "logo.nologo" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} logo.nologo"
  grep -qw "quiet" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} quiet"
  grep -qw "splash" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} splash"
  grep -q "vt.global_cursor_default=" <<<"${CMD_NEW}" || CMD_NEW="${CMD_NEW} vt.global_cursor_default=0"
  if [[ "${CMD_NEW}" != "${CMD_CUR}" ]]; then
    printf '%s\n' "${CMD_NEW}" > /boot/firmware/cmdline.txt 2>/dev/null || true
  fi
fi
printf 'options brcmfmac roamoff=1 feature_disable=0x82000\n' > /etc/modprobe.d/pibos-brcmfmac.conf 2>/dev/null || true
command -v iw >/dev/null 2>&1 && iw dev wlan0 set power_save off >/dev/null 2>&1 || true

printf '%s\n' "${NEW_HASH}" > "${STAMP_FILE}"
echo "  PIBos Boot-1 sync complete!"
