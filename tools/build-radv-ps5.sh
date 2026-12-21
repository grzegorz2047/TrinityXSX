#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Build a reproducible PS5 RADV libvulkan.prx from pinned PS5_Vulkan, PS5_Mesa,
# PS5_PayloadSDK, and patches/ps5-mesa/*.patch, then run the title ELF import
# and raw-syscall audit and write radv-report.json.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=../pins.env
. "$root/pins.env"

output_dir=""
work="$root/.work/radv-ps5"
llvm_bin=""
meson_bin=""
ninja_bin=""
pw_src=""
prx_foundation=""
jobs=$(nproc 2>/dev/null || echo 4)

while [ $# -gt 0 ]; do
  case "$1" in
    --output-dir) output_dir=$2; shift 2 ;;
    --work) work=$2; shift 2 ;;
    --llvm-bin) llvm_bin=$2; shift 2 ;;
    --meson) meson_bin=$2; shift 2 ;;
    --ninja) ninja_bin=$2; shift 2 ;;
    --pw-src) pw_src=$2; shift 2 ;;
    --prx-foundation) prx_foundation=$2; shift 2 ;;
    --jobs) jobs=$2; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

[ -n "$output_dir" ] || { echo "--output-dir DIR is required" >&2; exit 2; }

if [ -z "$llvm_bin" ]; then
  for candidate in /usr/lib/llvm-18/bin /usr/lib/llvm-19/bin /usr/lib/llvm-20/bin /usr/bin; do
    if [ -x "$candidate/clang" ] && [ -x "$candidate/ld.lld" ]; then
      llvm_bin="$candidate"
      break
    fi
  done
fi
[ -n "$llvm_bin" ] && [ -x "$llvm_bin/clang" ] && [ -x "$llvm_bin/ld.lld" ] || {
  echo "clang + ld.lld not found (install clang-18 lld-18 or pass --llvm-bin)" >&2
  exit 1
}
export PATH="$llvm_bin:$PATH"
export PS5_CLANG="${PS5_CLANG:-$llvm_bin/clang}"

if [ -z "$meson_bin" ]; then
  meson_bin=$(command -v meson || true)
fi
if [ -z "$ninja_bin" ]; then
  ninja_bin=$(command -v ninja || true)
fi
[ -n "$meson_bin" ] && [ -x "$meson_bin" ] || { echo "meson not found (pass --meson)" >&2; exit 1; }
[ -n "$ninja_bin" ] && [ -x "$ninja_bin" ] || { echo "ninja not found (pass --ninja)" >&2; exit 1; }

mkdir -p "$work" "$output_dir"
work=$(cd "$work" && pwd)
output_dir=$(cd "$output_dir" && pwd)

fetch_commit() {
  local repo=$1 rev=$2 dir=$3
  if [ ! -d "$dir/.git" ]; then
    git init -q "$dir"
    git -C "$dir" remote add origin "$repo"
  fi
  if ! git -C "$dir" cat-file -e "$rev^{commit}" 2>/dev/null; then
    echo "==> Fetching $(basename "$dir") @ ${rev:0:12}"
    git -C "$dir" fetch -q --depth 1 origin "$rev"
  fi
  git -C "$dir" checkout -q --force "$rev"
  git -C "$dir" clean -q -fdx -e .deps
}

# 1. Fetch pinned upstream repositories (PS5_Vulkan, PS5_Mesa, PS5_PayloadSDK)
radv="$work/PS5_Vulkan"
mesa_dir="$work/PS5_Mesa"
sdk_src="$work/PS5_PayloadSDK"

fetch_commit "$PS5_VULKAN_REPO" "$PS5_VULKAN_REV" "$radv"
fetch_commit "$PS5_MESA_REPO" "$PS5_MESA_REV" "$mesa_dir"
fetch_commit "$PS5_PAYLOAD_SDK_REPO" "$PS5_PAYLOAD_SDK_REV" "$sdk_src"

if [ -z "$pw_src" ]; then
  pw_src="$work/prospero-win"
  fetch_commit "$PROSPERO_WIN_REPO" "$PROSPERO_WIN_REV" "$pw_src"
else
  pw_src=$(cd "$pw_src" && pwd)
fi

if [ -z "$prx_foundation" ]; then
  prx_foundation="$work/prx-foundation"
  fetch_commit "$BOILERPLATE_REPO" "$BOILERPLATE_PRX_REV" "$prx_foundation"
