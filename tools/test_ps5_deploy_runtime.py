# SPDX-License-Identifier: MIT
"""Tests for tools/ps5_deploy_runtime.py (no PS5 needed): python -m unittest tools.test_ps5_deploy_runtime"""
import tempfile
import unittest
from pathlib import Path

from tools import ps5_deploy_runtime as dr


FAKE_PE_OLD = b"MZ" + b"\x11" * 126
FAKE_PE_NEW = b"MZ" + b"\x22" * 126 + dr.STANDALONE_LIBRARY_MARKER + b"\x00" * 64
FAKE_PE_NO_LIB = b"MZ" + b"\x33" * 254


class FakeFTP:
    def __init__(self, files: dict[str, bytes], *, corrupt_pending: bool = False, fail_second_rename: bool = False):
        self.files = files
        self.corrupt_pending = corrupt_pending
        self.fail_second_rename = fail_second_rename
        self.renames: list[tuple[str, str]] = []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect(self, host, port, timeout=30):
        self.host = host
        self.port = port

    def login(self):
        pass

    def retrbinary(self, cmd: str, cb):
        assert cmd.startswith("RETR ")
        path = cmd[5:]
        data = self.files[path]
        if self.corrupt_pending and ".pending-" in path:
            data = data[:-1] + bytes([data[-1] ^ 0xFF])
        cb(data)

    def storbinary(self, cmd: str, fp):
        assert cmd.startswith("STOR ")
        path = cmd[5:]
        self.files[path] = fp.read()

    def rename(self, src: str, dst: str):
        self.renames.append((src, dst))
        if self.fail_second_rename and len(self.renames) == 2:
            raise OSError("simulated rename failure")
        self.files[dst] = self.files.pop(src)


class DeployRuntimeTests(unittest.TestCase):
    def test_standalone_deploy_swaps_and_archives_pdb(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "xcl.exe"
            pdb = root / "xcl.pdb"
            exe.write_bytes(FAKE_PE_NEW)
            pdb.write_bytes(b"Microsoft C/C++ MSF 7.00\r\n")
            backup = root / "deploy-1"
            fs = {dr.STANDALONE_REMOTE: FAKE_PE_OLD}

            meta = dr.deploy(
                "127.0.0.1",
                2121,
                exe,
                backup,
                remote=dr.STANDALONE_REMOTE,
                web_port=dr.STANDALONE_WEB_PORT,
                ftp_factory=lambda: FakeFTP(fs),
                port_checker=lambda _h, _p: False,
            )
            self.assertEqual(fs[dr.STANDALONE_REMOTE], FAKE_PE_NEW)
            self.assertEqual(fs[meta["previous"]], FAKE_PE_OLD)
            self.assertEqual((backup / "xcl-library.previous.exe").read_bytes(), FAKE_PE_OLD)
            self.assertEqual((backup / "xcl.exe").read_bytes(), FAKE_PE_NEW)
            self.assertEqual((backup / "xcl.pdb").read_bytes(), b"Microsoft C/C++ MSF 7.00\r\n")
            self.assertTrue((backup / "deployment.txt").is_file())

    def test_standalone_refuses_when_web_companion_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "xcl.exe"
            exe.write_bytes(FAKE_PE_NEW)
            fs = {dr.STANDALONE_REMOTE: FAKE_PE_OLD}

            with self.assertRaises(RuntimeError):
                dr.deploy(
                    "127.0.0.1",
                    2121,
                    exe,
                    root / "deploy-blocked",
                    remote=dr.STANDALONE_REMOTE,
                    web_port=dr.STANDALONE_WEB_PORT,
                    ftp_factory=lambda: FakeFTP(fs),
                    port_checker=lambda _h, _p: True,
                )
            self.assertEqual(fs[dr.STANDALONE_REMOTE], FAKE_PE_OLD)

    def test_checksum_mismatch_leaves_original_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "xcl.exe"
            exe.write_bytes(FAKE_PE_NEW)
            fs = {dr.STANDALONE_REMOTE: FAKE_PE_OLD}

            with self.assertRaises(RuntimeError):
                dr.deploy(
                    "127.0.0.1",
                    2121,
                    exe,
                    root / "deploy-bad-sha",
                    remote=dr.STANDALONE_REMOTE,
                    web_port=dr.STANDALONE_WEB_PORT,
                    ftp_factory=lambda: FakeFTP(fs, corrupt_pending=True),
                    port_checker=lambda _h, _p: False,
                )
            self.assertEqual(fs[dr.STANDALONE_REMOTE], FAKE_PE_OLD)

    def test_rename_failure_rolls_back_original(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            exe = root / "xcl.exe"
            exe.write_bytes(FAKE_PE_NEW)
            fs = {dr.STANDALONE_REMOTE: FAKE_PE_OLD}

            with self.assertRaises(OSError):
                dr.deploy(
                    "127.0.0.1",
                    2121,
                    exe,
                    root / "deploy-rollback",
                    remote=dr.STANDALONE_REMOTE,
                    web_port=dr.STANDALONE_WEB_PORT,
                    ftp_factory=lambda: FakeFTP(fs, fail_second_rename=True),
                    port_checker=lambda _h, _p: False,
                )
            self.assertEqual(fs[dr.STANDALONE_REMOTE], FAKE_PE_OLD)

    def test_rejects_non_pe_binary(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = root / "not_pe.exe"
            bad.write_bytes(b"ELF" + b"\x00" * 100)
            with self.assertRaises(ValueError):
                dr.deploy("127.0.0.1", 2121, bad, root / "deploy-bad")

    def test_standalone_rejects_pe_without_library_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            no_lib = root / "xcl.exe"
            no_lib.write_bytes(FAKE_PE_NO_LIB)
            with self.assertRaises(ValueError):
                dr.deploy(
                    "127.0.0.1",
                    2121,
                    no_lib,
                    root / "deploy-no-lib",
                    remote=dr.STANDALONE_REMOTE,
                    web_port=dr.STANDALONE_WEB_PORT,
                    port_checker=lambda _h, _p: False,
                )

    def test_default_binary_prefers_local_worktree_in_standalone(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            xcl_dir = root / ".work/rebase-xcl"
            built = xcl_dir / "target/release/xcl.exe"
            built.parent.mkdir(parents=True)
            built.write_bytes(FAKE_PE_NEW)
            self.assertEqual(dr.default_binary(root, standalone=True, xcl_dir=xcl_dir), built)
            self.assertEqual(
                dr.default_binary(root, standalone=False, xcl_dir=xcl_dir),
                root / "dist/prospero-win/prefix/drive_c/XCL/xcl.exe",
            )


if __name__ == "__main__":
    unittest.main()
