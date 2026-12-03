#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Overlay TrinityXSX-owned prospero-win files and apply patches/prospero-win/*.patch
# onto a clean upstream prospero-win checkout.
# Usage: tools/apply-prospero-win.sh <prospero-win-checkout>
set -euo pipefail

if [ $# -ne 1 ] || [ ! -d "$1" ]; then
  echo "Usage: $0 <prospero-win-checkout>" >&2
  exit 2
fi

root=$(cd "$(dirname "$0")/.." && pwd)
pw_src=$(cd "$1" && pwd)
overlay="$root/standalone/prospero-win-overlay"

if [ -d "$overlay" ]; then
  echo "==> Overlaying standalone/prospero-win-overlay"
  while IFS= read -r -d '' file; do
    rel="${file#"$overlay"/}"
    if [ -e "$pw_src/$rel" ]; then
      echo "error: overlay file '$rel' already exists in upstream prospero-win checkout" >&2
      exit 1
    fi
    mkdir -p "$(dirname "$pw_src/$rel")"
    cp "$file" "$pw_src/$rel"
  done < <(find "$overlay" -type f -print0 | sort -z)
fi

echo "==> Applying patches/prospero-win"
for p in "$root"/patches/prospero-win/*.patch; do
  echo "    $(basename "$p")"
  git -C "$pw_src" apply --whitespace=nowarn "$p"
done
