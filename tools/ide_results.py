#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""Inspect a local PS5 bench run, UCL ram-report.json or PT44 summary.json.

Only direct JSON children of a directory are read. The output excludes file names,
title identities, paths and free-form input. Exit 0 means the reports were read
without an explicit failure, 1 means a failed run or queue, 2 means invalid input.
No baseline comparison, hardware access or validation of the original captures.
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path

MIB = 1 << 20
MAX_FILES = 128
MAX_BYTES = 2 * MIB


def number(value, *, count=False):
    if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
        raise ValueError
    if count and type(value) is not int:
        raise ValueError
    return value


def benchmark(data):
    status = data["status"]
    if status != "ok":
        if not isinstance(status, str) or not status:
            raise ValueError
        reason = status if status in ("crashed", "no-frames", "failed", "timeout") else "failed"
        return {"kind": "bench", "status": reason}, 1
    if "frames" in data and number(data["frames"], count=True) < 2:
        raise ValueError
    return {
        "kind": "bench", "status": "ok",
        "avg_fps": number(data["avg_fps"]), "low1_fps": number(data["low1_fps"]),
        "p99_ms": number(data["p99_ms"]), "stalls_100ms": number(data["stalls_100ms"], count=True),
        "first_frame_s": number(data["first_frame_s"]),
        "peak_commit_mib": number(data["peak_commit_mb"]),
    }, 0


def telemetry(data):
    verdict = data.get("verdict", {})
    status = verdict.get("status", "partial")
    if data.get("reason") in ("crash", "bench_no_frames", "failed") or status in ("failed", "error"):
        return {"kind": "ram", "status": "failed"}, 1
    if status not in ("measured", "partial", "paging_detected"):
        raise ValueError
    metrics = {}
    # Optional counters may legitimately be null, especially on short runs.
    for group, field, label, fallback in (
        ("host_ram", "avail_phys_min_bytes", "min_available_mib", "min_avail_ram_mb"),
        ("paging", "working_set_peak_bytes", "peak_ws_mib", "peak_ws_mb"),
        ("paging", "private_working_set_peak_bytes", "peak_private_ws_mib", "peak_private_ws_mb"),
        ("paging", "private_commit_peak_bytes", "peak_commit_mib", "peak_commit_mb"),
        ("subcounts", "d3d12_heaps_dxgi_local_bytes", "local_mib", None),
        ("subcounts", "d3d12_heaps_dxgi_local_budget_bytes", "local_budget_mib", None),
        ("subcounts", "d3d12_heaps_dxgi_non_local_bytes", "non_local_mib", None),
    ):
        value = data.get(group, {}).get(field)
        if value is not None:
            metrics[label] = number(value, count=True) / MIB
        elif fallback and verdict.get(fallback) is not None:
            metrics[label] = number(verdict[fallback])
    if not metrics:
        raise ValueError
    return {"kind": "ram", "status": status, **metrics}, 0


def lab(data):
    sessions = data["sessions"]
    if not isinstance(sessions, list) or len(sessions) not in (1, 2):
        raise ValueError
    releases = 0
    for session in sessions:
        check = session["release_check"]
        expected = number(check["expected_releases"], count=True)
        observed = number(check["observed_releases"], count=True)
        if (check["status"] != "BALANCED" or not expected or expected != observed
                or session["startup_healthy"] is not True
                or any(number(session[k], count=True) for k in ("heap_oom", "commit_fail"))
                or any(number(x) for x in check.get("after_mib", []))):
            return {"kind": "pt44", "status": "failed"}, 1
        releases += observed
    metrics = {
        "kind": "pt44", "status": "balanced", "sessions": len(sessions), "releases": releases,
        "min_available_mib": min(number(s["min_governor"]) for s in sessions),
        "peak_local_mib": max(number(s["peak_local_mib"]) for s in sessions),
    }
    for arm in ("pool", "reuse"):
        metrics[arm + "_median_ms_per_64_mib"] = number(data["median"][arm]["cost_ms"])
    if len(sessions) == 2:
        ids = [s["session"] for s in sessions]
        comparison = data["comparisons"]
        if len(set(ids)) != 2 or comparison["sessions"] != ids or {s["order"] for s in sessions} != {0, 1}:
            raise ValueError
        signal = comparison["reuse"]["signal"]
        if signal not in ("INCONCLUSIVE", "REPRODUCED"):
            raise ValueError
        metrics["free_ram_signal"] = signal
    return metrics, 0


def unique_keys(items):
    obj = dict(items)
    if len(obj) != len(items):
        raise ValueError
    return obj


def invalid_literal(_value):
    raise ValueError


def read_result(path, folder):
    if path.is_symlink() or not path.is_file():
        raise ValueError
    with path.open("rb") as stream:
        raw = stream.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError
    data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique_keys, parse_constant=invalid_literal)
    if not isinstance(data, dict):
        raise ValueError
    name = path.name.lower()
    if name == "queue.json":
        if data["state"] != "done" or data.get("current") is not None or data.get("remaining", []) != []:
            return {"kind": "queue", "status": "incomplete"}, 1
        return None, 0
    if name == "ram-report.json" or "host_ram" in data:
        return telemetry(data)
    if data.get("runtime") == "PT44":
        return lab(data)
    if folder and name == "report.json" and "ucl_version" in data:
        # A runtime log folder may also contain this auxiliary host report.
        if data.get("crash") or data.get("exit_code") not in (None, 0):
            return {"kind": "input", "status": "runtime_failed"}, 1
        return None, 0
    return benchmark(data)


def inspect_path(path):
    """Return a path-free report. Rows are in filename order for a run folder."""
    rows = []
    code = 0
    try:
        path = Path(path)
        folder = path.is_dir()
        files = []
        for item in (path.iterdir() if folder else [path]):
            # UCL rotates the previous run's host report into the same log directory.
            if folder and (item.suffix.lower() != ".json" or item.name.lower() == "report.prev.json"):
                continue
            if len(files) >= MAX_FILES:
                raise ValueError
            files.append(item)
        for item in sorted(files):
            try:
                row, rc = read_result(item, folder)
            except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
                row, rc = {"kind": "input", "status": "invalid"}, 2
            if row is not None:
                rows.append(row)
            code = max(code, rc)
    except (OSError, ValueError):
        rows, code = [{"kind": "input", "status": "unreadable_or_too_large"}], 2
    if not rows:
        rows, code = [{"kind": "input", "status": "no_results"}], 2
    return {"ok": code == 0, "exit_code": code, "results": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)
    report = inspect_path(args.path)
    if args.json:
        print(json.dumps(report, allow_nan=False))
    else:
        for i, row in enumerate(report["results"], 1):
            cells = [f"#{i}", row["kind"], row["status"]]
            for key, value in row.items():
                if key not in ("kind", "status"):
                    cells.append(f"{key}={value:.3f}" if isinstance(value, float) else f"{key}={value}")
            print("  ".join(cells))
    return report["exit_code"]


if __name__ == "__main__":
    raise SystemExit(main())
