#!/usr/bin/env bash
set -euo pipefail

# Build a ready-to-flash, shrunken PIBos ARM64 image (PIBos-arm64-rpi3.img.xz)
# from official Raspberry Pi OS Lite (Trixie arm64).
# Run on Linux (e.g. GitHub Actions ubuntu-latest) as root:
#   sudo bash scripts/build_pibos_img.sh

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "ERROR: Please run as root (sudo bash scripts/build_pibos_img.sh)" >&2
  exit 1
fi

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${OUT_DIR:-${REPO_ROOT}/dist}"
WORK_DIR="${WORK_DIR:-${REPO_ROOT}/build_work}"
BASE_URL="${BASE_URL:-https://downloads.raspberrypi.com/raspios_lite_arm64_latest}"
OUT_NAME="${OUT_NAME:-PIBos-arm64-rpi3.img}"
DEFAULT_USER="${PIBOS_USER:-pibos}"
DEFAULT_PASS="${PIBOS_PASS:-pibos}"

mkdir -p "${OUT_DIR}" "${WORK_DIR}"
MNT="${WORK_DIR}/mnt"
BASE_XZ="${WORK_DIR}/base_raspios.img.xz"
WORK_IMG="${WORK_DIR}/${OUT_NAME}"
LOOP=""

cleanup() {
  set +e
  sync
  if [[ -f "${WORK_DIR}/resolv.conf.bak" && -d "${MNT}/etc" ]]; then
    mv -f "${WORK_DIR}/resolv.conf.bak" "${MNT}/etc/resolv.conf" 2>/dev/null || true
  fi
  rm -f "${MNT}/usr/sbin/policy-rc.d" "${MNT}/usr/bin/qemu-aarch64-static" "${MNT}/usr/bin/qemu-aarch64" 2>/dev/null || true
  for sub in dev/pts dev proc sys; do
    mountpoint -q "${MNT}/${sub}" && umount -lf "${MNT}/${sub}" 2>/dev/null || true
  done
  for bootcand in boot/firmware boot; do
    mountpoint -q "${MNT}/${bootcand}" && umount -lf "${MNT}/${bootcand}" 2>/dev/null || true
  done
  mountpoint -q "${MNT}" && umount -lf "${MNT}" 2>/dev/null || true
  if [[ -n "${LOOP}" ]]; then
    losetup -d "${LOOP}" 2>/dev/null || true
  fi
}
trap cleanup EXIT

for cmd in curl xz parted losetup e2fsck resize2fs sfdisk truncate chroot; do
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    echo "ERROR: Missing required tool '${cmd}'" >&2
    exit 1
  fi
done

QEMU_BIN="$(command -v qemu-aarch64-static || command -v qemu-aarch64 || true)"
if [[ -z "${QEMU_BIN}" ]]; then
  echo "ERROR: Missing qemu-aarch64-static or qemu-aarch64" >&2
  exit 1
fi

# 1. Fetch official Raspberry Pi OS Lite arm64 image
if [[ -n "${BASE_IMG_XZ:-}" && -f "${BASE_IMG_XZ}" ]]; then
  cp -f "${BASE_IMG_XZ}" "${BASE_XZ}"
elif [[ ! -s "${BASE_XZ}" ]]; then
  echo "[1/7] Downloading base Raspberry Pi OS Lite ARM64..."
  curl -fsSL --retry 3 --retry-delay 5 "${BASE_URL}" -o "${BASE_XZ}"
fi

echo "[2/7] Decompressing & expanding workspace image (+2200MB)..."
rm -f "${WORK_IMG}"
xz -dc "${BASE_XZ}" > "${WORK_IMG}"
truncate -s +2200M "${WORK_IMG}"
parted -s "${WORK_IMG}" resizepart 2 100%

LOOP="$(losetup -fP --show "${WORK_IMG}")"
echo "[build] Attached loop device ${LOOP}"
e2fsck -fy -p "${LOOP}p2" >/dev/null 2>&1 || e2fsck -fy "${LOOP}p2"
resize2fs "${LOOP}p2"

# 2. Mount partitions + QEMU binfmt for ARM64 chroot
mkdir -p "${MNT}"
mount "${LOOP}p2" "${MNT}"
if [[ -d "${MNT}/boot/firmware" ]]; then
  BOOT_REL="/boot/firmware"
else
  BOOT_REL="/boot"
fi
mkdir -p "${MNT}${BOOT_REL}"
mount "${LOOP}p1" "${MNT}${BOOT_REL}"

mount --bind /dev "${MNT}/dev"
mount --bind /dev/pts "${MNT}/dev/pts"
mount --bind /proc "${MNT}/proc"
mount --bind /sys "${MNT}/sys"

