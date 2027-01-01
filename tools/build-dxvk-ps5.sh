#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Cross-build the 64-bit DXVK for PC games on the PS5: DXVK 2.6.2 plus a fix for a crash when a
# shared fence cannot be exported, which PS5 RADV cannot. DXVK 3.x crashes there; it stays for the
# library itself. Needs git, mingw-w64, meson, ninja and glslang. Usage: build-dxvk-ps5.sh <output>
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../pins.env
. "$root/pins.env"
[ $# -eq 1 ] || { echo "Usage: $0 <output-folder>" >&2; exit 2; }
mkdir -p "$1" "$root/.work"
output=$(cd "$1" && pwd)
work=$(mktemp -d "$root/.work/dxvk-ps5.XXXXXX")
trap 'rm -rf "$work"' EXIT

git init -q "$work/src"
git -C "$work/src" remote add origin "$DXVK_PS5_REPO"
git -C "$work/src" fetch -q --depth 1 origin "$DXVK_PS5_REV"
git -C "$work/src" checkout -q FETCH_HEAD
git -C "$work/src" submodule update -q --init --recursive --depth 1
cd "$work/src"
SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
export SOURCE_DATE_EPOCH
meson setup "$work/build" --cross-file build-win64.txt --buildtype release --strip \
  --prefix "$work/install" --bindir x64 --libdir x64 -Db_ndebug=if-release -Dbuild_id=false
ninja -C "$work/build" install
for dll in d3d8 d3d9 d3d10core d3d11 dxgi; do
  cp "$work/install/x64/$dll.dll" "$output/$dll.dll"
done
cp LICENSE "$output/LICENSE"
(cd "$output" && sha256sum ./*.dll)
