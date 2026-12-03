# SPDX-License-Identifier: MIT
"""Build the sandboxed PS5 Wine runner with the local native toolchain."""

import argparse
from hashlib import file_digest, sha256
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from standalone.native.build_launcher import content_version
from standalone.stage import TITLE_ID

# TrinityXSX's own sources built into the runner: plain-language startup failures, shared with
# eboot.bin (patches/prospero-win/0026 calls them)
TRINITYXSX_NATIVE = Path(__file__).resolve().parent


def _load_pins() -> dict[str, str]:
    pins_path = Path(__file__).resolve().parents[2] / "pins.env"
    pins: dict[str, str] = {}
    if not pins_path.is_file():
        return pins
    for line in pins_path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        pins[key.strip()] = raw_val.split("#", 1)[0].strip()
    return pins


_PINS = _load_pins()
PROSPERO_WIN_TAG = _PINS.get("PROSPERO_WIN_TAG", "v0.3.0")
SOURCE_REVISION = _PINS.get("PROSPERO_WIN_REV", "18115ce13e07cc3d70ca1a8a5a10ea6c8ef63dbe")
WINE_REVISION = _PINS.get("WINE_REV", "490f6d5dcbb2a5047345b8af88d114bbcaad69a8")
RELEASE_HASH = _PINS.get("PROSPERO_WIN_ZIP_SHA256", "b17c5daf19e5053edfbc1ce2588db403ae553592cced39ca92a337bfe1f8eb41")
WINE_MONO_VERSION_DEFAULT = _PINS.get("WINE_MONO_VERSION", "11.3.0")
DATA_ROOT = f"/data/homebrew/{TITLE_ID}"
DOWNLOAD_DATA_MIB = 4096
CONTENT_VERSION = "01.000.004"
REBUILT_SERVER_VERSION = "01.000.006"
SERVER_DIAGNOSTIC_VERSION = "01.000.007"
SERVER_STANDALONE_VERSION = "01.000.012"
SERVER_OWNER_PATCH = "0997-server-ps5-skip-config-dir-ownership.patch"
SERVER_PATCH = "0998-server-ps5-inspect-directories-by-descriptor.patch"
SERVER_DIAGNOSTIC_PATCH = "0999-server-ps5-record-fatal-startup-errors.patch"
SERVER_MODULE = "win/wine/lib/wine/x86_64-unix/wineserver.prx"
NTDLL_MODULE = "win/wine/lib/wine/x86_64-unix/ntdll.prx"
WIN32U_MODULE = "win/wine/lib/wine/x86_64-unix/win32u.prx"
WIN32U_MENU_PAUSE_PATCH = "0987-win32u-ps5-pause-vulkan-present-while-title-menu-open.patch"
WIN32U_TOAST_PATCH = "0992-win32u-ps5-vulkan-toast-overlay.patch"


def _pe_modules(*names: str) -> tuple[str, ...]:
    return tuple(f"{arch}/{name}.dll" for name in names for arch in ("x86_64-windows", "i386-windows"))


# Files below win/wine/lib/wine that Wine patches change and the older release archive has without
# them. The xinput DLLs and xinput1_3.prx exchange structures that 0471 changed, and the .prx
# calls functions that only the rebuilt ntdll.prx exports, so all of them are replaced together.
# xinput9_1_0.dll only forwards to xinput1_4.dll. After a change here, raise the version of the
# wine-cache key in .github/workflows/ci.yml and release.yml.
WINE_LIBRARY = "win/wine/lib/wine"
OVERLAY_PATCHES = Path(__file__).resolve().parents[1] / "prospero-win-overlay/wine/patches"
PATCHED_MODULES = {
    "0471-xinput-ps5-four-controllers.patch": (
        "x86_64-unix/xinput1_3.prx",
        *_pe_modules("xinput1_1", "xinput1_2", "xinput1_3", "xinput1_4", "xinputuap"),
    ),
    "0956-gdi32-keep-a-window-s-pixel-format-with-a-native-opengl32.patch": _pe_modules("gdi32"),
    "0957-kernelbase-fall-back-to-the-stored-computer-name.patch": _pe_modules("kernelbase"),
    "0985-ntdll-take-a-waiter-off-the-queue-before-clearing-its-address.patch": _pe_modules("ntdll"),
}


