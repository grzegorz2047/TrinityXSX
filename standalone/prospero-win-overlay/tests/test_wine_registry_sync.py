#!/usr/bin/env python3
# SPDX-License-Identifier: LGPL-2.1-or-later
"""Saved registry files are on the disk before they replace the old ones
(wine/patches/0995): the server syncs the temporary file, with everything in
it, before it renames it. If the disk does not take the data, the old file
stays and the temporary one goes; if the file system cannot sync at all, the
registry is saved as before.

tests/wine_registry_sync.c, preloaded into the PC's wineserver, records what
was synced when each file is renamed and makes fsync fail on request. The
server alone is enough: one started in an empty prefix and told to stop saves
the three files.

Needs the host Wine from tools/build_host_wine.sh (PROSPERO_HOST_WINE, default
.deps/wine-host/install/usr/bin/wine; its wineserver is the one beside it) and
a host C compiler (CC, default cc); without them the check is skipped with a
message."""
from __future__ import annotations

import errno
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SHIM = ROOT / "tests" / "wine_registry_sync.c"
HEADER = b"WINE REGISTRY Version 2\n"
NAMES = {"system.reg", "user.reg", "userdef.reg"}


def run_server(server: Path, shim: Path, prefix: Path, log: Path, fsync_errno: int = 0) -> list[str]:
    """Starts the server in `prefix`, has it save and stop, and returns the shim's lines."""
    log.unlink(missing_ok=True)
    env = dict(os.environ, WINEPREFIX=str(prefix), LD_PRELOAD=str(shim), PW_TEST_REGISTRY_LOG=str(log))
    if fsync_errno:
        env["PW_TEST_FSYNC_ERRNO"] = str(fsync_errno)
    info = prefix.stat()
    socket = Path(f"/tmp/.wine-{os.getuid()}/server-{info.st_dev:x}-{info.st_ino:x}/socket")
    process = subprocess.Popen([str(server), "-f", "-p"], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                               text=True)
    try:
        deadline = time.monotonic() + 60
        while not socket.exists():
            assert process.poll() is None, f"the server ended: {process.communicate()[0]}"
            assert time.monotonic() < deadline, f"no server socket at {socket}"
            time.sleep(0.05)
        # The registry is read, and the signal handlers are in place, a moment after the socket is there.
        time.sleep(1)
        process.send_signal(signal.SIGTERM)
        output = process.communicate(timeout=60)[0]
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert process.returncode >= 0, f"the server died of signal {-process.returncode}: {output}"
    return log.read_text().splitlines() if log.exists() else []


def main() -> int:
    wine = Path(os.environ.get("PROSPERO_HOST_WINE", str(ROOT / ".deps/wine-host/install/usr/bin/wine")))
    server = wine.with_name("wineserver")
    host_cc = shutil.which(os.environ.get("CC", "cc"))
    if not os.access(server, os.X_OK) or not host_cc:
        print("wine registry sync skipped: needs the host Wine and a host C compiler")
        return 0
    with tempfile.TemporaryDirectory() as directory:
        shim, log = Path(directory) / "registry-sync.so", Path(directory) / "log"
        subprocess.run([host_cc, "-shared", "-fPIC", "-O1", "-Wall", "-Wextra", "-o", str(shim), str(SHIM), "-ldl"],
                       check=True)

        prefix = Path(directory) / "saved"
        prefix.mkdir()
        lines = run_server(server, shim, prefix, log)
        assert "system.reg synced" in lines, f"system.reg was not synced before its rename: {lines}"
        assert set(lines) <= {f"{name} synced" for name in NAMES}, lines
        for line in lines:
            assert (prefix / line.split()[0]).read_bytes().startswith(HEADER), line
        assert not list(prefix.glob("*.tmp")), "a temporary file was left"

        # The disk did not take the data: the new files do not replace the old ones.
        prefix = Path(directory) / "failed"
        prefix.mkdir()
        lines = run_server(server, shim, prefix, log, errno.EIO)
        assert not lines, f"files that did not reach the disk were renamed: {lines}"
        assert not list(prefix.glob("*.reg")) and not list(prefix.glob("*.tmp")), sorted(prefix.iterdir())

        # The file system cannot sync: the registry is saved all the same.
        prefix = Path(directory) / "unsupported"
        prefix.mkdir()
        run_server(server, shim, prefix, log, errno.EINVAL)
        assert (prefix / "system.reg").read_bytes().startswith(HEADER)
    print("wine registry sync passed: saved registry files are synced before they replace the old ones")
    return 0


if __name__ == "__main__":
    sys.exit(main())
