# SPDX-License-Identifier: MIT
"""Offline checks for VS Code, Rust planning, leases and build records."""

import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
import zipfile
from unittest.mock import patch

from tools import compat, ide_cloud
from tools import pack_ps5_ide
from tools import ps5_ide as ide


class IDE(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix="IDE tests ")
        self.addCleanup(work.cleanup)
        self.temp = Path(work.name).resolve()
        self.out = self.temp / "job results"
        self.pin = "abc0" * 10
        self.source = {"head": self.pin, "dirty": False, "lock_sha256": "f" * 64}
        for name, value in (("WORK", self.temp / "work"), ("PC_LOCK", self.temp / "pc.reserved"),
                            ("BUS", self.temp / "bus"), ("BUS_CLI", self.temp / "bus.py")):
            self.enterContext(patch.object(ide, name, value))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def cli(self):
        return ide.parse(["--ucl", str(self.temp / "UCL repo"), "--output", str(self.out),
                          "--ci", "--expected-sha", self.pin.upper(), "release", "--shard", ide.SHARDS[3]])

    def test_workspace_default_and_task_argv(self):
        ws = json.loads((ide.ROOT / "TrinityXSX-PS5.code-workspace").read_text(encoding="utf-8"))
        config = ws["tasks"]
        tasks = config["tasks"]
        defaults = [t for t in tasks if t.get("group", {}).get("isDefault")]
        self.assertEqual(len(defaults), 1)
        self.assertEqual(defaults[0]["args"][-1], "offline")
        self.assertNotIn("runOn", str(config))
        self.assertEqual(sum("--submit" in t["args"] for t in tasks), 1)
        self.assertEqual({f["name"] for f in ws["folders"]}, {"TrinityXSX", "UCL"})
        self.assertEqual(ws["launch"]["configurations"][0]["args"], ["--help"])
        labels = [task["label"] for task in tasks]
        self.assertIn(ws["launch"]["configurations"][0]["preLaunchTask"], labels)
        self.assertEqual(len(labels), len(set(labels)))
        values = {"workspaceFolder:TrinityXSX": str(ide.ROOT), "workspaceFolder:UCL": str(self.temp),
                  "input:shard": ide.SHARDS[0], "input:filter": "", "input:folder": str(self.out),
                  "input:sha": self.pin, "input:report": "sample.json", "input:mode": "test"}
        for t in tasks:
            self.assertEqual(t["type"], "process")
            argv = list(t["args"])
            for i, arg in enumerate(argv):
                for key, value in values.items():
                    arg = arg.replace("$" + "{" + key + "}", value)
                argv[i] = arg
                self.assertNotIn("$" + "{", arg)
            script = Path(argv[3])
            self.assertTrue(script.is_file())
            if script.name == "ps5_ide.py":
                ide.parse(argv[4:])
            if script.name == "ide_queue.py":
                from tools import ide_queue
                ide_queue.parse(argv[4:])
        self.assertEqual(tuple(config["inputs"][0]["options"]), ide.SHARDS)
        self.assertEqual(ide_cloud.SHARDS, ide.SHARDS)

    def test_workflow_contract(self):
        workflow = (ide.ROOT / ".github/workflows/ps5-ide.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("push:", workflow)
        self.assertIn("contents: read", workflow)
        self.assertIn("--ci --expected-sha", workflow)
        for shard in ide.SHARDS:
            self.assertIn("- " + shard, workflow)

    def test_portable_kit_is_explicit_and_self_contained(self):
        destination = self.temp / "IDE.zip"
        self.assertEqual(pack_ps5_ide.pack(destination), ide.sha256(destination))
        with zipfile.ZipFile(destination) as archive:
            self.assertIsNone(archive.testzip())
            for path in (compat.KEYS_FILE, compat.DB, compat.DOC):
                self.assertIn("TrinityXSX/" + path.relative_to(ide.ROOT).as_posix(), archive.namelist())
            for name in archive.namelist():
                self.assertTrue(name.startswith("TrinityXSX/"))
                self.assertNotIn(".work/", name)
                self.assertNotIn("games/", name)
                self.assertNotIn("analysis/", name)
                self.assertFalse(name.endswith((".exe", ".dll", ".pdb", ".o", ".log")))
        with self.assertRaises(FileExistsError):
            pack_ps5_ide.pack(destination)

    def test_one_worker_and_one_shard(self):
        for shard in ide.SHARDS:
            args = ide.parse(["test", "--shard", shard, "--filter", "draw 02"])
            cmd, = ide.commands(args, self.out)
            self.assertEqual(cmd[cmd.index("-j") + 1], "1")
            self.assertIn("--locked", cmd)
            self.assertIn("--lib", cmd)
            self.assertIn("--no-default-features", cmd)
            self.assertEqual(cmd[cmd.index("--features") + 1], shard)
            self.assertEqual(cmd[-4:], ["draw 02", "--", "--test-threads=1", "--nocapture"])
        release, = ide.commands(self.cli(), self.out)
        self.assertEqual(release[-3:], ["--bin", "ucl", "--release"])
        self.assertNotIn("--release", ide.commands(ide.parse(["debug"]), self.out)[0])

    def test_plan_never_runs_cargo_or_writes(self):
        with patch.object(ide, "stream") as stream:
            self.assertEqual(ide.main(["--plan", "release", "--output", str(self.out)]), 0)
            stream.assert_not_called()
        self.assertFalse(self.out.exists())

    def test_local_incremental_uses_one_stable_profile_and_target(self):
        with patch.dict(ide.os.environ, {"CARGO_INCREMENTAL": "0", "CARGO_TARGET_DIR": "other"}, clear=True):
            for mode in ("check", "test"):
                env = ide.build_env(mode, True)
                self.assertEqual(env["CARGO_INCREMENTAL"], "1")
                self.assertEqual(env["CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER"], "rust-lld")
                self.assertEqual(env["XCL_BUILD_SLOTS"], "1")
                for profile in ("DEV", "TEST"):
                    self.assertEqual(env[f"CARGO_PROFILE_{profile}_DEBUG"], "0")
                    self.assertEqual(env[f"CARGO_PROFILE_{profile}_CODEGEN_UNITS"], "64")
                cmd, = ide.commands(ide.parse([mode, "--incremental"]), self.out)
                self.assertEqual(cmd[cmd.index("--target") + 1], ide.TARGET)
                target = ide.incremental_target(ide.ROOT.parent / "ucl")
                self.assertEqual(cmd[cmd.index("--target-dir") + 1], target)
                self.assertEqual(Path(env["CARGO_TARGET_DIR"]), target)
                self.assertEqual(cmd[cmd.index("-j") + 1], "1")
            for mode in ide.RUST:
                cmd, = ide.commands(ide.parse([mode]), self.out)
                self.assertEqual(cmd[cmd.index("--target-dir") + 1], ide.WORK / "target")
                env = ide.build_env(mode)
                self.assertEqual(env["CARGO_INCREMENTAL"], "0")
                self.assertNotIn("CARGO_TARGET_X86_64_PC_WINDOWS_MSVC_LINKER", env)
            for mode in ("release", "debug"):
                self.assertEqual(ide.build_env(mode, True), ide.build_env(mode))

    def test_incremental_cache_is_per_resolved_worktree(self):
        first = self.temp / "a" / "UCL FPS"
        second = self.temp / "b" / "UCL FPS"
        target = ide.incremental_target(first)
        self.assertEqual(target.name, "ide-incremental")
        self.assertRegex(target.parent.name, r"^ucl-fps-[0-9a-f]{12}$")
        self.assertEqual(target.parent.parent, ide.WORK.parent / "targets")
        self.assertEqual(target, ide.incremental_target(first / ".." / first.name))
        self.assertNotEqual(target, ide.incremental_target(second))
        for mode in ("check", "test"):
            cmd, = ide.commands(ide.parse([mode, "--ucl", str(first), "--incremental"]), self.out)
            self.assertEqual(cmd[cmd.index("--target-dir") + 1], target)
            self.assertEqual(Path(ide.build_env(mode, True, first)["CARGO_TARGET_DIR"]), target)
        self.assertFalse(target.exists())

    def test_test_batch_or_exact_and_blank_workspace_input(self):
        for flags in ([], ["--exact"]):
            args = ide.parse(["test", "--incremental", "--shard", "t-dxil,t-d3d12x-real,t-dxil",
                              "--filter", "a::test", "--filter", "b::test", *flags])
            cmd, = ide.commands(args, self.out)
            self.assertEqual(cmd[cmd.index("--features") + 1], "t-d3d12x-real,t-dxil")
            self.assertEqual(cmd[cmd.index("--"):], ["--", "--test-threads=1", "--nocapture",
                                                      *flags, "a::test", "b::test"])
        cmd, = ide.commands(ide.parse(["test", "--filter", "a::test", "--exact"]), self.out)
        self.assertEqual(cmd[-2:], ["--exact", "a::test"])
        self.assertEqual(cmd.count("a::test"), 1)
        self.assertEqual(ide.parse(["test", "--filter", ""]).filters, [])

    def test_local_options_invalid_combinations(self):
        ci = ["test", "--ci", "--output", str(self.out), "--expected-sha", self.pin]
        with contextlib.redirect_stderr(io.StringIO()):
            for argv in ([*ci, "--incremental"], [*ci, "--shard", "t-core-host,t-dxil"],
                         ["test", "--shard", "t-dxil,bad"], ["test", "--shard", "t-dxil,"],
                         ["test", "--filter", "ok", "--filter=--ignored"],
                         ["test", "--filter", "ok", "--filter", ""], ["test", "--exact"],
                         ["check", "--filter", "abc"], ["check", "--shard", "t-core-host,t-dxil"],
                         ["release", "--incremental"], ["debug", "--incremental"], ["native", "--incremental"]):
                with self.subTest(argv=argv), self.assertRaises(SystemExit):
                    ide.parse(argv)

    def test_incremental_guard_and_manifest_round_trip(self):
        @contextlib.contextmanager
        def guarded(cmd, cwd, env, free, lock, memory):
            self.assertEqual(cmd[0], "cargo")
            self.assertEqual(cwd, self.temp)
            self.assertEqual(env["CARGO_INCREMENTAL"], "1")
            self.assertEqual(Path(env["CARGO_TARGET_DIR"]), ide.incremental_target(cwd))
            self.assertIs(free, ide.free_mib)
            self.assertEqual(lock, ide.PC_LOCK)
            memory["min_free_mib"] = 4096
            yield SimpleNamespace(stdout=["test result: ok. 2 passed; 0 failed; 0 ignored;\n"], wait=lambda: 0)

        args = ide.parse(["test", "--ucl", str(self.temp), "--incremental", "--expected-sha", self.pin,
                          "--output", str(self.out), "--shard", "t-dxil,t-core-host",
                          "--filter", "a", "--filter", "b", "--exact"])
        with patch.dict(sys.modules, {"tools.ide_guard": SimpleNamespace(guarded_process=guarded)}), \
                patch.object(ide, "snapshot", return_value=self.source), \
                patch.object(ide, "free_mib", return_value=8000), \
                patch.object(ide.subprocess, "Popen", side_effect=AssertionError("unexpected build")), \
                patch.object(ide.subprocess, "check_output", return_value="rustc fixture"):
            ide.run_job(args)
        report = ide.verify(self.out, self.pin)
        self.assertEqual(report["memory"], {"start_free_mib": 8000, "min_free_mib": 4096})
        self.assertEqual(report["tests"]["passed"], 2)
        self.assertEqual(report["shard"], "t-core-host,t-dxil")
        self.assertEqual(report["filters"], ["a", "b"])
        self.assertTrue(report["incremental"] and report["exact"])
        report["shard"] = "t-core-host,unknown"
        (self.out / "manifest.json").write_text(json.dumps(report), encoding="utf-8")
        with self.assertRaises(ValueError):
            ide.verify(self.out)

    def test_incremental_job_preserves_start_guard_and_lease_failure(self):
        ide.BUS.mkdir()
        (ide.BUS / "bus.db").touch()
        ide.BUS_CLI.touch()
        with patch.object(ide, "snapshot", return_value=self.source), patch.object(ide, "stream") as stream, \
                patch.object(ide.subprocess, "run", side_effect=subprocess.CalledProcessError(3, ["busy"])) as lease:
            with patch.object(ide, "free_mib", return_value=5119), self.assertRaises(ValueError):
                ide.run_job(ide.parse(["test", "--incremental", "--output", str(self.out)]))
            lease.assert_not_called()
            with patch.object(ide, "free_mib", return_value=8000), self.assertRaises(subprocess.CalledProcessError) as err:
                ide.run_job(ide.parse(["test", "--incremental", "--output", str(self.temp / "busy")]))
            self.assertEqual(err.exception.returncode, 3)
            stream.assert_not_called()

    def test_native_has_no_link_or_install(self):
        args = ide.parse(["native", "--sdk", str(self.temp / "test SDK")])
        commands = ide.commands(args, self.out)
        self.assertEqual(len(commands), 3)
        for cmd in commands:
            self.assertIn("-c", cmd)
            self.assertIn("x86_64-sie-ps5", cmd)
            self.assertIn(str(args.sdk / "target/include"), cmd)
            self.assertEqual(cmd[-1].suffix, ".o")
        self.assertIn("-DTRINITYXSX_WITH_SEED", commands[-1])
        ide.compile_db(commands)
        db = json.loads((ide.WORK / "compile_commands.json").read_text(encoding="utf-8"))
        self.assertEqual(db[-1]["arguments"], list(map(str, commands[-1])))

    def test_ci_requires_commit_and_clean_checkout(self):
        ide.check_pin(self.source, self.pin.upper())
        for data, pin in [(dict(self.source, dirty=True), self.pin), (self.source, "0" * 40)]:
            with self.assertRaises(ValueError):
                ide.check_pin(data, pin)
        with contextlib.redirect_stderr(io.StringIO()):
            for args in (["--ci", "test"], ["test", "--filter=--ignored"],
                         ["--expected-sha", "main", "release"]):
                with self.assertRaises(SystemExit):
                    ide.parse(args)

    def test_low_memory_cold_test_uses_guard_without_changing_cargo_profile(self):
        @contextlib.contextmanager
        def guarded(cmd, cwd, env, free, lock, memory):
            self.assertEqual(env["CARGO_INCREMENTAL"], "0")
            self.assertEqual(free(), 5120)
            self.assertEqual(lock, ide.PC_LOCK)
            memory["min_free_mib"] = 1700
            yield SimpleNamespace(stdout=["test result: ok. 1 passed; 0 failed; 0 ignored;\n"], wait=lambda: 0)

        args = ide.parse(["test", "--ucl", str(self.temp), "--expected-sha", self.pin, "--output", str(self.out)])
        with patch.dict(sys.modules, {"tools.ide_guard": SimpleNamespace(guarded_process=guarded)}), \
                patch.object(ide, "snapshot", return_value=self.source), \
                patch.object(ide, "free_mib", return_value=5120), \
                patch.object(ide.subprocess, "Popen", side_effect=AssertionError("unguarded build")), \
                patch.object(ide.subprocess, "check_output", return_value="rustc fixture"):
            ide.run_job(args)
        report = ide.verify(self.out, self.pin)
        self.assertEqual(report["memory"], {"start_free_mib": 5120, "min_free_mib": 1700})
        self.assertFalse(report.get("incremental", False))

    def test_check_rechecks_ram_before_acquiring_the_job(self):
        args = ide.parse(["check", "--ucl", str(self.temp), "--output", str(self.out)])
        with patch.object(ide, "snapshot", return_value=self.source), \
                patch.object(ide, "free_mib", side_effect=[5200, 5119]), \
                patch.object(ide.subprocess, "check_output", return_value="rustc fixture"), \
                patch.object(ide, "stream") as stream, self.assertRaises(ide.ResourceBusy):
            ide.run_job(args, on_acquired=lambda: self.fail("job already acquired"))
        stream.assert_not_called()

    def test_low_memory_and_pc_reservation(self):
        for mode in ide.RUST:
            minimum = 5120 if mode in ("check", "test") else 6144
            with self.subTest(mode=mode), self.assertRaisesRegex(ide.ResourceBusy, f"start guard {minimum} MiB"):
                ide.check_resources(mode, minimum - 1)
            ide.check_resources(mode, minimum)
            with self.assertRaises(ide.ResourceBusy):
                ide.check_resources(mode, 6143, ci=True)
            ide.check_resources(mode, 6144, ci=True)
        ide.PC_LOCK.touch()
        with self.assertRaises(ValueError):
            ide.check_resources("native", 16000)

    def test_lease_released_on_failure_never_stolen(self):
        ide.BUS.mkdir()
        (ide.BUS / "bus.db").touch()
        ide.BUS_CLI.touch()
        with patch.object(ide.subprocess, "run") as call:
            with self.assertRaisesRegex(ValueError, "build failure"), ide.build_slot("native"):
                raise ValueError("build failure")
            self.assertEqual([x.args[0][7] for x in call.call_args_list], ["acquire", "release"])
            self.assertNotIn("--force", str(call.call_args_list))
            call.reset_mock()
            call.side_effect = subprocess.CalledProcessError(1, ["busy"])
            with self.assertRaises(subprocess.CalledProcessError), ide.build_slot("native"):
                self.fail("lease not acquired")
            self.assertEqual(call.call_count, 1)

    def test_stream_counts_ignored_and_skips(self):
        stats = dict(passed=0, failed=0, ignored=0, skip_lines=0)
        code = "print('SKIPPED no adapter'); print('test result: ok. 4 passed; 0 failed; 1 ignored;')"
        ide.stream([sys.executable, "-B", "-c", code], self.temp, io.StringIO(), stats, "test")
        self.assertEqual(stats, dict(passed=4, failed=0, ignored=1, skip_lines=1))
        self.assertEqual(ide.validate_stats("test", stats), "partial")
        with self.assertRaises(ValueError):
            ide.validate_stats("test", dict(stats, passed=0))
        with self.assertRaises(ValueError):
            ide.validate_stats("test", dict(stats, failed=1))

    def test_partial_lease_failure_releases_only_our_locks(self):
        ide.BUS.mkdir()
        (ide.BUS / "bus.db").touch()
        ide.BUS_CLI.touch()
        busy = subprocess.CalledProcessError(1, ["busy"])
        with patch.object(ide, "free_mib", return_value=8000), \
                patch.object(ide.subprocess, "run", side_effect=[None, None, busy, None, None]) as run:
            with self.assertRaises(subprocess.CalledProcessError), ide.build_slot("test"):
                self.fail("GPU busy")
        cmds = [call.args[0] for call in run.call_args_list]
        self.assertEqual([(c[7], c[c.index("--resource") + 1]) for c in cmds],
                         [("acquire", "build-box"), ("acquire", "bench-host"), ("acquire", "gpu-bench"),
                          ("release", "bench-host"), ("release", "build-box")])

    def test_test_profile_does_not_affect_debugger(self):
        with patch.dict(ide.os.environ, {}, clear=True):
            for mode in ("test", "check"):
                env = ide.build_env(mode)
                self.assertEqual(env["CARGO_PROFILE_TEST_DEBUG"], "0")
                self.assertEqual(env["CARGO_PROFILE_DEV_CODEGEN_UNITS"], "64")
                self.assertEqual(env["XCL_BUILD_SLOTS"], "1")
            for mode in ("debug", "release"):
                self.assertNotIn("CARGO_PROFILE_DEV_DEBUG", ide.build_env(mode))

    def test_test_manifest_rejects_empty_or_inconsistent_results(self):
        self.out.mkdir()
        (self.out / "job.log").touch()
        data = dict(schema=1, mode="test", status="ok", target=ide.TARGET,
                    ucl=self.source, ucl_after=self.source, shard=ide.SHARDS[0],
                    files={"job.log": ide.sha256(self.out / "job.log")})
        for passed, ignored in ((0, 0), (1, 1)):
            data["tests"] = dict(passed=passed, failed=0, ignored=ignored, skip_lines=0)
            (self.out / "manifest.json").write_text(json.dumps(data), encoding="utf-8")
            with self.assertRaises(ValueError):
                ide.verify(self.out, self.pin)

    def mock_release(self, after):
        # A local byte fixture for packaging tests. No compiler, console or external services.
        def fixture(*_):
            path = ide.WORK / "target" / ide.TARGET / "release" / "ucl.exe"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"fixture")
        with patch.object(ide, "snapshot", side_effect=[self.source, after]), \
                patch.object(ide, "stream", side_effect=fixture), \
                patch.object(ide, "free_mib", return_value=8000), \
                patch.object(ide.subprocess, "check_output", return_value="rustc fixture"):
            ide.run_job(self.cli())

    def test_ci_success_integrity_and_no_overwrite(self):
        self.mock_release(self.source)
        report = ide.verify(self.out, self.pin)
        self.assertEqual(report["status"], "ok")
        self.assertFalse(report["console_run"])
        with self.assertRaises(ValueError):
            ide.verify(self.out, "f" * 40)
        with self.assertRaises(FileExistsError):
            ide.run_job(self.cli())
        (self.out / "ucl.exe").write_bytes(b"changed")
        with self.assertRaises(ValueError):
            ide.verify(self.out, self.pin)

    def test_source_change_fails_before_copy(self):
        with self.assertRaises(ValueError):
            self.mock_release(dict(self.source, dirty=True))
        self.assertFalse((self.out / "ucl.exe").exists())
        with self.assertRaises(ValueError):
            ide.verify(self.out)

    def test_failure_manifest_from_wrong_commit(self):
        with patch.object(ide, "snapshot", return_value=dict(self.source, head="e" * 40)), \
                patch.object(ide, "stream") as run:
            with self.assertRaises(ValueError):
                ide.run_job(self.cli())
            run.assert_not_called()
        data = json.loads((self.out / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(data["status"], "failed")


if __name__ == "__main__":
    unittest.main()
