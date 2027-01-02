# SPDX-License-Identifier: MIT
"""Explicit VS Code build tasks for TrinityXSX and its sibling UCL checkout."""

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from standalone.native.build_launcher import compile_flags

WORK = ROOT / ".work" / "ps5-ide"
KIT = ROOT / "analysis" / "native-launcher-check"
TOOLCHAIN = "stable-x86_64-pc-windows-msvc"
TARGET = "x86_64-pc-windows-msvc"
SHARDS = ("t-core-host", "t-d3d12x-sparse", "t-d3d12x-vram", "t-d3d12x-real",
          "t-d3d12x-bind-pso", "t-d3d12x-misc", "t-recomp", "t-dxil")
RUST = ("check", "test", "debug", "release")
CHECK_TEST_START_MIB = 5120
BUILD_START_MIB = 6144
TESTS = ("tools.test_ps5_ide", "tools.test_ide_results", "tools.test_ide_cloud",
         "tools.test_ide_guard", "tools.test_ide_queue",
         "tools.test_ps5_bench", "tools.test_compat", "tools.test_release_guard")
NATIVE = ("crt0", "prefix_seed", "launcher")
BUS = ROOT / ".work" / "agent-bus-v2"
BUS_CLI = ROOT / ".work" / "Universal-agent-message-bus" / "bin" / "bus.py"
PC_LOCK = ROOT / ".work" / "pc-run.reserved"


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def git(path, *args):
    return subprocess.check_output(
        ["git", "--no-optional-locks", "-C", path, *args],
        encoding="utf-8", errors="replace", stderr=subprocess.PIPE,
    ).strip()


def snapshot(path):
    if not all((path / f).is_file() for f in ("Cargo.lock", "crates/ucl/Cargo.toml",
                                              "crates/ucl/src/main.rs", "library/menu.rs")):
        raise ValueError(f"UCL checkout missing at {path}. Set --ucl or UCL_ROOT.")
    if Path(git(path, "rev-parse", "--show-toplevel")).resolve() != path.resolve():
        raise ValueError("Select the root of the UCL checkout.")
    dirty = bool(git(path, "status", "--porcelain", "--untracked-files=normal"))
    return {"head": git(path, "rev-parse", "HEAD"), "dirty": dirty,
            "lock_sha256": sha256(path / "Cargo.lock")}


def check_pin(source, expected):
    if expected and (not re.fullmatch(r"[a-fA-F0-9]{40}", expected)
                     or source["head"] != expected.lower() or source["dirty"]):
        raise ValueError("Expected a clean checkout at the exact 40-digit UCL commit.")


def free_mib():
    if os.name != "nt":
        return None
    # MEMORYSTATUSEX starts with two DWORDs, then total and available physical bytes.
    info = (ctypes.c_uint64 * 8)()
    info[0] = ctypes.sizeof(info)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(info)):
        raise ctypes.WinError()
    return info[2] // (1024 * 1024)


class ResourceBusy(ValueError):
    """A local reservation or transient memory pressure prevented startup."""


def check_resources(mode, free, *, ci=False):
    if PC_LOCK.exists():
        raise ResourceBusy(f"PC run reserved ({PC_LOCK}). Try later or use a remote worker.")
    if mode in RUST:
        if free is None:
            raise ValueError("UCL requires a Windows x64 MSVC worker.")
        minimum = CHECK_TEST_START_MIB if not ci and mode in ("check", "test") else BUILD_START_MIB
        if free < minimum:
            raise ResourceBusy(f"Only {free} MiB available. Use a remote worker (start guard {minimum} MiB).")


