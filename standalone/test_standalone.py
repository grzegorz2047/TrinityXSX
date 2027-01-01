# SPDX-License-Identifier: MIT

import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory
import unittest
import zipfile

from .catalog import ManifestError, read_game, scan
from .image import write_app_zip
from .native.build_prefix_seed import (
    CONSOLE_CPU, CPU_KEY, PC_CPU, install_dxvk, overlay_prospero_pe_modules, rewrite_system_reg, sanitize_symlinks,
)
from .native.prefix_check import DXVK_DLLS, PeModule, check_first_install, missing_modules
from .stage import (
    RUNNER_EXECUTABLE, RUNTIME_FILES, library_version, prefix_seed_id, profile_text, read_library_executable, stage,
    vkd3d_cache_folder,
)


MANIFEST = """<Game>
  <Identity Name="Microsoft.MinecraftBeta" Version="1.18.3064.0" />
  <TitleId>639AA8DD</TitleId>
  <ShellVisuals DefaultDisplayName="Minecraft &amp; Preview" Square150x150Logo="logo.png" />
  <ExecutableList>
    <Executable Id="Game" Name="desktop.exe" TargetDeviceFamily="XboxOne" />
    <Executable Id="Tools" Name="dev.exe" TargetDeviceFamily="Scarlett" IsDevOnly="true" />
    <Executable Id="Game" Name="minecraft.windows.exe" TargetDeviceFamily="Scarlett" />
  </ExecutableList>
</Game>"""


def pe_file(exports, *, imports=(), is_64bit=True, builtin=True):
    """A PE file with one section that holds only its import and export tables."""
    base = 0x1000
    body = bytearray(40 + 4 * len(exports) + 20 * (len(imports) + 1))
    struct.pack_into("<IIIIIII", body, 12, 0, 1, len(exports), 0, base + 40, 0, 0)

    def text(value):
        at = base + len(body)
        body.extend(value.encode("ascii") + b"\0")
        return at

    for index, (_, forward) in enumerate(exports):
        struct.pack_into("<I", body, 40 + 4 * index, text(forward) if forward else 0x9000)
    export_size = len(body)
    table = 40 + 4 * len(exports)
    for index, name in enumerate(imports):
        struct.pack_into("<I", body, table + 20 * index + 12, text(name))
    optional = bytearray(240 if is_64bit else 224)
    struct.pack_into("<H", optional, 0, 0x20B if is_64bit else 0x10B)
    struct.pack_into("<IIII", optional, 112 if is_64bit else 96, base, export_size, base + table, 40)
    head = bytearray(0x80)
    head[:2] = b"MZ"
    struct.pack_into("<I", head, 0x3C, 0x80)
    if builtin:
        head[0x40:0x51] = b"Wine builtin DLL\0"
    header = b"PE\0\0" + struct.pack("<HHIIIHH", 0x8664 if is_64bit else 0x14C, 1, 0, 0, 0, len(optional), 0)
    raw = 0x80 + len(header) + len(optional) + 40
    section = b".rdata\0\0" + struct.pack("<IIII", len(body), base, len(body), raw) + bytes(16)
    return bytes(head) + header + bytes(optional) + section + bytes(body)


def missing_modules_without_kernel(folder):
    (folder / "kernel32.dll").unlink()
    return missing_modules(folder)


class StandaloneTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.games = self.root / "games"
        self.game = self.games / "Minecraft"
        self.game.mkdir(parents=True)
        (self.game / "Minecraft.Windows.exe").write_bytes(b"test executable")
        (self.game / "Logo.PNG").write_bytes(b"test logo")
        self.manifest = self.game / "MicrosoftGame.Config"
        self.manifest.write_text(MANIFEST, encoding="utf-8")

    def test_catalog_selects_scarlett_and_preserves_usable_asset_case(self):
        (self.games / "broken").mkdir()
        games, skipped = scan(self.games)
        self.assertEqual(len(games), 1)
        self.assertEqual(games[0].executable, "Minecraft.Windows.exe")
        self.assertEqual(games[0].logo, "Logo.PNG")
        self.assertEqual(games[0].name, "Minecraft & Preview")
        self.assertIn("broken", skipped)

    def test_outside_game_and_document_types_are_rejected(self):
        self.manifest.write_text(MANIFEST.replace("logo.png", "../logo.png"), encoding="utf-8")
        with self.assertRaisesRegex(ManifestError, "Invalid asset path"):
            read_game(self.game)
        self.manifest.write_text("<!DOCTYPE Game>\n" + MANIFEST, encoding="utf-8")
        with self.assertRaisesRegex(ManifestError, "Document type"):
            read_game(self.game)

    def test_profile_cannot_add_fields_through_game_name(self):
        with self.assertRaises(ValueError):
            profile_text("Minecraft\nexecutable = other.exe")

    def test_repo_profiles_only_use_prospero_win_allowed_debug_env_prefixes_and_quiet_defaults(self):
        allowed = ("PW_", "DXVK_", "VKD3D_", "MESA_", "GALLIUM_", "ZINK_", "RADV_", "VK_")
        configs = Path(__file__).resolve().parent.parent / "configs"
        profiles = [(p.name, p.read_text(encoding="utf-8")) for p in sorted(configs.glob("*.profile"))]
        names = {name for name, _ in profiles}
        self.assertTrue({"trinityxsx-library.profile", "minecraft-beta.profile"}.issubset(names))
        profiles.append(("stage.profile_text", profile_text("Test Game")))
        for name, text in profiles:
            lines = [line.strip() for line in text.splitlines()]
            for line in lines:
                if line.startswith("env ="):
                    entry = line.split("=", 1)[1].strip()
                    var_name = entry.split("=", 1)[0].strip()
                    self.assertFalse(var_name.startswith("UCL_"), f"{name}: unsupported UCL_* env {var_name}")
                    self.assertTrue(
                        var_name.startswith(allowed),
                        f"{name}: env {var_name} outside prospero-win allowlist {allowed}",
                    )
            self.assertIn("winedebug = -all", lines, f"{name}: expected quiet winedebug = -all")
            self.assertIn("env = VKD3D_DEBUG=none", lines, f"{name}: expected env = VKD3D_DEBUG=none")

    def test_full_stage_keeps_seed_and_profiles_isolated(self):
        runtime = self.root / "runtime"
        runner = self.root / "runner"
        seed = self.root / "seed"
        runtime.mkdir()
        runner.mkdir()
        seed.mkdir()
        (runtime / "licenses").mkdir()
        for name in RUNTIME_FILES:
            (runtime / name).write_bytes(b"test runtime file")
        for name in ("eboot.bin", "sce_sys/icon0.png", "sce_module/libc.prx", "SOURCES.txt",
                     "win/wine/lib/wine/x86_64-unix/ntdll.prx",
                     "win/wine/lib/wine/x86_64-unix/wineps5.prx"):
            entry = runner / name
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes(b"test runner file")
        param = runner / "sce_sys/param.json"
        param.write_text('{"titleId":"PPSA99995"}', encoding="utf-8")
        for name in ("system.reg", "user.reg", "userdef.reg"):
            (seed / name).write_text("test registry", encoding="utf-8")
        (seed / "drive_c/windows").mkdir(parents=True)
        (seed / "dosdevices").mkdir()
        (seed / "dosdevices/.pw-symlinks").write_text("c:\t../drive_c\n", encoding="utf-8")

        output = self.root / "PPSA83601"
        with self.assertRaisesRegex(ValueError, "already be built for PPSA83601"):
            stage(self.game, runtime, output, runner, seed)
        self.assertFalse(output.exists())

        param.write_text('{"titleId":"PPSA83601"}', encoding="utf-8")
        stage(self.game, runtime, output, runner, seed)
        record = json.loads((output / "TRINITYXSX-BUILD.json").read_text(encoding="utf-8"))
        self.assertTrue(record["contains_native_runner_and_prefix_seed"])
        self.assertEqual((output / "prefix/system.reg").read_text(), "test registry")
        self.assertEqual((output / "prefix/.trinityxsx-seed-id").read_text().strip(), prefix_seed_id(seed))
        self.assertEqual((output / "profiles/profiles.lst").read_text(), "minecraft-beta.profile\n")
        self.assertEqual(list((output / record["game_install_path"]).iterdir()), [])
        # vkd3d-proton does not create its cache folder: the staged prefix has it, empty
        self.assertEqual(list((output / "prefix/drive_c/UCL/cache/minecraft-beta").iterdir()), [])
        self.assertFalse((seed / "drive_c/UCL").exists())
        with self.assertRaises(FileExistsError):
            stage(self.game, runtime, output, runner, seed)

        library = self.root / "ucl-library.exe"
        built = b"MZ TrinityXSX: library window opened library-window.flag " + library_version().encode()
        for foreign in (b"MZ TrinityXSX: library window opened", built.replace(library_version().encode(), b"v0.2.21")):
            library.write_bytes(foreign)
            with self.assertRaisesRegex(ValueError, "not built from this repository"):
                read_library_executable(library)
        library.write_bytes(built)
        launcher = self.root / "launcher.bin"
        launcher.write_bytes(b"\x7fELF native launcher fixture")
        library_output = self.root / "library/PPSA83601"
        with self.assertRaisesRegex(ValueError, "native ELF or SELF"):
            stage(None, runtime, library_output, runner, seed, library_exe=library, launcher=library)
        self.assertFalse(library_output.exists())

        stage(None, runtime, library_output, runner, seed, library_exe=library, launcher=launcher)
        self.assertEqual((library_output / "eboot.bin").read_bytes(), launcher.read_bytes())
        self.assertEqual((library_output / RUNNER_EXECUTABLE).read_bytes(), (runner / "eboot.bin").read_bytes())
        metadata = json.loads((library_output / "sce_sys/param.json").read_text(encoding="utf-8"))
        self.assertEqual(metadata["localizedParameters"]["en-US"]["titleName"], "TrinityXSX")
        icon = Path(__file__).with_name("assets") / "icon0.png"
        self.assertEqual((library_output / "sce_sys/icon0.png").read_bytes(), icon.read_bytes())
        self.assertEqual((library_output / "profiles/profiles.lst").read_text(), "trinityxsx-library.profile\n")
        self.assertTrue((library_output / "prefix/drive_c/UCL/cache/trinityxsx-library").is_dir())
        stamp1 = (library_output / "prefix/drive_c/UCL/runtime-stamp.txt").read_text(encoding="ascii").strip()
        self.assertEqual(len(stamp1), 64)
        self.assertFalse((runner / RUNNER_EXECUTABLE).exists())

        library.write_bytes(built + b" v2")
        library_output_v2 = self.root / "library_v2/PPSA83601"
        stage(None, runtime, library_output_v2, runner, seed, library_exe=library, launcher=launcher)
        stamp2 = (library_output_v2 / "prefix/drive_c/UCL/runtime-stamp.txt").read_text(encoding="ascii").strip()
        self.assertEqual(len(stamp2), 64)
        self.assertNotEqual(stamp1, stamp2)

    def test_vkd3d_cache_folder_comes_from_the_profile_and_stays_under_ucl_cache(self):
        self.assertEqual(vkd3d_cache_folder(b"[debug]\nenv = VKD3D_SHADER_CACHE_PATH=C:/UCL/cache/game\n"), "game")
        self.assertEqual(vkd3d_cache_folder(b"env = VKD3D_SHADER_CACHE_PATH=C:\\UCL\\cache\\a\\b\n"), "a/b")
        self.assertIsNone(vkd3d_cache_folder(b"env = VKD3D_DEBUG=warn\n"))
        for bad in (b"D:/cache/x", b"C:/UCL/cache/", b"C:/UCL/cache/../prefix", b"C:/UCL/cachex/y"):
            with self.assertRaises(ValueError):
                vkd3d_cache_folder(b"env = VKD3D_SHADER_CACHE_PATH=" + bad + b"\n")

    def test_prefix_seed_registry_rewrite_preserves_other_sections(self):
        reg = (
            b"WINE REGISTRY Version 2\n\n"
            b"[Software\\\\Microsoft\\\\Other]\n" + PC_CPU + b"\n\n"
            + CPU_KEY + b"\n" + PC_CPU + b"\n\n"
            b"[Software\\\\Trailing]\n@=\"keep\"\n"
        )
        rewritten = rewrite_system_reg(reg)
        self.assertIn(CPU_KEY + b"\n" + CONSOLE_CPU, rewritten)
        self.assertIn(b"[Software\\\\Microsoft\\\\Other]\n" + PC_CPU, rewritten)
        self.assertIn(b"[Software\\\\Trailing]\n@=\"keep\"", rewritten)
        sanitize_symlinks(self.root / "games")

    def test_first_install_seed_is_complete_for_64_and_32_bit_programs(self):
        module = "PPSA99995/win/wine/lib/wine"
        kernel = [("Sleep", None)]
        advapi = [("RegOpenKeyExW", None), ("SystemFunction036", "cryptbase.SystemFunction036")]
        release = self.root / "release.zip"
        with zipfile.ZipFile(release, "w") as archive:
            for arch, is_64bit in (("x86_64-windows", True), ("i386-windows", False)):
                archive.writestr(f"{module}/{arch}/kernel32.dll", pe_file(kernel, is_64bit=is_64bit))
                archive.writestr(f"{module}/{arch}/advapi32.dll",
                                 pe_file(advapi, imports=("KERNEL32.dll",), is_64bit=is_64bit))
                archive.writestr(f"{module}/{arch}/cryptbase.dll",
                                 pe_file([("SystemFunction036", None)], is_64bit=is_64bit))
                archive.writestr(f"{module}/{arch}/d3d11.dll", pe_file(kernel, is_64bit=is_64bit))
                archive.writestr(f"{module}/{arch}/mountmgr.sys", pe_file(kernel, is_64bit=is_64bit))
            archive.writestr(f"{module}/x86_64-windows/wowprospero.dll", pe_file(kernel))
            archive.writestr(f"{module}/x86_64-unix/ntdll.so", b"unix")
        prefix = self.root / "seed"
        sys32 = prefix / "drive_c/windows/system32"
        syswow64 = prefix / "drive_c/windows/syswow64"
        sys32.mkdir(parents=True)
        # what the host's older Wine leaves: no cryptbase.dll and no 32-bit half
        (sys32 / "kernel32.dll").write_bytes(b"older")
        (sys32 / "advapi32.dll").write_bytes(pe_file(advapi))
        (prefix / "system.reg").write_bytes(b"WINE REGISTRY Version 2\n")
        # and modules that the package does not have: Wine's own, another maker's, a 16-bit stand-in
        syswow64.mkdir()
        (syswow64 / "winegstreamer.dll").write_bytes(pe_file(kernel, is_64bit=False))
        (syswow64 / "other.dll").write_bytes(pe_file(kernel, is_64bit=False, builtin=False))
        (syswow64 / "ole2.dll").write_bytes(
            b"MZ" + bytes(0x3A) + struct.pack("<I", 0x80) + b"Wine placeholder DLL".ljust(0x40, b"\0") + b"NE" + bytes(60))
        self.assertEqual(missing_modules_without_kernel(sys32), {"cryptbase.dll": ["advapi32.dll"]})

        overlay_prospero_pe_modules(prefix, release)
        self.assertEqual(missing_modules(sys32), {})
        self.assertEqual(missing_modules(syswow64), {})
        self.assertFalse(PeModule((syswow64 / "kernel32.dll").read_bytes()).is_64bit)
        self.assertFalse((sys32 / "mountmgr.sys").exists())
        self.assertFalse((syswow64 / "winegstreamer.dll").exists())
        self.assertTrue((syswow64 / "other.dll").exists())
        self.assertTrue((syswow64 / "ole2.dll").exists())
        self.assertFalse((sys32 / "ntdll.so").exists())
        with self.assertRaisesRegex(ValueError, "d3d11.dll is not DXVK.*lacks the 32-bit classes"):
            check_first_install(prefix)

        dxvk = self.root / "dxvk"
        dxvk.mkdir()
        for name in DXVK_DLLS:
            (dxvk / name).write_bytes(pe_file(kernel, builtin=False))
        install_dxvk(prefix, dxvk)
        (prefix / "system.reg").write_bytes(
            b"WINE REGISTRY Version 2\n\n"
            b"[Software\\\\Classes\\\\Wow6432Node\\\\CLSID\\\\{BCDE0395-E52F-467C-8E3D-C4579291692E}] 1\n")
        check_first_install(prefix)
        (syswow64 / "broken.dll").write_bytes(b"MZ" + bytes(200))
        with self.assertRaisesRegex(ValueError, "broken.dll: not a PE file"):
            check_first_install(prefix)
        (syswow64 / "broken.dll").unlink()
        (syswow64 / "cryptbase.dll").unlink()
        with self.assertRaisesRegex(ValueError, "syswow64 lacks cryptbase.dll"):
            check_first_install(prefix)
        (dxvk / "d3d11.dll").write_bytes(pe_file(kernel))
        with self.assertRaisesRegex(ValueError, "Expected a DXVK build"):
            install_dxvk(prefix, dxvk)

    def test_seed_id_follows_the_windows_files_only(self):
        prefix = self.root / "prefix"
        (prefix / "drive_c/windows/system32").mkdir(parents=True)
        (prefix / "drive_c/windows/system32/a.dll").write_bytes(b"1")
        first = prefix_seed_id(prefix)
        (prefix / "system.reg").write_bytes(b"other time stamps")
        self.assertEqual(prefix_seed_id(prefix), first)
        (prefix / "drive_c/windows/system32/b.dll").write_bytes(b"1")
        self.assertNotEqual(prefix_seed_id(prefix), first)

    def test_write_app_zip_preserves_top_level_title_id_and_exec_bits(self):
        app = self.root / "staged"
        (app / "sce_sys").mkdir(parents=True)
        (app / "runtime").mkdir()
        (app / "eboot.bin").write_bytes(b"\x7fELF")
        (app / RUNNER_EXECUTABLE).write_bytes(b"\x7fELF")
        (app / "sce_sys/param.json").write_text('{"titleId":"PPSA83601"}', encoding="utf-8")
        (app / "sce_sys/icon0.png").write_bytes(b"\x89PNG")
        out_zip = self.root / "out/PPSA83601.zip"
        digest = write_app_zip(app, out_zip)
        self.assertEqual(len(digest), 64)
        with zipfile.ZipFile(out_zip, "r") as zf:
            names = set(zf.namelist())
            self.assertIn("PPSA83601/eboot.bin", names)
            self.assertIn("PPSA83601/sce_sys/param.json", names)
            self.assertIn("PPSA83601/sce_sys/icon0.png", names)
            eboot_mode = (zf.getinfo("PPSA83601/eboot.bin").external_attr >> 16) & 0o777
            param_mode = (zf.getinfo("PPSA83601/sce_sys/param.json").external_attr >> 16) & 0o777
            self.assertEqual(eboot_mode, 0o755)
            self.assertEqual(param_mode, 0o644)

    def test_native_problem_report_explains_failures_in_plain_language(self):
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if not cc:
            self.skipTest("No C compiler available on host")
        native_dir = Path(__file__).with_name("native")
        root = self.root / "storage"
        root.mkdir()
        harness = self.root / "test_problem.c"
        binary = self.root / ("test_problem.exe" if os.name == "nt" else "test_problem")
        harness.write_text(
            r"""
            #include <assert.h>
            #include <errno.h>
            #include <stdio.h>
            #include <string.h>
            #include "trinityxsx_problem.h"
            extern char trinityxsx_problem_last_notice[1024];

            static int has(const char *text, const char *part) { return strstr(text, part) != NULL; }

            int main(int argc, char **argv) {
                (void)argc;
                static char buf[4096];
                struct trinityxsx_problem p;
                const char *stages[] = { "storage-root-mkdir", "storage-prefix-copy", "library-incomplete",
                    "load-exec-returned", "elevation-failed", "library-unavailable", "wine-start-failed",
                    "wine-exit-early", "seed-repair-failed", "something-new" };
                for (size_t i = 0; i < sizeof(stages) / sizeof(stages[0]); i++) {
                    trinityxsx_problem_lookup(stages[i], 0, &p);
                    assert(p.notice && p.what && p.why && p.steps && p.steps[0] == '1');
                    assert(strlen(p.notice) < 120);
                    assert(trinityxsx_problem_format(stages[i], 7, "01.002.021", buf, sizeof(buf)) > 0);
                    assert(has(buf, "What to try:\n1. "));
                    assert(has(buf, "TROUBLESHOOTING.md"));
                    assert(has(buf, "stage="));
                    assert(has(buf, "version=01.002.021"));
                }
                /* the error decides the explanation */
                trinityxsx_problem_lookup("storage-prefix-copy", ENOSPC, &p);
                assert(has(p.notice, "free space"));
                /* a user's real case: EPERM while copying, then library-incomplete on every start */
                trinityxsx_problem_lookup("storage-prefix-copy", EPERM, &p);
                assert(has(p.notice, "777") && has(p.steps, "File permissions"));
                trinityxsx_problem_lookup("library-incomplete", ENOENT, &p);
                assert(has(p.steps, "prefix-old") && has(p.steps, "777"));
                trinityxsx_problem_lookup("elevation-failed", 61, &p);
                assert(has(p.notice, "9021"));
                trinityxsx_problem_lookup("elevation-failed", 54, &p);
                assert(has(p.notice, "firmware"));
                assert(trinityxsx_problem_format("x", 1, NULL, buf, 16) == -1);

                /* the first report writes the file and names it in the notification ... */
                assert(trinityxsx_problem_report(argv[1], "elevation-failed", 54) == 1);
                assert(has(trinityxsx_problem_last_notice, "Lapy"));
                assert(has(trinityxsx_problem_last_notice, "TRINITYXSX-PROBLEM.txt"));
                char path[512];
                snprintf(path, sizeof(path), "%s/TRINITYXSX-PROBLEM.txt", argv[1]);
                FILE *f = fopen(path, "rb");
                assert(f);
                size_t n = fread(buf, 1, sizeof(buf) - 1, f);
                buf[n] = 0;
                fclose(f);
                assert(has(buf, "Lapy could not give TrinityXSX the access"));
                assert(has(buf, "stage=elevation-failed code=54"));
                /* ... and a later effect of the same failure does not replace it */
                strcpy(trinityxsx_problem_last_notice, "unchanged");
                assert(trinityxsx_problem_report(argv[1], "wine-exit-early", 0) == 0);
                assert(strcmp(trinityxsx_problem_last_notice, "unchanged") == 0);
                f = fopen(path, "rb");
                n = fread(buf, 1, sizeof(buf) - 1, f);
                buf[n] = 0;
                fclose(f);
                assert(has(buf, "stage=elevation-failed"));
                puts("problem ok");
                return 0;
            }
            """,
            encoding="utf-8",
        )
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-DTRINITYXSX_PROBLEM_HOST", "-O2", "-Wall", "-Wextra",
             "-Werror", f"-I{native_dir}", str(harness), str(native_dir / "trinityxsx_problem.c"), "-o", str(binary)],
            check=True,
        )
        out = subprocess.run([str(binary), str(root)], capture_output=True, text=True, check=True)
        self.assertIn("problem ok", out.stdout)
        self.assertFalse(list(root.glob("*.tmp")))

        # without a writable folder: the notification only, no file
        no_file = self.root / "no-file.c"
        no_file.write_text(
            r"""
            #include <assert.h>
            #include <string.h>
            #include "trinityxsx_problem.h"
            extern char trinityxsx_problem_last_notice[1024];
            int main(void) {
                assert(trinityxsx_problem_report(NULL, "storage-root-mkdir", 13) == 0);
                assert(strstr(trinityxsx_problem_last_notice, "jailbreak") != NULL);
                assert(strstr(trinityxsx_problem_last_notice, "TRINITYXSX-PROBLEM.txt") == NULL);
                return 0;
            }
            """,
            encoding="utf-8",
        )
        binary2 = self.root / ("no_file.exe" if os.name == "nt" else "no_file")
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-DTRINITYXSX_PROBLEM_HOST", "-O2", "-Wall", "-Wextra",
             "-Werror", f"-I{native_dir}", str(no_file), str(native_dir / "trinityxsx_problem.c"), "-o", str(binary2)],
            check=True,
        )
        subprocess.run([str(binary2)], check=True)

    def test_native_launcher_with_seed_and_problem_report_builds(self):
        # eboot.bin's own build needs the PS5 SDK; this checks the same sources compile and link
        # together on a POSIX host (it cannot run: the storage path is the PS5's).
        if os.name != "posix":
            self.skipTest("POSIX C11 host build of launcher.c runs on Linux/CI")
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if not cc:
            self.skipTest("No C compiler available on host")
        native_dir = Path(__file__).with_name("native")
        stubs = self.root / "ps5_stubs.c"
        stubs.write_text(
            "#include <stddef.h>\n"
            "int sceSystemServiceLoadExec(const char *p, char *const a[]) { (void)p; (void)a; return -1; }\n"
            "int sceKernelSendNotificationRequest(int d, void *r, size_t s, int b) { (void)d; (void)r; (void)s; (void)b; return 0; }\n",
            encoding="utf-8",
        )
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-D_DEFAULT_SOURCE", "-DTRINITYXSX_WITH_SEED",
             '-DTRINITYXSX_VERSION="01.000.000"', "-O2", "-Wall", "-Wextra", "-Werror", f"-I{native_dir}",
             str(native_dir / "launcher.c"), str(native_dir / "prefix_seed.c"),
             str(native_dir / "trinityxsx_problem.c"), str(stubs), "-o", str(self.root / "launcher_seed")],
            check=True,
        )

    def test_native_prefix_seed_sync_runtime_updates_binaries_and_keeps_user_data(self):
        if os.name != "posix":
            self.skipTest("POSIX C11 host test for prefix_seed.c runs on Linux/CI")
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if not cc:
            self.skipTest("No C compiler available on host")
        native_dir = Path(__file__).with_name("native")
        harness = self.root / "test_sync.c"
        binary = self.root / "test_sync"
        harness.write_text(
            """
            #include <assert.h>
            #include <errno.h>
            #include <stdio.h>
            #include <string.h>
            int trinityxsx_prepare_storage(const char *source, const char *parent, const char *root, const char **step);
            int trinityxsx_sync_runtime(const char *source, const char *root, const char **step);
            int main(int argc, char **argv) {
                assert(argc == 4);
                const char *step = "none";
                if (strcmp(argv[1], "prepare") == 0) {
                    int rc = trinityxsx_prepare_storage(argv[2], argv[3], argv[3], &step);
                    if (rc != 0) { fprintf(stderr, "prepare failed at %s errno=%d\\n", step, errno); return 1; }
                    return 0;
                }
                int rc = trinityxsx_sync_runtime(argv[2], argv[3], &step);
                printf("%d\\n", rc);
                if (rc < 0) { fprintf(stderr, "sync failed at %s\\n", step); return 1; }
                return 0;
            }
            """,
            encoding="utf-8",
        )
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra", "-Werror",
             str(native_dir / "prefix_seed.c"), str(harness), "-o", str(binary)],
            check=True,
        )
        # Also syntax-check launcher.c with -DTRINITYXSX_WITH_SEED -Wall -Wextra -Werror
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra", "-Werror", "-DTRINITYXSX_WITH_SEED",
             "-c", str(native_dir / "launcher.c"), "-o", str(self.root / "launcher.o")],
            check=True,
        )

        seed = self.root / "seed"
        dest = self.root / "dest/PPSA83601"
        (seed / "prefix/drive_c/UCL/games").mkdir(parents=True)
        (seed / "profiles").mkdir(parents=True)
        (seed / "prefix/drive_c/UCL/ucl-library.exe").write_bytes(b"v2-new-exe")
        (seed / "prefix/drive_c/UCL/d3d12core.dll").write_bytes(b"v2-new-dll")
        (seed / "prefix/drive_c/UCL/runtime-stamp.txt").write_text("stamp-v2\n", encoding="ascii")
        (seed / "profiles/profiles.lst").write_text("trinityxsx-library.profile\n", encoding="ascii")
        (seed / "profiles/trinityxsx-library.profile").write_text("default-profile\n", encoding="ascii")

        # Existing v1 install with user saves, framegen profile, game_paths, and user game
        (dest / "prefix/drive_c/UCL/games/mygame").mkdir(parents=True)
        (dest / "prefix/drive_c/users/prospero/saves").mkdir(parents=True)
        (dest / "profiles").mkdir(parents=True)
        (dest / "prefix/drive_c/UCL/ucl-library.exe").write_bytes(b"v1-old-exe")
        (dest / "prefix/drive_c/UCL/d3d12core.dll").write_bytes(b"v1-old-dll")
        (dest / "prefix/drive_c/UCL/games/mygame/game.exe").write_bytes(b"user-game")
        (dest / "prefix/drive_c/users/prospero/saves/world.dat").write_bytes(b"precious-save")
        (dest / "profiles/trinityxsx-library.profile").write_text("framegen = 2\n", encoding="ascii")
        (dest / "game_paths.txt").write_text("/mnt/ext1/xboxseries\n", encoding="ascii")

        # First sync: missing stamp -> upgrades runtime binaries, preserves all user data!
        r1 = subprocess.run([str(binary), "sync", str(seed), str(dest)], capture_output=True, text=True, check=True)
        self.assertEqual(r1.stdout.strip(), "1")
        self.assertEqual((dest / "prefix/drive_c/UCL/ucl-library.exe").read_bytes(), b"v2-new-exe")
        self.assertEqual((dest / "prefix/drive_c/UCL/d3d12core.dll").read_bytes(), b"v2-new-dll")
        self.assertEqual((dest / "prefix/drive_c/UCL/runtime-stamp.txt").read_text(), "stamp-v2\n")
        self.assertEqual((dest / "prefix/drive_c/UCL/games/mygame/game.exe").read_bytes(), b"user-game")
        self.assertEqual((dest / "prefix/drive_c/users/prospero/saves/world.dat").read_bytes(), b"precious-save")
        self.assertEqual((dest / "profiles/trinityxsx-library.profile").read_text(), "framegen = 2\n")
        self.assertEqual((dest / "game_paths.txt").read_text(), "/mnt/ext1/xboxseries\n")

        # Second sync: stamp matches -> no-op (returns 0)
        r2 = subprocess.run([str(binary), "sync", str(seed), str(dest)], capture_output=True, text=True, check=True)
        self.assertEqual(r2.stdout.strip(), "0")

        # A storage folder the app may not write to (the system owns it, mode 0555): the copy must
        # fail with EACCES/EPERM, not ENOENT, so that launcher.c hands the setup to the runner.
        if os.geteuid() != 0:
            locked = self.root / "locked/PPSA83601"
            locked.mkdir(parents=True)
            locked.chmod(0o555)
            try:
                r3 = subprocess.run([str(binary), "prepare", str(seed), str(locked)], capture_output=True, text=True)
            finally:
                locked.chmod(0o755)
            self.assertEqual(r3.returncode, 1)
            self.assertIn("prepare failed at storage-prefix-copy", r3.stderr)
            self.assertRegex(r3.stderr, r"errno=(1|13)\b")

        # Verify launcher.c parses profile=/cycle=/launcher=1 starting at argv[0] (PS5 LoadExec ABI)
        launcher_test = self.root / "test_launcher.c"
        launcher_bin = self.root / "test_launcher"
        launcher_test.write_text(
            """
            #include <assert.h>
            #include <string.h>
            static char got_path[128];
            static char got_arg0[128];
            static char got_arg1[128];
            static int got_null_args;
            int sceSystemServiceLoadExec(const char *path, char *const arguments[]) {
                strncpy(got_path, path ? path : "", sizeof(got_path) - 1);
                got_null_args = (arguments == NULL);
                got_arg0[0] = got_arg1[0] = '\\0';
                if (arguments && arguments[0]) strncpy(got_arg0, arguments[0], sizeof(got_arg0) - 1);
                if (arguments && arguments[0] && arguments[1]) strncpy(got_arg1, arguments[1], sizeof(got_arg1) - 1);
                return 0;
            }
            #define main launcher_main
            #include "launcher.c"
            #undef main
            int main(void) {
                char p1[] = "profile=trinityxsx-pc-game";
                char c1[] = "cycle=2";
                char *argv_pc[] = { p1, c1, NULL };
                assert(launcher_main(2, argv_pc) == 1);
                assert(strcmp(got_path, "/app0/runtime/pw_runner.bin") == 0);
                assert(strcmp(got_arg0, "profile=trinityxsx-pc-game") == 0);
                assert(strcmp(got_arg1, "cycle=2") == 0);

                char l1[] = "launcher=1";
                char *argv_exit[] = { l1, NULL };
                assert(launcher_main(1, argv_exit) == 1);
                assert(strcmp(got_path, "exit") == 0);
                assert(got_null_args == 1);

                char *argv_empty[] = { NULL };
                assert(launcher_main(0, argv_empty) == 1);
                assert(strcmp(got_path, "/app0/runtime/pw_runner.bin") == 0);
                assert(strcmp(got_arg0, "profile=trinityxsx-library") == 0);
                assert(strcmp(got_arg1, "cycle=1") == 0);
                return 0;
            }
            """,
            encoding="utf-8",
        )
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra", "-Werror",
             f"-I{native_dir}", str(launcher_test), "-o", str(launcher_bin)],
            check=True,
        )
        subprocess.run([str(launcher_bin)], check=True)

    def test_sce_sys_prosperostore_metadata_is_valid(self):
        repo_root = Path(__file__).resolve().parent.parent
        param = json.loads((repo_root / "sce_sys/param.json").read_text(encoding="utf-8-sig"))
        self.assertEqual(param["titleId"], "PPSA83601")
        self.assertRegex(param["contentVersion"], r"^\d{2}\.\d{3}\.\d{3}$")
        png = (repo_root / "sce_sys/icon0.png").read_bytes()
        self.assertTrue(png.startswith(b"\x89PNG\r\n\x1a\n"))

    def test_extract_wine_mono_resolves_links_skips_support_and_rejects_traversal(self):
        import io
        import tarfile
        from standalone.native.build_runner import extract_wine_mono

        archive = self.root / "wine-mono-test.tar.xz"
        with tarfile.open(archive, "w:xz") as tf:
            for name, payload in [
                ("wine-mono-11.3.0/bin/libmono-2.0-x86.dll", b"MZ32"),
                ("wine-mono-11.3.0/bin/libmono-2.0-x86_64.dll", b"MZ64"),
                ("wine-mono-11.3.0/lib/mono/gac/Demo.dll", b"DEMO"),
                ("wine-mono-11.3.0/support/ignored.msi", b"MSI"),
            ]:
                info = tarfile.TarInfo(name)
                info.size = len(payload)
                tf.addfile(info, io.BytesIO(payload))
            link = tarfile.TarInfo("wine-mono-11.3.0/lib/mono/4.5/Demo.dll")
            link.type = tarfile.SYMTYPE
            link.linkname = "../gac/Demo.dll"
            tf.addfile(link)

        dest = self.root / "mono-out"
        count, digest = extract_wine_mono(archive, dest)
        self.assertEqual(count, 4)
        self.assertEqual(len(digest), 64)
        self.assertEqual((dest / "bin/libmono-2.0-x86.dll").read_bytes(), b"MZ32")
        self.assertEqual((dest / "lib/mono/4.5/Demo.dll").read_bytes(), b"DEMO")
        self.assertFalse((dest / "support").exists())

        bad = self.root / "wine-mono-bad.tar.xz"
        with tarfile.open(bad, "w:xz") as tf:
            info = tarfile.TarInfo("wine-mono-11.3.0/../../escape.txt")
            info.size = 3
            tf.addfile(info, io.BytesIO(b"BAD"))
        with self.assertRaises(ValueError):
            extract_wine_mono(bad, self.root / "mono-bad-out")

    def test_runner_links_at_high_address_for_pe32_games(self):
        repo_root = Path(__file__).resolve().parent.parent
        src = (repo_root / "standalone/native/build_runner.py").read_text(encoding="utf-8")
        self.assertIn("ps5-pie-high.ld", src)
        self.assertNotIn('"ps5-pie.ld"', src)
        ffpkg_sh = (repo_root / "tools/build-standalone-ffpkg.sh").read_text(encoding="utf-8")
        self.assertIn('app_native_tool="$foundation/build/host/ps5-native-tool"', ffpkg_sh)
        self.assertIn('"$app_native_tool"', ffpkg_sh)

    def test_build_runner_reads_pinned_revisions_from_pins_env(self):
        from standalone.native import build_runner
        from tools.sync_upstream import read_pins

        pins = read_pins()
        self.assertEqual(build_runner.PROSPERO_WIN_TAG, pins["PROSPERO_WIN_TAG"])
        self.assertEqual(build_runner.SOURCE_REVISION, pins["PROSPERO_WIN_REV"])
        self.assertEqual(build_runner.WINE_REVISION, pins["WINE_REV"])
        self.assertEqual(build_runner.PS5_VULKAN_REVISION, pins["PS5_VULKAN_REV"])
        self.assertEqual(build_runner.PS5_MESA_REVISION, pins["PS5_MESA_REV"])
        self.assertEqual(build_runner.PS5_PAYLOAD_SDK_REVISION, pins["PS5_PAYLOAD_SDK_REV"])
        self.assertEqual(build_runner.RELEASE_HASH, pins["PROSPERO_WIN_ZIP_SHA256"])
        self.assertEqual(build_runner.WINE_MONO_VERSION_DEFAULT, pins["WINE_MONO_VERSION"])

    def test_rebuilt_radv_validates_report_imports_and_hash(self):
        import hashlib
        import json
        from standalone.native import build_runner

        radv_dir = self.root / "radv-build"
        radv_dir.mkdir(parents=True)
        payload = b"\x7fELF-fake-radv"
        digest = hashlib.sha256(payload).hexdigest()
        (radv_dir / "libvulkan.prx").write_bytes(payload)

        expected_patches = build_runner.expected_ps5_mesa_patches()
        self.assertTrue(expected_patches)

        def write_report(**overrides):
            report = {
                "ps5_vulkan": build_runner.PS5_VULKAN_REVISION,
                "ps5_mesa_base": build_runner.PS5_MESA_REVISION,
                "ps5_payload_sdk": build_runner.PS5_PAYLOAD_SDK_REVISION,
                "patches": list(expected_patches),
                "libvulkan": {
                    "built": True,
                    "unresolved": [],
                    "errors": [],
                    "title_unbound": [],
                    "webkit_unbound": [],
                    "raw_syscalls": [],
                    "sha256": digest,
                },
            }
            for key, value in overrides.items():
                if key in report["libvulkan"]:
                    report["libvulkan"][key] = value
                else:
                    report[key] = value
            (radv_dir / "radv-report.json").write_text(json.dumps(report), encoding="utf-8")

        write_report()
        path, got_digest, patches = build_runner.rebuilt_radv(radv_dir)
        self.assertEqual(path, radv_dir / "libvulkan.prx")
        self.assertEqual(got_digest, digest)
        self.assertEqual(patches, expected_patches)

        for bad in (
            {"sha256": "0" * 64},
            {"title_unbound": ["sceFoo"]},
            {"webkit_unbound": ["getaddrinfo"]},
            {"unresolved": ["missing_sym"]},
            {"raw_syscalls": ["bad_fn"]},
            {"built": False},
            {"ps5_mesa_base": "deadbeef" * 5},
            {"ps5_payload_sdk": "cafebabe" * 5},
            {"ps5_vulkan": "12345678" * 5},
            {"patches": ["0001-wrong.patch"]},
        ):
            write_report(**bad)
            with self.assertRaises(ValueError, msg=f"expected ValueError for {bad}"):
                build_runner.rebuilt_radv(radv_dir)

    def test_repo_ucl_toml_env_keys_follow_strict_ucl_allowlist(self):
        import re
        import tomllib

        repo_root = Path(__file__).resolve().parent.parent
        key_re = re.compile(r"^UCL_[A-Z0-9_]+$")
        required_keys = {
            "UCL_COMPACT_HISTORY_PACK",
            "UCL_VRAM_POOL_COMPACT",
            "UCL_SPARSE_COMPACT",
            "UCL_LIVE_MIP_EVICT",
            "UCL_PSO_TIGHT_VRAM_EVICT",
            "UCL_ADAPTIVE_SCRATCH",
            "UCL_DRIVER_BLOBS_RECLAIM",
            "UCL_SPLIT_SCRATCH_TOTAL_MB",
        }
        for rel in ("configs/game.example.ucl.toml", "configs/minecraft.ucl.toml"):
            path = repo_root / rel
            with path.open("rb") as f:
                data = tomllib.load(f)
            env = data.get("env")
            self.assertIsInstance(env, dict, f"{rel} missing [env] table")
            self.assertTrue(env, f"{rel} [env] table must be non-empty")
            for k, v in env.items():
                self.assertRegex(k, key_re, f"{rel} has disallowed [env] key: {k!r}")
                self.assertIsInstance(v, str, f"{rel} [env] value for {k!r} must be a string")
                self.assertTrue(v.strip(), f"{rel} [env] value for {k!r} must be non-empty")
            missing = required_keys - set(env.keys())
            self.assertFalse(missing, f"{rel} missing required PS5 RAM-slimming keys: {sorted(missing)}")


if __name__ == "__main__":
    unittest.main()
