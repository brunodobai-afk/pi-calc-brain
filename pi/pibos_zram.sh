#!/usr/bin/env bash
set -euo pipefail

# PIBos ZRAM Swap Daemon (512MB LZ4 compressed RAM swap, zero microSD wear)
ZDEV="/dev/zram0"
SIZE_BYTES=$((512 * 1024 * 1024))

modprobe zram num_devices=1 >/dev/null 2>&1 || true
if [[ ! -b "${ZDEV}" ]]; then
  exit 0
fi

# Turn off old swapfiles (dphys-swapfile etc.) if active so ZRAM leads at priority 100
if grep -q "${ZDEV}" /proc/swaps 2>/dev/null; then
  exit 0
fi

swapoff /var/swap >/dev/null 2>&1 || true

if [[ -w /sys/block/zram0/reset ]]; then
  echo 1 > /sys/block/zram0/reset 2>/dev/null || true
fi
if [[ -w /sys/block/zram0/comp_algorithm ]]; then
  if grep -q "lz4" /sys/block/zram0/comp_algorithm 2>/dev/null; then
    echo "lz4" > /sys/block/zram0/comp_algorithm 2>/dev/null || true
  fi
fi

echo "${SIZE_BYTES}" > /sys/block/zram0/disksize
mkswap -L pibos-zram "${ZDEV}" >/dev/null
swapon -p 100 "${ZDEV}"