def wine_build_file(module: str) -> str:
    """Where prospero-win's build_wine_ps5.sh leaves a file that belongs below WINE_LIBRARY."""
    directory, name = module.split("/")
    return f"prx/sce_module/{name}" if directory == "x86_64-unix" else f"pe/{module}"


# Everything the runner takes from a PS5 Wine build; tools/build-standalone-ffpkg.sh caches these files.
WINE_BUILD_FILES = (
    "report.json", "prx/sce_module/wineserver.prx", "prx/sce_module/ntdll.prx", "prx/sce_module/win32u.prx",
    *(wine_build_file(module) for modules in PATCHED_MODULES.values() for module in modules),
)
# What tools/build_wine_ps5.sh in the patched prospero-win tree builds these files from, beside the pins
# below. A file that patches/prospero-win or the overlay changes must also be in the wine-cache key of
# the workflows, or every CI run with that cache builds Wine again.
WINE_BUILD_SOURCES = (
    "wine/**/*", "include/**/*", "tools/build_wine_ps5.sh", "tools/gen_prx_descriptor.py",
    "tools/generate_vk_codecs.py", "tools/stage_vk_*.py", "src/pw_toast.*", "src/pw_audio_mix.*",
    "src/pw_guest_fp.*", "src/pw_vm*.*", "src/pw_x8*.*",
)
WINE_BUILD_PINS = ("WINE_REV", "PS5_SDK_SHA256", "BOILERPLATE_PRX_REV")
SOURCES = (
    "native/wine64_main.c", "native/pw_diagnostics.c", "native/pw_audio_ps5.c",
    "native/pw_data_mount.c", "native/pw_lapy_elevation.c",
    "native/pw_pad_ps5.c", "native/pw_agc_ps5.c", "native/pw_agc_submit_lifecycle.c",
    "native/pw_videoout_ps5.c", "native/pw_wine_display.c", "native/pw_wine_library.c",
    "native/pw_hid_ps5.c", "native/pw_netinput_ps5.c", "native/pw_webinput_ps5.c", "native/pw_osk_ps5.c",
    "native/pw_wine_prefix.c",
    "src/pw_result.c", "src/pw_wine_start.c", "src/pw_wine_launch.c", "src/pw_game_profile.c",
    "src/pw_prefix_temp.c", "src/pw_app_profile.c", "src/pw_profile_catalog.c",
    "src/pw_launcher_render.c", "src/pw_present.c", "src/pw_pad.c", "src/pw_game_menu.c", "src/pw_toast.c",
    "src/pw_osk.c", "src/pw_hid.c", "src/pw_netinput.c", "src/pw_webinput.c", "src/pw_webinput_page.c",
    "src/pw_spinner.c",
    "src/pw_script_input.c",
    "src/pw_tsc_calibrate.c", "wine/ps5/pw_wine_prx.c", "native/ps5log/ps5log.c",
    "native/ps5log/ps5log_ps5_net.c",
)


def wine_build_stamp(source: Path) -> str:
    """Identify what a PS5 Wine build of this patched prospero-win tree is made from."""
    files = set()
    for pattern in WINE_BUILD_SOURCES:
        found = {path.relative_to(source).as_posix() for path in source.glob(pattern) if path.is_file()}
        if not found:
            raise ValueError(f"The prospero-win tree has no {pattern}")
        files |= found
    script = (source / "tools/build_wine_ps5.sh").read_text(encoding="utf-8")
    unlisted = set(re.findall(r"\bsrc/\w+\.[ch]\b", script)) - files
    if unlisted:
        raise ValueError(f"build_wine_ps5.sh compiles files that WINE_BUILD_SOURCES leaves out: {sorted(unlisted)}")
    stamp = sha256()
    for pin in WINE_BUILD_PINS:
        stamp.update(f"{pin}={_PINS[pin]}\n".encode())
    for name in sorted(files):
        stamp.update(f"{sha256((source / name).read_bytes()).hexdigest()}  {name}\n".encode())
    return stamp.hexdigest()


def _read_report(wine_build: Path) -> dict:
    return json.loads((wine_build / "report.json").read_text(encoding="utf-8"))


