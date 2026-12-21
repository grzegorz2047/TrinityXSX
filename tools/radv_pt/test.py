"""Compile the PS5 platform code on a Linux host with simulated kernel calls."""
import argparse
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
VA = Path("src/amd/vulkan/winsys/ps5")
PATCHES = ROOT / "patches/ps5-mesa"
PIN = re.search(r"^PS5_MESA_REV=(\w+)", (ROOT/"pins.env").read_text(), re.M)[1]
FLAGS = ["-O2", "-std=gnu11", "-pthread", "-D_GNU_SOURCE", "-D__PROSPERO__",
         "-DHAVE_PTHREAD", "-DHAVE_ENDIAN_H", "-DHAVE_STRUCT_TIMESPEC", "-DHAVE_TIMESPEC_GET",
         "-DHAVE_POSIX_MEMALIGN", "-DHAVE___BUILTIN_CLZ", "-DHAVE___BUILTIN_CLZLL",
         "-DHAVE___BUILTIN_CTZ", "-DHAVE___BUILTIN_CTZLL", "-ffunction-sections",
         "-fdata-sections", "-Wl,--gc-sections", "-Wall", "-Werror", "-Wno-unused-function"]


def sources(mesa, work):
    def git(*args):
        return subprocess.check_output(["git", "-C", mesa, *args])

    patches = sorted(PATCHES.glob("*.patch"))
    inputs = set()
    for path in patches:
        inputs.update(re.findall(rb"^diff --git a/(\S+) b/", path.read_bytes(), re.M))
    tracked = set(git("ls-tree", "-r", "--name-only", PIN, "--", *sorted(inputs)).splitlines())
    archive = git("archive", "--format=tar", PIN, "--", "src/util", "include", "src/c11", *sorted(tracked))
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        for item in tar:
            if not item.isfile():
                continue
            dest = work / item.name
            if not dest.resolve().is_relative_to(work):
                raise ValueError(item.name)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(tar.extractfile(item).read())
    return patches


def build(args, work, name):
    exe = work / name
    flags = list(FLAGS)
    if args.ubsan:
        flags.extend(["-fsanitize=undefined", "-fno-sanitize-recover=all"])
    subprocess.run([args.cc, *flags, "-I", HERE, "-I", work/VA, "-I", work/"src",
                    "-I", work/"include", HERE/"check.c", work/"src/util/simple_mtx.c",
                    work/"src/util/u_call_once.c", "-ldl", "-o", exe], check=True)
    return exe


def measure(exe, settings, inputs, trace=False):
    env = {k:v for k,v in os.environ.items() if not k.startswith("RADV_PS5_")}
    for flag in settings:
        env["RADV_PS5_PACK_" + flag] = "1"
    if trace:
        env["RADV_PS5_SPARSE_PT_TRACE"] = "1"
    p = subprocess.run([exe, *inputs], env=env, capture_output=True, text=True, timeout=60)
    if p.returncode or not p.stdout.endswith("PASS\n"):
        raise RuntimeError(f"{exe.name} {settings} {p.stdout} {p.stderr}")
    if trace:
        assert re.search(
            r"pt_sym=0\(unavailable\) pt_rc=-1\b.*wide_hits=[1-9]\d* small_bo_hits=[1-9]\d* small_bo_retries=2\(rc=1,disp=1\)",
            p.stderr,
        )
    else:
        assert "radv/ps5-pt:" not in p.stderr
    rows = [list(map(int, row.split()[1:])) for row in p.stdout.splitlines()[:-1]]
    assert len(rows) == len(inputs) + 2
    return rows


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mesa", type=Path, required=True)
    parser.add_argument("--cc", default="gcc")
    parser.add_argument("--ubsan", action="store_true")
    parser.add_argument("inputs", nargs="*", type=Path, help="optional sizes in KiB, one per line, prefix d for direct BO")
    args = parser.parse_args()
    if not __debug__:
        parser.error("requires Python assertions")
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        patches = sources(args.mesa, work)
        data = {}
        for path in patches:
            if path.name.startswith("0019-"):
                base = build(args, work, "base")
                data["stock"] = measure(base, [], args.inputs)
                data["sparse"] = measure(base, ["SPARSE"], args.inputs)
            subprocess.run(["git", "apply", "--no-index", "--whitespace=nowarn", path], cwd=work, check=True)
        trial = build(args, work, "trial")
        for name, flags in (("default", []), ("existing", ["SPARSE"]), ("wide", ["SPARSE","WIDE"]),
                            ("small", ["SMALL_BO"]), ("both", ["SPARSE","WIDE","SMALL_BO"])):
            data[name] = measure(trial, flags, args.inputs)
        data["traced"] = measure(trial, ["SPARSE","WIDE","SMALL_BO"], args.inputs, trace=True)
        assert data["traced"] == data["both"]
        assert data["stock"] == data["default"] and data["sparse"] == data["existing"]
        assert data["small"][0] == data["stock"][0]
        assert data["wide"][0] == data["both"][0]
        for i, stock in enumerate(data["stock"]):
            for profile in data.values():
                assert profile[i][0] == stock[0] and profile[i][3:] == stock[3:]
            if stock[4] == 0:
                assert data["small"][i] == stock and data["wide"][i] == data["both"][i]
        assert data["both"][-1] == data["small"][-1]
        assert data["wide"][0][2] < data["existing"][0][2]
        assert data["small"][-1][2] < data["stock"][-1][2]
        assert data["small"][-1][3:] == data["stock"][-1][3:]
        print(json.dumps(dict(patches=len(patches), pin=PIN, compiler=args.cc, ubsan=args.ubsan,
                              fixtures=["generated", *[f.name for f in args.inputs], "direct"],
                              columns=["requests", "packed", "spans2m", "map_calls", "direct_bytes"],
                              results=data), indent=2))


if __name__ == "__main__":
    main()
