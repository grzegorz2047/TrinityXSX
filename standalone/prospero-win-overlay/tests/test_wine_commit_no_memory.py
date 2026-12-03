#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Memory the host cannot back (wine/patches/0994): a commit, a protection
change or a placeholder replacement that the host cannot back fails with
ERROR_NOT_ENOUGH_MEMORY and leaves the pages as they were, a reserved page
touched afterwards is an access violation, and a write to a write-watched
page whose host page cannot be made writable is raised as STATUS_IN_PAGE_ERROR
with STATUS_NO_MEMORY instead of faulting again forever. With 16 KiB host
pages, a write-watched page beside a read-only one is written without a loop.

On the PS5 the host's mprotect fails when no direct memory is left to back a
page. tests/wine_mprotect_fail.c, preloaded into the PC's Wine, makes it fail
the same way (ENOMEM) in a window of addresses that the test program
(tests/wine_commit_no_memory.c) arms and disarms; it also turns off the
kernel's write watches, which the PS5 does not have.

Needs the host Wine from tools/build_host_wine.sh (PROSPERO_HOST_WINE, default
.deps/wine-host/install/usr/bin/wine), the mingw compilers and a host C
compiler (CC, default cc); without them the check is skipped with a message.
Each program runs twice: with the PC's 4 KiB host pages, and with
WINE_HOST_PAGE_SIZE=16384, which makes the PC's Wine keep 16 KiB host pages as
the console's does."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "tests" / "wine_commit_no_memory.c"
SHIM = ROOT / "tests" / "wine_mprotect_fail.c"
COMPILERS = ("x86_64-w64-mingw32-gcc", "i686-w64-mingw32-gcc")


def main() -> int:
    wine = os.environ.get("PROSPERO_HOST_WINE", str(ROOT / ".deps/wine-host/install/usr/bin/wine"))
    compilers = [shutil.which(name) for name in COMPILERS]
    host_cc = shutil.which(os.environ.get("CC", "cc"))
    if not os.access(wine, os.X_OK) or not all(compilers) or not host_cc:
        print("wine commit no memory skipped: needs the host Wine, the mingw compilers and a host C compiler")
        return 0
    with tempfile.TemporaryDirectory() as directory:
        shim = Path(directory) / "mprotect-fail.so"
        subprocess.run([host_cc, "-shared", "-fPIC", "-O1", "-fno-stack-protector", "-Wall", "-Wextra", "-o", str(shim), str(SHIM), "-ldl"],
                       check=True)
        window = Path(directory) / "window"
        env = dict(os.environ, WINEPREFIX=str(Path(directory) / "pfx"), WINEDEBUG="-all",
                   WINEDLLOVERRIDES="winemenubuilder.exe=d", LD_PRELOAD=str(shim),
                   PW_TEST_MPROTECT_FAIL=str(window))
        for compiler in compilers:
            exe = Path(directory) / f"commit-no-memory-{Path(compiler).name.split('-')[0]}.exe"
            subprocess.run([compiler, "-O1", "-o", str(exe), str(SOURCE)], check=True)
            for host_page in ("", "16384"):
                run_env = dict(env, WINE_HOST_PAGE_SIZE=host_page) if host_page else env
                label = f"{exe.name} host pages {host_page or 'native'}"
                done = subprocess.run([wine, str(exe), "Z:" + str(window).replace("/", "\\")],
                                      capture_output=True, text=True, env=run_env, timeout=300)
                assert done.returncode == 0, f"{label}: {done.stdout}{done.stderr}"
                assert "commit-no-memory verdict=pass" in done.stdout, f"{label}: {done.stdout}"
                assert not window.exists(), f"{label}: the window was left armed"
    print("wine commit no memory passed: commits the host cannot back fail and leave the pages as they were, "
          "and their faults reach the program")
    return 0


if __name__ == "__main__":
    sys.exit(main())