def _checked_digest(path: Path, expected: str | None) -> str:
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    if expected != digest:
        raise ValueError(f"{path.name} does not match the build report SHA-256")
    return digest


def _checked_prx(wine_build: Path, report: dict, name: str) -> tuple[Path, str]:
    module = report.get("prx", {}).get("modules", {}).get(name, {})
    checks = ("unresolved", "errors", "title_unbound", "webkit_unbound", "raw_syscalls")
    if not module.get("built") or any(module.get(check) != [] for check in checks):
        raise ValueError(f"Expected a linked {name}.prx with a clean title import report")
    path = wine_build / f"prx/sce_module/{name}.prx"
    return path, _checked_digest(path, module.get("sha256"))


def rebuilt_server(wine_build: Path) -> tuple[Path, str, bool, bool]:
    report = _read_report(wine_build)
    patches = report.get("patches", [])
    if report.get("wine_commit") != WINE_REVISION or SERVER_PATCH not in patches:
        raise ValueError("Expected Wine's pinned source revision with the TrinityXSX server patch")
    path, digest = _checked_prx(wine_build, report, "wineserver")
    return path, digest, SERVER_DIAGNOSTIC_PATCH in patches, SERVER_OWNER_PATCH in patches


def rebuilt_ntdll(wine_build: Path) -> tuple[Path, str] | None:
    if not (wine_build / "prx/sce_module/ntdll.prx").is_file():
        return None
    report = _read_report(wine_build)
    if report.get("wine_commit") != WINE_REVISION:
        raise ValueError("Expected Wine's pinned source revision for ntdll.prx")
    return _checked_prx(wine_build, report, "ntdll")


def rebuilt_win32u(wine_build: Path) -> tuple[Path, str, bool, bool] | None:
    if not (wine_build / "prx/sce_module/win32u.prx").is_file():
        return None
    report = _read_report(wine_build)
    patches = report.get("patches", [])
    if report.get("wine_commit") != WINE_REVISION:
        raise ValueError("Expected Wine's pinned source revision for win32u.prx")
    path, digest = _checked_prx(wine_build, report, "win32u")
    return path, digest, WIN32U_MENU_PAUSE_PATCH in patches, WIN32U_TOAST_PATCH in patches


def rebuilt_patched_modules(wine_build: Path) -> dict[str, tuple[Path, str]]:
    """The files of PATCHED_MODULES with their SHA-256: all of them, or an error."""
    report = _read_report(wine_build)
    if report.get("wine_commit") != WINE_REVISION:
        raise ValueError("Expected Wine's pinned source revision for the patched Wine modules")
    if not (wine_build / "prx/sce_module/ntdll.prx").is_file():
        raise ValueError("The rebuilt xinput needs the ntdll.prx of the same Wine build")
    rebuilt = {}
    for patch, modules in PATCHED_MODULES.items():
        if patch not in report.get("patches", []):
            raise ValueError(f"Expected a Wine build with {patch}")
        for module in modules:
            path = wine_build / wine_build_file(module)
            if not path.is_file():
                raise ValueError(f"The Wine build has no {module}, which {patch} changes")
            if path.suffix == ".prx":
                rebuilt[module] = _checked_prx(wine_build, report, path.stem)
            else:
                rebuilt[module] = path, _checked_digest(path, report.get("pe", {}).get(module))
    return rebuilt


def replace_patched_modules(runner: Path, rebuilt: dict[str, tuple[Path, str]]) -> None:
    for module, (path, _) in rebuilt.items():
        target = runner / WINE_LIBRARY / module
        if not target.is_file():
            raise ValueError(f"The release archive has no {module} to replace")
        shutil.copyfile(path, target)


def patched_module_sources(rebuilt: dict[str, tuple[Path, str]]) -> str:
    """The lines of SOURCES.txt that name the patches and the files built with them."""
    lines = []
    for patch, modules in PATCHED_MODULES.items():
        ours = (OVERLAY_PATCHES / patch).is_file()
        lines.append(f"Patch: {'standalone/prospero-win-overlay/' if ours else 'prospero-win '}wine/patches/{patch}\n")
        lines += [f"{module} SHA-256: {rebuilt[module][1]}\n" for module in modules]
    return "".join(lines)


