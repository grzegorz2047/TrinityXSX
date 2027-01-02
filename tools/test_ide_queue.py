# SPDX-License-Identifier: MIT
"""Queue tests use an isolated database, no live PC slots and no Cargo."""
import contextlib
import io
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from tools import ide_queue as q
from tools import ps5_ide as ide


class QueueTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.root = base / "UCL repo"
        self.root.mkdir()
        for key, path in (("WORK", base / "ide"), ("PC_LOCK", base / "pc-run.reserved"),
                          ("BUS", base / "bus"), ("BUS_CLI", base / "bus.py")):
            self.enterContext(patch.object(ide, key, path))
        self.source = {"head": "b" * 40, "dirty": False, "lock_sha256": "e" * 64}
        self.enterContext(patch.object(ide, "snapshot", side_effect=lambda _: dict(self.source)))
        self.mem = self.enterContext(patch.object(ide, "free_mib", return_value=6500))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))
        self.db = self.enterContext(contextlib.closing(q.connect()))
        self.calls = []

    def put(self, *flags, mode="test", agent="agent-a"):
        return q.submit(self.db, q.parse([mode, "--ucl", str(self.root), "--agent", agent, *flags]))

    def job(self, key):
        return self.db.execute("SELECT * FROM jobs WHERE id=?", (key,)).fetchone()

    def fake_cargo(self, cmd, cwd, log, stats, mode, incremental, memory):
        self.assertTrue(incremental)
        self.calls.append(cmd)
        if mode == "test":
            self.assertIn("--show-output", cmd)
            self.assertNotIn("--nocapture", cmd)
            log.write("running 2 tests\ntest mod::one ... native diagnostic\nok\ntest mod::two ... ok\n"
                      "\nsuccesses:\n\ntest diagnostic ... ok\n"
                      "successes:\n    mod::one\n    mod::two\n\ntest result: ok. 2 passed; 0 failed\n")
            stats["passed"] = 2
        memory["min_free_mib"] = 1800

    def drain(self):
        with patch.object(ide, "stream", self.fake_cargo), \
                patch.object(subprocess, "check_output", return_value="rustc test"):
            return q.drain(self.db, self.root, 20)

    def test_one_invocation_distinct_agents_and_repeated_filters(self):
        a = self.put("--filter", "one", "--shard", "t-dxil,t-core-host")
        b = self.put("--filter", "two", "--filter", "one", "--shard", "t-core-host,t-dxil",
                     agent="agent-b")
        self.assertEqual(self.drain(), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0].count("one"), 1)
        self.assertEqual(self.job(a)["batch"], self.job(b)["batch"])
        for key in (a, b):
            self.assertEqual(self.job(key)["state"], "ok")
            lines = (ide.WORK / f"queue/{key}.log").read_text(encoding="utf-8").splitlines()
            self.assertIn("acquired", lines[0])
            self.assertIn("released exit=0", lines[1])

    def test_full_request_no_spurious_success_for_missing_filter(self):
        keys = [self.put(), self.put("--filter", "one"), self.put("--filter", "diagnostic")]
        self.assertEqual(self.drain(), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertNotIn("one", self.calls[0])
        self.assertEqual([self.job(i)["state"] for i in keys], ["ok", "ok", "failed"])

    def test_incomplete_success_list_does_not_confirm_a_batch(self):
        key = self.put("--filter", "one")
        rows = q.claim(self.db, self.root)
        out = ide.WORK / "partial"
        out.mkdir()
        (out / "job.log").write_text(
            "successes:\n    mod::one\n\ntest result: ok. 2 passed; 0 failed\n", encoding="utf-8")
        with patch.object(ide, "verify", return_value={"status": "ok", "tests": {"passed": 2}}):
            with self.assertRaisesRegex(ValueError, "success list"):
                list(q.results(rows, out))
        self.assertNotEqual(self.job(key)["state"], "ok")

    def test_foreground_submitter_returns_its_own_result(self):
        self.put("--filter", "missing", agent="agent-b")
        key = self.put("--filter", "one")
        with patch.object(ide, "stream", self.fake_cargo), \
                patch.object(subprocess, "check_output", return_value="rustc test"):
            self.assertEqual(q.drain(self.db, self.root, 20, own=key), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.job(key)["state"], "ok")

    def test_exact_and_shards_and_modes_separate(self):
        keys = [self.put("--exact", "--filter", "one"), self.put("--filter", "one"),
                self.put("--shard", "t-dxil"), self.put(mode="check"), self.put(mode="check")]
        self.assertEqual(self.drain(), 1)
        self.assertEqual(len(self.calls), 4)
        self.assertEqual(self.job(keys[0])["state"], "failed")
        self.assertEqual(self.job(keys[1])["state"], "ok")
        self.assertEqual(self.job(keys[3])["batch"], self.job(keys[4])["batch"])

    def test_clean_pin_rechecked_after_wait(self):
        key = self.put()
        self.source["head"] = "a" * 40
        second = self.put()
        self.assertEqual(self.drain(), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.job(key)["state"], "failed")
        self.assertEqual(self.job(second)["state"], "ok")
        self.source["dirty"] = True
        with self.assertRaises(ValueError):
            self.put()

    def test_other_profile_never_runs_silently(self):
        key = self.put()
        with patch.dict(os.environ, {"UCL_FAKE_OPTION": "different"}):
            self.assertEqual(self.drain(), 1)
            self.assertFalse(self.calls)
        with patch.dict(os.environ, {"UCL_ROOT": str(self.root)}):
            self.assertEqual(self.drain(), 0)
        self.assertEqual(self.job(key)["state"], "ok")

    def test_arrival_during_lease_wait_joins_pending_work(self):
        self.put("--filter", "one")
        ide.BUS.mkdir()
        (ide.BUS / "bus.db").touch()
        ide.BUS_CLI.touch()
        calls = []

        def bus(*args, **kwargs):
            calls.append(args)
            if args[0] == "wait":
                self.put("--filter", "two")
                self.assertIn("gpu-bench", args)
                self.assertNotIn("--update-cursor", args)
                return ""
            return '[{"resource":"gpu-bench"}]' if len(calls) == 1 else '[]'

        with patch.object(q, "bus", bus), patch.object(subprocess, "run") as lease:
            self.assertEqual(self.drain(), 0)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("two", self.calls[0])
        self.assertEqual(sum("acquire" in c.args[0] for c in lease.call_args_list), 3)
        self.assertEqual(sum("release" in c.args[0] for c in lease.call_args_list), 3)
        cmds = [c.args[0] for c in lease.call_args_list]
        self.assertEqual(len({cmd[cmd.index("--owner") + 1] for cmd in cmds}), 1)
        for cmd in cmds:
            self.assertNotIn("--pid", cmd)
            if "acquire" in cmd:
                self.assertEqual(cmd[cmd.index("--ttl") + 1], "2100")

    def test_conflict_after_first_lease_releases_then_retries(self):
        key = self.put(mode="check")
        ide.BUS.mkdir()
        (ide.BUS / "bus.db").touch()
        ide.BUS_CLI.touch()
        events = []

        def lease(cmd, **kwargs):
            events.append((cmd[cmd.index("lease") + 1], cmd[cmd.index("--resource") + 1]))
            if len(events) == 2:
                raise subprocess.CalledProcessError(3, cmd)

        with patch.object(q, "bus", return_value="[]"), patch.object(subprocess, "run", lease), \
                patch.object(q.time, "sleep"):
            self.assertEqual(self.drain(), 0)
        self.assertEqual(events[:3], [("acquire", "build-box"), ("acquire", "bench-host"),
                                      ("release", "build-box")])
        self.assertIn(("acquire", "gpu-bench"), events)
        self.assertEqual(self.job(key)["state"], "ok")
        self.assertEqual(len(self.calls), 1)

    def test_compiler_rc_three_is_not_a_lease_conflict(self):
        key = self.put()
        with patch.object(ide, "stream", side_effect=subprocess.CalledProcessError(3, ["cargo"])), \
                patch.object(subprocess, "check_output", return_value="rustc test"):
            self.assertEqual(q.drain(self.db, self.root, 5), 1)
        self.assertEqual(self.job(key)["state"], "failed")
        self.assertIn("released exit=3", (ide.WORK / f"queue/{key}.log").read_text())

    def test_only_one_worker_and_abandoned_claim_fails(self):
        key = self.put()
        with q.worker() as first, q.worker() as second:
            self.assertTrue(first)
            self.assertFalse(second)
            q.claim(self.db, self.root)
        self.assertEqual(self.drain(), 1)
        self.assertEqual(self.job(key)["state"], "failed")
        self.assertFalse(self.calls)

    def test_wait_timeout_persists_and_cancel_is_owner_scoped(self):
        key = self.put()
        self.assertEqual(q.drain(self.db, self.root, 0), 124)
        self.assertEqual(self.job(key)["state"], "pending")
        self.assertEqual(q.main(["cancel", "--id", str(key)]), 1)
        self.assertEqual(q.main(["cancel", "--id", str(key), "--agent", "agent-a"]), 0)
        self.assertFalse(q.pending(self.db, self.root))

    def test_no_start_under_pressure_or_legacy_marker(self):
        gate = ide.WORK.parent / "targets/.gate"
        gate.mkdir(parents=True)
        self.assertTrue(q.ready(0))
        self.mem.return_value = 5119
        self.assertFalse(q.ready(0))
        self.mem.return_value = 5120
        self.assertTrue(q.ready(0))
        (gate / "123").touch()
        self.assertFalse(q.ready(0))
        (gate / "123").unlink()
        ide.PC_LOCK.touch()
        self.assertFalse(q.ready(0))

    def test_invalid_args_never_start_jobs(self):
        for argv in (["test", "--filter=--ignored"], ["test", "--exact"], ["check", "--filter", "a"],
                     ["run", "--enqueue-only"], ["cancel"], ["test", "--filter", "a\nb"]):
            with self.assertRaises(SystemExit):
                q.parse(argv)
        with self.assertRaises(ValueError):
            q.parse(["test", "--shard", "custom"])


if __name__ == "__main__":
    unittest.main()
