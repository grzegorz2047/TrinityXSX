#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Build the PS5's Wine for this Linux PC: the pinned Wine with prospero-win's and TrinityXSX's
# patches, 64-bit programs only. With WINE_HOST_PAGE_SIZE=16384 it has the console's pages, so
# what they break shows without a console (tools/test-cores.sh). Writes one archive.
# Usage: tools/build-host-wine.sh <output folder>
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../pins.env
. "$root/pins.env"
mkdir -p "$1"
out=$(cd "$1" && pwd)
work=$root/.work/host-wine

fetch() { # url rev dir
  [ -d "$3/.git" ] || git init -q "$3"
  git -C "$3" cat-file -e "$2^{commit}" 2>/dev/null || git -C "$3" fetch -q --depth 1 "$1" "$2"
  git -C "$3" checkout -q --force "$2"
  git -C "$3" clean -qfdx
}
fetch "$PROSPERO_WIN_REPO" "$PROSPERO_WIN_REV" "$work/prospero-win"
fetch "$WINE_REPO" "$WINE_REV" "$work/wine-source"
bash "$root/tools/apply-prospero-win.sh" "$work/prospero-win"
PROSPERO_HOST_WINE_ARCHS=x86_64 sh "$work/prospero-win/tools/build_host_wine.sh" \
  --source "$work/wine-source" --work "$work/build" || {
    tail -n 60 "$work"/build/{configure,make,install}.log 2>/dev/null || true
    exit 1
  }
tar -C "$work/build/install" -caf "$out/host-wine.tar.zst" usr
ls -lh "$out"
