# SPDX-License-Identifier: MIT
"""Create a small portable editor and offline test kit. No remote operations."""

import argparse
from datetime import datetime, timezone
import hashlib
from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parents[1]
# Do not walk either checkout. Exclude SDKs, game data, builds, logs and local settings.
FILES = (
    "LICENSE", "TrinityXSX-PS5-Lite.cmd", "TrinityXSX-PS5.code-workspace",
    "docs/PS5_IDE_PL.md", "docs/COMPATIBILITY.md", ".github/workflows/ps5-ide.yml",
    "library/compat.toml", "library/compat_keys.txt",
    "standalone/LICENSE", "standalone/native/build_launcher.py",
    "standalone/native/crt0.c", "standalone/native/launcher.c", "standalone/native/prefix_seed.c",
    "tools/pack_ps5_ide.py", "tools/ps5_ide.py", "tools/test_ps5_ide.py",
    "tools/ide_queue.py", "tools/test_ide_queue.py", "tools/ide_guard.py", "tools/test_ide_guard.py",
    "tools/ide_cloud.py", "tools/test_ide_cloud.py", "tools/ide_results.py", "tools/test_ide_results.py",
    "tools/ps5_bench.py", "tools/test_ps5_bench.py", "tools/compat.py", "tools/test_compat.py",
    "tools/release_guard.py", "tools/test_release_guard.py",
)


def pack(destination):
    for name in FILES:
        path = ROOT / name
        if not path.is_file() or path.resolve() != path:
            raise ValueError(f"Missing file or link: {name}")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "x", zipfile.ZIP_DEFLATED) as archive:
        for name in FILES:
            archive.write(ROOT / name, "TrinityXSX/" + name)
    with destination.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    now = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    parser.add_argument("--output", type=Path,
                        default=ROOT / ".work/ps5-ide" / f"TrinityXSX-IDE-{now}.zip")
    archive_path = parser.parse_args().output.resolve()
    print(pack(archive_path), archive_path)
