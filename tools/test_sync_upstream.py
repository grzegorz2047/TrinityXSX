#!/usr/bin/env python3
"""Unit tests for tools/sync_upstream.py and tools/rebase_patches.py."""

from __future__ import annotations

from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest

from tools.rebase_patches import (
    PatchTarget,
    cmd_abort,
    cmd_finish,
    cmd_start,
    cmd_status,
    verify_target,
)
from tools.sync_upstream import (
    git_env,
    init_clean_git_repo,
    read_pins,
    rebase_patch_series,
    update_pins_file,
    write_refreshed_patches,
)


def _git(repo: Path, *args: str, extra_env: dict[str, str] | None = None) -> str:
    env = git_env()
    if extra_env:
        env.update(extra_env)
    return subprocess.check_output(
        ["git", "-C", str(repo), *args],
        text=True,
        env=env,
    ).strip()


def _commit_file(repo: Path, rel: str, content: str, message: str) -> str:
    target = repo / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    _git(repo, "add", rel)
    _git(repo, "commit", "-q", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


class SyncAndRebaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = TemporaryDirectory(prefix="test-sync-rebase-")
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def _make_upstream_repo(self) -> tuple[Path, str]:
        upstream = self.root / "upstream"
        init_clean_git_repo(upstream)
        base = _commit_file(
            upstream,
            "src/core.txt",
            "line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\nline9\nline10\n",
            "initial commit",
        )
        _commit_file(upstream, "src/feature.txt", "alpha\nbeta\ngamma\n", "add feature")
        base = _git(upstream, "rev-parse", "HEAD")
        return upstream, base

    def _export_patches(self, repo: Path, base: str, out_dir: Path) -> list[Path]:
        out_dir.mkdir(parents=True, exist_ok=True)
        _git(repo, "format-patch", "--no-signature", "--zero-commit", "-N", "-o", str(out_dir), f"{base}..HEAD")
        return sorted(out_dir.glob("*.patch"))

    def test_read_and_update_pins_preserves_comments_and_newlines(self) -> None:
        pins_file = self.root / "pins.env"
        pins_file.write_bytes(
            b"# Header\r\n"
            b"XCL_REV=1111111111111111111111111111111111111111  # main pin\r\n"
            b"DXVK_VERSION=3.1.1\r\n"
        )
        pins = read_pins(pins_file)
        self.assertEqual(pins["XCL_REV"], "1111111111111111111111111111111111111111")
        self.assertEqual(pins["DXVK_VERSION"], "3.1.1")

        changed = update_pins_file(pins_file, {"XCL_REV": "2" * 40, "DXVK_VERSION": "3.2"})
        self.assertTrue(changed)
        raw = pins_file.read_bytes()
        self.assertIn(b"XCL_REV=" + b"2" * 40 + b"  # main pin\r\n", raw)
        self.assertIn(b"DXVK_VERSION=3.2\r\n", raw)
        self.assertFalse(update_pins_file(pins_file, {"DXVK_VERSION": "3.2"}))

    def test_true_3way_rebase_over_65_commits_drops_upstreamed_and_refreshes_context(self) -> None:
        upstream, base_rev = self._make_upstream_repo()

        # Build two patches on top of base_rev:
        # 1) A fix to src/feature.txt that upstream will merge later
        # 2) A patch to the bottom of src/core.txt while upstream edits the top across 65 commits
        dev = self.root / "dev"
        init_clean_git_repo(dev)
        _git(dev, "fetch", "-q", str(upstream), base_rev)
        _git(dev, "checkout", "-q", base_rev)
        _commit_file(dev, "src/feature.txt", "alpha\nbeta-fixed\ngamma\n", "Fix beta in feature")
        _commit_file(
            dev,
            "src/core.txt",
            "line1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\nline9\nline10-trinity\n",
            "Add Trinity hook at bottom",
        )
        patch_dir = self.root / "patches"
        patches = self._export_patches(dev, base_rev, patch_dir)
        self.assertEqual(len(patches), 2)

        # Advance upstream by 65 commits (> old --depth 50 limit!), including the exact same feature fix
        # and shifting line numbers at the top of src/core.txt.
        _commit_file(upstream, "src/feature.txt", "alpha\nbeta-fixed\ngamma\n", "upstream: fix beta")
        header_lines = []
        for i in range(64):
            header_lines.append(f"upstream-header-{i}")
            _commit_file(
                upstream,
                "src/core.txt",
                "\n".join(header_lines) + "\nline1\nline2\nline3\nline4\nline5\nline6\nline7\nline8\nline9\nline10\n",
                f"upstream commit {i}",
            )
        new_rev = _git(upstream, "rev-parse", "HEAD")

        work = self.root / "work-rebase"
        init_clean_git_repo(work)
        _git(work, "fetch", "-q", str(upstream), base_rev, new_rev)

        ok, dropped, detail, refreshed = rebase_patch_series(
            work, base_rev, new_rev, patches, use_git_am=True, target_hint="xcl"
        )
        self.assertTrue(ok, detail)
        self.assertEqual(len(dropped), 1)
        self.assertIn("Fix-beta", dropped[0])
        self.assertEqual(len(refreshed), 1)
        self.assertIn("refreshed", detail)

        self.assertTrue(write_refreshed_patches(patch_dir, refreshed))
        self.assertEqual(len(list(patch_dir.glob("*.patch"))), 1)

    def test_rebase_reports_conflict_and_overlay_collisions(self) -> None:
        upstream, base_rev = self._make_upstream_repo()
        dev = self.root / "dev-conflict"
        init_clean_git_repo(dev)
        _git(dev, "fetch", "-q", str(upstream), base_rev)
        _git(dev, "checkout", "-q", base_rev)
        _commit_file(dev, "src/feature.txt", "alpha\nbeta-trinity\ngamma\n", "Change beta for Trinity")
        patch_dir = self.root / "patches-conflict"
        patches = self._export_patches(dev, base_rev, patch_dir)

        new_rev = _commit_file(upstream, "src/feature.txt", "alpha\nbeta-upstream\ngamma\n", "Upstream beta rewrite")

        work = self.root / "work-conflict"
        init_clean_git_repo(work)
        _git(work, "fetch", "-q", str(upstream), base_rev, new_rev)
        ok, _, detail, _ = rebase_patch_series(
            work, base_rev, new_rev, patches, use_git_am=False, target_hint="prospero-win"
        )
        self.assertFalse(ok)
        self.assertIn("src/feature.txt", detail)
        self.assertIn("rebase_patches.py start prospero-win", detail)

        # Overlay collision check
        overlay = self.root / "overlay"
        (overlay / "src").mkdir(parents=True)
        (overlay / "src/feature.txt").write_text("overlay copy\n", encoding="utf-8")
        ok2, _, detail2, _ = rebase_patch_series(
            work, base_rev, new_rev, patches, use_git_am=False, target_hint="prospero-win", overlay_dir=overlay
        )
        self.assertFalse(ok2)
        self.assertIn("Overlay collision", detail2)
        self.assertIn("src/feature.txt", detail2)

    def test_rebase_patches_full_conflict_rerere_finish_and_verify_flow(self) -> None:
        upstream, base_rev = self._make_upstream_repo()
        dev = self.root / "dev-flow"
        init_clean_git_repo(dev)
        _git(dev, "fetch", "-q", str(upstream), base_rev)
        _git(dev, "checkout", "-q", base_rev)
        _commit_file(dev, "src/feature.txt", "alpha\nbeta-trinity\ngamma\n", "Trinity beta tweak")
        patch_dir = self.root / "patches-flow"
        self._export_patches(dev, base_rev, patch_dir)

        overlay = self.root / "overlay-flow"
        (overlay / "src").mkdir(parents=True)
        (overlay / "src/trinity_extra.c").write_text("int trinity_extra(void) { return 42; }\n", encoding="utf-8")

        new_rev = _commit_file(upstream, "src/feature.txt", "alpha\nbeta-upstream\ngamma\n", "Upstream beta change")

        pins_file = self.root / "pins.env"
        pins_file.write_text(f"PW_REPO={upstream}\nPW_REV={base_rev}\n", encoding="utf-8")
        target = PatchTarget(
            name="prospero-win",
            repo_key="PW_REPO",
            rev_key="PW_REV",
            patch_dir=patch_dir,
            use_git_am=False,
            overlay_dir=overlay,
        )
        work_root = self.root / ".work"

        # 1. Start hits conflict (exit code 1)
        rc = cmd_start(target, rev=new_rev, pins_path=pins_file, work_root=work_root, auto_finish=False, no_pins=False)
        self.assertEqual(rc, 1)
        self.assertEqual(cmd_status(target, work_root=work_root), 1)

        # 2. Resolve conflict manually and continue rebase
        work_dir = work_root / "rebase-prospero-win"
        (work_dir / "src/feature.txt").write_text("alpha\nbeta-upstream-and-trinity\ngamma\n", encoding="utf-8", newline="\n")
        _git(work_dir, "add", "src/feature.txt")
        _git(work_dir, "rebase", "--continue", extra_env={"GIT_EDITOR": "true"})
        self.assertEqual(cmd_status(target, work_root=work_root), 0)

        # 3. Finish exports strictly verified patches, saves rerere cache, and updates pins.env
        rc_fin = cmd_finish(target, pins_path=pins_file, work_root=work_root, no_pins=False, keep_work=False)
        self.assertEqual(rc_fin, 0)
        self.assertEqual(read_pins(pins_file)["PW_REV"], new_rev)
        self.assertFalse(work_dir.exists())
        self.assertTrue((work_root / "rerere" / "prospero-win").is_dir())

        # 4. Strict verify succeeds on the updated pin
        ok, msg = verify_target(target, pins_path=pins_file)
        self.assertTrue(ok, msg)
        self.assertIn("STRICT_OK", msg)
        self.assertIn("1 overlay files", msg)

        # 5. Abort on clean state is a safe no-op
        self.assertEqual(cmd_abort(target, work_root=work_root), 0)

    def test_start_and_finish_without_git_am_keep_descriptions_authors_and_dates(self) -> None:
        upstream, base_rev = self._make_upstream_repo()
        dev = self.root / "dev-headers"
        init_clean_git_repo(dev)
        _git(dev, "fetch", "-q", str(upstream), base_rev)
        _git(dev, "checkout", "-q", base_rev)
        subject = (
            "[input] Keep a subject that is too long for one header line whole "
            "when the series moves to another revision"
        )
        message = self.root / "message.txt"
        message.write_text(
            f"{subject}\n\nFirst paragraph,\non two lines.\n\n# not a comment\n  indented: line\n\n"
            "Co-Authored-By: Someone Else <else@example.com>\n",
            encoding="utf-8", newline="\n",
        )
        _commit_file(dev, "src/feature.txt", "alpha\nbeta-trinity\ngamma\n", "placeholder")
        _git(
            dev, "commit", "-q", "--amend", "--cleanup=verbatim", "-F", str(message),
            "--author=Zażółć Author <author@example.com>", "--date=Mon, 30 Nov 2026 07:02:48 +0100",
        )
        _commit_file(dev, "src/extra.txt", "extra\n", "Add the extra file")
        patch_dir = self.root / "patches-headers"
        described, bare = self._export_patches(dev, base_rev, patch_dir)
        original = described.read_bytes()
        self.assertNotIn(subject.encode(), original, "the subject must be folded for this test")
        # The second patch is a diff without a mail header.
        raw = bare.read_bytes()
        bare.write_bytes(raw[raw.index(b"diff --git "):])

        new_rev = _commit_file(upstream, "src/other.txt", "other\n", "Upstream adds another file")
        pins_file = self.root / "pins.env"
        pins_file.write_text(f"PW_REPO={upstream}\nPW_REV={base_rev}\n", encoding="utf-8")
        target = PatchTarget(
            name="prospero-win", repo_key="PW_REPO", rev_key="PW_REV", patch_dir=patch_dir, use_git_am=False,
        )
        # First on the pinned revision itself, then onto a newer one.
        for rev in (base_rev, new_rev):
            rc = cmd_start(
                target, rev=rev, pins_path=pins_file, work_root=self.root / ".work", auto_finish=True, no_pins=False,
            )
            self.assertEqual(rc, 0)
            self.assertEqual(sorted(p.name for p in patch_dir.glob("*.patch")), [described.name, bare.name])
            self.assertEqual(described.read_bytes(), original)
            self.assertIn(b"\nFrom: TrinityXSX <trinityxsx@localhost>\n", bare.read_bytes())
            self.assertIn(b"\nSubject: [PATCH] Add the extra file\n", bare.read_bytes())


if __name__ == "__main__":
    unittest.main()
