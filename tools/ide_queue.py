# SPDX-License-Identifier: MIT
"""Coalesce local UCL tests at a clean, pinned revision. No persistent service."""
import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import uuid

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import ps5_ide as ide


def connect():
    ide.WORK.mkdir(exist_ok=True, parents=True)
    db = sqlite3.connect(ide.WORK / "queue.sqlite", timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS jobs(
        id INTEGER PRIMARY KEY AUTOINCREMENT, agent TEXT, added REAL,
        root TEXT, profile TEXT, sha TEXT, mode TEXT, shard TEXT, exact INTEGER,
        filters TEXT, state TEXT DEFAULT 'pending', batch TEXT, detail TEXT DEFAULT '',
        started REAL, ended REAL)""")
    return db


def profile(root):
    # Keep unlike runtime/compiler configurations apart. Never store env values.
    env = ide.build_env("test", incremental=True, cwd=root)
    env.pop("UCL_ROOT", None)  # root was resolved before selecting the build directory
    relevant = {k: v for k, v in env.items()
                if k.startswith(("UCL_", "XCL_", "D3D", "DXC", "RUST", "CARGO_"))}
    return hashlib.sha256(json.dumps([ide.TOOLCHAIN, ide.TARGET, relevant],
                                     sort_keys=True).encode()).hexdigest()


def submit(db, args):
    source = ide.snapshot(args.ucl)
    if source["dirty"]:
        raise ValueError("Shared jobs require a clean UCL checkout. Commit first or run ps5_ide.py locally.")
    with db:
        cursor = db.execute("""INSERT INTO jobs(agent,added,root,profile,sha,mode,shard,exact,filters)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (args.agent, time.time(), str(args.ucl), profile(args.ucl), source["head"], args.mode,
             args.shard, args.exact, json.dumps(args.filters)))
    print(f"Queued #{cursor.lastrowid} {args.agent} {source['head'][:12]}", flush=True)
    return cursor.lastrowid


