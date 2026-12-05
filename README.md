# Pi-Brain OS (`PIBRAIN.8xp` + Raspberry Pi 3B Host)

Turn your **TI-83 Premium CE** (or TI-84 Plus CE) into a USB Display + Controller terminal powered by a headless **Raspberry Pi 3 Model B**!

- **TI-83 Premium CE (`SEND_TO_CALC/PIBRAIN.8xp`)**: Ultra-fast v3.2 USB CDC-ACM decoder & keypad sender (~6.0 KB) with continuous non-blocking `MODE_3_CONTINUOUS` key scan, tight `usb_HandleEvents()` burst RX pump, hand-tuned eZ80 assembly blitters across **8 resolutions (`64x48` `5x`, `80x60` `4x`, `96x72` `3:10`, `128x96` `2:5`, `160x120` `2x`, `192x144` `3:5`, `240x180` `3:4`, `320x240` `1x`)**, hardware `LDIR` LZ4 decompression, `12.2 KB` RX ring, and sequence-tagged `ack_seq`/`rx_err` sync. Never needs recompiling to add Pi games.
- **Raspberry Pi 3B (`pi/`)**: Runs the Console Launcher, reads live microSD storage capacity (`16 GB` / etc.), hosts games in `~/pi_games/`, bridges full `320x240` Linux X11 desktop/emulators via `Xvfb` + `/dev/uinput`, and outputs audio over the Pi's 3.5 mm jack or Bluetooth.

---

## Step 1: Flash Headless Raspberry Pi OS Lite (64-bit)
1. Open **Raspberry Pi Imager** on Windows.
2. Device: **Raspberry Pi 3** | OS: **Raspberry Pi OS (other) -> Raspberry Pi OS Lite (64-bit)**.
3. Storage: Your **16 GB microSD card**.
4. Click **Edit Settings** (OS Customisation):
   - Set hostname (e.g. `pibrain`), username/password (e.g. `pi`).
   - Enable **Wireless LAN** with your Wi-Fi SSID/password.
   - Under **Services**, enable **SSH** (`Use password authentication`).
5. Flash the SD card, insert it into your Pi 3B, and power the Pi with a **5V 2.5A** capable power bank port.

---

## Step 2: Install `PIBRAIN.8xp` onto Your Calculator
1. Send `calc_client/bin/PIBRAIN.8xp` to your TI-83 Premium CE using **TI-Connect CE** (or copy to Archive/RAM and run via **Cesium**).
2. Ensure the **CE C Libraries (`clibs.8xg`)**—specifically `LibLoad`, `GraphX`, `KeypadC`, `USBDRVCE`, and `SRLDRVCE`—are installed on the calculator.
*(When upgrading to v3.2+, resend `SEND_TO_CALC/PIBRAIN.8xp` via TI-Connect CE for the `64x48`–`320x240` ASM blitters, continuous keypad scan, and zero-stall USB burst RX.)*

---

## Step 3: Install Pi-Brain on the Raspberry Pi
If you already copied `pi/` onto the microSD card's **`bootfs`** partition as `pibrain/`, it is automatically mounted inside Linux at **`/boot/firmware/pibrain/`**!
Log in over SSH and run one command:
```bash
ssh pi@pibrain.local
bash /boot/firmware/pibrain/setup_pi.sh
```
*(Or copy `pi/` manually from this repository via `scp -r ./pi pi@pibrain.local:~/pi_brain_setup` and run `bash ~/pi_brain_setup/setup_pi.sh`.)*

That automatically:
- Installs `python3-serial`, `python3-pil`, `python3-numpy`, `python3-pygame`, `python3-evdev`, `python3-lz4`, `xvfb`, `openbox`, `xterm`
- Configures `/dev/uinput` + serial permissions
- Installs 4 built-in Pi games (including **3D Arena FPS**, **Space Dodger**, **Brick Breaker**, and **Storage/FPS Benchmark**)
- Optionally installs **`chocolate-doom` + `freedoom`** and **`openarena`** via `apt` (`~/pi_games/Freedoom_3D.sh` & `OpenArena_3D.sh`)
- Enables `pibrain.service` to auto-start on every boot
- Creates `~/pi_games/` on your 16 GB microSD (and optionally shares it on Wi-Fi as `\\pibrain.local\pi_games`)

---

