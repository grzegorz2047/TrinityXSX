# SPDX-License-Identifier: MIT
"""Offline tests for the optional GitHub Actions helper."""

import contextlib
import io
from pathlib import Path
import subprocess
import unittest
from unittest.mock import patch

from tools import ide_cloud as cloud


class CloudTests(unittest.TestCase):
    def setUp(self):
        self.sha = "1a" * 20
        self.ucl = (cloud.ROOT.parent / "ucl").resolve()
        self.answers = {
            "rev-parse --show-toplevel": str(self.ucl),
            "remote get-url": "https://github.com/grzegorz2047/ucl.git",
            "rev-parse --verify": self.sha,
            "cat-file -e": "",
            "status --porcelain=v1": "",
            f"for-each-ref --contains={self.sha}": self.sha,
        }
        self.commands = []
        self.patcher = patch.object(cloud.subprocess, "run", side_effect=self.fake_run)
        self.patcher.start()
        self.addCleanup(self.patcher.stop)

    def fake_run(self, cmd, **kwargs):
        self.assertIs(kwargs["shell"], False)
        self.assertEqual(kwargs["env"]["GIT_OPTIONAL_LOCKS"], "0")
        self.assertNotIn("GIT_DIR", kwargs["env"])
        self.assertNotIn("GH_DEBUG", kwargs["env"])
        self.assertEqual(kwargs["env"]["GH_HOST"], "github.com")
        self.commands.append(cmd)
        if cmd[0] == "git":
            self.assertEqual(kwargs["cwd"], self.ucl)
            answer = self.answers[" ".join(cmd[1:3])]
        else:
            self.assertEqual(cmd[0], "gh")
            self.assertEqual(kwargs["cwd"], cloud.ROOT)
            answer = "job-123" if cmd[1] == "run" else "confidential"
        return subprocess.CompletedProcess(cmd, 0, stdout=answer, stderr="confidential")

    def invoke(self, *args):
        self.commands.clear()
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            rc = cloud.main(list(args))
        self.assertNotIn("confidential", output.getvalue())
        return rc, output.getvalue()

    def test_preview_never_needs_gh(self):
        rc, output = self.invoke()
        self.assertEqual(rc, 0)
        self.assertIn(self.sha, output)
        self.assertIn("check", output)
        self.assertIn("t-d3d12x-vram", output)
        self.assertTrue(all(c[0] == "git" for c in self.commands))

    def test_submit_only_pinned_inputs(self):
        self.ucl = (Path.cwd() / "a checkout with spaces").resolve()
        self.answers["rev-parse --show-toplevel"] = str(self.ucl)
        self.answers["remote get-url"] = "git@github.com:grzegorz2047/ucl.git"
        with patch.dict("os.environ", {"GIT_DIR": "elsewhere", "GH_DEBUG": "api"}):
            rc, _ = self.invoke("--ucl", str(self.ucl), "--mode", "test",
                                "--shard", "t-core-host", "--submit")
        self.assertEqual(rc, 0)
        self.assertEqual([c for c in self.commands if c[0] == "gh"], [[
            "gh", "workflow", "run", "ps5-ide.yml", "--repo", "grzegorz2047/TrinityXSX",
            "-f", f"ucl_sha={self.sha}", "-f", "mode=test", "-f", "shard=t-core-host",
        ]])
        status = next(c for c in self.commands if c[1] == "status")
        self.assertIn("--untracked-files=normal", status)
        self.assertIn("--ignore-submodules=none", status)

    def test_bad_checkout_fails_before_network(self):
        for check, value in (
            ("rev-parse --show-toplevel", str(self.ucl.parent)),
            ("remote get-url", "https://github.com/grzegorz2047/xcl.git"),
            ("remote get-url", "https://github.com.example.com/grzegorz2047/ucl"),
            ("rev-parse --verify", "abcd"),
            ("status --porcelain=v1", "?? confidential"),
            ("status --porcelain=v1", "M  confidential"),
            (f"for-each-ref --contains={self.sha}", ""),
        ):
            with self.subTest(check=check), patch.dict(self.answers, {check: value}):
                self.assertEqual(self.invoke("--submit")[0], 1)
                self.assertTrue(all(c[0] == "git" for c in self.commands))

    def test_list_does_not_visit_source_or_fetch_logs(self):
        rc, output = self.invoke("--list")
        self.assertEqual(rc, 0)
        self.assertIn("job-123", output)
        self.assertEqual(len(self.commands), 1)
        cmd = self.commands[0]
        self.assertEqual(cmd[:3], ["gh", "run", "list"])
        self.assertEqual(cmd[cmd.index("--json") + 1], "databaseId,createdAt,status,conclusion,url")
        self.assertIn("ps5-ide.yml", cmd)

    def test_no_accidental_dispatch(self):
        for args in (["--sub"], ["--list", "--submit"], ["--mode", "push"], ["--shard", "other"]):
            with self.subTest(args=args), self.assertRaises(SystemExit):
                self.invoke(*args)
            self.assertEqual(self.commands, [])

    def test_cli_failure_is_redacted(self):
        with patch.object(cloud.subprocess, "run", return_value=subprocess.CompletedProcess(
                ["gh"], 1, stdout="confidential", stderr="confidential")):
            self.assertEqual(self.invoke("--list")[0], 1)


if __name__ == "__main__":
    unittest.main()
