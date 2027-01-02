# SPDX-License-Identifier: MIT
"""Offline fixtures for python -B -m unittest tools.test_ide_results."""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from tools import ide_results as ide


BENCH = dict(status="ok", avg_fps=59.9, low1_fps=40, p99_ms=21.5, stalls_100ms=1,
             first_frame_s=2.2, peak_commit_mb=2345, identity="Private.Title")


def session(token, order):
    return dict(session=token, order=order, min_governor=9800, peak_local_mib=615,
                startup_healthy=True, heap_oom=0, commit_fail=0,
                release_check=dict(status="BALANCED", expected_releases=18, observed_releases=18))


class InspectorTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def save(self, name, obj):
        path = self.root / name
        path.write_text(json.dumps(obj), encoding="utf-8-sig")
        return path

    def report(self, path, expected=0):
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(ide.main([str(path), "--json"]), expected)
        text = output.getvalue()
        self.assertNotIn("Private", text)
        self.assertNotIn(self.root.name, text)
        report = json.loads(text)
        self.assertEqual(report["ok"], expected == 0)
        self.assertEqual(report["exit_code"], expected)
        return report["results"]

    def test_run_queue_and_anonymous_output(self):
        self.save("queue.json", {"state": "done"})
        self.report(self.root, 2)
        self.save("Private.Title.json", BENCH)
        rows = self.report(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["avg_fps"], 59.9)
        self.assertEqual(rows[0]["peak_commit_mib"], 2345)
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(ide.main([str(self.root)]), 0)
        self.assertNotIn("Private", output.getvalue())
        self.assertIn("p99_ms=21.5", output.getvalue())
        self.save("queue.json", {"state": "running", "current": "Private.Title"})
        self.report(self.root, 1)
        self.save("Other.json", {"status": "crashed"})
        self.assertEqual(self.report(self.root, 1)[0]["status"], "crashed")

    def test_failures_and_invalid_numbers(self):
        for status in ("no-frames", "Private error"):
            self.report(self.save("Private.json", dict(status=status)), 1)
        for value in (True, "Private", None, -1, float("nan"), float("inf")):
            with self.subTest(value=value):
                self.report(self.save("Private.json", dict(BENCH, avg_fps=value)), 2)
        self.report(self.save("Private.json", {"status": "ok"}), 2)

    def test_telemetry_converts_bytes_preserves_unavailable_and_detects_crash(self):
        data = dict(host_ram={"avail_phys_min_bytes": 1572864},
                    paging={"private_working_set_peak_bytes": None},
                    verdict={"status": "partial", "peak_commit_mb": 504.25},
                    subcounts={"d3d12_heaps_dxgi_local_bytes": 2097152})
        path = self.save("ram-report.json", data)
        row = self.report(path)[0]
        self.assertEqual(row["min_available_mib"], 1.5)
        self.assertEqual(row["local_mib"], 2)
        self.assertEqual(row["peak_commit_mib"], 504.25)
        self.assertEqual(row["status"], "partial")
        self.assertNotIn("peak_private_ws_mib", row)
        self.save("report.json", dict(ucl_version="test", crash=None, exe="Private"))
        self.save("report.prev.json", dict(ucl_version="test", crash="Private"))
        self.assertEqual(len(self.report(self.root)), 1)
        self.save("report.json", dict(ucl_version="test", crash="Private"))
        self.report(self.root, 1)
        self.report(self.save("ram-report.json", dict(data, reason="crash")), 1)

    def test_lab_distinguishes_release_balance_from_physical_ram(self):
        first, second = session("Private-A", 0), session("Private-B", 1)
        data = dict(runtime="PT44", sessions=[first, second],
                    median={"pool": {"cost_ms": 368}, "reuse": {"cost_ms": 219}},
                    comparisons={"sessions": ["Private-A", "Private-B"], "reuse": {"signal": "INCONCLUSIVE"}})
        row = self.report(self.save("summary.json", data))[0]
        self.assertEqual(row["releases"], 36)
        self.assertEqual(row["free_ram_signal"], "INCONCLUSIVE")
        second["order"] = 0
        self.report(self.save("summary.json", data), 2)
        data.update(sessions=[first], comparisons=None)
        self.assertNotIn("free_ram_signal", self.report(self.save("summary.json", data))[0])
        first["release_check"]["observed_releases"] = 17
        self.report(self.save("summary.json", data), 1)

    def test_no_recursion_and_invalid_files(self):
        nested = self.root / "nested"
        nested.mkdir()
        self.save("nested/Private.json", BENCH)
        self.report(self.root, 2)
        self.report(self.root / "Private.json", 2)
        self.save("good.json", BENCH)
        for raw in (b"{", b'{"status":"failed","status":"ok"}', b"[]", b"x" * (ide.MAX_BYTES + 1)):
            (self.root / "Private.json").write_bytes(raw)
            self.report(self.root, 2)

    def test_limit_directory_entries(self):
        for n in range(ide.MAX_FILES + 1):
            self.save(f"Private{n}.json", BENCH)
        self.report(self.root, 2)


if __name__ == "__main__":
    unittest.main()
