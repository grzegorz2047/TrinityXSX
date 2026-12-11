# SPDX-License-Identifier: MIT
"""Replace PS5 UCL using verified uploads and rename, preserving the previous binary.

Supports both the legacy prospero-win layout (default: /data/prospero-win/prefix/drive_c/UCL/ucl.exe)
and standalone PPSA83601 (--standalone: /data/homebrew/PPSA83601/prefix/drive_c/UCL/ucl-library.exe).

In standalone mode, the launcher only re-syncs prefix/drive_c/UCL from the .ffpkg when
runtime-stamp.txt changes, so hot-swapping ucl-library.exe over FTP lets UCL-only changes be built
locally and tested on PS5 in ~30-60 s without rebuilding PPSA83601.ffpkg.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import os
import shutil
import socket
import subprocess
from datetime import datetime
from ftplib import FTP
from pathlib import Path

LEGACY_REMOTE = "/data/prospero-win/prefix/drive_c/UCL/ucl.exe"
STANDALONE_REMOTE = "/data/homebrew/PPSA83601/prefix/drive_c/UCL/ucl-library.exe"
STANDALONE_WEB_PORT = 8360
STANDALONE_LIBRARY_MARKER = b"TrinityXSX: library window opened"


def port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def build_local_ucl(ucl_dir: Path, *, debug_lines: bool = False) -> Path:
    if not (ucl_dir / "Cargo.toml").is_file():
        raise FileNotFoundError(f"UCL Cargo workspace not found in {ucl_dir}")
    env = os.environ.copy()
    if debug_lines:
        env["CARGO_PROFILE_RELEASE_DEBUG"] = "line-tables-only"
    cmd = ["cargo", "build", "-p", "ucl", "--release"]
    print(f"Running {' '.join(cmd)} in {ucl_dir}" + (" (line-tables-only PDB)" if debug_lines else "") + " ...")
    subprocess.run(cmd, cwd=ucl_dir, env=env, check=True)
    return ucl_dir / "target/release/ucl.exe"


def default_binary(root: Path, *, standalone: bool, ucl_dir: Path) -> Path:
    if standalone:
        local_ucl = ucl_dir / "target/release/ucl.exe"
        if local_ucl.is_file():
            return local_ucl
    return root / "dist/prospero-win/prefix/drive_c/UCL/ucl.exe"


def deploy(
    host: str,
    port: int,
    binary: Path,
    backup_dir: Path,
    *,
    remote: str = LEGACY_REMOTE,
    web_port: int | None = None,
    force: bool = False,
    ftp_factory=FTP,
    port_checker=port_open,
) -> dict[str, str]:
    if not binary.is_file():
        raise FileNotFoundError(f"Binary not found: {binary}")
    data = binary.read_bytes()
    if len(data) < 64 or not data.startswith(b"MZ"):
        raise ValueError(f"Expected a Windows PE executable (MZ header): {binary}")
    if remote == STANDALONE_REMOTE and STANDALONE_LIBRARY_MARKER not in data:
        raise ValueError(f"Expected an UCL executable containing the TrinityXSX library: {binary}")
    if web_port is not None and not force and port_checker(host, web_port):
        raise RuntimeError(
            f"TrinityXSX appears to be running ({host}:{web_port} is open). "
            "Close TrinityXSX on the PS5 first (or pass --force)."
        )

    digest = hashlib.sha256(data).hexdigest()
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    remote_name = Path(remote).name
    backup_dir.mkdir(parents=True, exist_ok=False)
    pending = f"{remote}.pending-{stamp}"
    previous = f"{remote}.previous-{stamp}"
    local_previous = backup_dir / f"{Path(remote_name).stem}.previous.exe"

    with ftp_factory() as ftp:
        ftp.connect(host, port, timeout=30)
        ftp.login()
        with local_previous.open("xb") as stream:
            ftp.retrbinary(f"RETR {remote}", stream.write)
        ftp.storbinary(f"STOR {pending}", io.BytesIO(data))
        uploaded = hashlib.sha256()
        ftp.retrbinary(f"RETR {pending}", uploaded.update)
        if uploaded.hexdigest() != digest:
            raise RuntimeError(f"Upload checksum mismatch; original unchanged, pending: {pending}")
        if web_port is not None and not force and port_checker(host, web_port):
            raise RuntimeError(
                f"TrinityXSX opened during upload ({host}:{web_port}); original unchanged, pending: {pending}"
            )
        ftp.rename(remote, previous)
        try:
            ftp.rename(pending, remote)
        except Exception:
            ftp.rename(previous, remote)
            raise

    # Archive matched exe + PDB locally when available so subsequent rebuilds cannot clobber
    # symbols needed by tools/pdbsym.py.
    pdb_src = binary.with_suffix(".pdb")
    saved_exe = ""
    saved_pdb = ""
    if pdb_src.is_file():
        exe_dst = backup_dir / binary.name
        pdb_dst = backup_dir / pdb_src.name
        shutil.copy2(binary, exe_dst)
        shutil.copy2(pdb_src, pdb_dst)
        saved_exe = str(exe_dst.resolve())
        saved_pdb = str(pdb_dst.resolve())

    meta = {
        "source": str(binary.resolve()),
        "sha256": digest,
        "bytes": str(len(data)),
        "remote": remote,
        "previous": previous,
        "local_previous": str(local_previous.resolve()),
        "saved_exe": saved_exe,
        "saved_pdb": saved_pdb,
    }
    (backup_dir / "deployment.txt").write_text(
        "".join(f"{k}={v}\n" for k, v in meta.items() if v),
        encoding="utf-8",
    )
    print(f"Deployed {binary.name} -> {remote} ({len(data):,} bytes, SHA256 {digest})")
    print(f"Backup: {backup_dir}; PS5 previous: {previous}")
    if saved_pdb:
        print(f"Symbols archived: {saved_pdb}")
        print(f"Resolve offsets: python -I tools/pdbsym.py \"{saved_exe}\" <hex-offset>")
    if remote == STANDALONE_REMOTE:
        print("Start TrinityXSX on the PS5 to run the replacement (runtime-stamp.txt unchanged).")
    else:
        print("Restart the title in prospero-win to load the replacement.")
    return meta


def parse_args(argv: list[str] | None = None, root: Path | None = None) -> argparse.Namespace:
    if root is None:
        root = Path(__file__).resolve().parent.parent
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("host", help="PS5 IP address or hostname")
    parser.add_argument("--port", type=int, default=2121, help="PS5 FTP port (default: 2121)")
    parser.add_argument(
        "--standalone",
        action="store_true",
        help=f"Target standalone PPSA83601 ({STANDALONE_REMOTE}) and verify Web Companion :{STANDALONE_WEB_PORT} is closed",
    )
    parser.add_argument(
        "--remote",
        help="Override remote destination path on PS5",
    )
    parser.add_argument(
        "--binary",
        type=Path,
        help="Local ucl.exe path to deploy (default: .work/rebase-ucl/target/release/ucl.exe in --standalone if present, else dist/.../ucl.exe)",
    )
    parser.add_argument(
        "--build",
        action="store_true",
        help="Run 'cargo build -p ucl --release' in --ucl-dir before deploying",
    )
    parser.add_argument(
        "--debug-lines",
        action="store_true",
        help="With --build, set CARGO_PROFILE_RELEASE_DEBUG=line-tables-only to emit ucl.pdb for tools/pdbsym.py",
    )
    parser.add_argument(
        "--ucl-dir",
        type=Path,
        default=root / ".work/rebase-ucl",
        help="Local UCL workspace directory for --build / default --standalone binary",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Skip the :8360 running-app safety check in --standalone mode",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    root = Path(__file__).resolve().parent.parent
    args = parse_args(argv, root=root)
    if args.debug_lines and not args.build:
        raise SystemExit("--debug-lines requires --build")
    if args.build:
        built = build_local_ucl(args.ucl_dir, debug_lines=args.debug_lines)
        binary = args.binary if args.binary is not None else built
    else:
        binary = args.binary if args.binary is not None else default_binary(
            root, standalone=args.standalone, ucl_dir=args.ucl_dir
        )
    remote = args.remote or (STANDALONE_REMOTE if args.standalone else LEGACY_REMOTE)
    web_port = STANDALONE_WEB_PORT if args.standalone else None
    log_bucket = "standalone" if args.standalone else "minecraft"
    backup = root / "ps5-logs" / log_bucket / datetime.now().strftime("deploy-%Y%m%d-%H%M%S-%f")
    deploy(
        args.host,
        args.port,
        binary,
        backup,
        remote=remote,
        web_port=web_port,
        force=args.force,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