@contextlib.contextmanager
def build_slot(mode, *, exclusive=False, ci=False):
    """Use the workstation's existing lease if present. Fresh CI has no bus."""
    check_resources(mode, free_mib(), ci=ci)
    if not (BUS / "bus.db").exists():
        yield
        return
    if not BUS_CLI.is_file():
        raise ValueError("Bus present but its CLI is missing. Cannot reserve build-box.")
    cmd = [sys.executable, "-I", "-B", "-X", "utf8", BUS_CLI, "lease"]
    resources = ["build-box"]
    if mode == "test" or exclusive:  # Keep queued checks away from live GPU benchmarks too.
        resources.extend(("bench-host", "gpu-bench"))
    # A separate Windows sandbox cannot see this PID. Letting it reap our live
    # worker as "dead" would allow another build in the middle of a test.
    # Exclusive jobs have a 1800 s process deadline. Keep time for setup/cleanup.
    owner = f"ps5-ide-{os.getpid()}-{uuid.uuid4().hex[:12]}"
    ttl = "2100" if exclusive else "7200"
    with contextlib.ExitStack() as stack:
        for resource in resources:
            opts = ["--dir", BUS, "--resource", resource, "--owner", owner]
            subprocess.run([*cmd, "acquire", *opts, "--ttl", ttl,
                            "--purpose", f"PS5 IDE {mode}"], check=True)
            stack.callback(subprocess.run, [*cmd, "release", *opts], check=True)
        check_resources(mode, free_mib(), ci=ci)
        yield


def clang(args):
    return args.llvm_bin / ("clang.exe" if os.name == "nt" else "clang")


def doctor(args):
    print(f"Python {sys.version.split()[0]} | free physical MiB: {free_mib()} | "
          f"PC reservation: {PC_LOCK.exists()}")
    print("Work:", WORK)
    for tool in ("git", "cargo", "rustup", "gh", "code", "dxc"):
        print(tool, shutil.which(tool) or "not on PATH")
    for path in (clang(args), args.sdk / "target/include"):
        print("OK" if path.exists() else "missing", path)
    if shutil.which("rustup"):
        toolchains = subprocess.run(["rustup", "toolchain", "list"], capture_output=True, text=True)
        print(TOOLCHAIN, "installed" if TOOLCHAIN in toolchains.stdout else "not found")
    print("UCL:", args.ucl)
    state = snapshot(args.ucl)
    print(git(args.ucl, "rev-parse", "--abbrev-ref", "HEAD"), state["head"],
          "DIRTY (unpublished changes excluded from cloud builds)" if state["dirty"] else "clean")
    print("This inventory does not test the linker, remote access, a GPU or a console.")


def normalized_shard(value):
    """Canonical feature set for the same binary regardless of request order."""
    if not isinstance(value, str):
        raise ValueError("Unexpected test shard.")
    names = {part.strip() for part in value.split(",")}
    if not names.issubset(SHARDS):
        raise ValueError("Expected comma-separated test shards from " + ", ".join(SHARDS))
    return ",".join(name for name in SHARDS if name in names)


def incremental_target(ucl):
    # Share only within a checkout. Different worktrees can have identical names.
    path = Path(ucl).resolve()
    key = hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:12]
    name = re.sub(r"[^a-z0-9._-]+", "-", path.name.lower()).strip(".-")[:48] or "ucl"
    return WORK.parent / "targets" / f"{name}-{key}" / "ide-incremental"


def commands(args, output):
    mode = args.mode
    if mode == "offline":
        return [[sys.executable, "-B", "-X", "utf8", "-m", "unittest", *TESTS]]
    if mode == "native":
        flags = compile_flags(args.sdk / "target/include")
        return [[clang(args), *flags, "-std=c11",
                 *(["-DTRINITYXSX_WITH_SEED"] if name == "launcher" else []),
                 "-c", ROOT / "standalone/native" / (name + ".c"), "-o", output / (name + ".o")]
                for name in NATIVE]
    verb = mode if mode in ("check", "test") else "build"
    target_dir = incremental_target(args.ucl) if args.incremental else WORK / "target"
    cmd = ["cargo", "+" + TOOLCHAIN, verb, "--locked", "--message-format", "short", "--target", TARGET,
           "-j", "1", "-p", "ucl", "--target-dir", target_dir]
    if mode in ("check", "test"):
        cmd += ["--lib", "--no-default-features"]
        if mode == "test":
            cmd += ["--features", args.shard]
            if args.filter and not args.exact:
                cmd.append(args.filter)
            cmd += ["--", "--test-threads=1"]
            if getattr(args, "queued", False):
                # Ask for the final success list even when native output splits pass lines.
                cmd += ["--format=pretty", "--show-output"]
            else:
                cmd.append("--nocapture")
            if args.exact:
                cmd.append("--exact")
            if args.exact or len(args.filters) > 1:
                cmd.extend(args.filters)  # libtest ORs positional filters in one process
    else:
        cmd += ["--bin", "ucl"]
        if mode == "release":
            cmd.append("--release")
    return [cmd]