else
  prx_foundation=$(cd "$prx_foundation" && pwd)
fi

# 2. Build PRX ps5-native-tool if needed
mkdir -p "$prx_foundation/build/host"
prx_native_tool="$prx_foundation/build/host/ps5-native-tool"
if [ ! -x "$prx_native_tool" ]; then
  echo "==> Building PRX ps5-native-tool"
  "$llvm_bin/clang++" -std=c++20 -O2 \
    "$prx_foundation/tooling/native/native_app_builder.cpp" \
    "$prx_foundation/tooling/native/self_container.cpp" \
    "$prx_foundation/tooling/native/elf_object.cpp" \
    "$prx_foundation/tooling/native/sce_module_writer.cpp" \
    -lz -o "$prx_native_tool"
fi

# 3. Apply patches/ps5-payload-sdk/*.patch and install pinned PS5_PayloadSDK fork
#    (includes 55a2de04 burst heap reclaim + PR #2 piecewise/large-arena/sampler)
git -C "$sdk_src" config user.name "TrinityXSX"
git -C "$sdk_src" config user.email "trinityxsx@example.invalid"
git -C "$sdk_src" config core.autocrlf false
sdk_patch_names=()
shopt -s nullglob
for patch in "$root"/patches/ps5-payload-sdk/*.patch; do
  name=$(basename "$patch")
  echo "==> Applying patches/ps5-payload-sdk/$name"
  if ! git -C "$sdk_src" am -q --3way --committer-date-is-author-date "$patch"; then
    git -C "$sdk_src" am --abort >/dev/null 2>&1 || true
    echo "Failed to apply $patch" >&2
    exit 1
  fi
  sdk_patch_names+=("$name")
done
shopt -u nullglob
patched_sdk_rev=$(git -C "$sdk_src" rev-parse HEAD)
echo "==> Patched PS5_PayloadSDK revision: $patched_sdk_rev (${#sdk_patch_names[@]} patches)"

deps_cache="$radv/.deps/native"
sdk="$deps_cache/ps5-payload-sdk"
mkdir -p "$deps_cache"
if [ ! -f "$sdk/.ps5-sdk-revision" ] || [ "$(cat "$sdk/.ps5-sdk-revision")" != "$patched_sdk_rev" ]; then
  echo "==> Installing PS5_PayloadSDK @ ${patched_sdk_rev:0:12}"
  sdk_tree=$(mktemp -d "$work/sdk-tree.XXXXXX")
  git -C "$sdk_src" archive "$patched_sdk_rev" | tar -x -C "$sdk_tree"
  bash "$sdk_tree/platform/tools/setup-sdk.sh" "$sdk" "$patched_sdk_rev" "$deps_cache"
  rm -rf "$sdk_tree"
fi
find "$sdk/bin" -maxdepth 1 -type f -exec chmod +x {} +

# 4. Apply patches/ps5-mesa/*.patch as local commits on PS5_Mesa
git -C "$mesa_dir" config user.name "TrinityXSX"
git -C "$mesa_dir" config user.email "trinityxsx@example.invalid"
git -C "$mesa_dir" config core.autocrlf false
patch_names=()
shopt -s nullglob
for patch in "$root"/patches/ps5-mesa/*.patch; do
  name=$(basename "$patch")
  echo "==> Applying patches/ps5-mesa/$name"
  if ! git -C "$mesa_dir" am -q --3way --committer-date-is-author-date "$patch"; then
    git -C "$mesa_dir" am --abort >/dev/null 2>&1 || true
    echo "Failed to apply $patch" >&2
    exit 1
  fi
  patch_names+=("$name")
done
shopt -u nullglob
patched_mesa_rev=$(git -C "$mesa_dir" rev-parse HEAD)
echo "==> Patched PS5_Mesa revision: $patched_mesa_rev (${#patch_names[@]} patches)"

# 5. Patch workdir copy of PS5_Vulkan and prospero-win link scripts:
#    - allow PS5_MESA_REVISION override in build-radv.sh
#    - conditionally bind localeconv/strcasestr/mkstemp/link/symlink from libps5platform.a
#      in radv-link.sh, intentionally EXCLUDING readlink because pw_vulkan_radv.c defines it.
#    - in link_radv_prx.sh, exclude PS5 system exports (libkernel.so, libSceLibcInternal.so,
#      libSceVideoOut.so) from mesa_optional_zero.ld so weak references such as
#      pthread_mutexattr_init / pthread_mutexattr_destroy import from libkernel.sprx instead
#      of being hidden as 0, and drop --warn-unresolved-symbols so -z defs fails hard.
python3 - "$radv/tools/build-radv.sh" "$radv/tools/radv-link.sh" "$pw_src/tools/link_radv_prx.sh" "$PS5_MESA_REV" <<'PY'
import pathlib, sys

build_radv = pathlib.Path(sys.argv[1])
radv_link = pathlib.Path(sys.argv[2])
link_prx = pathlib.Path(sys.argv[3])
base_rev = sys.argv[4]

txt = build_radv.read_text(encoding="utf-8")
old = f"mesa_revision={base_rev}"
new = f"mesa_revision=${{PS5_MESA_REVISION:-{base_rev}}}"
if new not in txt:
    if old not in txt:
        raise SystemExit(f"Expected {old!r} in {build_radv}")
    txt = txt.replace(old, new, 1)
    build_radv.write_text(txt, encoding="utf-8")

ltxt = radv_link.read_text(encoding="utf-8")
marker = "    for name in arc4random arc4random_buf arc4random_uniform gmtime_r statvfs fstatvfs \\"
inject = '''    # Bind extra libps5platform.a helpers when present in the pinned SDK.
    # Intentionally omit readlink: prospero-win wine/ps5/pw_vulkan_radv.c defines readlink().
    local platform_symbols
    platform_symbols=$("$sdk_root/bin/llvm-nm" --defined-only "$platform" 2>/dev/null || true)
    for name in localeconv strcasestr mkstemp link symlink; do
        if grep -q " T ps5_${name}$" <<<"$platform_symbols"; then
            radv_link_flags+=("--defsym=${name}=ps5_${name}")
        fi
    done
'''
if "platform_symbols=" not in ltxt:
    if marker not in ltxt:
        raise SystemExit(f"Expected marker in {radv_link}")
    ltxt = ltxt.replace(marker, inject + marker, 1)
    radv_link.write_text(ltxt, encoding="utf-8")

ptxt = link_prx.read_text(encoding="utf-8")
old_zero = (
    '"$sdk/bin/llvm-nm" -g "$archive" | awk \'$1 == "w" {print $2}\' | LC_ALL=C sort -u |\n'
    '    awk \'{print "PROVIDE_HIDDEN(" $0 " = 0);"}\' > "$work/build/mesa_optional_zero.ld"'
)
new_zero = '''python3 - "$sdk" "$archive" "$work/build/mesa_optional_zero.ld" "$work/build/mesa_optional_excluded.txt" <<'PYZERO'
import pathlib, shutil, subprocess, sys
sdk = pathlib.Path(sys.argv[1])
archive = pathlib.Path(sys.argv[2])
ld_out = pathlib.Path(sys.argv[3])
excl_out = pathlib.Path(sys.argv[4])
nm = str(sdk / "bin/llvm-nm")
readelf = shutil.which("llvm-readelf-18") or shutil.which("llvm-readelf") or str(sdk / "bin/llvm-readelf")
weak = set()
for line in subprocess.check_output([nm, "-g", str(archive)], text=True).splitlines():
    parts = line.split()
    if len(parts) >= 2 and parts[0] == "w":
        weak.add(parts[1])
sys_exports = set()
for lib in ("libkernel.so", "libSceLibcInternal.so", "libSceVideoOut.so"):
    p = sdk / "target/lib" / lib
    if not p.is_file():
        continue
    out = subprocess.check_output([readelf, "--dyn-syms", "-W", str(p)], text=True)
    for line in out.splitlines():
        f = line.split()
        if len(f) >= 8 and f[6] != "UND" and f[4] in ("GLOBAL", "WEAK"):
            sys_exports.add(f[7].split("@")[0])
excluded = sorted(weak & sys_exports)
zeroed = sorted(weak - sys_exports)
excl_out.write_text("".join(s + "\\n" for s in excluded), encoding="utf-8")
ld_out.write_text("".join(f"PROVIDE_HIDDEN({s} = 0);\\n" for s in zeroed), encoding="utf-8")
print(f"mesa_optional_zero.ld: {len(zeroed)} zeroed, {len(excluded)} system exports preserved: {', '.join(excluded)}")
PYZERO'''
if "mesa_optional_excluded.txt" not in ptxt:
    if old_zero not in ptxt:
        raise SystemExit(f"Expected mesa_optional_zero generator in {link_prx}")
    ptxt = ptxt.replace(old_zero, new_zero, 1)
if "--warn-unresolved-symbols " in ptxt:
    ptxt = ptxt.replace("--warn-unresolved-symbols ", "")
link_prx.write_text(ptxt, encoding="utf-8")
PY

# 6. Build release libvulkan_radeon.ps5.a
echo "==> Building PS5 RADV release archive (jobs=$jobs)"
BUILD_JOBS="$jobs" \
PS5_MESA_FORK="$mesa_dir" \
PS5_MESA_REVISION="$patched_mesa_rev" \
MESON="$meson_bin" \
NINJA="$ninja_bin" \
bash "$radv/tools/build-radv.sh" release

# 7. Link libvulkan.prx using prospero-win's shim + MihawkGen recipe
prx_dir="$work/prx"
rm -rf "$prx_dir"
mkdir -p "$prx_dir"
pie="$prx_foundation/tooling/native/ps5-pie.ld"
echo "==> Linking libvulkan.prx"
linked_rev=$(bash "$pw_src/tools/link_radv_prx.sh" "$radv" "$prx_dir" "$prx_native_tool" "$pie")
echo "==> Linked libvulkan.prx for PS5_Mesa $linked_rev"

# 8. ELF import & raw-syscall audit (mirrors prospero-win tools/build_wine_ps5.sh)
PATCH_LIST="$(printf '%s\n' "${patch_names[@]}")" \
SDK_PATCH_LIST="$(printf '%s\n' "${sdk_patch_names[@]}")" \
PS5_VULKAN_REV="$PS5_VULKAN_REV" \
PS5_MESA_BASE_REV="$PS5_MESA_REV" \
PS5_MESA_PATCHED_REV="$patched_mesa_rev" \
PS5_PAYLOAD_SDK_REV="$PS5_PAYLOAD_SDK_REV" \
PS5_PAYLOAD_SDK_PATCHED_REV="$patched_sdk_rev" \
python3 - "$sdk" "$prx_dir" "$output_dir/radv-report.json" <<'PY'
import hashlib, json, os, pathlib, re, shutil, subprocess, sys

sdk = pathlib.Path(sys.argv[1])
prx = pathlib.Path(sys.argv[2])
report_path = pathlib.Path(sys.argv[3])

readelf = shutil.which("llvm-readelf-18") or shutil.which("llvm-readelf") or str(sdk / "bin/llvm-readelf")
objdump = shutil.which("llvm-objdump-18") or shutil.which("llvm-objdump") or str(sdk / "bin/llvm-objdump")

def exports(lib_name, directory=None):
    base = pathlib.Path(directory) if directory else sdk / "target/lib"
    out = subprocess.run([readelf, "--dyn-syms", "-W", str(base / lib_name)],
                         capture_output=True, text=True, check=True).stdout
    syms = set()
    for line in out.splitlines():
        fields = line.split()
        if len(fields) >= 8 and fields[6] != "UND" and fields[4] in ("GLOBAL", "WEAK"):
            syms.add(fields[7].split("@")[0])
    return syms

title_exports = exports("libkernel.so") | exports("libSceLibcInternal.so")
webkit_exports = exports("libkernel_web.so") | exports("libScePosixForWebKit.so")
kernel_sys_exports = exports("libkernel_sys.so")

module = prx / "sce_module/libvulkan.prx"
link_log = prx / "libvulkan.link.log"
shared = prx / "libvulkan.shared.elf"
link_text = link_log.read_text(errors="replace") if link_log.is_file() else ""

entry = {
    "built": module.is_file(),
    "unresolved": sorted(set(re.findall(r"undefined symbol: (\S+)", link_text))),
    "unresolved_imports": [],
    "zeroed_optional_count": 0,
    "excluded_from_zero": [],
    "zeroed_system_symbols": [],
    "errors": sorted(set(re.findall(r"error: (.+)", link_text))),
    "title_unbound": [],
    "webkit_unbound": [],
    "raw_syscalls": [],
    "needed": [],
    "data_imports": [],
}

provided = (
    title_exports
    | exports("libSceVideoOut.so")
    | exports("libSceAgc.so", prx / "radv/stubs")
    | exports("libSceAgcDriver.so", prx / "radv/stubs")
)

zero_ld = prx / "radv/build/mesa_optional_zero.ld"
excl_txt = prx / "radv/build/mesa_optional_excluded.txt"
zeroed_set = set()
if zero_ld.is_file():
    for line in zero_ld.read_text(encoding="utf-8", errors="replace").splitlines():
        m = re.match(r"^\s*PROVIDE_HIDDEN\((\S+)\s*=\s*0\);\s*$", line)
        if m:
            zeroed_set.add(m.group(1))
entry["zeroed_optional_count"] = len(zeroed_set)
entry["zeroed_system_symbols"] = sorted(zeroed_set & provided)
if excl_txt.is_file():
    entry["excluded_from_zero"] = sorted(
        s.strip() for s in excl_txt.read_text(encoding="utf-8", errors="replace").splitlines() if s.strip()
    )

imports = set()
if shared.is_file():
    dynamic = subprocess.run([readelf, "-d", str(shared)], capture_output=True, text=True, check=True).stdout
    entry["needed"] = re.findall(r"Shared library: \[([^\]]+)\]", dynamic)
    symbols = subprocess.run([readelf, "--dyn-syms", "-W", str(shared)],
                             capture_output=True, text=True, check=True).stdout
    entry["data_imports"] = sorted({
        f[7] for f in (line.split() for line in symbols.splitlines())
        if len(f) >= 8 and f[3] == "OBJECT" and f[6] == "UND"
    })
    imports = {
        f[7].split("@")[0] for f in (line.split() for line in symbols.splitlines())
        if len(f) >= 8 and f[6] == "UND"
    }
    entry["unresolved_imports"] = sorted(imports - provided)
    entry["title_unbound"] = sorted((imports & kernel_sys_exports) - title_exports)
    entry["webkit_unbound"] = sorted((imports & webkit_exports) - title_exports)
    listing = subprocess.run([objdump, "-d", "--no-show-raw-insn", str(shared)],
                             capture_output=True, text=True, check=True).stdout
    fn = None
    found = set()
    for line in listing.splitlines():
        if line.endswith(">:"):
            fn = line.split("<", 1)[1].split(">", 1)[0]
        elif fn and "\tsyscall" in line:
            found.add(fn)
    entry["raw_syscalls"] = sorted(found)

if module.is_file():
    h = hashlib.sha256()
    with module.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    entry["sha256"] = h.hexdigest()
    entry["bytes"] = module.stat().st_size

patches = [p for p in os.environ.get("PATCH_LIST", "").splitlines() if p.strip()]
sdk_patches = [p for p in os.environ.get("SDK_PATCH_LIST", "").splitlines() if p.strip()]
report = {
    "ps5_vulkan": os.environ["PS5_VULKAN_REV"],
    "ps5_mesa_base": os.environ["PS5_MESA_BASE_REV"],
    "ps5_mesa_patched": os.environ["PS5_MESA_PATCHED_REV"],
    "ps5_payload_sdk": os.environ["PS5_PAYLOAD_SDK_REV"],
    "ps5_payload_sdk_base": os.environ["PS5_PAYLOAD_SDK_REV"],
    "ps5_payload_sdk_patched": os.environ["PS5_PAYLOAD_SDK_PATCHED_REV"],
    "sdk_patches": sdk_patches,
    "patches": patches,
    "libvulkan": entry,
}
report_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
print(json.dumps(report, indent=2))

failed = []
if not entry["built"]:
    failed.append("libvulkan.prx not built")
for check in ("unresolved", "unresolved_imports", "zeroed_system_symbols", "errors", "title_unbound", "webkit_unbound", "raw_syscalls"):
    if entry[check]:
        failed.append(f"{check}={entry[check]}")
for required_import in ("pthread_mutexattr_init", "pthread_mutexattr_destroy"):
    if required_import in zeroed_set:
        failed.append(f"{required_import} was zeroed in mesa_optional_zero.ld")
    if required_import not in imports:
        failed.append(f"{required_import} missing from dynamic imports")
if failed:
    raise SystemExit("RADV PRX audit FAILED: " + "; ".join(failed))
PY

cp "$prx_dir/sce_module/libvulkan.prx" "$output_dir/libvulkan.prx"
cp "$prx_dir/libvulkan.link.log" "$output_dir/libvulkan.link.log"
cp "$radv/.deps/native/radv-release/PROVENANCE.txt" "$output_dir/PROVENANCE.txt"
echo "==> Done: $output_dir/libvulkan.prx"
