#!/usr/bin/env python3
"""Guided upstream patch rebasing, persistent git rerere, and strict verification.

Makes rebasing TrinityXSX's patch series (xcl, prospero-win, vkd3d-proton, dxil-spirv)
a repeatable 2-step workflow with zero manual git boilerplate:

  1. Start a rebase onto upstream HEAD (or a specific commit/tag):
       python tools/rebase_patches.py start xcl
       python tools/rebase_patches.py start prospero-win --rev v0.4.0

     If all patches rebase cleanly, pass `--auto-finish` (or run `finish` next).
     If a conflict occurs, resolve the listed files inside `.work/rebase-<target>`,
     run `git -C .work/rebase-<target> add <files> && git -C .work/rebase-<target> rebase --continue`,
     and finish with:

  2. Verify from scratch, export refreshed patches, save rerere memory, update pins.env:
       python tools/rebase_patches.py finish xcl

  Other useful commands:
       python tools/rebase_patches.py status xcl
       python tools/rebase_patches.py verify all
       python tools/rebase_patches.py abort xcl
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys

# Support both `python tools/rebase_patches.py` and `import tools.rebase_patches`
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from sync_upstream import (  # noqa: E402
    PINS_PATH,
    PROSPERO_WIN_OVERLAY_DIR,
    ROOT,
    apply_patches_as_commits,
    check_overlay_collisions,
    export_and_verify_patches,
    fetch_commits_with_history,
    git_env,
    git_ls_remote_head,
    init_clean_git_repo,
    read_pins,
    update_pins_file,
    write_refreshed_patches,
)


STATE_FILENAME = ".trinity-rebase.json"


@dataclass(frozen=True)
class PatchTarget:
    name: str
    repo_key: str
    rev_key: str
    patch_dir: Path
    use_git_am: bool
    overlay_dir: Path | None = None
    repo_url_fallback: str | None = None


def default_targets(root: Path = ROOT) -> dict[str, PatchTarget]:
    return {
        "xcl": PatchTarget(
            name="xcl",
            repo_key="XCL_REPO",
            rev_key="XCL_REV",
            patch_dir=root / "patches" / "xcl",
            use_git_am=True,
        ),
        "prospero-win": PatchTarget(
            name="prospero-win",
            repo_key="PROSPERO_WIN_REPO",
            rev_key="PROSPERO_WIN_REV",
            patch_dir=root / "patches" / "prospero-win",
            use_git_am=False,
            overlay_dir=root / "standalone" / "prospero-win-overlay",
        ),
        "vkd3d-proton": PatchTarget(
            name="vkd3d-proton",
            repo_key="VKD3D_REPO",
            rev_key="VKD3D_REV",
            patch_dir=root / "patches" / "vkd3d-proton",
            use_git_am=True,
        ),
        "dxil-spirv": PatchTarget(
            name="dxil-spirv",
            repo_key="DXIL_SPIRV_REPO",
            rev_key="DXIL_SPIRV_REV",
            patch_dir=root / "patches" / "dxil-spirv",
            use_git_am=True,
            repo_url_fallback="https://github.com/HansKristian-Work/dxil-spirv.git",
        ),
    }


def _rmtree_force(path: Path) -> None:
    """Remove a directory tree including Windows read-only .git/objects pack files."""
    if not path.exists():
        return

    def _onexc(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE | stat.S_IREAD)
            func(p)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_onexc)
    else:
        shutil.rmtree(path, onerror=_onexc)


def _copy_tree_contents(src: Path, dst: Path) -> None:
    if not src.is_dir():
        return
    dst.mkdir(parents=True, exist_ok=True)
    for item in src.rglob("*"):
        rel = item.relative_to(src)
        target = dst / rel
        if item.is_dir():
            target.mkdir(parents=True, exist_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item, target)


def _sync_rerere_in(work_dir: Path, rerere_store: Path) -> None:
    env = git_env()
    subprocess.run(["git", "-C", str(work_dir), "config", "rerere.enabled", "true"], check=True, env=env)
    subprocess.run(["git", "-C", str(work_dir), "config", "rerere.autoupdate", "true"], check=True, env=env)
    _copy_tree_contents(rerere_store, work_dir / ".git" / "rr-cache")


def _sync_rerere_out(work_dir: Path, rerere_store: Path) -> None:
    rr_cache = work_dir / ".git" / "rr-cache"
    if rr_cache.is_dir():
        _copy_tree_contents(rr_cache, rerere_store)


def _rebase_in_progress(work_dir: Path) -> bool:
    git_dir = work_dir / ".git"
    return (git_dir / "rebase-merge").exists() or (git_dir / "rebase-apply").exists()


def _resolve_target_rev(repo_url: str, rev_spec: str) -> str:
    if len(rev_spec) == 40 and all(c in "0123456789abcdefABCDEF" for c in rev_spec):
        return rev_spec.lower()
    if rev_spec == "HEAD":
        return git_ls_remote_head(repo_url, "HEAD")
    # Try annotated tag peel first, then lightweight tag / branch / ref
    out = subprocess.check_output(
        ["git", "ls-remote", repo_url, rev_spec, f"refs/tags/{rev_spec}", f"refs/tags/{rev_spec}^{{}}", f"refs/heads/{rev_spec}"],
        text=True, timeout=30,
    ).strip()
    if not out:
        raise RuntimeError(f"Could not resolve `{rev_spec}` in {repo_url}")
    lines = [l.split() for l in out.splitlines() if l.strip()]
    peeled = [sha for sha, ref in lines if ref.endswith("^{}")]
    return peeled[0] if peeled else lines[0][0]


def _print_conflict_guidance(target: PatchTarget, work_dir: Path) -> None:
    env = git_env()
    unmerged = subprocess.run(
        ["git", "-C", str(work_dir), "diff", "--name-only", "--diff-filter=U"],
        capture_output=True, text=True, env=env,
    ).stdout.strip().splitlines()
    msg_file = work_dir / ".git" / "rebase-merge" / "message"
    stopped = msg_file.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip() if msg_file.is_file() else "unknown patch"
    msgnum = (work_dir / ".git" / "rebase-merge" / "msgnum")
    endnum = (work_dir / ".git" / "rebase-merge" / "end")
    progress = ""
    if msgnum.is_file() and endnum.is_file():
        progress = f" ({msgnum.read_text().strip()}/{endnum.read_text().strip()})"

    print(f"\nREBASE_CONFLICT [{target.name}]{progress}: {stopped}")
    if unmerged:
        print("Conflicting files:")
        for f in unmerged:
            print(f"  - {work_dir / f}")
    print("\nNext steps:")
    print(f"  1. Resolve conflict markers in the file(s) above")
    print(f"  2. git -C \"{work_dir}\" add {' '.join(unmerged) if unmerged else '-A'}")
    print(f"  3. git -C \"{work_dir}\" rebase --continue")
    print(f"  4. When rebase finishes: python tools/rebase_patches.py finish {target.name}")


def cmd_start(
    target: PatchTarget,
    *,
    rev: str,
    pins_path: Path,
    work_root: Path,
    auto_finish: bool,
    no_pins: bool,
    repo_override: str | None = None,
) -> int:
    pins = read_pins(pins_path)
    repo_url = repo_override or pins.get(target.repo_key) or target.repo_url_fallback
    if not repo_url:
        raise RuntimeError(f"Missing {target.repo_key} in {pins_path}")
    old_rev = pins.get(target.rev_key, "")
    if not old_rev:
        raise RuntimeError(f"Missing {target.rev_key} in {pins_path}")

    new_rev = _resolve_target_rev(repo_url, rev)
    work_dir = work_root / f"rebase-{target.name}"
    rerere_store = work_root / "rerere" / target.name

    if work_dir.exists():
        if _rebase_in_progress(work_dir):
            print(f"A rebase is already in progress in {work_dir}. Run `status`, `finish`, or `abort` first.", file=sys.stderr)
            return 2
        _rmtree_force(work_dir)

    print(f"==> Initializing {work_dir} ({old_rev[:10]} -> {new_rev[:10]})")
    init_clean_git_repo(work_dir)
    _sync_rerere_in(work_dir, rerere_store)
    fetch_commits_with_history(work_dir, repo_url, [old_rev, new_rev])

    env = git_env()
    # Check overlay collisions against target rev early
    subprocess.run(["git", "-C", str(work_dir), "checkout", "-q", new_rev], check=True, env=env)
    collisions = check_overlay_collisions(work_dir, target.overlay_dir)
    if collisions:
        print(f"ERROR: upstream {new_rev[:10]} now contains files present in {target.overlay_dir}:", file=sys.stderr)
        for c in collisions:
            print(f"  - {c}", file=sys.stderr)
        return 1

    patches = sorted(target.patch_dir.glob("*.patch")) if target.patch_dir.is_dir() else []
    subprocess.run(["git", "-C", str(work_dir), "checkout", "-q", old_rev], check=True, env=env)
    applied = apply_patches_as_commits(work_dir, patches, use_git_am=target.use_git_am)

    state = {
        "target": target.name,
        "repo_url": repo_url,
        "old_rev": old_rev,
        "new_rev": new_rev,
        "use_git_am": target.use_git_am,
        "applied": applied,
    }
    (work_dir / STATE_FILENAME).write_text(json.dumps(state, indent=2) + "\n", encoding="utf-8")

    if not patches:
        subprocess.run(["git", "-C", str(work_dir), "checkout", "-q", new_rev], check=True, env=env)
        print(f"REBASE_CLEAN [{target.name}]: 0 patches")
        if auto_finish:
            return cmd_finish(target, pins_path=pins_path, work_root=work_root, no_pins=no_pins, keep_work=False)
        return 0

    print(f"==> Rebasing {len(patches)} patches from {old_rev[:10]} onto {new_rev[:10]} (git rerere enabled)")
    res = subprocess.run(
        ["git", "-C", str(work_dir), "rebase", "--onto", new_rev, old_rev],
        capture_output=True, text=True, env=env,
    )
    _sync_rerere_out(work_dir, rerere_store)

    if res.returncode != 0:
        _print_conflict_guidance(target, work_dir)
        return 1

    remaining_subjects = set(
        subprocess.check_output(
            ["git", "-C", str(work_dir), "log", "--format=%s", f"{new_rev}..HEAD"],
            text=True, env=env,
        ).splitlines()
    )
    dropped = [name for name, subj in applied if subj not in remaining_subjects]
    print(f"REBASE_CLEAN [{target.name}]: {len(remaining_subjects)}/{len(applied)} patches kept")
    if dropped:
        print(f"  Upstreamed/dropped: {', '.join(dropped)}")
    if auto_finish:
        return cmd_finish(target, pins_path=pins_path, work_root=work_root, no_pins=no_pins, keep_work=False)
    print(f"Run `python tools/rebase_patches.py finish {target.name}` to verify, export patches, and update pins.env.")
    return 0


def cmd_status(target: PatchTarget, *, work_root: Path) -> int:
    work_dir = work_root / f"rebase-{target.name}"
    state_path = work_dir / STATE_FILENAME
    if not state_path.is_file():
        print(f"No active rebase session for `{target.name}` in {work_dir}.")
        return 0
    state = json.loads(state_path.read_text(encoding="utf-8"))
    print(f"Target:   {state['target']}")
    print(f"Range:    {state['old_rev'][:10]} -> {state['new_rev'][:10]}")
    print(f"Work dir: {work_dir}")
    if _rebase_in_progress(work_dir):
        _print_conflict_guidance(target, work_dir)
        return 1
    env = git_env()
    count = subprocess.check_output(
        ["git", "-C", str(work_dir), "rev-list", "--count", f"{state['new_rev']}..HEAD"],
        text=True, env=env,
    ).strip()
    print(f"State:    READY TO FINISH ({count} patches above {state['new_rev'][:10]})")
    print(f"Next:     python tools/rebase_patches.py finish {target.name}")
    return 0


def cmd_finish(
    target: PatchTarget,
    *,
    pins_path: Path,
    work_root: Path,
    no_pins: bool,
    keep_work: bool,
) -> int:
    work_dir = work_root / f"rebase-{target.name}"
    rerere_store = work_root / "rerere" / target.name
    state_path = work_dir / STATE_FILENAME
    if not state_path.is_file():
        print(f"No active rebase session for `{target.name}` in {work_dir}.", file=sys.stderr)
        return 2
    if _rebase_in_progress(work_dir):
        print(f"Rebase is still in progress in {work_dir}. Finish `git rebase --continue` first.", file=sys.stderr)
        _print_conflict_guidance(target, work_dir)
        return 1

    env = git_env()
    dirty = subprocess.check_output(["git", "-C", str(work_dir), "status", "--porcelain"], text=True, env=env)
    # Ignore our own untracked state file
    dirty_lines = [l for l in dirty.splitlines() if not l.endswith(STATE_FILENAME)]
    if dirty_lines:
        print(f"Uncommitted changes in {work_dir}:\n" + "\n".join(dirty_lines), file=sys.stderr)
        return 1

    _sync_rerere_out(work_dir, rerere_store)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    new_rev = state["new_rev"]

    # Check that no exported patch touches an overlay-managed file
    if target.overlay_dir and target.overlay_dir.is_dir():
        overlay_files = {p.relative_to(target.overlay_dir).as_posix() for p in target.overlay_dir.rglob("*") if p.is_file()}
        touched = set(
            subprocess.check_output(
                ["git", "-C", str(work_dir), "diff", "--name-only", f"{new_rev}..HEAD"],
                text=True, env=env,
            ).splitlines()
        )
        overlap = sorted(overlay_files & touched)
        if overlap:
            print(f"ERROR: rebased commits modify overlay-managed files ({', '.join(overlap)}).", file=sys.stderr)
            return 1

    print(f"==> Exporting and strictly verifying patches for {target.name} on {new_rev[:10]}")
    exported = export_and_verify_patches(work_dir, new_rev, use_git_am=target.use_git_am)
    write_refreshed_patches(target.patch_dir, exported)
    if not no_pins:
        update_pins_file(pins_path, {target.rev_key: new_rev})

    print(f"FINISH_OK [{target.name}]: {len(exported)} verified patches written to {target.patch_dir}")
    if not no_pins:
        print(f"  Updated {target.rev_key}={new_rev} in {pins_path}")
    if not keep_work:
        _rmtree_force(work_dir)
    return 0


def cmd_abort(target: PatchTarget, *, work_root: Path) -> int:
    work_dir = work_root / f"rebase-{target.name}"
    if work_dir.exists():
        _sync_rerere_out(work_dir, work_root / "rerere" / target.name)
        _rmtree_force(work_dir)
        print(f"Removed {work_dir} (rerere cache preserved).")
    else:
        print(f"No active rebase workspace for `{target.name}`.")
    return 0


def verify_target(target: PatchTarget, *, pins_path: Path, repo_override: str | None = None) -> tuple[bool, str]:
    """Strictly verify (zero fuzz, zero --3way) that patches apply cleanly to the pinned rev."""
    pins = read_pins(pins_path)
    repo_url = repo_override or pins.get(target.repo_key) or target.repo_url_fallback
    rev = pins.get(target.rev_key, "")
    if not repo_url or not rev:
        return True, "skipped (not pinned)"
    patches = sorted(target.patch_dir.glob("*.patch")) if target.patch_dir.is_dir() else []
    if not patches and not (target.overlay_dir and target.overlay_dir.is_dir()):
        return True, f"0 patches on {rev[:10]}"

    from tempfile import TemporaryDirectory

    env = git_env()
    with TemporaryDirectory(prefix=f"verify-{target.name}-") as tmp:
        repo_dir = Path(tmp) / target.name
        init_clean_git_repo(repo_dir)
        if repo_url.startswith(("http://", "https://", "ssh://", "git://")):
            subprocess.run(["git", "-C", str(repo_dir), "fetch", "-q", "--depth", "1", repo_url, rev], check=True, env=env)
        else:
            subprocess.run(["git", "-C", str(repo_dir), "fetch", "-q", repo_url, rev], check=True, env=env)
        subprocess.run(["git", "-C", str(repo_dir), "checkout", "-q", "FETCH_HEAD"], check=True, env=env)

        collisions = check_overlay_collisions(repo_dir, target.overlay_dir)
        if collisions:
            return False, f"overlay collision with upstream: {', '.join(collisions[:4])}"

        overlay_files: set[str] = set()
        if target.overlay_dir and target.overlay_dir.is_dir():
            for src in sorted(target.overlay_dir.rglob("*")):
                if src.is_file():
                    overlay_files.add(src.relative_to(target.overlay_dir).as_posix())

        for p in patches:
            if overlay_files:
                for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
                    if line.startswith("+++ b/") and line[6:] in overlay_files:
                        return False, f"patch `{p.name}` touches overlay-managed file `{line[6:]}`"
            cmd = (
                ["git", "-C", str(repo_dir), "am", "--whitespace=nowarn", str(p)]
                if target.use_git_am
                else ["git", "-C", str(repo_dir), "apply", "--whitespace=nowarn", str(p)]
            )
            res = subprocess.run(cmd, capture_output=True, text=True, env=env)
            if res.returncode != 0:
                return False, f"patch `{p.name}` failed strict apply on {rev[:10]}: {(res.stdout + res.stderr).strip()}"

        overlay_note = f" + {len(overlay_files)} overlay files" if overlay_files else ""
        return True, f"STRICT_OK: {len(patches)} patches{overlay_note} on {rev[:10]}"


def main(argv: list[str] | None = None) -> int:
    targets = default_targets(ROOT)
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--work-root", type=Path, default=ROOT / ".work", help="Directory for rebase workspaces & rerere cache")
    parser.add_argument("--pins", type=Path, default=PINS_PATH, help="Path to pins.env")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_start = sub.add_parser("start", help="Start a 3-way rebase of a patch series onto a new upstream rev")
    p_start.add_argument("target", choices=tuple(targets.keys()))
    p_start.add_argument("--rev", default="HEAD", help="Target upstream commit/tag/branch (default: HEAD)")
    p_start.add_argument("--auto-finish", action="store_true", help="Export patches & update pins.env automatically if clean")
    p_start.add_argument("--no-pins", action="store_true", help="Do not update pins.env when used with --auto-finish")

    p_status = sub.add_parser("status", help="Show status of an in-progress rebase")
    p_status.add_argument("target", choices=tuple(targets.keys()))

    p_finish = sub.add_parser("finish", help="Verify, export refreshed patches, save rerere, and update pins.env")
    p_finish.add_argument("target", choices=tuple(targets.keys()))
    p_finish.add_argument("--no-pins", action="store_true", help="Export patches without modifying pins.env")
    p_finish.add_argument("--keep-work", action="store_true", help="Keep .work/rebase-<target> directory after export")

    p_abort = sub.add_parser("abort", help="Discard an in-progress rebase workspace (keeps rerere cache)")
    p_abort.add_argument("target", choices=tuple(targets.keys()))

    p_verify = sub.add_parser("verify", help="Strictly verify patches apply cleanly to pinned revisions")
    p_verify.add_argument("target", choices=("all", *targets.keys()), default="all", nargs="?")

    args = parser.parse_args(argv)
    if args.cmd == "start":
        return cmd_start(
            targets[args.target],
            rev=args.rev,
            pins_path=args.pins,
            work_root=args.work_root,
            auto_finish=args.auto_finish,
            no_pins=args.no_pins,
        )
    if args.cmd == "status":
        return cmd_status(targets[args.target], work_root=args.work_root)
    if args.cmd == "finish":
        return cmd_finish(
            targets[args.target],
            pins_path=args.pins,
            work_root=args.work_root,
            no_pins=args.no_pins,
            keep_work=args.keep_work,
        )
    if args.cmd == "abort":
        return cmd_abort(targets[args.target], work_root=args.work_root)
    if args.cmd == "verify":
        chosen = list(targets.values()) if args.target == "all" else [targets[args.target]]
        all_ok = True
        for t in chosen:
            ok, msg = verify_target(t, pins_path=args.pins)
            print(f"[{'OK' if ok else 'FAIL'}] {t.name}: {msg}")
            if not ok:
                all_ok = False
        return 0 if all_ok else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
