#!/usr/bin/env bash
set -euo pipefail

# PIBos OS Stripper & Rebrander
# Strips non-essential Raspberry Pi OS bloat while keeping Wi-Fi, SSH, APT,
# USB-Serial (/dev/ttyACM0), Xorg/VC4 KMS GPU, DOOM, OpenArena, and PIBos intact.
# Safe to run both inside qemu chroot during image build AND live on Raspberry Pi.

export DEBIAN_FRONTEND=noninteractive
CODENAME="$(. /etc/os-release 2>/dev/null && printf '%s' "${VERSION_CODENAME:-trixie}" || printf 'trixie')"

echo "[pibos-strip] Stopping & removing bloat services..."
for svc in dphys-swapfile triggerhappy ModemManager cups cups-browsed \
           NetworkManager-wait-online systemd-networkd-wait-online \
           apt-daily.timer apt-daily-upgrade.timer dpkg-db-backup.timer man-db.timer; do
  systemctl disable --now "${svc}" >/dev/null 2>&1 || true
  systemctl mask "${svc}" >/dev/null 2>&1 || true
done

swapoff /var/swap >/dev/null 2>&1 || true
rm -f /var/swap /etc/dphys-swapfile 2>/dev/null || true

# Purge heavy or interfering packages (modemmanager breaks /dev/ttyACM0 calculator serial!)
PURGE_CANDIDATES=(
  modemmanager
  triggerhappy
  dphys-swapfile
  cloud-init
  cloud-guest-utils
  plymouth
  plymouth-themes
  "cups*"
  "printer-driver-*"
  bluez-cups
  man-db
  manpages
  texinfo
  info
  iso-codes
  nfs-common
  rpcbind
  avahi-discover
  libreoffice*
  wolfram-engine
  scratch*
  thonny
  geany*
  mu-editor
  realvnc-vnc-server
)

INSTALLED_PURGE=()
for pat in "${PURGE_CANDIDATES[@]}"; do
  while IFS= read -r pkg; do
    [[ -n "${pkg}" ]] && INSTALLED_PURGE+=("${pkg}")
  done < <(dpkg-query -W -f='${Package}\n' "${pat}" 2>/dev/null || true)
done

if [[ ${#INSTALLED_PURGE[@]} -gt 0 ]]; then
  echo "[pibos-strip] Purging ${#INSTALLED_PURGE[@]} unnecessary packages..."
  apt-get purge -y "${INSTALLED_PURGE[@]}" || true
fi

apt-get autoremove --purge -y || true
apt-get clean || true

# Prevent future APT App Store installs from unpacking docs/manpages/translations
mkdir -p /etc/dpkg/dpkg.cfg.d
cat <<'EOF' > /etc/dpkg/dpkg.cfg.d/01_pibos_nodoc
path-exclude=/usr/share/doc/*
path-exclude=/usr/share/man/*
path-exclude=/usr/share/info/*
path-exclude=/usr/share/lintian/*
path-exclude=/usr/share/linda/*
path-exclude=/usr/share/locale/*
path-include=/usr/share/locale/en*
path-include=/usr/share/locale/locale.alias
EOF

# Volatile RAM journald (16MB cap -> zero SD card wear, fast boot)
mkdir -p /etc/systemd/journald.conf.d
cat <<'EOF' > /etc/systemd/journald.conf.d/01-pibos-volatile.conf
[Journal]
Storage=volatile
RuntimeMaxUse=16M
SystemMaxUse=8M
Compress=yes
EOF

# Wipe bulky caches/docs safely without breaking dpkg/python runtime
rm -rf /usr/share/man/* /usr/share/info/* /usr/share/lintian/* 2>/dev/null || true
find /usr/share/doc -type f ! -name 'copyright' -delete 2>/dev/null || true
if [[ -d /usr/share/locale ]]; then
  find /usr/share/locale -mindepth 1 -maxdepth 1 ! -name 'en*' -exec rm -rf {} + 2>/dev/null || true
fi
rm -rf /var/cache/apt/archives/*.deb /var/cache/apt/archives/partial/*.deb /tmp/* 2>/dev/null || true

# Disable cloud-init permanently
mkdir -p /etc/cloud
touch /etc/cloud/cloud-init.disabled

# Rebrand OS cleanly to PIBos while preserving VERSION_CODENAME for APT compatibility
cat <<EOF > /etc/os-release
PRETTY_NAME="PIBos 1.0 (Matrix ARM64)"
NAME="PIBos"
VERSION_ID="1.0"
VERSION="1.0 (Matrix)"
VERSION_CODENAME=${CODENAME:-trixie}
ID=pibos
ID_LIKE=debian
HOME_URL="https://github.com/brunodobai-afk/pi-calc-brain"
SUPPORT_URL="https://github.com/brunodobai-afk/pi-calc-brain"
BUG_REPORT_URL="https://github.com/brunodobai-afk/pi-calc-brain/issues"
EOF
ln -sf /etc/os-release /usr/lib/os-release 2>/dev/null || true

printf 'pibos\n' > /etc/hostname
if [[ -f /etc/hosts ]]; then
  if grep -qE '^127\.0\.1\.1[[:space:]]+' /etc/hosts; then
    sed -i -E 's|^127\.0\.1\.1[[:space:]]+.*|127.0.1.1\tpibos|' /etc/hosts
  else
    printf '127.0.1.1\tpibos\n' >> /etc/hosts
  fi
fi
command -v hostnamectl >/dev/null 2>&1 && hostnamectl set-hostname pibos >/dev/null 2>&1 || true

cat <<'EOF' > /etc/issue
  +---------------------------+
  | [ PIBos :: MATRIX ARM64 ] |  \n  \l
  |  TI-83 CE USB OS  (60FPS) |
  +---------------------------+

EOF

cat <<'EOF' > /etc/motd

   .-------------------.
   |  [ PIBos  1.0 ]   |   Matrix-ARM64 Calc OS
   |  ===============  |   Host : pibos.local
   |  [7][8][9] [/]    |   App  : /opt/pibos
   |  [4][5][6] [*]    |   Games: ~/pibos_games
   |  [1][2][3] [ENT]  |
   '-------------------'

EOF

# Kernel HDMI Matrix splash & Wi-Fi reliability flags in cmdline.txt
for cmdline in /boot/firmware/cmdline.txt /boot/cmdline.txt; do
  if [[ -f "${cmdline}" ]]; then
    CUR="$(tr -d '\r\n' < "${cmdline}")"
    NEW="${CUR}"
    for tok in \
      "cloud-init=disabled" \
      "logo.nologo" \
      "quiet" \
      "splash" \
      "vt.global_cursor_default=0" \
      "loglevel=3" \
      "video=HDMI-A-1:640x480@60D" \
      "brcmfmac.roamoff=1" \
      "brcmfmac.feature_disable=0x82000"; do
      key="${tok%%=*}"
      if [[ "${tok}" == video=HDMI-A-1:* ]]; then
        grep -q "video=HDMI-A-1:" <<<"${NEW}" || NEW="${NEW} ${tok}"
      elif [[ "${tok}" == *=* ]]; then
        grep -q "${key}=" <<<"${NEW}" || NEW="${NEW} ${tok}"
      else
        grep -qw "${tok}" <<<"${NEW}" || NEW="${NEW} ${tok}"
      fi
    done
    if [[ "${NEW}" != "${CUR}" ]]; then
      printf '%s\n' "${NEW}" > "${cmdline}"
    fi
  fi
done

echo "[pibos-strip] Strip & PIBos rebrand complete!"