def compile_db(steps):
    """Give C/C++ IntelliSense the real target, headers and defines from a successful job."""
    entries = [{"directory": str(ROOT), "arguments": list(map(str, cmd)),
                "file": str(cmd[cmd.index("-c") + 1])} for cmd in steps]
    WORK.mkdir(exist_ok=True, parents=True)
    tmp = WORK / f"compile_commands.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(entries, indent=2) + "\n", encoding="utf-8")
    tmp.replace(WORK / "compile_commands.json")


def build_env(mode, incremental=False, cwd=None):
    env = dict(os.environ, CARGO_TERM_COLOR="never", CARGO_INCREMENTAL="0",
               PYTHONDONTWRITEBYTECODE="1")
    if mode in ("check", "test"):
        # Match UCL scripts/test.ps1 without altering release or debugger symbols.
        env.update(CARGO_PROFILE_DEV_DEBUG="0", CARGO_PROFILE_TEST_DEBUG="0",
                   CARGO_PROFILE_DEV_CODEGEN_UNITS="64", CARGO_PROFILE_TEST_CODEGEN_UNITS="64",
                   XCL_BUILD_SLOTS="1")
        if incremental:
            target = incremental_target(cwd if cwd is not None else os.environ.get("UCL_ROOT", ROOT.parent / "ucl"))
            env.update(CARGO_INCREMENTAL="1", CARGO_TARGET_DIR=str(target),
                       CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER="rust-lld")
    return env


def stream(cmd, cwd, log, stats, mode, incremental=False, memory=None):
    env = build_env(mode, incremental, cwd)
    if incremental or memory is not None:
        from tools.ide_guard import guarded_process
        process = guarded_process(cmd, cwd, env, free_mib, PC_LOCK, memory if memory is not None else {})
    else:
        process = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE,
                                   stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                                   errors="replace")
    with process as proc:
        try:
            for line in proc.stdout:
                log.write(line)
                print(line, end="", flush=True)
                if "SKIPPED" in line:
                    stats["skip_lines"] += 1
                offline = re.match(r"^Ran (\d+) tests? in ", line)
                if offline:
                    stats["unittest_count"] = int(offline[1])
                match = re.search(r"test result: \w+\. (\d+) passed; (\d+) failed; (\d+) ignored", line)
                if match:
                    for key, count in zip(("passed", "failed", "ignored"), match.groups()):
                        stats[key] += int(count)
        except BaseException:
            proc.terminate()
            raise
        rc = proc.wait()
        if rc:
            raise subprocess.CalledProcessError(rc, cmd)


def validate_stats(mode, stats):
    if not isinstance(stats, dict) or any(type(v) is not int or v < 0 for v in stats.values()):
        raise ValueError("Invalid test counters.")
    if mode == "offline" and not stats.get("unittest_count"):
        raise ValueError("No Python tests were executed.")
    if mode == "test" and (not stats["passed"] or stats["failed"]):
        raise ValueError("No passing Rust tests or a failure. Check shard, filter and job.log.")
    return "partial" if stats["skip_lines"] or stats["ignored"] else "ok"


def validate_files(folder, mode, digests):
    names = {"job.log"}
    if mode == "native":
        names.update(name + ".o" for name in NATIVE)
    elif mode == "release":
        names.add("ucl.exe")
    if not isinstance(digests, dict) or set(digests) != names:
        raise ValueError("Unexpected artifact file list.")
    for name in names:
        path = folder / name
        if path.is_symlink() or not path.is_file() or sha256(path) != digests[name]:
            raise ValueError(f"Missing file or checksum mismatch: {name}")


