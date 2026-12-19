#!/usr/bin/env bash
# Fetch UCL and vkd3d-proton at the revisions in pins.env and apply any patches/ on top (git am).
#   tools/setup-sources.sh [--only ucl|vkd3d] [DEST]     (DEST defaults to the repo root)
# Creates DEST/ucl and DEST/vkd3d-proton; an existing folder is left alone. ucl.exe builds the
# TrinityXSX library from $root/library/ (linked at DEST/ucl/library so edits in TrinityXSX's
# library/ are always built directly).
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../pins.env
. "$root/pins.env"
only=
if [ "${1:-}" = --only ]; then only=$2; shift 2; fi
dest=${1:-$root}
export GIT_COMMITTER_NAME=${GIT_COMMITTER_NAME:-TrinityXSX} GIT_COMMITTER_EMAIL=${GIT_COMMITTER_EMAIL:-trinityxsx@localhost}

fetch() { # url rev dir
  if [ -e "$3" ]; then echo "$3 exists, left alone"; return 1; fi
  git init -q "$3"
  git -C "$3" fetch -q --depth 1 "$1" "$2"
  git -C "$3" checkout -q FETCH_HEAD
}

if [ -z "$only" ] || [ "$only" = ucl ]; then
  if fetch "$UCL_REPO" "$UCL_REV" "$dest/ucl"; then
    if compgen -G "$root/patches/ucl/*.patch" >/dev/null; then
      git -C "$dest/ucl" am -q "$root"/patches/ucl/*.patch
      git -C "$dest/ucl" log --oneline -n "$(ls "$root"/patches/ucl/*.patch | wc -l)"
    else
      git -C "$dest/ucl" log --oneline -n 1
    fi
  fi
  # UCL builds the TrinityXSX library from <ucl_root>/library/mod.rs (or legacy library.rs).
  ucl_lib_entry=
  if [ -e "$dest/ucl/crates/ucl/src/lib.rs" ]; then
    if grep -q '#\[path = "../../../library/mod.rs"\]' "$dest/ucl/crates/ucl/src/lib.rs"; then
      ucl_lib_entry="mod.rs"
    elif grep -q '#\[path = "../../../library/library.rs"\]' "$dest/ucl/crates/ucl/src/lib.rs"; then
      ucl_lib_entry="library.rs"
    else
      cat >&2 <<EOF2
error: $dest/ucl does not load library/ from ../../../library/mod.rs or ../../../library/library.rs.
       Move $dest/ucl aside and rerun tools/setup-sources.sh --only ucl.
EOF2
      exit 1
    fi
  fi
  # Point DEST/ucl/library at TrinityXSX's own $root/library only when the entrypoint layout
  # matches (otherwise keep UCL's bundled library/ intact).
  if [ -n "$ucl_lib_entry" ] && [ -d "$dest/ucl" ] && [ -e "$root/library/$ucl_lib_entry" ]; then
    root_lib_real=$(cd "$root/library" && pwd -P)
    ucl_lib_real=$(cd "$dest/ucl/library" 2>/dev/null && pwd -P || true)
    if [ "$ucl_lib_real" != "$root_lib_real" ]; then
      rm -rf "$dest/ucl/library"
      case "$(uname -s)" in
        MINGW* | MSYS* | CYGWIN*) # a junction: no admin rights or Developer Mode needed
          MSYS_NO_PATHCONV=1 MSYS2_ARG_CONV_EXCL="*" cmd /c mklink /J "$(cygpath -w "$dest/ucl/library")" "$(cygpath -w "$root/library")" >/dev/null ;;
        *) ln -s "$root/library" "$dest/ucl/library" ;;
      esac
    fi
  fi
fi

if [ -z "$only" ] || [ "$only" = vkd3d ]; then
  if fetch "$VKD3D_REPO" "$VKD3D_REV" "$dest/vkd3d-proton"; then
    git -C "$dest/vkd3d-proton" submodule update -q --init --recursive --depth 1
    if [ "$(git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" rev-parse HEAD)" != "$DXIL_SPIRV_REV" ]; then
      git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" fetch -q --depth 1 origin "$DXIL_SPIRV_REV"
      git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" checkout -q "$DXIL_SPIRV_REV"
      git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" submodule update -q --init --recursive --depth 1
    fi
    [ "$(git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" rev-parse HEAD)" = "$DXIL_SPIRV_REV" ] ||
      { echo "dxil-spirv is not at $DXIL_SPIRV_REV" >&2; exit 1; }
    git -C "$dest/vkd3d-proton" am -q "$root"/patches/vkd3d-proton/*.patch
    if compgen -G "$root/patches/dxil-spirv/*.patch" >/dev/null; then
      git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" am -q "$root"/patches/dxil-spirv/*.patch
      git -C "$dest/vkd3d-proton/subprojects/dxil-spirv" log --oneline -n "$(ls "$root"/patches/dxil-spirv/*.patch | wc -l)"
    fi
    git -C "$dest/vkd3d-proton" log --oneline -n "$(ls "$root"/patches/vkd3d-proton/*.patch | wc -l)"
  fi
fi