def extract_wine_mono(archive_path: Path, dest_dir: Path) -> tuple[int, str]:
    """Extract a wine-mono-<ver>-x86.tar.xz archive into `dest_dir`, skipping MSI support
    helpers and materializing symlinks/hardlinks as real files for UFS2/ZIP compatibility."""
    with archive_path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    dest_root = dest_dir.resolve()
    dest_root.mkdir(parents=True, exist_ok=True)
    written = 0
    with tarfile.open(archive_path, "r:*") as tf:
        members = tf.getmembers()
        deferred_links = []
        for member in members:
            parts = PurePosixPath(member.name).parts
            if len(parts) < 2:
                continue
            rel_parts = parts[1:]
            if rel_parts[0] == "support":
                continue
            target = (dest_root.joinpath(*rel_parts)).resolve()
            if not target.is_relative_to(dest_root):
                raise ValueError(f"Unexpected wine-mono archive member: {member.name}")
            if member.isfile():
                target.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is None:
                    continue
                with extracted, target.open("wb") as out:
                    shutil.copyfileobj(extracted, out)
                written += 1
            elif member.issym() or member.islnk():
                deferred_links.append((member, target))
        for member, target in deferred_links:
            if member.islnk():
                linked = member.linkname
            else:
                linked = posixpath.normpath(posixpath.join(posixpath.dirname(member.name), member.linkname))
            link_parts = PurePosixPath(linked).parts
            if len(link_parts) < 2:
                continue
            src = (dest_root.joinpath(*link_parts[1:])).resolve()
            if not src.is_relative_to(dest_root):
                raise ValueError(f"Unexpected wine-mono link target: {member.name} -> {member.linkname}")
            if src.is_file():
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(src, target)
                written += 1
    for required in ("bin/libmono-2.0-x86.dll", "bin/libmono-2.0-x86_64.dll"):
        if not (dest_root / required).is_file():
            raise ValueError(f"Wine Mono archive missing required runtime: {required}")
    return written, digest