@contextlib.contextmanager
def worker():
    # OS lock is released on process death. It must not be a bus lease:
    # some bench launchers require an empty lease list before reserving the PC.
    with (ide.WORK / "queue.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except (PermissionError, BlockingIOError):
            yield False
        else:
            yield True


def bus(*args, timeout=15):
    result = subprocess.run([sys.executable, "-I", "-B", "-X", "utf8", ide.BUS_CLI,
                             *args, "--dir", ide.BUS], text=True, encoding="utf-8",
                            stdout=subprocess.PIPE, timeout=timeout)
    if result.returncode != 124 or args[0] != "wait":
        result.check_returncode()
    return result.stdout


def legacy_busy():
    targets = ide.WORK.parent / "targets"
    return (ide.PC_LOCK.exists() or ide.PC_LOCK.with_name(ide.PC_LOCK.name + ".d").exists()
            or (ide.WORK.parent / "va-target/.xcl-tool-lock").exists()
            or any((targets / ".gate").glob("*")) or any(targets.glob(".slot-*")))


def ready(remaining):
    """Wait for one busy resource. Only the IDE's atomic acquisition grants access."""
    if (ide.BUS / "bus.db").exists():
        resources = ("build-box", "bench-host", "gpu-bench")
        busy = {lease["resource"] for lease in json.loads(bus("lease", "list"))}
        for name in resources:
            if name in busy:
                seconds = min(remaining, 15)
                bus("wait", "--on-lease-free", name, "--since", str(2**63 - 1),
                    "--timeout", str(seconds), "--parent-pid", str(os.getpid()),
                    timeout=seconds + 10)
                return False
    if legacy_busy():
        time.sleep(min(2, remaining))
        return False
    available = ide.free_mib()
    if available is None:
        raise ValueError("Queued UCL jobs require Windows x64 MSVC.")
    if available < ide.CHECK_TEST_START_MIB:
        time.sleep(min(2, remaining))
        return False
    return True


def pending(db, root):
    return db.execute("""SELECT * FROM jobs WHERE state='pending' AND root=? AND profile=?
                         ORDER BY id LIMIT 64""", (str(root), profile(root))).fetchall()


def claim(db, root):
    """Take a fresh snapshot after waiting, including requests that arrived meanwhile."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        rows = pending(db, root)
        if not rows:
            return []
        first = rows[0]
        keys = ("sha", "mode", "shard", "exact")
        batch, size, selected = uuid.uuid4().hex, 0, []
        for row in rows:
            if any(row[key] != first[key] for key in keys):
                continue
            size += len(row["filters"])
            if size > 16000:
                break
            selected.append(row["id"])
        db.executemany("UPDATE jobs SET state='running', batch=?, started=? WHERE id=?",
                       ((batch, time.time(), key) for key in selected))
        return db.execute("SELECT * FROM jobs WHERE batch=? ORDER BY id", (batch,)).fetchall()


def update(db, rows, state, detail):
    with db:
        db.executemany("UPDATE jobs SET state=?,detail=?,ended=? WHERE id=?",
                       ((state, detail, None if state == "pending" else time.time(), row["id"])
                        for row in rows))


def arguments(rows, root, output):
    first = rows[0]
    argv = [first["mode"], "--ucl", str(root), "--incremental",
            "--expected-sha", first["sha"], "--output", str(output)]
    if first["mode"] == "test":
        argv += ["--shard", first["shard"]]
        filters = [json.loads(row["filters"]) for row in rows]
        if all(filters):  # A full-shard request already includes all filtered requests.
            for name in dict.fromkeys(name for group in filters for name in group):
                argv.extend(("--filter", name))
        if first["exact"]:
            argv.append("--exact")
    args = ide.parse(argv)
    args.queued = True
    return args


def results(rows, output):
    report = ide.verify(output, rows[0]["sha"])
    # A libtest OR filter may return success for A even if B matched nothing.
    passed = set()
    if rows[0]["mode"] == "test":
        # Native diagnostics may still split "... ok" across lines. libtest
        # --show-output emits an authoritative, indented list after diagnostics.
        names = None
        with (output / "job.log").open(encoding="utf-8", errors="replace") as log:
            for line in log:
                if line.rstrip() == "successes:":
                    names = set()
                elif names is not None and line.startswith("    ") and line.strip():
                    names.add(line.strip())
                elif line.startswith("test result: ok."):
                    passed = names or set()
                    names = None
        if len(passed) != report["tests"]["passed"]:
            raise ValueError("libtest success list does not match the number of passing tests")
    for row in rows:
        missing = [f for f in json.loads(row["filters"])
                   if not any((f == test if row["exact"] else f in test) for test in passed)]
        if missing:
            yield row, "failed", f"No confirmed pass for {missing}"
        else:
            yield row, report["status"], str(output)

def record(rows, event):
    for row in rows:
        path = ide.WORK / "queue" / f"{row['id']}.log"
        path.parent.mkdir(exist_ok=True)
        with path.open("a", encoding="utf-8") as log:
            log.write(f"{time.time():.3f} {event} batch={row['batch']} sha={row['sha']}\n")


def execute(db, rows, root):
    output = ide.WORK / "jobs" / rows[0]["batch"]
    acquired = False

    def start():
        nonlocal acquired
        if legacy_busy():
            raise ide.ResourceBusy("PC reserved by legacy runner")
        acquired = True
        record(rows, f"acquired pid={os.getpid()} output={output}")

    try:
        args = arguments(rows, root, output)
        ide.run_job(args, on_acquired=start)
        outcomes = list(results(rows, output))
    except BaseException as exc:
        # Retry only a pre-start collision. A compiler returning 3 is a real failure.
        conflict = (isinstance(exc, subprocess.CalledProcessError) and exc.returncode == 3
                    and str(ide.BUS_CLI) in map(str, exc.cmd) and "acquire" in exc.cmd)
        if not acquired and (conflict or isinstance(exc, ide.ResourceBusy)):
            update(db, rows, "pending", "Reservation changed. Waiting again.")
            return "retry"
        detail = f"{type(exc).__name__}: {exc} ({output})"
        update(db, rows, "failed", detail)
        code = getattr(exc, "returncode", 1)
        record(rows, f"{'released' if acquired else 'rejected'} exit={code} {detail}")
        print(detail, file=sys.stderr)
        if not isinstance(exc, Exception):
            raise
        return "failed"
    for row, state, detail in outcomes:
        record([row], f"released exit={0 if state == 'ok' else 1} state={state} {detail}")
        update(db, [row], state, detail)
        print(f"#{row['id']} {state} {detail}", flush=True)
    return "ok" if all(state == "ok" for _, state, _ in outcomes) else "failed"


def drain(db, root, timeout, own=None):
    """Foreground worker, also run by every submitter. No lost wakeup on exit."""
    deadline = time.monotonic() + timeout
    failed = False
    while True:
        if own is not None:
            row = db.execute("SELECT state,detail FROM jobs WHERE id=?", (own,)).fetchone()
            if row["state"] not in ("pending", "running"):
                print(f"#{own} {row['state']} {row['detail']}")
                return int(row["state"] != "ok")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            print("Wait limit reached. Pending jobs persist. Resume with run.", file=sys.stderr)
            return 124
        with worker() as leader:
            if leader:
                # The OS lock rules out a live queue worker. Never replay an
                # interrupted test automatically or report it as successful.
                with db:
                    recovered = db.execute("""UPDATE jobs SET state='failed',detail='Worker interrupted',ended=?
                                  WHERE state='running' AND root=? AND profile=?""",
                                           (time.time(), str(root), profile(root))).rowcount
                    failed |= bool(recovered)
                if not pending(db, root):
                    if own is not None:
                        continue
                    other = db.execute("SELECT id FROM jobs WHERE state='pending' AND root=?",
                                       (str(root),)).fetchall()
                    if other:
                        print("Pending under another environment profile:", [r["id"] for r in other],
                              file=sys.stderr)
                        return 1
                    return int(failed)
                if not ready(remaining):
                    continue
                if time.monotonic() >= deadline:
                    continue
                rows = claim(db, root)
                if not rows:
                    continue
                status = execute(db, rows, root)
                if status != "retry":
                    failed |= status == "failed"
                    # The time limit bounds waiting for the next job, not compilation.
                    deadline = time.monotonic() + timeout
                    continue
        time.sleep(min(1, remaining))


def parse(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("mode", choices=("test", "check", "run", "status", "cancel"))
    p.add_argument("--ucl", type=Path, default=Path(os.environ.get("UCL_ROOT", ide.ROOT.parent / "ucl")))
    p.add_argument("--agent", default="local")
    p.add_argument("--id", type=int)
    p.add_argument("--timeout", type=int, default=1800, help="Max wait seconds per batch")
    p.add_argument("--enqueue-only", action="store_true", help="Submit for a later run")
    p.add_argument("--shard")
    p.add_argument("--filter", dest="filters", action="append", default=[])
    p.add_argument("--exact", action="store_true")
    args = p.parse_args(argv)
    args.ucl = args.ucl.resolve()
    if not re.fullmatch(r"[a-zA-Z0-9._-]{1,48}", args.agent) or args.timeout < 1:
        p.error("Expected a short agent name and positive timeout")
    if (args.mode == "cancel") != (args.id is not None):
        p.error("Use --id with cancel")
    if args.enqueue_only and args.mode not in ("check", "test"):
        p.error("--enqueue-only requires check or test")
    if args.filters == [""]:
        args.filters = []
    if (args.mode != "test" and (args.filters or args.exact or args.shard is not None)
            or args.exact and not args.filters or len(json.dumps(args.filters)) > 12000
            or any(not f.strip() or f.startswith("-") or not f.isprintable() for f in args.filters)):
        p.error("Invalid test flags or filter")
    args.shard = ide.normalized_shard(args.shard if args.shard is not None else "t-d3d12x-vram")
    return args


def main(argv=None):
    try:
        args = parse(argv)
        with contextlib.closing(connect()) as db:
            if args.mode == "status":
                for row in db.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT 50"):
                    print(json.dumps(dict(row)))
                return 0
            if args.mode == "cancel":
                with db:
                    changed = db.execute("""UPDATE jobs SET state='cancelled', ended=?
                        WHERE id=? AND agent=? AND state='pending'""", (time.time(), args.id, args.agent))
                return int(not changed.rowcount)
            if args.mode == "run":
                return drain(db, args.ucl, args.timeout)
            job_id = submit(db, args)
            if args.enqueue_only:
                return 0
            # Give simultaneous submissions a short window to share a single cargo command.
            time.sleep(0.75)
            return drain(db, args.ucl, args.timeout, job_id)
    except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print("UCL queue:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