## Step 4: Plug & Play!
1. Connect a standard **Mini-USB -> USB-A cable** from your TI-83 Premium CE to any USB-A port on the Raspberry Pi 3B.
2. Launch **`PIBRAIN`** on the calculator.
3. The calculator screen immediately displays:
   - Live **Pi SD Storage** (`Free GB / Total GB`)
   - Installed games from `~/pi_games/`
   - **Linux X11 Desktop (`320x240`)**

### Adding More Games & Auto-Upgrading from Windows
- **Easy SD Card Auto-Sync (`pibrain-update.service`):** After running `setup_pi.sh` once, simply drop `.py`, `.sh`, or ROM files into **`bootfs\pibrain\drop_games\`** (or replace updated `.py` files in `bootfs\pibrain\`) when your SD card is plugged into Windows—the Pi automatically syncs all updates into `/opt/pibrain/` and `~/pi_games/` on boot before `pibrain` starts!
- **Over Wi-Fi:** Drop games into **`~/pi_games/`** (via SCP or `\\pibrain.local\pi_games`), then press **`[ALPHA]`** in the launcher to rescan:
- **`.py` games**: Scripts defining `run_pibrain(link)` run natively over USB at top speed; standard Pygame/Tkinter `.py` scripts launch automatically inside `Xvfb`.
- **`.sh` / Linux apps**: Any Linux script or binary runs in `Xvfb 320x240` with `/dev/uinput` mapping.
- **ROMs (`.gb`, `.gbc`, `.gba`, `.nes`, `.sfc`, `.md`)**: Supported automatically if `mgba-qt`, `mednafen`, or `retroarch` is installed on the Pi (`sudo apt install -y mgba-qt`).

### Controls & PS4 Dynamic UI
- **PS4-Style Launcher & Live Clock:** `[LEFT]/[RIGHT]` scroll horizontally through covers or the Top System Function Bar (`Store`, `PibFetch`, `Network`, `Ongezellig`, `Video`, `Browser`, `Settings`), `[UP]/[DOWN]` switch between Top Bar & Content Covers, `[ENTER]` or `[2nd]` starts, `[STAT]` opens Display Settings, `[ALPHA]` rescans `~/pi_games/`, `[ON]` exits back to TI-OS.
- **`[MODE]` cycles 4 input modes inside Browser / X11 Terminal / Games:**
  1. **`GAME` mode:** Arrows = Arrow keys, `[Y=]` = Ctrl (Fire), `[ZOOM]` = Space (Open/Jump), `[2nd]` = Z, `[ALPHA]` = X, `[TRACE]` = Y, `0`–`9` = `0`–`9`, `[ANNUL/CLEAR]` = Esc
  2. **`abc` typing mode:** Type `a-z` using the **green `[ALPHA]` letters printed on your TI-83 keypad** (press `[ALPHA]` or `[MODE]` anytime to switch straight to `123` numbers!).
  3. **`123` numeric mode:** Keys `0`–`9` type digits `0`–`9` (`[2nd]+0..9` = `!@#$%^&*()`), plus `[.]` `.`, `[(-)]` `-`, `[+]` `+`, `[*]` `*`, `[/]` `/`, `[X,T,0,n]` `_`, `[STAT]` `@` (with full `SYM` grid in Wi-Fi/Store/YouTube dialogs!).
  4. **`MOUSE` mode:** Arrows = Move Cursor, `[2nd]` = Left Click, `[ALPHA]` = Right Click, `[+]`/`[-]` = Scroll Up/Down