def build(
    source: Path, foundation: Path, sdk: Path, llvm: Path, tool: Path, release: Path, output: Path,
    *, wine_build: Path | None = None, lapy_elf: Path | None = None,
    wine_mono: Path | None = None, wine_mono_version: str = WINE_MONO_VERSION_DEFAULT,
) -> None:
    if output.exists() or output.is_symlink():
        raise FileExistsError(output)
    with release.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != RELEASE_HASH:
            raise ValueError(f"Expected the verified prospero-win {PROSPERO_WIN_TAG} release archive")
    revision = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True).strip()
    if revision != SOURCE_REVISION:
        raise ValueError(f"Use the prospero-win source at {SOURCE_REVISION}")
    runner_source = (source / SOURCES[0]).read_text(encoding="utf-8")
    server = rebuilt_server(wine_build) if wine_build else None
    ntdll_mod = rebuilt_ntdll(wine_build) if wine_build else None
    win32u_mod = rebuilt_win32u(wine_build) if wine_build else None
    patched_mods = rebuilt_patched_modules(wine_build) if wine_build else None
    if server and server[2] and "WINE_PS5_SERVER_STARTUP_LOG" not in runner_source:
        raise ValueError("Apply the TrinityXSX server startup diagnostic patch to the runner source")

    suffix = ".exe" if (llvm / "clang.exe").exists() else ""
    clang = llvm / f"clang{suffix}"
    lld = llvm / f"ld.lld{suffix}"
    native = foundation / "tooling/native"
    include = sdk / "target/include"
    libs = sdk / "target/lib"
    output.parent.mkdir(parents=True, exist_ok=True)

    def run(*args):
        subprocess.run(args, check=True)

    with TemporaryDirectory(dir=output.parent, prefix="trinity-runner-") as temporary:
        scratch = Path(temporary)
        runner = scratch / TITLE_ID
        runner.mkdir()
        compile_flags = (
            "-target", "x86_64-sie-ps5", "-fvisibility-nodllstorageclass=default",
            "-isystem", include / "c++/v1", "-isystem", include, "-fno-stack-protector",
            "-fno-plt", "-femulated-tls", "-O2", "-Wall", "-Wextra", "-Werror",
            "-ffunction-sections", "-fdata-sections",
        )
        link_flags = ("-m", "elf_x86_64", "--eh-frame-hdr", "-z", "max-page-size=0x4000",
                      "-mllvm", "-emulated-tls", "--hash-style=gnu")
        imports = []
        for name in ("libSceAgc", "libSceAgcDriver"):
            obj = scratch / f"{name}.o"
            stub = scratch / f"{name}.so"
            run(clang, *compile_flags, "-std=c11", "-fPIC", "-c", source / f"native/stubs/{name}.c", "-o", obj)
            run(lld, *link_flags, "--shared", "-soname", f"{name}.prx", "-o", stub, obj)
            imports.append(stub)

        crt = scratch / "app_crt.o"
        run(clang, *compile_flags, "-std=c++20", "-fno-exceptions", "-fno-rtti", "-c", native / "app_crt.cpp", "-o", crt)
        objects = [crt]
        for name in SOURCES:
            obj = scratch / name.replace("/", "_").replace(".c", ".o")
            extra = ("-include", source / "native/ps5log/ps5log_ps5_net.h") if name.endswith("/ps5log.c") else ()
            run(
                clang, *compile_flags, "-std=c11", *extra,
                "-I", source / "include", "-I", source / "src", "-I", source / "native", "-I", TRINITYXSX_NATIVE,
                f'-DPW_TITLE_ID="{TITLE_ID}"', '-DPW_FIXED_PROFILE="trinityxsx-library"',
                f'-DPW_WINE64_ROOT_DATA="{DATA_ROOT}"', f'-DPW_WINE64_ROOT_SANDBOX="{DATA_ROOT}"',
                f'-DPW_BUILD_ID="{SOURCE_REVISION}-trinityxsx"',
                "-c", source / name, "-o", obj,
            )
            objects.append(obj)
        problem = scratch / "trinityxsx_problem.o"
        run(clang, *compile_flags, "-std=c11", f'-DTRINITYXSX_VERSION="{content_version()}"',
            "-c", TRINITYXSX_NATIVE / "trinityxsx_problem.c", "-o", problem)
        objects.append(problem)

        pie = scratch / "runner-pie.elf"
        elf = scratch / "runner-sce.elf"
        # Link pw_runner.bin at 0x100000000 (ps5-pie-high.ld, matching upstream prospero-win)
        # so the low 32-bit address space (0x00400000) stays free for fixed-base PE32 games.
        run(lld, *link_flags, "-pie", "-T", native / "ps5-pie-high.ld", "-e", "_start", "-o", pie,
            *objects, "--as-needed", *sorted(libs.glob("*.so")), *imports)
        run(tool, "link", "--in", pie, "--out", elf, "--stub-dir", libs, "--stub", imports[0], "--stub", imports[1],
            "--module-sdk", "0x02000009", "--companion-sdk", "0x08050001", "--file-name", "pw_runner.elf")
        executable = runner / "eboot.bin"
        run(tool, "self", "--sign", "--in", elf, "--out", executable, "--magic", "0x1D3D154F")
        run(tool, "self", "--inspect", "--file", executable)

        with ZipFile(release) as archive:
            for entry in archive.infolist():
                parts = PurePosixPath(entry.filename).parts
                if entry.is_dir() or len(parts) < 2 or parts[0] != "PPSA99995":
                    continue
                if parts[1] not in {"win", "sce_module", "sce_sys", "LICENSE", "LICENSES", "THIRD_PARTY.md", "SOURCES.txt"}:
                    continue
                target = runner.joinpath(*parts[1:])
                if not target.resolve().is_relative_to(runner.resolve()):
                    raise ValueError(f"Unexpected archive member: {entry.filename}")
                target.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as original, target.open("xb") as destination:
                    shutil.copyfileobj(original, destination)
        if server:
            shutil.copyfile(server[0], runner / SERVER_MODULE)
        if ntdll_mod:
            shutil.copyfile(ntdll_mod[0], runner / NTDLL_MODULE)
        if win32u_mod:
            shutil.copyfile(win32u_mod[0], runner / WIN32U_MODULE)
        if patched_mods:
            replace_patched_modules(runner, patched_mods)
        if lapy_elf is not None:
            lapy_bytes = lapy_elf.read_bytes()
            if not lapy_bytes.startswith(b"\x7fELF"):
                raise ValueError(f"Expected an ELF file for --lapy-elf: {lapy_elf}")
            (runner / "lapy.elf").write_bytes(lapy_bytes)
        mono_info = None
        if wine_mono is not None:
            mono_dest = runner / "win/wine/share/wine/mono" / f"wine-mono-{wine_mono_version}"
            mono_info = extract_wine_mono(wine_mono, mono_dest)
        params = runner / "sce_sys/param.json"
        metadata = json.loads(params.read_text(encoding="utf-8"))
        metadata["titleId"] = TITLE_ID
        metadata["conceptId"] = TITLE_ID[4:]
        metadata["contentId"] = metadata["contentId"].replace("PPSA99995", TITLE_ID)
        metadata["downloadDataSize"] = DOWNLOAD_DATA_MIB
        metadata["contentVersion"] = CONTENT_VERSION
        if server:
            if server[3]:
                metadata["contentVersion"] = SERVER_STANDALONE_VERSION
            else:
                metadata["contentVersion"] = SERVER_DIAGNOSTIC_VERSION if server[2] else REBUILT_SERVER_VERSION
        params.write_text(json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        with (runner / "SOURCES.txt").open("a", encoding="utf-8") as sources:
            sources.write("\nTrinityXSX native runner: patches/prospero-win/ + standalone/prospero-win-overlay/\n")
            # The release archive's own lines above name an older revision.
            sources.write(f"Source of the runner and the rebuilt Wine modules: prospero-win {SOURCE_REVISION}\n")
            sources.write(f"Writable library root: {DATA_ROOT}\n")
            if server:
                sources.write(f"TrinityXSX PS5 Wine server: Wine {WINE_REVISION}\n")
                sources.write("Patch: patches/prospero-win/0001-Inspect-server-directories-by-descriptor-on-PS5.patch\n")
                sources.write(f"Patch: standalone/prospero-win-overlay/wine/patches/{SERVER_PATCH}\n")
                if server[2]:
                    sources.write(f"Patch: standalone/prospero-win-overlay/wine/patches/{SERVER_DIAGNOSTIC_PATCH}\n")
                if server[3]:
                    sources.write(f"Patch: standalone/prospero-win-overlay/wine/patches/{SERVER_OWNER_PATCH}\n")
                sources.write(f"wineserver.prx SHA-256: {server[1]}\n")
            if ntdll_mod:
                sources.write(f"ntdll.prx SHA-256: {ntdll_mod[1]}\n")
            if win32u_mod:
                if win32u_mod[2]:
                    sources.write(f"Patch: standalone/prospero-win-overlay/wine/patches/{WIN32U_MENU_PAUSE_PATCH}\n")
                if win32u_mod[3]:
                    sources.write(f"Patch: standalone/prospero-win-overlay/wine/patches/{WIN32U_TOAST_PATCH}\n")
                sources.write(f"win32u.prx SHA-256: {win32u_mod[1]}\n")
            if patched_mods:
                sources.write(patched_module_sources(patched_mods))
            if mono_info:
                sources.write(f"Wine Mono {wine_mono_version}: {mono_info[0]} files, SHA-256: {mono_info[1]}\n")
        runner.rename(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    names = ("source", "foundation", "sdk", "llvm", "tool", "release", "output")
    for name in names:
        parser.add_argument(name, type=Path)
    parser.add_argument("--wine-build", type=Path, help="PS5 Wine build directory containing report.json, prx/ and pe/")
    parser.add_argument("--lapy-elf", type=Path, help="MIT lapy.elf one-shot helper built for PPSA83601")
    parser.add_argument("--wine-mono", type=Path, help="wine-mono-<ver>-x86.tar.xz archive to bundle in win/wine/share/wine/mono")
    parser.add_argument("--wine-mono-version", default=WINE_MONO_VERSION_DEFAULT, help="Wine Mono version directory suffix")
    args = parser.parse_args()
    try:
        build(*(getattr(args, name).resolve() for name in names), wine_build=args.wine_build,
              lapy_elf=args.lapy_elf.resolve() if args.lapy_elf else None,
              wine_mono=args.wine_mono.resolve() if args.wine_mono else None,
              wine_mono_version=args.wine_mono_version)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"build_runner: {error}\n")
    print(f"Built runner: {args.output.resolve()}")


if __name__ == "__main__":
    main()
