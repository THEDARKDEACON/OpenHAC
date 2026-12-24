#!/usr/bin/env bash
# Build pcbroute (MIT, https://github.com/techcantv/pcbroute) into ~/.cache/openhac/pcbroute.
#
# OpenHaC finds it there (or at $OPENHAC_PCBROUTE_BIN, or `pcbroute` on PATH) and routes with it
# when OPENHAC_ROUTER is `auto` (the default) or `pcbroute`. The commit is pinned: routing results
# change between pcbroute versions, so a new pin is a deliberate change, benchmarked first.
#
#   scripts/install_pcbroute.sh          # CPU build (-march=native)
#   GPU=1 scripts/install_pcbroute.sh    # also the CUDA back end (needs nvcc; see the note below)
#
# GPU note: on a 4 GB card every GPU search fell back to the CPU (benchmark 2026-12-24), so the
# CPU build is the default. Speed comes from pcbroute's CPU router, not from the GPU.
set -euo pipefail

PIN="${PCBROUTE_COMMIT:-3b6314e}"
DEST="${OPENHAC_CACHE_DIR:-$HOME/.cache/openhac}/pcbroute"
SRC="$DEST/src"

mkdir -p "$DEST"
if [ ! -d "$SRC/.git" ]; then
  git clone https://github.com/techcantv/pcbroute.git "$SRC"
fi
git -C "$SRC" fetch --quiet origin
git -C "$SRC" checkout --quiet "$PIN"

flags=()
if [ "${GPU:-0}" = "1" ]; then
  flags+=(GPU=1 "CUDA_ARCH=${CUDA_ARCH:-sm_86}")
fi
make -C "$SRC" -j"$(nproc)" BD="$DEST/build" "${flags[@]}"
ln -sf "$DEST/build/pcbroute" "$DEST/pcbroute"
git -C "$SRC" rev-parse --short HEAD > "$DEST/pcbroute.commit"
echo "pcbroute $(cat "$DEST/pcbroute.commit") installed: $DEST/pcbroute"
