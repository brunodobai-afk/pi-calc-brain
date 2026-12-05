# PIBos (`PIBRAIN.8xp` + Matrix ARM64 Raspberry Pi OS)

**PIBos** is a stripped, performance-tuned ARM64 Raspberry Pi OS edition built exclusively to turn your **TI-83 Premium CE** (or TI-84 Plus CE) into a crisp USB Display, Game Console, and Linux Terminal over Mini-USB (`60 FPS` blitters, hardware KMS `vc4`, zero bloat).

- **Flashable OS Image (`PIBos-arm64-rpi3.img.xz`):** Built cleanly from Raspberry Pi OS Lite ARM64 via [`scripts/build_pibos_img.sh`](scripts/build_pibos_img.sh) and automated in [GitHub Releases](https://github.com/brunodobai-afk/pi-calc-brain/releases) — stripped of printers, `modemmanager` serial blockers, docs, manpages, and disk swap, with **`chocolate-doom` + `freedoom`** and **`openarena`** preinstalled!
- **Matrix Calculator HDMI Boot Splash (`pibos-splash.service`):** Booting with HDMI attached displays a live falling Matrix code rain & glowing **TI Calculator `PIBos`** logo directly on `/dev/fb0` (plus a connect splash on the calculator LCD!).
- **Custom Performance Daemons:**
  - `pibos-perf.service`: disables USB autosuspend (zero mid-frame TI-83 resets), sets `iw wlan0 power_save off`, tunes `vm`/`net.core` sysctls, and optimizes `ondemand` CPU scaling & `mq-deadline` SD scheduling.
  - `pibos-zram.service`: `512 MB` LZ4 compressed RAM swap (`priority 100`, zero microSD wear).
  - `Nice=-5` real-time priority on `pibos.service`.
- **Clean Vertical Matrix-Obsidian UI:** Simple single vertical list (`[UP]/[DOWN]`), live clock (`HH:MM`), inspector artwork card, universal **`123` / `abc` / `ABC` / `SYM`** keypad modes, **`pibfetch`** (`USB KB/s`, `CPU%`, `RAM`, **`PiB-DLSS`**, **`FrameGen`**), **`Overclock (Pi & CE)`**, **`PIBos App Store`**, **`Wi-Fi Settings`**, **`NetSurf`**, **`Ongezellig`**, and **`YouTube`**.
- **Calculator Overclock & Hardware Lab (`SEND_TO_CALC/PIBOC.8xp`):** Native CE C/ASM overclock utility (`Flash Wait States 0xE00305` `4->3->2->1*`, PL111/ST7789 LCD timing `~48Hz BusBoost`..`105Hz VSYNC`, USB `ASST=0` + `1024B` burst profile saved in `PIBOCFG` for `PIBRAIN.8xp`) + **Raspberry Pi 3B Silicon Overclocker (`Overclock (Pi & CE)` in `PIBos`)** (`arm_freq` `1200..1450 MHz`, `core_freq`, `sdram_freq`, warranty-safe `over_voltage<=6`, live `vcgencmd` clock/volts/throttle monitor).

---

## Option A: Flash Ready-to-Run `PIBos` Image (Recommended)
1. Download **`PIBos-arm64-rpi3.img.xz`** from [**Releases**](https://github.com/brunodobai-afk/pi-calc-brain/releases) (or the latest **Actions** workflow artifact).
2. Flash it to your microSD card using **Raspberry Pi Imager** (`Use custom` -> select `.img.xz`).
3. Boot your Pi 3B (default SSH/console login if needed: user **`pibos`**, password **`pibos`**, hostname **`pibos.local`**).
4. Copy `SEND_TO_CALC/PIBRAIN.8xp` (and `clibs.8xg`) to your **TI-83 Premium CE** via TI-Connect CE, plug the Mini-USB cable into the Pi, and open **`PIBRAIN`**!

### Building the `.img.xz` Yourself on Linux
```bash
sudo apt-get install -y qemu-user-static binfmt-support parted e2fsprogs xz-utils curl fdisk
sudo bash scripts/build_pibos_img.sh
# Output: dist/PIBos-arm64-rpi3.img.xz
```

---

## Option B: Upgrade an Existing SD Card via `bootfs`
If your Raspberry Pi SD card already runs our older `pibrain` setup, copy `pi/` onto the FAT32 `bootfs` partition as `pibos/` (and keep `pibrain/` Boot-1 shim or run `bash /boot/firmware/pibos/setup_pi.sh`). On boot it automatically:
- Syncs into `/opt/pibos` and migrates `~/pi_games` -> `~/pibos_games`
- Enables `pibos.service`, `pibos-splash.service`, `pibos-perf.service`, `pibos-zram.service`, `pibos-update.service`
- Runs `pibos_strip.sh` to purge bloat (`modemmanager`, `cups*`, `dphys-swapfile`, docs/man) and rebrand `/etc/os-release` & hostname to **`pibos`**

---

## Controls & Built-In Apps
- **Launcher (`PIBos`):** `[UP]/[DOWN]` move selection, `[LEFT]/[RIGHT]` page jump, `[ENTER]/[2nd]` launch, `[STAT]` Resolution Settings (`64x48`..`320x240`), `[ALPHA]` rescan `~/pibos_games`, `[ON]` quit to TI-OS.
- **`[MODE]` cycles 4 input modes inside Browser / Terminal / Games:**
  1. **`GAME`:** D-pad = Arrows, `[Y=]` = Ctrl, `[ZOOM]` = Space, `[2nd]` = Z, `[ALPHA]` = X, `[TRACE]` = Y, `0`–`9` = `0`–`9`, `[ANNUL]` = Esc.
  2. **`abc` / `ABC`:** Green `ALPHA` keys type letters; `[0]` = Space, `[2nd]` = Shift.
  3. **`123`:** `0`–`9` keys type digits (`[2nd]+0..9` = symbols); `[ALPHA]` switches `abc` <-> `123` <-> `SYM` in any dialog.
  4. **`MOUSE`:** Arrows = Cursor, `[2nd]` = Left Click, `[ALPHA]` = Right Click, `[+]`/`[-]` = Scroll.
- **Hold `[GRAPH] + [ANNUL]` (0.5s)** to exit any X11 game/browser cleanly back to **`PIBos`**.
- **Power-Bank Unplug Safety:** Once configured, run `sudo raspi-config` -> **Performance Options -> Overlay File System -> Enable** so sudden power cuts never corrupt your microSD card.