QEMU_NAME="$(basename "${QEMU_BIN}")"
cp -f "${QEMU_BIN}" "${MNT}/usr/bin/${QEMU_NAME}"
chmod +x "${MNT}/usr/bin/${QEMU_NAME}"
if [[ "${QEMU_NAME}" != "qemu-aarch64-static" ]]; then
  ln -sf "${QEMU_NAME}" "${MNT}/usr/bin/qemu-aarch64-static"
fi

# Avoid daemon starts during chroot package installation
cat <<'EOF' > "${MNT}/usr/sbin/policy-rc.d"
#!/bin/sh
exit 101
EOF
chmod +x "${MNT}/usr/sbin/policy-rc.d"

# Temporary DNS inside chroot (save symlink/file cleanly)
if [[ -e "${MNT}/etc/resolv.conf" || -L "${MNT}/etc/resolv.conf" ]]; then
  cp -a "${MNT}/etc/resolv.conf" "${WORK_DIR}/resolv.conf.bak" || true
  rm -f "${MNT}/etc/resolv.conf"
fi
printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > "${MNT}/etc/resolv.conf"

# 3. Pre-configure dpkg nodoc & copy PIBos payload into /opt/pibos and /boot/firmware/pibos
echo "[3/7] Staging PIBos core, daemons, splash & scripts..."
mkdir -p "${MNT}/etc/dpkg/dpkg.cfg.d"
cat <<'EOF' > "${MNT}/etc/dpkg/dpkg.cfg.d/01_pibos_nodoc"
path-exclude=/usr/share/doc/*
path-exclude=/usr/share/man/*
path-exclude=/usr/share/info/*
path-exclude=/usr/share/lintian/*
path-exclude=/usr/share/linda/*
path-exclude=/usr/share/locale/*
path-include=/usr/share/locale/en*
path-include=/usr/share/locale/locale.alias
EOF

INSTALL_DIR="${MNT}/opt/pibos"
BOOT_PIBOS="${MNT}${BOOT_REL}/pibos"
mkdir -p "${INSTALL_DIR}/games" "${INSTALL_DIR}/media" "${BOOT_PIBOS}/games" "${BOOT_PIBOS}/drop_games"

cp -f "${REPO_ROOT}/pi/"*.py "${INSTALL_DIR}/"
cp -f "${REPO_ROOT}/pi/"*.sh "${INSTALL_DIR}/"
cp -f "${REPO_ROOT}/pi/"*.service "${INSTALL_DIR}/"
cp -f "${REPO_ROOT}/pi/games/"* "${INSTALL_DIR}/games/"
chmod +x "${INSTALL_DIR}/"*.sh

cp -f "${REPO_ROOT}/pi/"*.py "${BOOT_PIBOS}/"
cp -f "${REPO_ROOT}/pi/"*.sh "${BOOT_PIBOS}/"
cp -f "${REPO_ROOT}/pi/"*.service "${BOOT_PIBOS}/"
cp -f "${REPO_ROOT}/pi/games/"* "${BOOT_PIBOS}/games/"
if compgen -G "${REPO_ROOT}/pi/drop_games/*" >/dev/null; then
  cp -rf "${REPO_ROOT}/pi/drop_games/"* "${BOOT_PIBOS}/drop_games/"
fi
if compgen -G "${REPO_ROOT}/SEND_TO_CALC/*.8xp" >/dev/null; then
  mkdir -p "${BOOT_PIBOS}/calc_files"
  cp -f "${REPO_ROOT}/SEND_TO_CALC/"*.8xp "${BOOT_PIBOS}/calc_files/"
fi
# Leave media excluded if absent; enable SSH & skip cloud-init cleanly on bootfs
touch "${MNT}${BOOT_REL}/ssh"

# 4. Run ARM64 chroot installation + strip + rebrand
echo "[4/7] Installing bare-minimum PIBos + DOOM + OpenArena inside ARM64 chroot..."
CHROOT_SHELL="/bin/bash"
if grep -q "flags:.*F" /proc/sys/fs/binfmt_misc/qemu-aarch64* 2>/dev/null; then
  CHROOT_EXEC=("chroot" "${MNT}" "/bin/bash" "-euo" "pipefail")
else
  CHROOT_EXEC=("chroot" "${MNT}" "/usr/bin/${QEMU_NAME}" "/bin/bash" "-euo" "pipefail")
fi
"${CHROOT_EXEC[@]}" <<CHROOT_EOF
export DEBIAN_FRONTEND=noninteractive
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin:/usr/games"

# Ensure default headless user exists cleanly (user=pibos, pass=pibos)
if ! id "${DEFAULT_USER}" >/dev/null 2>&1; then
  useradd -m -s /bin/bash "${DEFAULT_USER}"
fi
echo "${DEFAULT_USER}:${DEFAULT_PASS}" | chpasswd
usermod -aG sudo,adm,dialout,cdrom,audio,video,plugdev,games,users,input,render,netdev,tty "${DEFAULT_USER}" || true

HOME_DIR="/home/${DEFAULT_USER}"
GAMES_DIR="\${HOME_DIR}/pibos_games"
mkdir -p "\${GAMES_DIR}"

# Enable tty1 autologin
mkdir -p /etc/systemd/system/getty@tty1.service.d
cat <<AUTOEOF > /etc/systemd/system/getty@tty1.service.d/autologin.conf
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin ${DEFAULT_USER} --noclear %I 38400 linux
AUTOEOF

apt-get update
apt-get install -y --no-install-recommends \
  python3-serial python3-pil python3-numpy python3-pygame \
  python3-xlib python3-evdev python3-lz4 \
  xdotool xvfb openbox xterm \
  ffmpeg curl alsa-utils avahi-daemon netsurf-gtk \
  xserver-xorg xserver-xorg-legacy libgl1-mesa-dri mesa-utils \
  chocolate-doom freedoom openarena

# Download universal ARM64 yt-dlp zipapp
curl -fsSL --retry 3 https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp -o /usr/local/bin/yt-dlp || true
chmod a+rx /usr/local/bin/yt-dlp 2>/dev/null || true

# Copy DOOM & OpenArena launch scripts
for gsh in Freedoom_3D.sh OpenArena_3D.sh; do
  if [[ -f /boot/firmware/pibos/drop_games/\${gsh} ]]; then
    cp -f /boot/firmware/pibos/drop_games/\${gsh} "\${GAMES_DIR}/\${gsh}"
    chmod +x "\${GAMES_DIR}/\${gsh}"
  elif [[ -f /boot/pibos/drop_games/\${gsh} ]]; then
    cp -f /boot/pibos/drop_games/\${gsh} "\${GAMES_DIR}/\${gsh}"
    chmod +x "\${GAMES_DIR}/\${gsh}"
  fi
done

# Install daemons, admin helper & systemd units
mkdir -p /usr/local/bin /usr/local/sbin /etc/X11 /etc/sudoers.d /etc/polkit-1/rules.d
cp -f /opt/pibos/pibos-update.sh /usr/local/bin/pibos-update.sh
cp -f /opt/pibos/pibos_perf_daemon.sh /usr/local/sbin/pibos-perf-daemon.sh
cp -f /opt/pibos/pibos_zram.sh /usr/local/sbin/pibos-zram.sh
cp -f /opt/pibos/pibrain_admin_helper.py /usr/local/sbin/pibos-admin-helper
chmod +x /usr/local/bin/pibos-update.sh /usr/local/sbin/pibos-perf-daemon.sh /usr/local/sbin/pibos-zram.sh /usr/local/sbin/pibos-admin-helper
ln -sf /usr/local/sbin/pibos-admin-helper /usr/local/sbin/pibrain-admin-helper

printf 'allowed_users=anybody\nneeds_root_rights=yes\n' > /etc/X11/Xwrapper.config
printf 'options brcmfmac roamoff=1 feature_disable=0x82000\n' > /etc/modprobe.d/pibos-brcmfmac.conf

echo "${DEFAULT_USER} ALL=(root) NOPASSWD: /usr/local/sbin/pibos-admin-helper, /usr/local/sbin/pibrain-admin-helper" > /etc/sudoers.d/090-pibos-admin
chmod 0440 /etc/sudoers.d/090-pibos-admin
visudo -c -f /etc/sudoers.d/090-pibos-admin

cat <<NMPEOF > /etc/polkit-1/rules.d/49-pibrain-networkmanager.rules
polkit.addRule(function(action, subject) {
  if ((subject.user == "${DEFAULT_USER}" || subject.isInGroup("netdev")) &&
      action.id.indexOf("org.freedesktop.NetworkManager.") === 0) {
    return polkit.Result.YES;
  }
});
NMPEOF

for uname in pibos.service pibos-update.service pibos-splash.service pibos-perf.service pibos-zram.service; do
  sed -e "s|__USER__|${DEFAULT_USER}|g" -e "s|__GAMES_DIR__|\${GAMES_DIR}|g" "/opt/pibos/\${uname}" > "/etc/systemd/system/\${uname}"
done

systemctl enable pibos.service pibos-update.service pibos-splash.service pibos-perf.service pibos-zram.service ssh avahi-daemon >/dev/null 2>&1 || true

# Render static Matrix Calculator logo PNGs
/usr/bin/python3 /opt/pibos/pibos_splash.py --export-png /opt/pibos/pibos_logo.png --width 640 --height 480
/usr/bin/python3 /opt/pibos/pibos_splash.py --export-icon /opt/pibos/pibos_icon.png --size 128

# Strip non-essential OS bloat + rebrand /etc/os-release + hostname pibos + cmdline flags
bash /opt/pibos/pibos_strip.sh

# Mark preinstalled tools & migration complete so Boot 1 starts instantaneously
touch /opt/pibos/.tools_v32 /opt/pibos/.wifi_v33 /opt/pibos/.pibos_migrated_v1
chown -R "${DEFAULT_USER}:${DEFAULT_USER}" "\${HOME_DIR}" /opt/pibos
CHROOT_EOF

# Compute sync hash so Boot-1 doesnt redundantly copy identical files
BOOT_HASH="$(
  {
    sha256sum "${BOOT_PIBOS}"/*.py 2>/dev/null || true
    sha256sum "${BOOT_PIBOS}"/*.sh 2>/dev/null || true
    sha256sum "${BOOT_PIBOS}"/*.service 2>/dev/null || true
    sha256sum "${BOOT_PIBOS}/games/"* 2>/dev/null || true
    sha256sum "${BOOT_PIBOS}/drop_games/"* 2>/dev/null || true
  } | sed "s|${BOOT_PIBOS}|/boot/firmware/pibos|g" | sha256sum | awk '{print $1}'
)"
printf '%s\n' "${BOOT_HASH}" > "${INSTALL_DIR}/.bootfs_sync_hash"

# Restore resolv.conf & unmount cleanly before shrinking
echo "[5/7] Cleaning chroot & unmounting partitions..."
if [[ -f "${WORK_DIR}/resolv.conf.bak" ]]; then
  mv -f "${WORK_DIR}/resolv.conf.bak" "${MNT}/etc/resolv.conf"
fi
rm -f "${MNT}/usr/sbin/policy-rc.d" "${MNT}/usr/bin/qemu-aarch64-static" "${MNT}/usr/bin/qemu-aarch64"
sync
for sub in dev/pts dev proc sys; do
  mountpoint -q "${MNT}/${sub}" && umount "${MNT}/${sub}"
done
mountpoint -q "${MNT}${BOOT_REL}" && umount "${MNT}${BOOT_REL}"
mountpoint -q "${MNT}" && umount "${MNT}"

# 6. Shrink ext4 + MBR partition table + truncate image
echo "[6/7] Shrinking rootfs & image size..."
e2fsck -fy -p "${LOOP}p2" >/dev/null 2>&1 || e2fsck -fy "${LOOP}p2"
MIN_BLOCKS="$(resize2fs -P "${LOOP}p2" 2>/dev/null | awk -F: '{gsub(/[^0-9]/,"",$2); print $2}')"
# Add ~256MB headroom (65536 * 4KB blocks) so first boot runs smoothly before expanding SD
TARGET_BLOCKS=$(( MIN_BLOCKS + 65536 ))
echo "[build] Min blocks=${MIN_BLOCKS}, target blocks=${TARGET_BLOCKS} (4KB each)"
resize2fs -f "${LOOP}p2" "${TARGET_BLOCKS}"
e2fsck -fy -p "${LOOP}p2" >/dev/null 2>&1 || true

losetup -d "${LOOP}"
LOOP=""

P2_START="$(parted -ms "${WORK_IMG}" unit s print | awk -F: '$1=="2"{gsub(/s/,"",$2); print $2}')"
EXT4_BYTES=$(( TARGET_BLOCKS * 4096 ))
P2_SECTORS=$(( (EXT4_BYTES / 512) + 8192 ))
echo "${P2_START},${P2_SECTORS}" | sfdisk --no-reread --force -N 2 "${WORK_IMG}"

END_BYTES=$(( (P2_START + P2_SECTORS + 2048) * 512 ))
truncate -s "${END_BYTES}" "${WORK_IMG}"

# Verify final image filesystem integrity
LOOP="$(losetup -fP --show "${WORK_IMG}")"
e2fsck -fn "${LOOP}p2"
losetup -d "${LOOP}"
LOOP=""

# 7. Compress to .img.xz + SHA-256
echo "[7/7] Compressing ${OUT_NAME}.xz..."
FINAL_XZ="${OUT_DIR}/${OUT_NAME}.xz"
rm -f "${FINAL_XZ}" "${FINAL_XZ}.sha256"
xz -T0 -6 -c "${WORK_IMG}" > "${FINAL_XZ}"
(cd "${OUT_DIR}" && sha256sum "${OUT_NAME}.xz" > "${OUT_NAME}.xz.sha256")
rm -f "${WORK_IMG}"

echo "========================================"
echo "  Built ${FINAL_XZ} ($(du -h "${FINAL_XZ}" | awk '{print $1}'))"
echo "========================================"
