# SPDX-License-Identifier: MIT
"""Check that a console prefix seed can start 64-bit and 32-bit programs on a first install.

v0.3.0 and v0.3.1 shipped a seed without cryptbase.dll, without any 32-bit DLL, without the
registry of the 32-bit half and without DXVK. Updates of older prefixes hid it."""

import argparse
from pathlib import Path
import struct

WINDOWS = "drive_c/windows"
DXVK_DLLS = ("d3d8.dll", "d3d9.dll", "d3d10core.dll", "d3d11.dll", "dxgi.dll")
# hal.dll forwards to the kernel, which only drivers load; prospero-win has no 32-bit GStreamer
# bridge, so ir50_32.dll and wmadmod.dll (old video and audio formats) do not load
NOT_SHIPPED = {"ntoskrnl.exe", "winegstreamer.dll"}
# MMDeviceEnumerator: without its 32-bit entry DirectSound games are silent
WOW64_SOUND_KEY = rb"[software\\classes\\wow6432node\\clsid\\{bcde0395-e52f-467c-8e3d-c4579291692e}"


class PeModule:
    """The names of the modules that a PE file needs, by import or by forwarded export."""

    def __init__(self, data: bytes) -> None:
        self.data = data
        if data[:2] != b"MZ":
            raise ValueError("not a PE file")
        pe = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe:pe + 4] != b"PE\0\0":
            raise ValueError("not a PE file")
        self.machine, sections = struct.unpack_from("<HH", data, pe + 4)
        optional_size = struct.unpack_from("<H", data, pe + 20)[0]
        optional = pe + 24
        self.is_64bit = struct.unpack_from("<H", data, optional)[0] == 0x20B
        self.directories = optional + (112 if self.is_64bit else 96)
        self.sections = [
            struct.unpack_from("<IIII", data, optional + optional_size + 40 * index + 8)
            for index in range(sections)
        ]

    def offset(self, rva: int) -> int:
        for virtual_size, address, raw_size, raw in self.sections:
            if address <= rva < address + max(virtual_size, raw_size):
                return raw + rva - address
        raise ValueError(f"RVA {rva:#x} is outside the sections")

    def text(self, rva: int) -> str:
        start = self.offset(rva)
        return self.data[start:self.data.index(b"\0", start)].decode("ascii")

    def imports(self) -> set[str]:
        rva = struct.unpack_from("<I", self.data, self.directories + 8)[0]
        names: set[str] = set()
        while rva:
            name = struct.unpack_from("<5I", self.data, self.offset(rva))[3]
            if not name:
                break
            names.add(self.text(name).lower())
            rva += 20
        return names

    def forwards(self) -> set[str]:
        rva, size = struct.unpack_from("<II", self.data, self.directories)
        if not rva:
            return set()
        base = self.offset(rva)
        count = struct.unpack_from("<I", self.data, base + 20)[0]
        functions = struct.unpack_from("<I", self.data, base + 28)[0]
        names: set[str] = set()
        for index in range(count):
            target = struct.unpack_from("<I", self.data, self.offset(functions) + 4 * index)[0]
            if rva <= target < rva + size:
                module = self.text(target).rsplit(".", 1)[0].lower()
                names.add(module if "." in module else f"{module}.dll")
        return names


def is_16bit(data: bytes) -> bool:
    """A Windows 3.x module. 32-bit Wine puts a stand-in for each of its own in syswow64."""
    if data[:2] != b"MZ" or len(data) < 0x40:
        return False
    header = struct.unpack_from("<I", data, 0x3C)[0]
    return data[header:header + 2] == b"NE"


def is_wine_builtin(data: bytes) -> bool:
    return data[0x40:].startswith((b"Wine builtin DLL", b"Wine placeholder DLL"))


def missing_modules(folder: Path) -> dict[str, list[str]]:
    """Modules that DLLs in folder need and that are not there, with the DLLs that need them."""
    present = {entry.name.lower(): entry for entry in folder.iterdir() if entry.is_file()}
    missing: dict[str, list[str]] = {}
    for name, entry in sorted(present.items()):
        if not name.endswith(".dll"):
            continue
        data = entry.read_bytes()
        if is_16bit(data):
            continue
        try:
            module = PeModule(data)
        except ValueError as error:
            raise ValueError(f"{name}: {error}") from error
        for needed in module.imports() | module.forwards():
            if needed in present or needed in NOT_SHIPPED or needed.startswith(("api-", "ext-")):
                continue
            missing.setdefault(needed, []).append(name)
    return missing


def check_first_install(prefix: Path) -> None:
    """Raise ValueError with every reason why a first install from this seed would not work."""
    problems = []
    for folder, machine in (("system32", 0x8664), ("syswow64", 0x014C)):
        path = prefix / WINDOWS / folder
        kernel = path / "kernel32.dll"
        if not kernel.is_file():
            problems.append(f"{folder} has no kernel32.dll")
            continue
        if PeModule(kernel.read_bytes()).machine != machine:
            problems.append(f"{folder} has DLLs of the wrong architecture")
        for needed, users in sorted(missing_modules(path).items()):
            problems.append(f"{folder} lacks {needed} (needed by {', '.join(users[:3])})")
    for name in DXVK_DLLS:
        dll = prefix / WINDOWS / "system32" / name
        if not dll.is_file() or is_wine_builtin(dll.read_bytes()):
            problems.append(f"system32/{name} is not DXVK")
    if WOW64_SOUND_KEY not in (prefix / "system.reg").read_bytes().lower():
        problems.append("system.reg lacks the 32-bit classes")
    if problems:
        raise ValueError("The prefix seed is incomplete: " + "; ".join(problems))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("prefix", type=Path, help="The prefix folder of a seed or a staged data seed")
    args = parser.parse_args()
    try:
        check_first_install(args.prefix)
    except (OSError, ValueError) as error:
        parser.exit(1, f"prefix_check: {error}\n")
    print(f"Complete for a first install: {args.prefix.resolve()}")


if __name__ == "__main__":
    main()
