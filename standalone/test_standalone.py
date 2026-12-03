# SPDX-License-Identifier: MIT

import errno
from fnmatch import fnmatchcase
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest import mock
import zipfile

from .catalog import ManifestError, read_game, scan
from .image import write_app_zip
from .native.build_prefix_seed import CONSOLE_CPU, CPU_KEY, PC_CPU, rewrite_system_reg, sanitize_symlinks
from .stage import (
    RUNNER_EXECUTABLE, RUNTIME_FILES, WOW_SOUND_CLASS, profile_text, stage, verify_prefix_seed, vkd3d_cache_folder,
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


REGISTRY_FILES = ("system.reg", "user.reg", "userdef.reg")


def registry_text(value: str, keys: int = 1) -> bytes:
    """A registry file as Wine's server writes it."""
    lines = ["WINE REGISTRY Version 2", ";; All keys relative to REGISTRY\\\\Machine", "", "#arch=win64"]
    for index in range(keys):
        lines += ["", f"[Software\\\\Key{index}] 1796125811", "#time=1dd818a1f34ad50", f'"Value"="{value}"']
    return ("\n".join(lines) + "\n").encode("ascii")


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

    def prefix_seed(self) -> Path:
        """A clean prefix with its 32-bit half."""
        seed = self.root / "seed"
        for name in ("kernel32.dll", "mmdevapi.dll"):
            entry = seed / "drive_c/windows/syswow64" / name
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes(b"test module")
        (seed / "system.reg").write_bytes(WOW_SOUND_CLASS + b" 1796184391\n")
        for name in ("user.reg", "userdef.reg"):
            (seed / name).write_text("test registry", encoding="utf-8")
        (seed / "dosdevices").mkdir()
        (seed / "dosdevices/.pw-symlinks").write_text("c:\t../drive_c\n", encoding="utf-8")
        return seed

    def test_prefix_seed_without_its_32_bit_half_is_refused(self):
        seed = self.prefix_seed()
        verify_prefix_seed(seed)
        (seed / "system.reg").write_bytes(WOW_SOUND_CLASS.lower() + b" 1796184391\n")
        verify_prefix_seed(seed)

        # Wine without its 32-bit half writes the 64-bit class only, and an empty syswow64
        (seed / "system.reg").write_bytes(WOW_SOUND_CLASS.replace(rb"Wow6432Node\\", b"") + b" 1796184391\n")
        with self.assertRaisesRegex(ValueError, "without its 32-bit half.*lacks: the 32-bit sound device class"):
            verify_prefix_seed(seed)
        (seed / "system.reg").write_bytes(WOW_SOUND_CLASS + b" 1796184391\n")
        for name in ("kernel32.dll", "mmdevapi.dll"):
            (seed / "drive_c/windows/syswow64" / name).unlink()
        with self.assertRaisesRegex(ValueError, "without its 32-bit half.*lacks: kernel32.dll, mmdevapi.dll$"):
            verify_prefix_seed(seed)

    def test_full_stage_keeps_seed_and_profiles_isolated(self):
        runtime = self.root / "runtime"
        runner = self.root / "runner"
        seed = self.prefix_seed()
        runtime.mkdir()
        runner.mkdir()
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

        output = self.root / "PPSA83601"
        with self.assertRaisesRegex(ValueError, "already be built for PPSA83601"):
            stage(self.game, runtime, output, runner, seed)
        self.assertFalse(output.exists())

        param.write_text('{"titleId":"PPSA83601"}', encoding="utf-8")
        stage(self.game, runtime, output, runner, seed)
        record = json.loads((output / "TRINITYXSX-BUILD.json").read_text(encoding="utf-8"))
        self.assertTrue(record["contains_native_runner_and_prefix_seed"])
        self.assertEqual((output / "prefix/user.reg").read_text(), "test registry")
        self.assertEqual((output / "profiles/profiles.lst").read_text(), "minecraft-beta.profile\n")
        self.assertEqual(list((output / record["game_install_path"]).iterdir()), [])
        # vkd3d-proton does not create its cache folder: the staged prefix has it, empty
        self.assertEqual(list((output / "prefix/drive_c/XCL/cache/minecraft-beta").iterdir()), [])
        self.assertFalse((seed / "drive_c/XCL").exists())
        with self.assertRaises(FileExistsError):
            stage(self.game, runtime, output, runner, seed)

        library = self.root / "xcl-library.exe"
        library.write_bytes(b"MZ TrinityXSX: library window opened")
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
        self.assertTrue((library_output / "prefix/drive_c/XCL/cache/trinityxsx-library").is_dir())
        stamp1 = (library_output / "prefix/drive_c/XCL/runtime-stamp.txt").read_text(encoding="ascii").strip()
        self.assertEqual(len(stamp1), 64)
        self.assertFalse((runner / RUNNER_EXECUTABLE).exists())

        library.write_bytes(b"MZ TrinityXSX: library window opened v2")
        library_output_v2 = self.root / "library_v2/PPSA83601"
        stage(None, runtime, library_output_v2, runner, seed, library_exe=library, launcher=launcher)
        stamp2 = (library_output_v2 / "prefix/drive_c/XCL/runtime-stamp.txt").read_text(encoding="ascii").strip()
        self.assertEqual(len(stamp2), 64)
        self.assertNotEqual(stamp1, stamp2)

    def test_vkd3d_cache_folder_comes_from_the_profile_and_stays_under_xcl_cache(self):
        self.assertEqual(vkd3d_cache_folder(b"[debug]\nenv = VKD3D_SHADER_CACHE_PATH=C:/XCL/cache/game\n"), "game")
        self.assertEqual(vkd3d_cache_folder(b"env = VKD3D_SHADER_CACHE_PATH=C:\\XCL\\cache\\a\\b\n"), "a/b")
        self.assertIsNone(vkd3d_cache_folder(b"env = VKD3D_DEBUG=warn\n"))
        for bad in (b"D:/cache/x", b"C:/XCL/cache/", b"C:/XCL/cache/../prefix", b"C:/XCL/cachex/y"):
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
                    "wine-exit-early", "seed-repair-failed", "seed-update-failed", "something-new" };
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
                /* an update that found no room must not send the user to set up from scratch */
                trinityxsx_problem_lookup("seed-update-failed", ENOSPC, &p);
                assert(has(p.notice, "full") && has(p.steps, "Free up") && !has(p.steps, "prefix-old"));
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
        (seed / "prefix/drive_c/XCL/games").mkdir(parents=True)
        (seed / "profiles").mkdir(parents=True)
        (seed / "prefix/drive_c/XCL/xcl-library.exe").write_bytes(b"v2-new-exe")
        (seed / "prefix/drive_c/XCL/d3d12core.dll").write_bytes(b"v2-new-dll")
        (seed / "prefix/drive_c/XCL/runtime-stamp.txt").write_text("stamp-v2\n", encoding="ascii")
        (seed / "profiles/profiles.lst").write_text("trinityxsx-library.profile\n", encoding="ascii")
        (seed / "profiles/trinityxsx-library.profile").write_text("default-profile\n", encoding="ascii")

        # Existing v1 install with user saves, framegen profile, game_paths, and user game
        (dest / "prefix/drive_c/XCL/games/mygame").mkdir(parents=True)
        (dest / "prefix/drive_c/users/prospero/saves").mkdir(parents=True)
        (dest / "profiles").mkdir(parents=True)
        (dest / "prefix/drive_c/XCL/xcl-library.exe").write_bytes(b"v1-old-exe")
        (dest / "prefix/drive_c/XCL/d3d12core.dll").write_bytes(b"v1-old-dll")
        (dest / "prefix/drive_c/XCL/games/mygame/game.exe").write_bytes(b"user-game")
        (dest / "prefix/drive_c/users/prospero/saves/world.dat").write_bytes(b"precious-save")
        (dest / "profiles/trinityxsx-library.profile").write_text("framegen = 2\n", encoding="ascii")
        (dest / "game_paths.txt").write_text("/mnt/ext1/xboxseries\n", encoding="ascii")

        # First sync: missing stamp -> upgrades runtime binaries, preserves all user data!
        r1 = subprocess.run([str(binary), "sync", str(seed), str(dest)], capture_output=True, text=True, check=True)
        self.assertEqual(r1.stdout.strip(), "1")
        self.assertEqual((dest / "prefix/drive_c/XCL/xcl-library.exe").read_bytes(), b"v2-new-exe")
        self.assertEqual((dest / "prefix/drive_c/XCL/d3d12core.dll").read_bytes(), b"v2-new-dll")
        self.assertEqual((dest / "prefix/drive_c/XCL/runtime-stamp.txt").read_text(), "stamp-v2\n")
        self.assertEqual((dest / "prefix/drive_c/XCL/games/mygame/game.exe").read_bytes(), b"user-game")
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

    def build_registry_harness(self) -> Path:
        """prefix_seed.c's registry repair as a program: `registry <seed> <root>` prints its events,
        then "ok" or "failed <what> <errno>". Each file it renames into place must have been synced;
        FSYNC_ERRNO makes fsync fail. Opening a stdio stream fails as it did on the console."""
        if os.name != "posix":
            self.skipTest("POSIX C11 host test for pw_prefix_registry.h runs on Linux/CI")
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if not cc:
            self.skipTest("No C compiler available on host")
        harness = self.root / "test_registry.c"
        binary = self.root / "registry"
        harness.write_text(
            """
            #include <assert.h>
            #include <errno.h>
            #include <stdio.h>
            #include <stdlib.h>
            #include <string.h>
            #include <sys/stat.h>
            int trinityxsx_keep_registry(const char *source, const char *root, void (*log)(const char *, int),
                                         char *failed, size_t failed_size);
            FILE *__wrap_fopen(const char *path, const char *mode) {
                (void)path; (void)mode;
                errno = ENOENT;
                return NULL;
            }
            FILE *__wrap_fdopen(int fd, const char *mode) {
                (void)fd; (void)mode;
                errno = ENOENT;
                return NULL;
            }
            int __real_fsync(int fd);
            int __real_rename(const char *from, const char *to);
            static ino_t synced;
            int __wrap_fsync(int fd) {
                const char *error = getenv("FSYNC_ERRNO");
                struct stat info;
                if (error) { errno = atoi(error); return -1; }
                assert(fstat(fd, &info) == 0);
                synced = info.st_ino;
                return __real_fsync(fd);
            }
            int __wrap_rename(const char *from, const char *to) {
                struct stat info;
                if (!getenv("FSYNC_ERRNO") && strstr(from, ".pending")) {
                    assert(stat(from, &info) == 0 && info.st_ino == synced);
                }
                return __real_rename(from, to);
            }
            static void event(const char *text, int status) { printf("%s status=%d\\n", text, status); }
            int main(int argc, char **argv) {
                char failed[64] = "";
                assert(argc == 3);
                if (trinityxsx_keep_registry(argv[1], argv[2], event, failed, sizeof(failed)) == 0) puts("ok");
                else printf("failed %s %d\\n", failed, errno);
                return 0;
            }
            """,
            encoding="utf-8",
        )
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra", "-Werror",
             "-Wl,--wrap=fsync,--wrap=rename,--wrap=fopen,--wrap=fdopen",
             str(Path(__file__).with_name("native") / "prefix_seed.c"), str(harness), "-o", str(binary)],
            check=True,
        )
        return binary

    def registry_install(self, name: str) -> tuple[Path, dict[str, bytes], dict[str, bytes]]:
        """An install whose registry files are good, the content of those files, and the seed's."""
        seed = {file: registry_text(f"seed {file}") for file in REGISTRY_FILES}
        user = {file: registry_text(f"user {file}", 2000) for file in REGISTRY_FILES}
        (self.root / "seed/prefix").mkdir(parents=True, exist_ok=True)
        install = self.root / name
        (install / "prefix/drive_c/users/prospero/saves").mkdir(parents=True)
        (install / "profiles").mkdir()
        (install / "prefix/drive_c/users/prospero/saves/world.dat").write_bytes(b"precious-save")
        (install / "profiles/trinityxsx-library.profile").write_bytes(b"framegen = 2\n")
        for file in REGISTRY_FILES:
            (self.root / "seed/prefix" / file).write_bytes(seed[file])
            (install / "prefix" / file).write_bytes(user[file])
        return install, user, seed

    def keep_registry(self, binary: Path, install: Path, **env: str) -> list[str]:
        done = subprocess.run([str(binary), str(self.root / "seed"), str(install)],
                              capture_output=True, text=True, check=True, env={**os.environ, **env})
        self.assertEqual((install / "prefix/drive_c/users/prospero/saves/world.dat").read_bytes(), b"precious-save")
        self.assertEqual((install / "profiles/trinityxsx-library.profile").read_bytes(), b"framegen = 2\n")
        self.assertEqual(list((install / "prefix").glob("*.pending")), [])
        return done.stdout.splitlines()

    def test_registry_files_lost_to_a_power_loss_are_restored_before_wine_starts(self):
        binary = self.build_registry_harness()
        whole = registry_text("user", 2000)
        lost = {  # name: (what is left of the file, how the log calls it)
            "empty": (b"", "empty"),
            "missing": (None, "missing"),
            "cut-header": (whole[:12], "damaged"),
            "header-only": (whole[:23], "damaged"),
            "cut-line": (whole[:20001], "damaged"),
            "unwritten-tail": (whole[:16384] + bytes(4096), "damaged"),
            "unwritten-block": (whole[:4096] + bytes(4096) + whole[8192:], "damaged"),
            "other-version": (whole.replace(b"Version 2", b"Version 1", 1), "damaged"),
            "other-content": (b"Not a registry\n", "damaged"),
        }
        self.assertFalse(whole[:20001].endswith(b"\n"))
        for backup in (True, False):
            for name, (left, state) in lost.items():
                for file in REGISTRY_FILES:
                    with self.subTest(lost=name, file=file, backup=backup):
                        install, user, seed = self.registry_install(f"{name}-{file}-{backup}")
                        prefix = install / "prefix"
                        if backup:
                            self.assertEqual(self.keep_registry(binary, install), ["ok"])
                        if left is None:
                            (prefix / file).unlink()
                        else:
                            (prefix / file).write_bytes(left)

                        events = self.keep_registry(binary, install)

                        origin = "backup" if backup else "clean-prefix"
                        self.assertEqual(events, [f"registry-restored {file} {state} from={origin} status=0", "ok"])
                        self.assertEqual((prefix / file).read_bytes(), user[file] if backup else seed[file])
                        if backup:
                            self.assertEqual((prefix / f"{file}.good").read_bytes(), user[file])
                        damaged = prefix / f"{file}.damaged"
                        self.assertEqual(damaged.read_bytes() if damaged.exists() else None, left or None)
                        for other in REGISTRY_FILES:
                            if other != file:
                                self.assertEqual((prefix / other).read_bytes(), user[other])
                                self.assertEqual((prefix / f"{other}.good").read_bytes(), user[other])
                        self.assertEqual(self.keep_registry(binary, install), ["ok"])  # and the next start is quiet

    def test_all_registry_files_empty_at_once(self):
        binary = self.build_registry_harness()
        install, _, seed = self.registry_install("all-empty")
        for file in REGISTRY_FILES:
            (install / "prefix" / file).write_bytes(b"")
        self.assertEqual(
            self.keep_registry(binary, install),
            [f"registry-restored {file} empty from=clean-prefix status=0" for file in REGISTRY_FILES] + ["ok"],
        )
        for file in REGISTRY_FILES:
            self.assertEqual((install / "prefix" / file).read_bytes(), seed[file])

    def test_good_registry_files_are_left_alone_and_their_copies_follow_them(self):
        binary = self.build_registry_harness()
        install, user, _ = self.registry_install("good")
        prefix = install / "prefix"
        before = {file: (prefix / file).stat() for file in REGISTRY_FILES}
        self.assertEqual(self.keep_registry(binary, install), ["ok"])
        copies = {file: (prefix / f"{file}.good").stat().st_ino for file in REGISTRY_FILES}
        for file in REGISTRY_FILES:
            after = (prefix / file).stat()
            self.assertEqual((after.st_ino, after.st_mtime_ns), (before[file].st_ino, before[file].st_mtime_ns))
            self.assertEqual((prefix / f"{file}.good").read_bytes(), user[file])
        self.assertEqual(
            sorted(path.name for path in prefix.iterdir()),
            sorted(["drive_c", *REGISTRY_FILES, *(f"{file}.good" for file in REGISTRY_FILES)]),
        )

        # Only a file that changed is copied again, and a bad copy is replaced by a good file.
        changed = registry_text("a game was installed", 10)
        (prefix / "user.reg").write_bytes(changed)
        (prefix / "userdef.reg.good").write_bytes(b"")
        self.assertEqual(self.keep_registry(binary, install), ["ok"])
        self.assertEqual((prefix / "user.reg.good").read_bytes(), changed)
        self.assertEqual((prefix / "userdef.reg.good").read_bytes(), user["userdef.reg"])
        self.assertEqual((prefix / "system.reg.good").stat().st_ino, copies["system.reg"])

    def test_registry_repair_failures_lose_nothing(self):
        binary = self.build_registry_harness()
        install, user, _ = self.registry_install("failures")
        prefix = install / "prefix"
        self.assertEqual(self.keep_registry(binary, install), ["ok"])

        # A copy that did not reach the disk replaces neither the last good copy nor the damaged file.
        changed, cut = registry_text("changed"), user["user.reg"][:20001]
        (prefix / "system.reg").write_bytes(changed)
        (prefix / "user.reg").write_bytes(cut)
        self.assertEqual(self.keep_registry(binary, install, FSYNC_ERRNO=str(errno.EIO)),
                         [f"failed registry-backup system.reg {errno.EIO}"])
        self.assertEqual((prefix / "system.reg").read_bytes(), changed)
        self.assertEqual((prefix / "system.reg.good").read_bytes(), user["system.reg"])
        self.assertEqual((prefix / "user.reg").read_bytes(), cut)
        self.assertEqual((prefix / "user.reg.good").read_bytes(), user["user.reg"])

        # A file system that cannot sync at all still gets its files back.
        self.assertEqual(self.keep_registry(binary, install, FSYNC_ERRNO=str(errno.EINVAL)),
                         ["registry-restored user.reg damaged from=backup status=0", "ok"])
        self.assertEqual((prefix / "system.reg.good").read_bytes(), changed)

        # With a bad copy and a bad seed the file stays as it is; the other files are still restored.
        (prefix / "system.reg").write_bytes(cut)
        (prefix / "system.reg.good").write_bytes(cut)
        (self.root / "seed/prefix/system.reg").write_bytes(b"")
        (prefix / "userdef.reg").unlink()
        self.assertEqual(self.keep_registry(binary, install),
                         ["registry-restored userdef.reg missing from=backup status=0",
                          f"failed registry-no-good-copy system.reg {errno.ENOENT}"])
        self.assertEqual((prefix / "system.reg").read_bytes(), cut)

    def test_a_registry_without_32_bit_programs_gets_their_keys_once(self):
        binary = self.build_registry_harness()
        install, _, _ = self.registry_install("wow64")
        prefix, clean = install / "prefix", self.root / "seed/prefix/system.reg"

        def key(name: str, *lines: str) -> bytes:
            return "\n".join(("", f"[{name}] 1796184391", "#time=1dd821283496316", *lines, "")).encode("ascii")

        head = registry_text("user", 3)
        classes = "Software\\\\Classes\\\\Wow6432Node\\\\"
        sound = key(WOW_SOUND_CLASS.decode("ascii")[1:-1], '@="C:\\\\windows\\\\system32\\\\mmdevapi.dll"')
        new = [
            key(classes + "AppId", "#link", '"SymbolicLinkValue"=hex(6):5c,00,52,00,65,00,\\', "  67,00,69,00,73,00"),
            key(classes + "CLSID\\\\{0000002F-0000-0000-C000-000000000046}", '@="CLSID_RecordInfo"'),
            sound,
            key(classes + "Odd \\] name", '"[Not\\\\Wow6432Node\\\\a key]"="[Wow6432Node]"'),
            # a line longer than the reader's buffer whose next part begins with a bracket, and one that ends there
            key("Software\\\\WOW6432NODE\\\\Long", '"a"="' + "x" * 4090 + "[Software] 1" + "y" * 9000 + '"',
                '"b"="' + "z" * 4089 + '"', '"c"="after"'),
            key("Software\\\\Wow6432Node\\\\Microsoft", '"Seed"="1"'),
        ]
        mine = [  # what the user has stays, also where the seed says something else
            key("software\\\\wow6432node\\\\a Game", '"Language"="EN"'),
            key("Software\\\\Wow6432Node\\\\Shared", '"Value"="user"'),
        ]
        theirs = [key("Software\\\\Wow6432Node\\\\A GAME", '"Language"="seed"'),
                  key("Software\\\\Wow6432Node\\\\shared", '"Value"="seed"')]
        seed = registry_text("seed", 5) + new[0] + theirs[0] + b"".join(new[1:5]) + theirs[1] + new[5] + key("Zlib", '"x"="y"')
        user = head + b"".join(mine) + key("System\\\\Select", '"Current"=dword:00000001')
        merged = user + b"".join(new)

        # Nothing is taken from a clean prefix that has no 32-bit half, or that is damaged.
        for other in (seed.replace(sound, b""), seed[:-1]):
            clean.write_bytes(other)
            (prefix / "system.reg").write_bytes(user)
            self.assertEqual(self.keep_registry(binary, install), ["ok"])
            self.assertEqual((prefix / "system.reg").read_bytes(), user)

        # A copy that did not reach the disk replaces nothing.
        clean.write_bytes(seed)
        self.assertEqual(self.keep_registry(binary, install, FSYNC_ERRNO=str(errno.EIO)),
                         [f"failed registry-add-32bit-copy system.reg {errno.EIO}"])
        self.assertEqual((prefix / "system.reg").read_bytes(), user)
        self.assertEqual((prefix / "system.reg.good").read_bytes(), user)

        self.assertEqual(self.keep_registry(binary, install),
                         [f"registry-added system.reg 32bit-keys={len(new)} from=clean-prefix status=0", "ok"])
        self.assertEqual((prefix / "system.reg").read_bytes(), merged)
        self.assertEqual((prefix / "system.reg.good").read_bytes(), user)
        self.assertEqual(clean.read_bytes(), seed)
        self.assertEqual(self.keep_registry(binary, install), ["ok"])
        self.assertEqual((prefix / "system.reg.good").read_bytes(), merged)

        # It happens once; a key that the user removes later does not come back.
        (prefix / "system.reg").write_bytes(merged.replace(new[5], b""))
        before = (prefix / "system.reg").stat()
        self.assertEqual(self.keep_registry(binary, install), ["ok"])
        after = (prefix / "system.reg").stat()
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))

        # A file restored from a copy without them gets them at once.
        (prefix / "system.reg").write_bytes(b"")
        (prefix / "system.reg.good").write_bytes(user)
        self.assertEqual(self.keep_registry(binary, install),
                         ["registry-restored system.reg empty from=backup status=0",
                          f"registry-added system.reg 32bit-keys={len(new)} from=clean-prefix status=0", "ok"])
        self.assertEqual((prefix / "system.reg").read_bytes(), merged)

        # More keys than there is room for: the file stays as it is, and still gets its copy.
        many = head + b"".join(key(f"Software\\\\Wow6432Node\\\\{index}") for index in range(16385))
        for copy in (None, user):
            (prefix / "system.reg").write_bytes(many)
            (prefix / "system.reg.good").unlink()
            if copy:
                (prefix / "system.reg.good").write_bytes(copy)
            self.assertEqual(self.keep_registry(binary, install),
                             [f"failed registry-add-32bit-read system.reg {errno.EFBIG}"])
            self.assertEqual((prefix / "system.reg").read_bytes(), many)
            self.assertEqual((prefix / "system.reg.good").read_bytes(), many)

    def test_launcher_restores_the_registry_and_logs_it(self):
        self.build_registry_harness()  # skips where the launcher cannot be built for the host
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        native_dir = Path(__file__).with_name("native")
        parent = self.root / "homebrew"
        parent.mkdir()
        install, user, seed = self.registry_install("homebrew/PPSA83601")
        (install / "prefix/drive_c/XCL").mkdir()
        (install / "prefix/drive_c/XCL/xcl-library.exe").write_bytes(b"exe")
        (install / "profiles/profiles.lst").write_bytes(b"trinityxsx-library.profile\n")

        source = (native_dir / "launcher.c").read_text(encoding="utf-8")
        for path, host in (("/data/homebrew", parent), ("/app0/data-seed", self.root / "seed")):
            self.assertEqual(source.count(f'"{path}"'), 1)
            source = source.replace(f'"{path}"', f'"{host}"')
        (self.root / "launcher.c").write_text(source, encoding="utf-8")
        (self.root / "load_exec.c").write_text(
            """
            #include <stdio.h>
            extern char trinityxsx_problem_last_notice[1024];
            int sceSystemServiceLoadExec(const char *path, char *const arguments[]);
            int sceSystemServiceLoadExec(const char *path, char *const arguments[]) {
                (void)arguments;
                printf("%s|%s\\n", path, trinityxsx_problem_last_notice);
                return 0;
            }
            """,
            encoding="utf-8",
        )
        launcher = self.root / "launcher"
        subprocess.run(
            [cc, "-std=c11", "-D_POSIX_C_SOURCE=200809L", "-O2", "-Wall", "-Wextra", "-Werror",
             "-DTRINITYXSX_WITH_SEED", "-DTRINITYXSX_PROBLEM_HOST", f"-I{native_dir}", str(self.root / "launcher.c"),
             str(self.root / "load_exec.c"), str(native_dir / "prefix_seed.c"),
             str(native_dir / "trinityxsx_problem.c"), "-o", str(launcher)],
            check=True,
        )

        def start() -> list[str]:
            log = install / "startup.log"
            log.unlink(missing_ok=True)
            subprocess.run([str(launcher)], capture_output=True)
            return log.read_text(encoding="utf-8").splitlines()[1:-1]  # without storage-start, load-exec-returned

        self.assertEqual(start(), ["TrinityXSX runner-start status=0"])
        self.assertEqual((install / "prefix/system.reg.good").read_bytes(), user["system.reg"])
        for file in REGISTRY_FILES:
            (install / "prefix" / file).write_bytes(b"")
        (install / "prefix/user.reg.good").unlink()
        self.assertEqual(start(), [
            "TrinityXSX registry-restored system.reg empty from=backup status=0",
            "TrinityXSX registry-restored user.reg empty from=clean-prefix status=0",
            "TrinityXSX registry-restored userdef.reg empty from=backup status=0",
            "TrinityXSX runner-start status=0",
        ])
        self.assertEqual((install / "prefix/system.reg").read_bytes(), user["system.reg"])
        self.assertEqual((install / "prefix/user.reg").read_bytes(), seed["user.reg"])

        # A prefix that only UID 0 may write is left to the elevated runner.
        if os.geteuid() != 0:
            (install / "prefix/system.reg").write_bytes(b"")
            (install / "prefix").chmod(0o555)
            try:
                self.assertEqual(start(), ["TrinityXSX registry-deferred status=0", "TrinityXSX runner-start status=0"])
            finally:
                (install / "prefix").chmod(0o755)
            self.assertEqual((install / "prefix/system.reg").read_bytes(), b"")

        # A notification says that something happens, unless a program is started from the library.
        def notice(*arguments: str) -> str:
            # the PS5 passes no program name, so the arguments start at argv[0]
            done = subprocess.run(arguments or ["launcher"], executable=str(launcher), capture_output=True, text=True)
            return done.stdout.splitlines()[0]

        runner = "/app0/runtime/pw_runner.bin|"
        self.assertEqual(notice(), runner + "TrinityXSX is starting...")
        self.assertEqual(notice("profile=trinityxsx-pc-game", "cycle=2"), runner)
        self.assertEqual(notice("launcher=1"), "exit|")
        (install / "restart.flag").touch()
        self.assertEqual(notice("launcher=1"), runner + "TrinityXSX is starting...")
        (install / "profiles/profiles.lst").unlink()
        self.assertTrue(notice().startswith(runner + "TrinityXSX is setting itself up. This takes a few minutes"))

    def build_seed_harness(self) -> Path:
        """The elevated runner's first-time setup (0027), runtime sync (0007) and registry step (0016), taken
        from the patches, as a program: `seed setup|sync|start <root>` prints the startup events; `start` does
        all three as a start does. The seed is app/data-seed in the working directory. READDIR_FAIL=n makes the
        n-th readdir fail with EIO, MARKER_FAIL=open|close the marker of a complete setup, and DISK_FREE=n
        every write after n bytes with ENOSPC. Notifications that are no problem go to stderr."""
        if os.name != "posix":
            self.skipTest("POSIX C11 host test for the runner's setup runs on Linux/CI")
        cc = shutil.which("clang") or shutil.which("gcc") or shutil.which("cc")
        if not cc:
            self.skipTest("No C compiler available on host")
        patches = Path(__file__).resolve().parents[1] / "patches/prospero-win"
        functions = []
        for title, names in (
            ("TrinityXSX-runner-main-loop", ("trinityxsx_read_stamp", "trinityxsx_copy_file_atomic",
                                             "trinityxsx_copy_xcl_tree",
                                             "trinityxsx_sync_runtime_elevated")),
            ("Restore-the-prefix-s-registry-files", ("trinityxsx_registry_log",
                                                     "trinityxsx_keep_registry_elevated")),
            ("Finish-an-interrupted-first-time-setup", ("trinityxsx_fill_missing_tree",
                                                        "trinityxsx_library_installed",
                                                        "trinityxsx_hold_room",
                                                        "trinityxsx_complete_seed_elevated",
                                                        "trinityxsx_prepare_library")),
        ):
            (patch,) = patches.glob(f"*-{title}*.patch")
            added = "".join(line[1:] + "\n" for line in patch.read_text(encoding="utf-8").split("\n")
                            if line.startswith("+") and not line.startswith("+++ "))
            for name in names:
                found = re.search(rf"^static \w+ {name}\(.*?^}}\n", added, re.M | re.S)
                self.assertIsNotNone(found, f"{name} is not in {patch.name}")
                functions.append(found.group())
        marker = re.search(r"^#define TRINITYXSX_SEED_COMPLETE .*\n", added, re.M).group()
        harness = self.root / "test_seed.c"
        binary = self.root / "seed"
        harness.write_text(
            """
            #define _GNU_SOURCE
            #include <dirent.h>
            #include <errno.h>
            #include <fcntl.h>
            #include <limits.h>
            #include <stdarg.h>
            #include <stdio.h>
            #include <stdlib.h>
            #include <string.h>
            #include <sys/stat.h>
            #include <unistd.h>
            #include "pw_prefix_registry.h"
            #define PS5LOG_LOG(...) ((void)fprintf(stderr, __VA_ARGS__), (void)fputc(10, stderr))
            """
            + marker
            + """
            static const char *const runtime_roots[] = { "app" };
            static void trinityxsx_startup(const char *stage, int status, int detail)
            {
                printf("%s %d %d\\n", stage, status, detail);
            }
            static void trinityxsx_problem(const char *stage, int code) { printf("problem %s %d\\n", stage, code); }
            static int trinityxsx_notice(const char *text) { fprintf(stderr, "notice %s\\n", text); return 0; }

            struct dirent *__real_readdir(DIR *dir);
            struct dirent *__wrap_readdir(DIR *dir)
            {
                static int calls;
                const char *fail = getenv("READDIR_FAIL");
                if (fail && ++calls == atoi(fail)) { errno = EIO; return NULL; }
                return __real_readdir(dir);
            }
            static int marker_fd = -1;
            int __real_open(const char *path, int flags, ...);
            int __wrap_open(const char *path, int flags, ...)
            {
                const char *fail = getenv("MARKER_FAIL");
                int marker = strstr(path, TRINITYXSX_SEED_COMPLETE) != NULL;
                va_list list;
                va_start(list, flags);
                int mode = flags & O_CREAT ? va_arg(list, int) : 0;
                va_end(list);
                if (marker && fail && !strcmp(fail, "open")) { errno = EACCES; return -1; }
                int fd = __real_open(path, flags, mode);
                if (marker) marker_fd = fd;
                return fd;
            }
            int __real_close(int fd);
            int __wrap_close(int fd)
            {
                const char *fail = getenv("MARKER_FAIL");
                int result = __real_close(fd);
                if (fd == marker_fd && fail && !strcmp(fail, "close")) { errno = EIO; return -1; }
                return result;
            }
            ssize_t __real_write(int fd, const void *data, size_t size);
            ssize_t __wrap_write(int fd, const void *data, size_t size)
            {
                static size_t written;
                const char *free_bytes = getenv("DISK_FREE");
                written += size;
                if (free_bytes && written > strtoul(free_bytes, NULL, 10)) { errno = ENOSPC; return -1; }
                return __real_write(fd, data, size);
            }
            """
            + "\n".join(functions)
            + """
            int main(int argc, char **argv)
            {
                if (argc != 3) return 2;
                if (!strcmp(argv[1], "setup")) trinityxsx_complete_seed_elevated(argv[2]);
                else if (!strcmp(argv[1], "sync")) trinityxsx_sync_runtime_elevated(argv[2]);
                else trinityxsx_prepare_library(argv[2], 1);
                return 0;
            }
            """,
            encoding="utf-8",
        )
        subprocess.run(
            [cc, "-std=c11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-Wl,--wrap=readdir,--wrap=open,--wrap=close,--wrap=write",
             f"-I{Path(__file__).with_name('prospero-win-overlay') / 'native'}", str(harness), "-o", str(binary)],
            check=True,
        )
        for name in ("prefix/drive_c/XCL/xcl-library.exe", "prefix/drive_c/XCL/D3D12/core.dll",
                     "prefix/drive_c/windows/system32/ntdll.dll", "prefix/drive_c/windows/win.ini",
                     "profiles/profiles.lst", "profiles/trinityxsx-library.profile",
                     "prefix/drive_c/XCL/runtime-stamp.txt"):
            file = self.root / "app/data-seed" / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(f"seed {file.name}", encoding="utf-8")
        return binary

    def run_seed(self, binary: Path, step: str, root: Path, **env: str) -> list[str]:
        done = subprocess.run([str(binary), step, str(root)], cwd=self.root, env={**os.environ, **env},
                              capture_output=True, text=True, check=True)
        self.notices = [line for line in done.stderr.splitlines() if line.startswith("notice ")]
        return done.stdout.splitlines()

    def missing_from(self, install: Path, folder: str) -> list[str]:
        seed = self.root / "app/data-seed"
        return [str(file.relative_to(seed)) for file in sorted((seed / folder).rglob("*"))
                if file.is_file() and file.name != "runtime-stamp.txt"
                and not (install / file.relative_to(seed)).is_file()]

    def test_a_setup_that_could_not_read_the_seed_is_not_marked_complete(self):
        binary = self.build_seed_harness()
        failed = [f"seed-repair-elevated 1 {errno.EIO}"]
        for call in range(1, 1000):
            install = self.root / f"setup-{call}"
            (install / "prefix").mkdir(parents=True)
            events = self.run_seed(binary, "setup", install, READDIR_FAIL=str(call))
            marker = install / "prefix/.trinityxsx-seed-complete-2"
            if marker.exists() and not self.missing_from(install, "."):
                break  # the walk has fewer calls than this
            with self.subTest(failed_readdir=call):
                self.assertEqual(events[:1], failed)
                self.assertFalse(marker.exists())
                self.assertEqual(self.run_seed(binary, "setup", install)[0].split()[:2], ["seed-repair-elevated", "0"])
                self.assertEqual(self.missing_from(install, "."), [])
                self.assertTrue(marker.exists())
                self.assertEqual(self.run_seed(binary, "setup", install), [])  # the walk runs once
        self.assertGreater(call, 20)

    def test_a_prefix_that_a_seed_without_the_32_bit_files_completed_gets_them(self):
        binary = self.build_seed_harness()
        install = self.root / "draft"
        install.mkdir()
        self.assertEqual(self.run_seed(binary, "setup", install)[0].split()[:2], ["seed-repair-elevated", "0"])
        (install / "prefix/.trinityxsx-seed-complete-2").rename(install / "prefix/.trinityxsx-seed-complete")
        (install / "prefix/drive_c/windows/win.ini").write_text("user", encoding="utf-8")
        module = "prefix/drive_c/windows/syswow64/mmdevapi.dll"
        (self.root / "app/data-seed" / module).parent.mkdir()
        (self.root / "app/data-seed" / module).write_text("seed", encoding="utf-8")
        (install / module).parent.mkdir()  # there, but empty
        self.assertEqual(self.run_seed(binary, "setup", install), ["seed-repair-elevated 0 1"])
        self.assertEqual(len(self.notices), 1)
        self.assertIn("Only this start takes longer.", self.notices[0])
        self.assertEqual((install / module).read_text(encoding="utf-8"), "seed")
        self.assertEqual((install / "prefix/drive_c/windows/win.ini").read_text(encoding="utf-8"), "user")
        self.assertEqual(self.run_seed(binary, "setup", install), [])
        self.assertEqual(self.notices, [])

    def test_an_update_without_room_for_every_file_still_updates_what_runs(self):
        binary = self.build_seed_harness()
        seed = self.root / "app/data-seed"
        new, old = registry_text("new"), registry_text("old")
        for name in REGISTRY_FILES:
            (seed / "prefix" / name).write_bytes(new)
        module = "prefix/drive_c/windows/syswow64/mmdevapi.dll"
        (seed / module).parent.mkdir()
        (seed / module).write_bytes(bytes(100_000))
        events = lambda lines: [line.split()[:2] for line in lines]
        free = str((32 << 20) + 50_000)  # the files would fit, but not with the room that is left for saves

        # A first setup copies everything first, for the rest needs it.
        install = self.root / "install"
        install.mkdir()
        self.assertEqual(self.run_seed(binary, "start", install, DISK_FREE=free)[:2],
                         [f"seed-repair-elevated 1 {errno.ENOSPC}", f"problem seed-repair-failed {errno.ENOSPC}"])
        self.assertEqual(list(install.glob(".*")), [])
        self.assertEqual(events(self.run_seed(binary, "start", install))[0], ["seed-repair-elevated", "0"])
        self.assertEqual(self.missing_from(install, "."), [])

        # An update of an installed library
        (install / "prefix/.trinityxsx-seed-complete-2").unlink()
        (install / module).unlink()
        (install / "prefix/drive_c/XCL/xcl-library.exe").write_text("old", encoding="utf-8")
        (install / "prefix/drive_c/XCL/runtime-stamp.txt").write_text("old", encoding="utf-8")
        for name in REGISTRY_FILES:
            (install / "prefix" / name).write_bytes(old)
            (install / "prefix" / f"{name}.good").unlink(missing_ok=True)
        lines = self.run_seed(binary, "start", install, DISK_FREE=free)
        self.assertEqual(events(lines), [["runtime-updated-elevated", "0"], ["seed-repair-elevated", "1"],
                                         ["problem", "seed-update-failed"]])
        self.assertEqual((install / "prefix/drive_c/XCL/xcl-library.exe").read_text(encoding="utf-8"),
                         "seed xcl-library.exe")
        for name in REGISTRY_FILES:
            self.assertEqual((install / "prefix" / f"{name}.good").read_bytes(), old)
        self.assertFalse((install / module).exists())
        self.assertFalse((install / "prefix/.trinityxsx-seed-complete-2").exists())

        self.assertEqual(list(install.glob(".*")), [])

        # Without even that room nothing is copied.
        (install / "prefix/drive_c/windows/win.ini").unlink()
        self.assertEqual(events(self.run_seed(binary, "start", install, DISK_FREE="1000000")),
                         [["runtime-current-elevated", "0"], ["seed-repair-elevated", "1"],
                          ["problem", "seed-update-failed"]])
        self.assertFalse((install / "prefix/drive_c/windows/win.ini").exists())
        self.assertEqual(list(install.glob(".*")), [])

        # Only a full disk is worth a message there; the next start with room finishes it.
        self.assertEqual(events(self.run_seed(binary, "start", install, READDIR_FAIL="1")),
                         [["runtime-current-elevated", "0"], ["seed-repair-elevated", "1"]])
        self.assertEqual(events(self.run_seed(binary, "start", install)),
                         [["runtime-current-elevated", "0"], ["seed-repair-elevated", "0"]])
        self.assertEqual(self.missing_from(install, "."), [])

    def test_a_setup_without_its_marker_is_not_called_complete(self):
        binary = self.build_seed_harness()
        for step, error in (("open", errno.EACCES), ("close", errno.EIO)):
            with self.subTest(step=step):
                install = self.root / f"marker-{step}"
                (install / "prefix").mkdir(parents=True)
                self.assertEqual(self.run_seed(binary, "setup", install, MARKER_FAIL=step),
                                 [f"seed-repair-elevated 2 {error}"])
                self.assertEqual(self.missing_from(install, "."), [])
                self.assertEqual(self.run_seed(binary, "setup", install), ["seed-repair-elevated 0 0"])
                self.assertEqual(self.notices, [])  # nothing was copied

    def test_a_runtime_sync_that_could_not_read_the_seed_is_not_stamped(self):
        binary = self.build_seed_harness()
        for call in range(1, 1000):
            install = self.root / f"sync-{call}"
            (install / "prefix").mkdir(parents=True)
            events = self.run_seed(binary, "sync", install, READDIR_FAIL=str(call))
            stamp = install / "prefix/drive_c/XCL/runtime-stamp.txt"
            if stamp.exists() and not self.missing_from(install, "prefix/drive_c/XCL"):
                break
            with self.subTest(failed_readdir=call):
                self.assertEqual(events, [f"runtime-sync-elevated 1 {errno.EIO}"])
                self.assertFalse(stamp.exists())
                self.assertEqual(self.run_seed(binary, "sync", install)[0].split()[0], "runtime-updated-elevated")
                self.assertEqual(self.missing_from(install, "prefix/drive_c/XCL"), [])
                self.assertEqual(self.run_seed(binary, "sync", install)[0].split()[0], "runtime-current-elevated")
        self.assertGreater(call, 5)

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
        self.assertEqual(build_runner.RELEASE_HASH, pins["PROSPERO_WIN_ZIP_SHA256"])
        self.assertEqual(build_runner.WINE_MONO_VERSION_DEFAULT, pins["WINE_MONO_VERSION"])

    def make_wine_build(self) -> tuple[Path, dict]:
        """A PS5 Wine build's output: every file the runner takes, and the report that names them."""
        from standalone.native import build_runner

        build = self.root / "wine-build"
        report = {"wine_commit": build_runner.WINE_REVISION, "patches": list(build_runner.PATCHED_MODULES),
                  "prx": {"modules": {}}, "pe": {}}
        for name in build_runner.WINE_BUILD_FILES:
            if name == "report.json":
                continue
            path = build / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(f"rebuilt {name}".encode())
            digest = sha256(path.read_bytes()).hexdigest()
            if path.suffix == ".prx":
                report["prx"]["modules"][path.stem] = {
                    "built": True, "unresolved": [], "errors": [], "title_unbound": [], "webkit_unbound": [],
                    "raw_syscalls": [], "sha256": digest}
            else:
                report["pe"][name.removeprefix("pe/")] = digest
        self.write_report(build, report)
        return build, report

    @staticmethod
    def write_report(build: Path, report: dict) -> None:
        (build / "report.json").write_text(json.dumps(report), encoding="utf-8")

    def test_patched_wine_modules_replace_the_release_files(self):
        from standalone.native.build_runner import (
            PATCHED_MODULES, patched_module_sources, rebuilt_patched_modules, replace_patched_modules)

        build, _ = self.make_wine_build()
        rebuilt = rebuilt_patched_modules(build)
        names = ("xinput1_1", "xinput1_2", "xinput1_3", "xinput1_4", "xinputuap", "gdi32", "kernelbase", "ntdll")
        expected = {f"{arch}-windows/{name}.dll" for arch in ("x86_64", "i386") for name in names}
        expected.add("x86_64-unix/xinput1_3.prx")
        self.assertEqual(set(rebuilt), expected)

        library = self.root / "runner/win/wine/lib/wine"
        others = {"x86_64-windows/xinput9_1_0.dll", "x86_64-unix/opengl32.prx"}
        for name in expected | others:
            (library / name).parent.mkdir(parents=True, exist_ok=True)
            (library / name).write_bytes(b"release")
        replace_patched_modules(self.root / "runner", rebuilt)
        sources = patched_module_sources(rebuilt).splitlines()
        for name in expected:
            # Each architecture's file comes from that architecture's directory.
            origin = "prx/sce_module/xinput1_3.prx" if name.endswith(".prx") else f"pe/{name}"
            data = (library / name).read_bytes()
            self.assertEqual(data, f"rebuilt {origin}".encode())
            self.assertIn(f"{name} SHA-256: {sha256(data).hexdigest()}", sources)
        for name in others:
            self.assertEqual((library / name).read_bytes(), b"release")
        # SOURCES.txt says where each patch is: upstream's, or ours in the overlay.
        self.assertEqual([line for line in sources if line.startswith("Patch: ")], [
            "Patch: prospero-win wine/patches/0471-xinput-ps5-four-controllers.patch",
            "Patch: prospero-win wine/patches/0956-gdi32-keep-a-window-s-pixel-format-with-a-native-opengl32.patch",
            "Patch: prospero-win wine/patches/0957-kernelbase-fall-back-to-the-stored-computer-name.patch",
            "Patch: standalone/prospero-win-overlay/wine/patches/"
            "0985-ntdll-take-a-waiter-off-the-queue-before-clearing-its-address.patch"])

        # A file the release archive does not have is a wrong path, not a new module.
        (library / "i386-windows/gdi32.dll").unlink()
        with self.assertRaisesRegex(ValueError, "no i386-windows/gdi32.dll to replace"):
            replace_patched_modules(self.root / "runner", rebuilt)

    def test_patched_wine_modules_must_match_the_build_report(self):
        from standalone.native.build_runner import PATCHED_MODULES, rebuilt_patched_modules

        build, report = self.make_wine_build()

        def refused(message: str, changed: dict) -> None:
            self.write_report(build, changed)
            with self.assertRaisesRegex(ValueError, message):
                rebuilt_patched_modules(build)
            self.write_report(build, report)

        refused("pinned source revision", report | {"wine_commit": "0" * 40})
        for patch in PATCHED_MODULES:
            refused(patch, report | {"patches": [name for name in PATCHED_MODULES if name != patch]})
        # The report names no such DLL, or the other architecture's hash.
        refused("gdi32.dll does not match", report | {
            "pe": {name: digest for name, digest in report["pe"].items() if name != "i386-windows/gdi32.dll"}})
        refused("xinput1_4.dll does not match", report | {
            "pe": report["pe"] | {"i386-windows/xinput1_4.dll": report["pe"]["x86_64-windows/xinput1_4.dll"]}})
        xinput = report["prx"]["modules"]["xinput1_3"]
        for broken in ({"title_unbound": ["ptrace"]}, {"built": False}):
            modules = report["prx"]["modules"] | {"xinput1_3": xinput | broken}
            refused("clean title import report", report | {"prx": {"modules": modules}})

        self.assertTrue(rebuilt_patched_modules(build))
        for name in ("pe/x86_64-windows/kernelbase.dll", "prx/sce_module/xinput1_3.prx", "prx/sce_module/ntdll.prx"):
            data = (build / name).read_bytes()
            (build / name).unlink()
            with self.assertRaisesRegex(ValueError, "has no|needs the ntdll.prx"):
                rebuilt_patched_modules(build)
            (build / name).write_bytes(data)
        (build / "pe/x86_64-windows/kernelbase.dll").write_bytes(b"changed after the report")
        with self.assertRaisesRegex(ValueError, "kernelbase.dll does not match"):
            rebuilt_patched_modules(build)

    def test_image_build_caches_every_wine_file_the_runner_takes(self):
        repo_root = Path(__file__).resolve().parent.parent
        ffpkg_sh = (repo_root / "tools/build-standalone-ffpkg.sh").read_text(encoding="utf-8")
        self.assertIn("from standalone.native.build_runner import WINE_BUILD_FILES", ffpkg_sh)
        self.assertIn('cp "$wine_ps5_work/$file" "$cached_wine/$file"', ffpkg_sh)
        keys = [
            next(line.strip() for line in (repo_root / ".github/workflows" / name).read_text(encoding="utf-8").splitlines()
                 if "key: wine-cache-" in line)
            for name in ("ci.yml", "release.yml")
        ]
        self.assertEqual(keys[0], keys[1])
        self.assertIn("'tools/build-standalone-ffpkg.sh'", keys[0])  # it says how the cached files are made
        self.assertIn('verify_prefix_seed(pathlib.Path(sys.argv[1]))', ffpkg_sh)  # an old cached seed is not kept

        # The cache is used only with the stamp of its sources, which is written after the last copy.
        self.assertIn('[ "$(cat "$cached_wine/source.stamp" 2>/dev/null)" = "$wine_stamp" ] || wine_cached=0', ffpkg_sh)
        self.assertLess(ffpkg_sh.index('cp "$wine_ps5_work/$file" "$cached_wine/$file"'),
                        ffpkg_sh.index('echo "$wine_stamp" > "$cached_wine/source.stamp"'))

    def test_wine_cache_key_names_every_wine_source_we_change(self):
        from standalone.native.build_runner import WINE_BUILD_SOURCES

        repo_root = Path(__file__).resolve().parent.parent
        overlay = repo_root / "standalone/prospero-win-overlay"
        ours = {path.relative_to(repo_root).as_posix()
                for pattern in WINE_BUILD_SOURCES for path in overlay.glob(pattern) if path.is_file()}
        self.assertIn("standalone/prospero-win-overlay/src/pw_toast.c", ours)
        for patch in (repo_root / "patches/prospero-win").glob("*.patch"):
            changed = [line[6:].strip() for line in patch.read_text(encoding="utf-8").splitlines()
                       if line.startswith("+++ b/")]
            if any(fnmatchcase(name, pattern.replace("**/*", "*")) for name in changed for pattern in WINE_BUILD_SOURCES):
                ours.add(patch.relative_to(repo_root).as_posix())
        self.assertIn("patches/prospero-win/0002-Wire-win32u-toast-overlay-into-Wine-PRX-build.patch", ours)
        for workflow in ("ci.yml", "release.yml"):
            text = (repo_root / ".github/workflows" / workflow).read_text(encoding="utf-8")
            key = next(line for line in text.splitlines() if "key: wine-cache-" in line)
            patterns = re.findall(r"'([^']+)'", key)
            self.assertIn("pins.env", patterns)
            missing = [name for name in sorted(ours) if not any(fnmatchcase(name, pattern) for pattern in patterns)]
            self.assertEqual(missing, [], f"not in the wine-cache key of {workflow}")

    def test_wine_build_stamp_follows_the_sources_of_the_build(self):
        from standalone.native import build_runner
        from standalone.native.build_runner import WINE_BUILD_PINS, wine_build_stamp

        def tree(name: str) -> Path:
            source = self.root / name
            for file in ("wine/patches/0001-a.patch", "wine/ps5/menu/pw_menu.h", "include/prospero_win.h",
                         "tools/gen_prx_descriptor.py", "tools/generate_vk_codecs.py", "tools/stage_vk_batch.py",
                         "src/pw_toast.c", "src/pw_toast.h", "src/pw_audio_mix.c", "src/pw_guest_fp.c", "src/pw_vm.c",
                         "src/pw_x87.c", "src/pw_game_menu.c", "native/wine64_main.c"):
                (source / file).parent.mkdir(parents=True, exist_ok=True)
                (source / file).write_bytes(file.encode())
            (source / "tools/build_wine_ps5.sh").write_bytes(b"for unit in src/pw_x87.c src/pw_vm.c; do :; done\n")
            return source

        source = tree("pw")
        stamp = wine_build_stamp(source)
        self.assertRegex(stamp, r"^[0-9a-f]{64}$")
        self.assertEqual(wine_build_stamp(tree("other/place")), stamp)

        for file in ("wine/patches/0001-a.patch", "wine/ps5/menu/pw_menu.h", "src/pw_toast.c", "src/pw_toast.h",
                     "include/prospero_win.h", "tools/stage_vk_batch.py", "tools/build_wine_ps5.sh"):
            data = (source / file).read_bytes()
            (source / file).write_bytes(data + b"\n")
            self.assertNotEqual(wine_build_stamp(source), stamp, file)
            (source / file).write_bytes(data)
        (source / "wine/patches/0001-a.patch").rename(source / "wine/patches/0002-a.patch")
        self.assertNotEqual(wine_build_stamp(source), stamp)
        (source / "wine/patches/0002-a.patch").rename(source / "wine/patches/0001-a.patch")

        # The runner's own sources are not part of the Wine build.
        (source / "src/pw_game_menu.c").write_bytes(b"changed")
        (source / "native/wine64_main.c").write_bytes(b"changed")
        self.assertEqual(wine_build_stamp(source), stamp)
        for pin in WINE_BUILD_PINS:
            with mock.patch.dict(build_runner._PINS, {pin: "0" * 40}):
                self.assertNotEqual(wine_build_stamp(source), stamp, pin)

        # A source the build script names and the stamp would miss is an error.
        (source / "tools/build_wine_ps5.sh").write_bytes(b"for unit in src/pw_new.c; do :; done\n")
        with self.assertRaisesRegex(ValueError, "src/pw_new.c"):
            wine_build_stamp(source)


if __name__ == "__main__":
    unittest.main()
