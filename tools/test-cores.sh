#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# Run UCL's own test titles for the Xbox 360 and the first Xbox as the PS5 does: ucl.exe in the
# PS5's Wine, in one process, with pages of 16 KiB. Vulkan is drawn by the CPU (Mesa's lavapipe).
# What this cannot show: the console's kernel, its graphics driver, its speed, and real games.
# Usage: tools/test-cores.sh <wine> <ucl.exe> <folder with the cores> [xbox|x360 ...]
# Needs: an X display, UCL's sources in ucl/ (tools/setup-sources.sh --only ucl), Mesa's Vulkan
# drivers, binutils, and binutils-powerpc-linux-gnu for the Xbox 360.
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
wine=$(realpath "$1") ucl=$(realpath "$2") cores=$(realpath "$3")
shift 3
[ $# -gt 0 ] || set -- xbox x360
work=$(mktemp -d)
icd=$(ls /usr/share/vulkan/icd.d/lvp_icd*.json | head -1)

cat > "$work/environment" <<EOF
export HOME=$work WINEPREFIX=$work/prefix WINEDEBUG=${WINEDEBUG:-err+all,fixme-all} WINE_HOST_PAGE_SIZE=16384
export WINEDLLOVERRIDES="mscoree,mshtml=" VK_ICD_FILENAMES=$icd VK_DRIVER_FILES=$icd
EOF
# title_test.py starts "<program> run <title>"; paths become Windows' ones.
cat > "$work/ucl" <<EOF
#!/usr/bin/env bash
. "$work/environment"
windows() { printf 'Z:%s' "\${1//\\//\\\\}"; }
export UCL_DATA_ROOT="\$(windows "\$UCL_DATA_ROOT")" UCL_CORES_DIR='Z:${cores//\//\\}'
exec "$wine" '$ucl' run --in-process "\$(windows "\$2")"
EOF
chmod +x "$work/ucl"

"$wine" --version
(. "$work/environment" && timeout 120 "$wine" wineboot -i)
status=0
for core in "$@"; do
  echo "== $core"
  python3 "$root/ucl/cores/$core/test/title_test.py" --make "$work/$core"
  if [ "$core" = xbox ]; then
    set -- --ucl "$work/ucl" "$work/$core" "$work/$core-run"
  else
    set -- "$work/ucl" "$work/$core" "$work/$core-run"
  fi
  python3 "$root/ucl/cores/$core/test/title_test.py" "$@" || status=1
done
exit $status
