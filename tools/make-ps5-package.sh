#!/usr/bin/env bash
# Assemble UCL + its test title for prospero-win (Wine on the PS5), laid out as
# /data/prospero-win on the console:
#   dist/prospero-win/prefix/drive_c/UCL/     ucl.exe, vkd3d-proton, DXVK, DXC, testtitle/
#   dist/prospero-win/profiles/ucl-testtitle.profile
#   dist/prospero-win/profiles/profiles.lst   (only used when the console has none yet)
# "prefix = default" is /data/prospero-win/prefix (native/wine64_main.c of prospero-win).
set -euo pipefail
root=$(cd "$(dirname "$0")/.." && pwd)
. "$root/pins.env"
ucl=$root/ucl
rel=$ucl/target/release
vk=$root/vkd3d-proton/${VKD3D_BUILD:-build-ndebug}/libs
dxvk=$root/tools/dxvk/dxvk-$DXVK_VERSION/x64
dxc=$root/tools/dxc/x/bin/x64
out=$root/dist/prospero-win
dir=$out/prefix/drive_c/UCL

for f in "$rel/ucl.exe" "$rel/ucl_testtitle.exe" "$rel/testgame_mw.dll" "$vk/d3d12/d3d12.dll" "$vk/d3d12core/d3d12core.dll" \
         "$dxvk/dxgi.dll" "$dxvk/d3d11.dll" "$dxc/dxcompiler.dll" "$dxc/dxil.dll"; do
  [ -f "$f" ] || { echo "missing $f" >&2; exit 1; }
done
# the release ucl.exe must contain the --in-process mode
grep -a -q -- '--in-process' "$rel/ucl.exe" || { echo "ucl.exe has no --in-process: build ps5/test-package" >&2; exit 1; }

mkdir -p "$dir/testtitle" "$dir/licenses" "$out/profiles"
cp "$rel/ucl.exe" "$vk/d3d12/d3d12.dll" "$vk/d3d12core/d3d12core.dll" "$dxvk/dxgi.dll" "$dxvk/d3d11.dll" \
   "$dxc/dxcompiler.dll" "$dxc/dxil.dll" "$dir/"
cp -r "$ucl/tests/data/testgame/." "$dir/testtitle/"
cp "$rel/ucl_testtitle.exe" "$rel/testgame_mw.dll" "$dir/testtitle/"

# UCL's emulator cores with their licences (.github/workflows/cores.yml, or UCL's cores/*/build.py
# with --out cores). UCL runs without them, so only CI insists.
cores=$root/cores
if [ -f "$cores/ucl_x360.dll" ] && [ -f "$cores/ucl_xbox.dll" ]; then
  mkdir -p "$dir/cores"
  cp "$cores/ucl_x360.dll" "$cores/ucl_xbox.dll" "$dir/cores/"
  cp "$cores/ucl_x360.LICENSE.txt" "$dir/licenses/"
  cp -r "$cores/ucl_xbox.licenses" "$dir/licenses/ucl_xbox"
elif [ -n "${CI:-}" ]; then
  echo "missing $cores/ucl_x360.dll or ucl_xbox.dll" >&2; exit 1
else
  echo "no emulator cores in $cores: the package will not run Xbox 360 and original Xbox titles" >&2
fi

cp "$ucl/LICENSE" "$dir/licenses/UCL-GPL-3.0.txt"
cp "$root/vkd3d-proton/LICENSE" "$dir/licenses/vkd3d-proton-LGPL-2.1.txt"
cp "$root/vkd3d-proton/COPYING" "$dir/licenses/vkd3d-proton-COPYING.txt"
cp "$root/vkd3d-proton/subprojects/dxil-spirv/LICENSE.MIT" "$dir/licenses/dxil-spirv-MIT.txt"
cp "$root/tools/dxvk/LICENSE" "$dir/licenses/dxvk-zlib.txt"
cp "$root/tools/dxc/x/LICENSE-LLVM.txt" "$root/tools/dxc/x/LICENSE-MS.txt" "$dir/licenses/"
if [ -f "$root/innoextract/trinity_innoextract.dll" ]; then
  cp "$root/innoextract/trinity_innoextract.dll" "$dir/"
  [ -f "$root/innoextract/innoextract-zlib.txt" ] && cp "$root/innoextract/innoextract-zlib.txt" "$dir/licenses/"
fi

cat > "$out/profiles/ucl-testtitle.profile" <<'EOF'
; UCL (Xbox Series X|S compatibility layer) running its own test title.
; Wine on the console runs one process, so UCL runs the title in its own
; process (ucl run --in-process). D3D12 is vkd3d-proton with UCL's patches
; (C:\UCL\d3d12*.dll), dxgi/d3d11 are DXVK, all native from C:\UCL.
; The title prints [PASS]/[FAIL] lines to stdout: STDOUT records of the
; session log. UCL's own log: drive_c/users/prospero/AppData/Local/UCL/
; UCL.TestTitle/logs/ucl.log (and report.json) in this prefix.
[application]
id = ucl-testtitle
name = UCL test title
executable = C:\UCL\ucl.exe
working_directory = C:\UCL
arguments = run --in-process testtitle -- --hello --present-seconds 10
dll_overrides = d3d12,d3d12core,dxgi,d3d11=n
prefix = default
runtime = wine-wow64
architecture = pe64
graphics = dxvk

[display]
desktop = 1920x1080

[input]
mode = xinput

[debug]
winedebug = -all
env = VKD3D_DEBUG=none
env = VKD3D_LOG_FILE=C:/UCL/vkd3d.log
env = DXVK_LOG_PATH=C:/UCL
EOF
printf 'ucl-testtitle.profile\n' > "$out/profiles/profiles.lst"

# a checkout's branch @ commit; without one (CI: built elsewhere) the pinned revision + patches
rev() { # dir pinned-rev
  local b c
  if [ -e "$1/.git" ] && c=$(git -C "$1" rev-parse --short HEAD 2>/dev/null); then
    b=$(git -C "$1" branch --show-current 2>/dev/null)
    echo "${b:-detached} @ $c"
  else
    echo "${2:0:7} + patches/ of TrinityXSX @ $(git -C "$root" rev-parse --short HEAD 2>/dev/null || echo '?')"
  fi
}
cat > "$dir/VERSION.txt" <<EOF
UCL test package for prospero-win
UCL          $(rev "$ucl" "$UCL_REV") (release build)
vkd3d-proton $(rev "$root/vkd3d-proton" "$VKD3D_REV"), dxil-spirv $(rev "$root/vkd3d-proton/subprojects/dxil-spirv" "$DXIL_SPIRV_REV") (meson release, b_ndebug=true)
Cores        $([ -d "$dir/cores" ] && echo "ucl_x360.dll (Xenia Canary), ucl_xbox.dll (hakuX) of the same UCL" || echo none)
DXVK         $DXVK_VERSION dxgi.dll + d3d11.dll (upstream release)
DXC          $DXC_TAG dxcompiler.dll + dxil.dll (official GitHub release)
EOF
du -sh "$out"; find "$out" -type f | sed "s|$out/||" | sort
