"""Windows watchdog for queued Cargo jobs. No scheduler or lease management."""
import contextlib
import ctypes as c
from ctypes import wintypes as w
import os
import subprocess
import sys
import threading
import time
from types import SimpleNamespace


MIN_MIB = 600
MAX_SECONDS = 1800
POLL_SECONDS = 0.25
_GATE = (
    "import subprocess,sys; "
    "sys.exit(subprocess.call(sys.argv[1:],stdin=subprocess.DEVNULL) "
    "if sys.stdin.readline().strip()=='run' else 125)"
)


class _BasicLimits(c.Structure):
    _fields_ = [
        ("times", c.c_longlong * 2), ("flags", w.DWORD),
        ("working_sets", c.c_size_t * 2), ("active_process_limit", w.DWORD),
        ("affinity", c.c_size_t), ("priority", w.DWORD), ("scheduling", w.DWORD),
    ]


class _ExtendedLimits(c.Structure):
    _fields_ = [("basic", _BasicLimits), ("io_counters", c.c_ulonglong * 6),
                ("memory_limits_and_peaks", c.c_size_t * 4)]


@contextlib.contextmanager
def _job():
    kernel = c.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateJobObjectW
    create.argtypes, create.restype = [c.c_void_p, w.LPCWSTR], w.HANDLE
    configure = kernel.SetInformationJobObject
    configure.argtypes = [w.HANDLE, c.c_int, c.c_void_p, w.DWORD]
    assign = kernel.AssignProcessToJobObject
    assign.argtypes = [w.HANDLE, w.HANDLE]
    close = kernel.CloseHandle
    close.argtypes = [w.HANDLE]
    lock = threading.Lock()
    handle = create(None, None)  # anonymous, non-inheritable
    if not handle:
        raise c.WinError(c.get_last_error())

    def terminate():
        nonlocal handle
        with lock:
            if handle:
                if not close(handle):
                    raise c.WinError(c.get_last_error())
                handle = None

    def attach(proc):
        if not assign(handle, int(proc._handle)):
            raise c.WinError(c.get_last_error())

    try:
        limits = _ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not configure(handle, 9, c.byref(limits), c.sizeof(limits)):
            raise c.WinError(c.get_last_error())
        yield attach, terminate
    finally:
        terminate()


@contextlib.contextmanager
def guarded_process(cmd, cwd, env, free_mib, pc_lock, stats):
    """Yield a text-output process. stats is the job's separate memory record."""
    if os.name != "nt":
        raise ValueError("Queued Cargo jobs require Windows Job Objects.")
    deadline = time.monotonic() + MAX_SECONDS
    done = threading.Event()

    def check():
        free = free_mib()
        if type(free) is not int or free < 0:
            raise ValueError("Available physical memory unknown.")
        stats["min_free_mib"] = min(stats.get("min_free_mib", free), free)
        if free < MIN_MIB:
            raise ValueError(f"Only {free} MiB available.")
        if pc_lock.exists() or pc_lock.with_name(pc_lock.name + ".d").exists():
            raise ValueError("PC run reserved.")
        if time.monotonic() >= deadline:
            raise ValueError(f"Job timed out after {MAX_SECONDS} s.")

    with _job() as (attach, terminate):
        def abort(reason="Terminated by caller."):
            stats.setdefault("guard_abort", reason)
            terminate()

        # A silent compiler still needs supervision while the caller blocks on stdout.
        def watch():
            try:
                while not done.wait(POLL_SECONDS):
                    check()
            except Exception as exc:
                abort(str(exc) or type(exc).__name__)

        def wait():
            rc = proc.wait()
            done.set()
            monitor.join()
            return 125 if "guard_abort" in stats else rc

        monitor = threading.Thread(target=watch, name="ide-guard", daemon=True)
        child = [sys.executable, "-I", "-B", "-S", "-c", _GATE, *cmd]
        with subprocess.Popen(child, cwd=cwd, env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding="utf-8", errors="replace",
                              creationflags=subprocess.CREATE_NO_WINDOW) as proc:
            try:
                # Until the gate opens, even failed nested job assignment cannot start Cargo.
                attach(proc)
                try:
                    check()
                except Exception as exc:
                    stats["guard_abort"] = str(exc) or type(exc).__name__
                    raise
                monitor.start()
                proc.stdin.write("run\n")
                proc.stdin.close()
                yield SimpleNamespace(stdout=proc.stdout, wait=wait, terminate=abort)
            finally:
                done.set()
                terminate()  # close before Popen.__exit__ waits, including on interruption
                if monitor.ident is not None:
                    monitor.join()
