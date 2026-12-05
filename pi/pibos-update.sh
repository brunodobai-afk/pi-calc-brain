#!/usr/bin/env bash
set -euo pipefail

# Syncs PIBos Python code, splash, built-in games, drop_games, daemons, and systemd units
# from /boot/firmware/pibos (Windows-writable FAT32 bootfs) on boot if changed.
# Usage: pibos-update.sh <target_user> <games_dir>

TARGET_USER="${1:-}"
if [[ -z "${TARGET_USER}" || "${TARGET_USER}" == "__USER__" ]]; then
  TARGET_USER="$(awk -F: '$3 >= 1000 && $3 < 60000 {print $1; exit}' /etc/passwd)"
  TARGET_USER="${TARGET_USER:-pibos}"
fi
HOME_DIR="$(eval echo "~${TARGET_USER}")"
GAMES_DIR="${2:-}"
if [[ -z "${GAMES_DIR}" || "${GAMES_DIR}" == "__GAMES_DIR__" ]]; then
  GAMES_DIR="${HOME_DIR}/pibos_games"
fi

SRC_DIR="/boot/firmware/pibos"
[[ -d "${SRC_DIR}" ]] || SRC_DIR="/boot/firmware/pibrain"
if [[ ! -d "${SRC_DIR}" ]]; then
  exit 0
fi

INSTALL_DIR="/opt/pibos"
STAMP_FILE="${INSTALL_DIR}/.bootfs_sync_hash"

NEW_HASH="$(
  {
    sha256sum "${SRC_DIR}"/*.py 2>/dev/null || true
    sha256sum "${SRC_DIR}"/*.sh 2>/dev/null || true
    sha256sum "${SRC_DIR}"/*.service 2>/dev/null || true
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
echo "  Updating PIBos..."
echo "========================================"

if [[ -f "${INSTALL_DIR}/pibrain_launcher.py" ]]; then
  timeout 3 /usr/bin/python3 "${INSTALL_DIR}/pibrain_launcher.py" --banner "Updating PIBos..." >/dev/null 2>&1 || true
fi

mkdir -p "${INSTALL_DIR}/games" "${GAMES_DIR}"

# Migrate legacy ~/pi_games -> ~/pibos_games once cleanly
OLD_GAMES="${HOME_DIR}/pi_games"
if [[ -d "${OLD_GAMES}" && ! -L "${OLD_GAMES}" ]]; then
  cp -an "${OLD_GAMES}/"* "${GAMES_DIR}/" 2>/dev/null || true
fi

cp -f "${SRC_DIR}"/*.py "${INSTALL_DIR}/" 2>/dev/null || true
for shf in "${SRC_DIR}"/*.sh; do
  [[ -f "${shf}" ]] || continue
  cp -f "${shf}" "${INSTALL_DIR}/"
  chmod +x "${INSTALL_DIR}/$(basename "${shf}")" 2>/dev/null || true
done

if compgen -G "${SRC_DIR}/games/*" >/dev/null; then
  cp -f "${SRC_DIR}/games/"* "${INSTALL_DIR}/games/"
fi

# Sync Ongezellig/video media from either /boot/firmware/pibos/media or pibrain/media
for mdir in "${SRC_DIR}/media" "/boot/firmware/pibrain/media"; do
  if compgen -G "${mdir}/*" >/dev/null; then
    mkdir -p "${INSTALL_DIR}/media"
    for mfile in "${mdir}/"*; do
      mbase="$(basename "${mfile}")"
      [[ "${mbase}" == .* ]] && continue
      if [[ ! -f "${INSTALL_DIR}/media/${mbase}" ]] || ! cmp -s "${mfile}" "${INSTALL_DIR}/media/${mbase}"; then
        cp -f "${mfile}" "${INSTALL_DIR}/media/${mbase}"
      fi
    done
  fi
done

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

# Install/update daemons & admin helper
mkdir -p /usr/local/sbin /usr/local/bin
if [[ -f "${INSTALL_DIR}/pibrain_admin_helper.py" ]]; then
  cp -f "${INSTALL_DIR}/pibrain_admin_helper.py" /usr/local/sbin/pibos-admin-helper
  chmod +x /usr/local/sbin/pibos-admin-helper
  ln -sf /usr/local/sbin/pibos-admin-helper /usr/local/sbin/pibrain-admin-helper
fi
for pair in \
  "pibos_perf_daemon.sh:/usr/local/sbin/pibos-perf-daemon.sh" \
  "pibos_zram.sh:/usr/local/sbin/pibos-zram.sh" \
  "pibos-update.sh:/usr/local/bin/pibos-update.sh"; do
  src_name="${pair%%:*}"
  dst_path="${pair##*:}"
  if [[ -f "${SRC_DIR}/${src_name}" ]]; then
    cp -f "${SRC_DIR}/${src_name}" "${dst_path}"
    chmod +x "${dst_path}" 2>/dev/null || true
  fi
done

# Install/refresh systemd units
UNIT_CHANGED=0
for unit_name in pibos.service pibos-update.service pibos-splash.service pibos-perf.service pibos-zram.service; do
  if [[ -f "${SRC_DIR}/${unit_name}" ]]; then
    TMP_U="$(mktemp)"
    sed \
      -e "s|__USER__|${TARGET_USER}|g" \
      -e "s|__GAMES_DIR__|${GAMES_DIR}|g" \
      "${SRC_DIR}/${unit_name}" > "${TMP_U}"
    if ! cmp -s "${TMP_U}" "/etc/systemd/system/${unit_name}" 2>/dev/null; then
      cp -f "${TMP_U}" "/etc/systemd/system/${unit_name}"
      UNIT_CHANGED=1
    fi
    rm -f "${TMP_U}"
  fi
done
if [[ "${UNIT_CHANGED}" -eq 1 ]]; then
  systemctl daemon-reload >/dev/null 2>&1 || true
  systemctl enable pibos.service pibos-update.service pibos-splash.service pibos-perf.service pibos-zram.service >/dev/null 2>&1 || true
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
echo "  PIBos update complete!"
