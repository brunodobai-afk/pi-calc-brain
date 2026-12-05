#!/usr/bin/env bash
# PIBRAIN_RES=192x144
# PIBRAIN_GPU=1
export PATH="/usr/games:${PATH}"
export SDL_VIDEODRIVER=x11
export SDL_VIDEO_WINDOW_POS=0,0
export MESA_SHADER_CACHE_DISABLE=false
export MESA_GLSL_CACHE_DISABLE=false
if [[ "${PIBRAIN_GPU_ACTIVE:-0}" != "1" ]]; then
  export LIBGL_ALWAYS_SOFTWARE=1
  export SDL_RENDER_DRIVER=software
fi

OA_BIN="$(command -v openarena || echo /usr/games/openarena)"
if [[ ! -x "${OA_BIN}" ]]; then
  echo "ERROR: openarena binary not found at ${OA_BIN}" >&2
  exit 1
fi

TARGET_W="${PIBRAIN_TARGET_W:-192}"
TARGET_H="${PIBRAIN_TARGET_H:-144}"

COMMON_FLAGS="+set com_hunkMegs 96 +set r_mode -1 +set r_customwidth ${TARGET_W} +set r_customheight ${TARGET_H} +set r_fullscreen 0 +set r_swapinterval 0 +set r_finish 0 +set r_dither 0 +set r_lodCurveError 150 +set r_picmip 3 +set r_lodbias 2 +set r_detailtextures 0 +set r_textureMode GL_LINEAR_MIPMAP_NEAREST +set r_texturebits 16 +set r_colorbits 16 +set r_dynamiclight 0 +set r_vertexlight 1 +set r_fastsky 1 +set r_drawSun 0 +set r_flares 0 +set r_subdivisions 32 +set cg_shadows 0 +set cg_simpleItems 1 +set cg_marks 0 +set cg_brassTime 0 +set cg_gibs 0 +set cg_noProjectileTrail 1 +set cg_muzzleFlash 0 +set com_maxfps 45"

"${OA_BIN}" ${COMMON_FLAGS} && exit 0
exec "${OA_BIN}" ${COMMON_FLAGS} +set s_initsound 0