def verify(folder, expected=None):
    if not folder:
        raise ValueError("Select the extracted job directory with --output.")
    manifest = folder / "manifest.json"
    if manifest.stat().st_size > 65536:
        raise ValueError("Invalid manifest size.")
    data = json.loads(manifest.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or data.get("schema") != 1 or data.get("status") not in ("ok", "partial"):
        raise ValueError("No successful job manifest.")
    mode = data["mode"]
    if mode not in (*RUST, "native", "offline"):
        raise ValueError("Unknown job type.")
    if validate_stats(mode, data["tests"]) != data["status"]:
        raise ValueError("Test counters do not match status.")
    if mode == "test" and normalized_shard(data.get("shard")) != data["shard"]:
        raise ValueError("Unexpected test shard.")
    if mode in RUST:
        if data.get("target") != TARGET:
            raise ValueError("Unexpected UCL target.")
        source = data["ucl"]
        if not isinstance(source, dict) or not re.fullmatch("[0-9a-f]{40}", str(source.get("head"))):
            raise ValueError("Invalid UCL revision.")
        check_pin(source, expected)
        if source != data["ucl_after"]:
            raise ValueError("UCL changed during the job.")
        print("UCL", source["head"], "dirty" if source["dirty"] else "clean")
    elif expected:
        raise ValueError("No UCL revision in this job.")
    validate_files(folder, mode, data["files"])
    print(f"{mode}: verified checksums | status={data['status']} | {data['tests']}")
    return data


def run_job(args, *, on_acquired=None):
    mode = args.mode
    now = datetime.now(timezone.utc)
    out = args.output or WORK / "jobs" / (now.strftime("%Y%m%dT%H%M%S.%fZ-") + mode)
    steps = commands(args, out)
    cwd = args.ucl if mode in RUST else ROOT
    if args.plan:
        print("cwd:", cwd)
        for cmd in steps:
            print(subprocess.list2cmdline(cmd))
        return
    out.mkdir(parents=True, exist_ok=False)
    print("Job:", out, flush=True)
    stats = dict(passed=0, failed=0, ignored=0, skip_lines=0)
    report = dict(schema=1, mode=mode, start_utc=now.isoformat(), status="failed",
                  tests=stats, files={}, console_run=False)
    start = time.monotonic()
    log = out / "job.log"
    products = [log]
    try:
        with log.open("x", encoding="utf-8") as stream_out:
            if mode in RUST:
                report["ucl"] = snapshot(cwd)
                check_pin(report["ucl"], args.expected_sha)
                report["target"] = TARGET
                if args.incremental:
                    report["incremental"] = True
                    report["linker"] = "rust-lld"
                if mode == "test":
                    report["shard"] = args.shard
                    report["filter"] = args.filter
                    if args.exact or len(args.filters) > 1:
                        report["filters"] = args.filters
                        report["exact"] = args.exact
                if report["ucl"]["dirty"]:
                    print("WARNING: local changes present. HEAD alone cannot reproduce this build.")
                if mode == "debug" and "UCL_HOST" in os.environ:
                    raise ValueError("Unset UCL_HOST before starting the debug task.")
            elif mode == "native":
                if not (args.sdk / "target/include").is_dir() or not clang(args).is_file():
                    raise ValueError("Set PS5_SDK and LLVM_BIN to an existing SDK and Clang bin directory.")
                products.extend(out / (n + ".o") for n in NATIVE)
            if mode == "offline":
                context = contextlib.nullcontext()
            elif getattr(args, "queued", False):
                context = build_slot(mode, exclusive=True)
            else:
                context = build_slot(mode, ci=args.ci)
            with context:
                monitor = not args.ci and mode in ("check", "test")
                if mode in RUST:
                    report["rustc"] = subprocess.check_output(
                        ["rustc", "+" + TOOLCHAIN, "-V"], text=True).strip()
                if monitor:
                    # Check again before the queue commits to running a job.
                    start_free = free_mib()
                    check_resources(mode, start_free)
                    report["memory"] = {"start_free_mib": start_free}
                if on_acquired is not None:
                    on_acquired()
                for cmd in steps:
                    stream_out.write(subprocess.list2cmdline(cmd) + "\n")
                    if monitor:
                        stream(cmd, cwd, stream_out, stats, mode, args.incremental, report["memory"])
                    else:
                        stream(cmd, cwd, stream_out, stats, mode)
                if mode == "native":
                    compile_db(steps)
                if mode in RUST:
                    report["ucl_after"] = snapshot(cwd)
                    if report["ucl_after"] != report["ucl"]:
                        raise ValueError("UCL revision, cleanliness or Cargo.lock changed during the job.")
                    if mode == "release":
                        products.append(out / "ucl.exe")
                        shutil.copyfile(WORK / "target" / TARGET / "release/ucl.exe", products[-1])
        report["files"] = {p.name: sha256(p) for p in products}
        report["status"] = validate_stats(mode, stats)
        if mode == "test":
            print("Rust test counts (SKIPPED lines may also be counted as passed):", stats)
        if report["status"] == "partial":
            print("WARNING: incomplete coverage. Review job.log for ignored or SKIPPED tests.")
    except (Exception, KeyboardInterrupt) as exc:
        report["error"] = str(exc) or type(exc).__name__
        raise
    finally:
        report["seconds"] = round(time.monotonic() - start, 3)
        (out / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
        print(f"{mode}: {report['status']} ({report['seconds']} s)")


def parse(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("doctor", "offline", "native", *RUST, "verify"))
    p.add_argument("--ucl", type=Path, default=Path(os.environ.get("UCL_ROOT", ROOT.parent / "ucl")))
    p.add_argument("--sdk", type=Path, default=Path(os.environ.get("PS5_SDK", KIT / "sdk/ps5-payload-sdk")))
    p.add_argument("--llvm-bin", type=Path, default=Path(os.environ.get("LLVM_BIN", KIT / "llvm/bin")))
    p.add_argument("--output", type=Path, help="New job directory, or extracted directory for verify")
    p.add_argument("--shard", default="t-d3d12x-vram", help="Test feature(s), comma-separated")
    p.add_argument("--filter", dest="filters", action="append", default=[],
                   help="Test name substring, repeat for OR in one binary")
    p.add_argument("--exact", action="store_true", help="Match full libtest names")
    p.add_argument("--incremental", action="store_true", help="Reuse local check/test builds with rust-lld")
    p.add_argument("--expected-sha")
    p.add_argument("--ci", action="store_true")
    p.add_argument("--plan", action="store_true", help="Print command lines without writing or running")
    args = p.parse_args(argv)
    if args.ci and (not args.expected_sha or not args.output or args.mode not in ("check", "test", "release")
                    or args.plan):
        p.error("--ci needs a build mode (check/test/release), --expected-sha and --output")
    if args.expected_sha is not None and (not re.fullmatch("[a-fA-F0-9]{40}", args.expected_sha)
                                          or args.mode not in (*RUST, "verify")):
        p.error("--expected-sha requires a full UCL commit and a UCL job or verify")
    if args.incremental and (args.ci or args.mode not in ("check", "test")):
        p.error("--incremental is for local check/test only")
    try:
        args.shard = normalized_shard(args.shard)
    except ValueError as exc:
        p.error(str(exc))
    if "," in args.shard and (args.ci or args.mode != "test"):
        p.error("Multiple shards are for local test jobs only")
    # The workspace sends an empty string when the optional input is blank.
    if args.filters == [""]:
        args.filters = []
    if args.filters and (args.mode != "test" or any(not f.strip() or f.startswith("-") for f in args.filters)):
        p.error("Use --filter with a test name only.")
    if args.exact and not args.filters:
        p.error("--exact requires at least one --filter")
    args.filter = args.filters[0] if len(args.filters) == 1 else ""
    if args.plan and args.mode in ("verify", "doctor"):
        p.error("--plan is for build or test jobs")
    for option in ("ucl", "sdk", "llvm_bin", "output"):
        path = getattr(args, option)
        if path is not None:
            setattr(args, option, path.resolve())
    return args


def main(argv=None):
    args = parse(argv)
    try:
        if args.mode == "doctor":
            doctor(args)
        elif args.mode == "verify":
            verify(args.output, args.expected_sha)
        else:
            run_job(args)
    except (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError) as exc:
        print("PS5 IDE:", exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