- **`pibfetch` (`pibfetch (Perf/DLSS)`):** Live system fetch & PS4 performance monitor showing real USB wire speed (`KB/s` + `[Y=]` Burst Probe + `RTT`), `CPU%`, `RAM MB`, Temp, SD storage, Clock, plus interactive **`PiB-DLSS`** (`OFF / QUALITY / BALANCED / ULTRA` — CAS edge sharpening + temporal anti-shimmer) and **`FrameGen`** (`OFF / AUTO / ALWAYS` — motion-compensated half-step frame synthesis).
- **App Store (`App Store (Ubuntu)`):** Ubuntu-inspired graphical store right on your calculator! Browse **Featured**, **Games** (`Freedoom`, `OpenArena`, `Bastet`, `nInvaders`, `OpenTTD`, ...), **Emulators** (`ScummVM`, `mGBA`, `Mednafen`, `DOSBox`), **Media** (`VLC`, `mtPaint`, `Audacious`), **Internet** (`NetSurf`, `Lynx`), and **Tools** (`htop`, `mc`, `micro`), OR search 60,000+ Debian/Pi APT packages (`[Y=]`), install/remove with live progress bars, and auto-create launcher shortcuts.
- **Wi-Fi Settings (`Wi-Fi Settings`):** Scan nearby SSIDs with live signal bars, connect/forget saved profiles, add hidden SSIDs, toggle Wi-Fi radio / `power_save off` quick-fix, and type passwords using full **`abc` / `ABC` / `123` (digits `0-9`) / `SYM`** keypad modes (`[MODE]` shows/hides password).
- **Web Browser (`Web Browser (NetSurf)`):** Starts in `MOUSE` mode on `lite.duckduckgo.com`. Press **`[ENTER]`** to start typing directly into the search bar (clicks aimed box if you moved the cursor, or keeps page autofocus!), type your search/URL with debounced green keys (no double letters!), and press **`[ENTER]`** to submit and return to `MOUSE` mode (`[Y=]` jumps to URL bar).
- **Resolution Menu (`[STAT]` in Launcher or `Resolution` at top of menu):** Choose **`AUTO`**, **`64x48 (5x)`**, **`80x60 (4x)`**, **`96x72 (3:10)`**, **`128x96 (2:5)`**, **`160x120 (2x)`**, **`192x144 (3:5)`**, **`240x180 (3:4)`**, or **`320x240 (1x)`**, and toggle **On Everything: YES** to force that exact resolution across **every screen, game, browser, desktop, and video**!
- **YouTube & Ongezellig (`YouTube & Video (Pi)` / `Ongezellig (320x240)`):** Opens right from the Pi-Brain Launcher (`AUTO` search across YouTube `yt-dlp`/Invidious AND Internet Archive open MP4s, plus dedicated offline chapter/subtitle support). Press **`[Y=]`/`[ALPHA]`** to type search terms (`abc`/`123`/`SYM`), **`[ENTER]`/`[ZOOM]`** to play/pause, **`[LEFT]/[RIGHT]`** to seek ±15s, **`[STAT]`** to cycle `320x240` down to `64x48`, **`[COS]`** for subtitles, **`[TAN]`** for Bayer dithering!
- **Freedoom (DOOM):** Starts in **`192x144` (3:5 ASM Crisp)** (or your global Display Mode) for **15+ FPS** gameplay (`[STAT]` cycles `320x240` down to `64x48`).
- **Pi USB & FPS Benchmark (`Benchmark USB FPS`):** Measures Pi CPU speed (LUT + LZ4), USB ping RTT latency, and real end-to-end FPS / KB/s across `64x48`, `128x96`, `160x120`, `192x144`, `240x180`, and `320x240` (saving `/boot/firmware/pibrain/benchmark_report.txt` onto your SD card!).
- **OpenArena & ROMs (`OpenArena 3D`):** Starts with hardware KMS `Xorg` (`vc4` + `libgl1-mesa-dri` + `r_finish 0` / `16-bit`) when HDMI hotplug `D` is active (reboot once after updating via SD so `/boot/firmware/cmdline.txt` applies!), with `Xvfb` fallback. Hold `[GRAPH]+[ANNUL/CLEAR]` 0.5s to return to Launcher.
- **Turbo Video/FPS Controls (inside Browser, Desktop, Doom, OpenArena):**
  - Press **`[STAT]`** in `GAME`/`MOUSE` mode to cycle **`320x240` → `240x180` → `192x144` → `160x120` → `128x96` → `96x72` → `80x60` → `64x48`** live!
  - Press **`[TAN]`** in `GAME`/`MOUSE` mode to toggle smooth **Bayer dithering** (great for video/photos).
- Hold **`[GRAPH] + [ANNUL/CLEAR]`** for 0.5s to close any X11 app/game and return to the Pi-Brain Launcher!

---

## Power-Bank Unplug Safety (`OverlayFS`)
Before regularly unplugging your power bank without running `sudo poweroff`:
```bash
sudo raspi-config
```
Go to **Performance Options -> Overlay File System -> Enable** (once finished installing games/setup) so power cuts never corrupt your microSD card.
