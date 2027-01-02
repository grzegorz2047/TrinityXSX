"""Lightweight guard checks with isolated Python processes only."""
import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location("ide_guard", Path(__file__).with_name("ide_guard.py"))
guard = importlib.util.module_from_spec(spec)
spec.loader.exec_module(guard)


@unittest.skipUnless(os.name == "nt", "Windows Job Objects")
class GuardTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.cwd = Path(temp.name)
        self.lock = self.cwd / "pc-run.reserved"
        self.stats = {}

    def run_child(self, code, free=lambda: 2048):
        cmd = [sys.executable, "-I", "-B", "-S", "-u", "-c", code]
        return guard.guarded_process(cmd, self.cwd, os.environ.copy(), free, self.lock, self.stats)

    def test_stream_and_exit_code(self):
        with self.run_child("import sys; print('ok'); print('err', file=sys.stderr); sys.exit(7)") as proc:
            self.assertEqual(list(proc.stdout), ["ok\n", "err\n"])
            self.assertEqual(proc.wait(), 7)
        self.assertEqual(self.stats, {"min_free_mib": 2048})

    def test_closed_gate(self):
        code = "open('escaped', 'w').close()"
        for value in (None, 599):
            with self.assertRaises(ValueError), self.run_child(code, lambda: value):
                self.fail("guard opened")
        self.lock.touch()
        with self.assertRaisesRegex(ValueError, "reserved"), self.run_child(code):
            self.fail("reserved PC")
        self.assertFalse((self.cwd / "escaped").exists())

    def test_exact_memory_floor_is_allowed(self):
        self.assertEqual(guard.MIN_MIB, 600)
        with self.run_child("print('ok')", lambda: 600) as proc:
            self.assertEqual(list(proc.stdout), ["ok\n"])
            self.assertEqual(proc.wait(), 0)
        self.assertEqual(self.stats["min_free_mib"], 600)

    def test_silent_child_aborted_under_pressure(self):
        values = iter([600, 599])
        with self.run_child("import time; time.sleep(3); print('escaped')", lambda: next(values)) as proc:
            self.assertEqual(list(proc.stdout), [])
            self.assertEqual(proc.wait(), 125)
        self.assertEqual(self.stats["min_free_mib"], 599)
        self.assertIn("599", self.stats["guard_abort"])

    def test_reservation_stops_running_descendant(self):
        with self.run_child("import time; print('ready'); time.sleep(3); print('escaped')") as proc:
            self.assertEqual(proc.stdout.readline(), "ready\n")
            self.lock.touch()
            self.assertEqual(list(proc.stdout), [])
            self.assertEqual(proc.wait(), 125)
        self.assertIn("reserved", self.stats["guard_abort"])

    def test_expired_deadline(self):
        with patch.object(guard, "MAX_SECONDS", 0):
            with self.assertRaisesRegex(ValueError, "timed out"), self.run_child("pass"):
                self.fail("expired deadline")

    def test_reservation_directory_precedes_marker(self):
        with self.run_child("import time; print('ready'); time.sleep(3)") as proc:
            self.assertEqual(proc.stdout.readline(), "ready\n")
            self.lock.with_name("pc-run.reserved.d").mkdir()
            self.assertEqual(proc.wait(), 125)
        self.assertIn("reserved", self.stats["guard_abort"])

    def test_explicit_terminate(self):
        with self.run_child("import time; print('ready'); time.sleep(3); print('escaped')") as proc:
            self.assertEqual(proc.stdout.readline(), "ready\n")
            proc.terminate()
            self.assertEqual(list(proc.stdout), [])
            self.assertEqual(proc.wait(), 125)

    def test_sensor_failure_stops_silent_child(self):
        def sensor():
            if self.stats:
                raise OSError("sensor error")
            return 5000

        with self.run_child("import time; time.sleep(3); print('escaped')", sensor) as proc:
            self.assertEqual(list(proc.stdout), [])
            self.assertEqual(proc.wait(), 125)
        self.assertIn("sensor error", self.stats["guard_abort"])


if __name__ == "__main__":
    unittest.main()
