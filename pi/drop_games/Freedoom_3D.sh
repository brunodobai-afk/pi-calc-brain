#!/usr/bin/env bash
# PIBRAIN_RES=192x144
# PIBRAIN_FB=320x240
export PATH="/usr/games:${PATH}"
export SDL_VIDEODRIVER=x11
export SDL_RENDER_DRIVER=software

IWAD=""
for cand in \
  /usr/share/games/doom/freedoom1.wad \
  /usr/share/doom/freedoom1.wad \
  /usr/share/games/doom/freedoom2.wad \
  /usr/share/doom/freedoom2.wad; do
  if [[ -f "${cand}" ]]; then
    IWAD="${cand}"
    break
  fi
done

if [[ -z "${IWAD}" ]]; then
  echo "ERROR: Freedoom WAD not found under /usr/share/games/doom/" >&2
  exit 1
fi

DOOM_BIN="$(command -v chocolate-doom || echo /usr/games/chocolate-doom)"
if [[ ! -x "${DOOM_BIN}" ]]; then
  echo "ERROR: chocolate-doom binary not found at ${DOOM_BIN}" >&2
  exit 1
fi

"${DOOM_BIN}" -iwad "${IWAD}" -window -geometry 320x240 && exit 0
export SDL_AUDIODRIVER=dummy
exec "${DOOM_BIN}" -iwad "${IWAD}" -window -geometry 320x240
