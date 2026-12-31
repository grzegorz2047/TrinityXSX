#!/usr/bin/env python3
"""Track upstream repositories and releases listed in pins.env.

Checks latest upstream commits/releases for:
- grzegorz2047/ucl (patches/ucl/*.patch)
- HansKristian-Work/vkd3d-proton + subprojects/dxil-spirv (patches/vkd3d-proton/*.patch, patches/dxil-spirv/*.patch)
- mpereiraesaa/prospero-win (patches/prospero-win/*.patch + standalone/prospero-win-overlay/)
- mpereiraesaa/PS5-Lapy-JB-Daemon (pinned commit)
- doitsujin/dxvk (GitHub release tarball + SHA-256)
- microsoft/DirectXShaderCompiler (GitHub release zip + SHA-256)
- ps5-payload-dev/sdk (GitHub release zip + SHA-256; opt-in for --apply)
- wine-mono/wine-mono (GitHub release tar.xz + SHA-256)
- Opus (downloads.xiph.org release tar.gz + SHA-256)
- dscharrer/innoextract (pinned commit)
- mpereiraesaa/ps5-native-app-boilerplate (pinned commit; opt-in for --apply)
- SvenGDK/UFS2Tool (pinned commit)

Modes:
  python tools/sync_upstream.py --check               # dry-run check & report
  python tools/sync_upstream.py --apply               # update pins.env & refresh patches for clean updates
  python tools/sync_upstream.py --apply --report out.md --json out.json
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
import urllib.request


ROOT = Path(__file__).resolve().parent.parent
PINS_PATH = ROOT / "pins.env"
PROSPERO_WIN_OVERLAY_DIR = ROOT / "standalone" / "prospero-win-overlay"
# xiph.org publishes every Opus release here; GitHub's release list stopped at 1.5.2.
OPUS_RELEASES_URL = "https://downloads.xiph.org/releases/opus/"

ALL_TARGETS = (
    "ucl",
    "vkd3d",
    "dxvk",
    "dxc",
    "prospero-win",
    "lapy",
    "ps5-sdk",
    "wine-mono",
    "opus",
    "innoextract",
    "boilerplate",
    "ufs2tool",
)

# Targets whose ABI/toolchain upgrades require explicit human sign-off before auto-PRs bump them.
SENSITIVE_TARGETS = frozenset({"ps5-sdk", "boilerplate"})

GIT_IDENTITY_ENV = {
    "GIT_COMMITTER_NAME": "TrinityXSX",
    "GIT_COMMITTER_EMAIL": "trinityxsx@localhost",
    "GIT_AUTHOR_NAME": "TrinityXSX",
    "GIT_AUTHOR_EMAIL": "trinityxsx@localhost",
}


@dataclass
class RepoResult:
    name: str
    old_rev: str
    new_rev: str
    status: str  # up-to-date | updated | available | conflict | error
    detail: str = ""
    dropped_patches: list[str] = field(default_factory=list)
    extra_updates: dict[str, str] = field(default_factory=dict)
    refreshed_patch_dir: Path | None = None
    refreshed_patches: list[tuple[str, bytes]] = field(default_factory=list)


def git_env() -> dict[str, str]:
    env = dict(os.environ)
    env.update(GIT_IDENTITY_ENV)
    env.setdefault("GIT_TERMINAL_PROMPT", "0")
    return env


def init_clean_git_repo(repo_dir: Path) -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(repo_dir)], check=True, env=git_env())
    # Never let host core.autocrlf corrupt patch bytes on Windows.
    subprocess.run(["git", "-C", str(repo_dir), "config", "core.autocrlf", "false"], check=True, env=git_env())
    subprocess.run(["git", "-C", str(repo_dir), "config", "core.safecrlf", "false"], check=True, env=git_env())
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.name", "TrinityXSX"], check=True, env=git_env())
    subprocess.run(["git", "-C", str(repo_dir), "config", "user.email", "trinityxsx@localhost"], check=True, env=git_env())


def fetch_commits_with_history(repo_dir: Path, repo_url: str, revs: list[str]) -> None:
    """Fetch commits preserving commit history so git rebase has a true merge base.

    Uses `--filter=blob:none` when supported by the remote (fast even across 1000+
    commits), falling back to a regular fetch for local paths or servers without
    partial clone support.
    """
    unique_revs = list(dict.fromkeys(r for r in revs if r))
    if not unique_revs:
        return
    env = git_env()
    # Check if already present locally
    missing = [
        r for r in unique_revs
        if subprocess.run(
            ["git", "-C", str(repo_dir), "cat-file", "-e", f"{r}^{{commit}}"],
            capture_output=True, env=env,
        ).returncode != 0
    ]
    if not missing:
        return

    # Prefer blobless fetch for HTTP/HTTPS/SSH remotes so 3-way rebase always has the
    # full commit graph between old_rev and new_rev without downloading unrelated blobs.
    if repo_url.startswith(("http://", "https://", "ssh://", "git://")):
        res = subprocess.run(
            ["git", "-C", str(repo_dir), "fetch", "-q", "--filter=blob:none", repo_url, *missing],
            capture_output=True, text=True, env=env,
        )
        if res.returncode == 0:
            return

    subprocess.run(
        ["git", "-C", str(repo_dir), "fetch", "-q", repo_url, *missing],
        check=True, env=env,
    )


def read_pins(path: Path = PINS_PATH) -> dict[str, str]:
    pins: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, raw_val = stripped.split("=", 1)
        val = raw_val.split("#", 1)[0].strip()
        pins[key.strip()] = val
    return pins


def update_pins_file(path: Path, updates: dict[str, str]) -> bool:
    if not updates:
        return False
    with path.open("r", encoding="utf-8", newline="") as inp:
        lines = inp.read().splitlines(keepends=True)
    changed = False
    new_lines: list[str] = []
    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                after_eq = line.split("=", 1)[1]
                comment = ""
                if "#" in after_eq:
                    idx = after_eq.index("#")
                    comment = "  " + after_eq[idx:].rstrip("\r\n")
                newline = "\r\n" if line.endswith("\r\n") else "\n"
                replacement = f"{key}={updates[key]}{comment}{newline}"
                if replacement != line:
                    changed = True
                new_lines.append(replacement)
                continue
        new_lines.append(line)
    if changed:
        with path.open("w", encoding="utf-8", newline="") as out:
            out.write("".join(new_lines))
    return changed


def github_api_json(url: str) -> dict:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "TrinityXSX-upstream-sync"}
    token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "TrinityXSX-upstream-sync"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def version_key(version: str) -> tuple[int, ...]:
    """Order dotted release numbers as numbers: 1.10 is newer than 1.9."""
    return tuple(int(part) for part in version.split("."))


def sha256_url(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "TrinityXSX-upstream-sync"})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=120) as resp:
        while chunk := resp.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def git_ls_remote_head(repo_url: str, ref: str = "HEAD") -> str:
    out = subprocess.check_output(["git", "ls-remote", repo_url, ref], text=True, timeout=30).strip()
    if not out:
        raise RuntimeError(f"git ls-remote returned empty for {repo_url} {ref}")
    return out.splitlines()[0].split()[0]


def patch_subject(patch_path: Path) -> str:
    """Extract a readable commit subject from a patch file or its filename."""
    for line in patch_path.read_text(encoding="utf-8", errors="replace").splitlines()[:30]:
        if line.startswith("Subject:"):
            subj = line[len("Subject:"):].strip()
            subj = re.sub(r"^\[PATCH[^\]]*\]\s*", "", subj)
            if subj:
                return subj
    stem = re.sub(r"^\d+-", "", patch_path.stem)
    return stem.replace("-", " ") or patch_path.name


def apply_patches_as_commits(repo_dir: Path, patches: list[Path], *, use_git_am: bool) -> list[tuple[str, str]]:
    """Apply patch series onto the currently checked-out base revision as commits.

    Returns a list of `(patch_filename, commit_subject)` for each applied patch.
    """
    env = git_env()
    applied: list[tuple[str, str]] = []
    for patch in patches:
        if use_git_am:
            res = subprocess.run(
                ["git", "-C", str(repo_dir), "am", "--whitespace=nowarn", str(patch)],
                capture_output=True, text=True, env=env,
            )
            if res.returncode != 0:
                subprocess.run(["git", "-C", str(repo_dir), "am", "--abort"], capture_output=True, env=env)
                raise RuntimeError(f"Base patch `{patch.name}` failed to apply on pinned rev: {(res.stdout + res.stderr).strip()}")
            subj = subprocess.check_output(
                ["git", "-C", str(repo_dir), "log", "-1", "--format=%s"],
                text=True, env=env,
            ).strip()
            applied.append((patch.name, subj))
        else:
            res = subprocess.run(
                ["git", "-C", str(repo_dir), "apply", "--whitespace=nowarn", str(patch)],
                capture_output=True, text=True, env=env,
            )
            if res.returncode != 0:
                raise RuntimeError(f"Base patch `{patch.name}` failed to apply on pinned rev: {(res.stdout + res.stderr).strip()}")
            subprocess.run(["git", "-C", str(repo_dir), "add", "-A"], check=True, env=env)
            subj = patch_subject(patch)
            subprocess.run(
                ["git", "-C", str(repo_dir), "commit", "-q", "-m", subj],
                check=True, env=env,
            )
            applied.append((patch.name, subj))
    return applied


def check_overlay_collisions(repo_dir: Path, overlay_dir: Path | None) -> list[str]:
    """Return overlay relative paths that already exist in the target upstream commit."""
    if not overlay_dir or not overlay_dir.is_dir():
        return []
    collisions: list[str] = []
    for src in sorted(overlay_dir.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(overlay_dir)
        if (repo_dir / rel).exists():
            collisions.append(rel.as_posix())
    return collisions


def export_and_verify_patches(
    repo_dir: Path,
    base_rev: str,
    *,
    use_git_am: bool,
) -> list[tuple[str, bytes]]:
    """Export `base_rev..HEAD` as normalized patches and strictly verify them from scratch."""
    env = git_env()
    with TemporaryDirectory(prefix="export-verify-") as tmp:
        out_dir = Path(tmp) / "patches"
        out_dir.mkdir()
        subprocess.run(
            [
                "git", "-C", str(repo_dir), "format-patch",
                "--no-signature", "--zero-commit", "-N",
                "-o", str(out_dir), f"{base_rev}..HEAD",
            ],
            check=True, capture_output=True, text=True, env=env,
        )
        exported = sorted(out_dir.glob("*.patch"))
        verify_dir = Path(tmp) / "verify"
        subprocess.run(
            [
                "git", "-c", "core.autocrlf=false", "-C", str(repo_dir),
                "worktree", "add", "--detach", "-q", str(verify_dir), base_rev,
            ],
            check=True, env=env,
        )
        try:
            subprocess.run(["git", "-C", str(verify_dir), "config", "core.autocrlf", "false"], check=True, env=env)
            for p in exported:
                cmd = (
                    ["git", "-C", str(verify_dir), "am", "--whitespace=nowarn", str(p)]
                    if use_git_am
                    else ["git", "-C", str(verify_dir), "apply", "--whitespace=nowarn", str(p)]
                )
                res = subprocess.run(cmd, capture_output=True, text=True, env=env)
                if res.returncode != 0:
                    raise RuntimeError(
                        f"Exported patch `{p.name}` failed strict verification on {base_rev[:10]}: "
                        f"{(res.stdout + res.stderr).strip()}"
                    )
        finally:
            subprocess.run(
                ["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(verify_dir)],
                capture_output=True, env=env,
            )
        return [(p.name, p.read_bytes()) for p in exported]


def write_refreshed_patches(patch_dir: Path, patches: list[tuple[str, bytes]]) -> bool:
    """Atomically replace `patch_dir/*.patch` with verified exported patches. Returns True if changed."""
    patch_dir.mkdir(parents=True, exist_ok=True)
    existing = {p.name: p.read_bytes() for p in sorted(patch_dir.glob("*.patch"))}
    desired = dict(patches)
    if existing == desired:
        return False
    for old_name in existing:
        if old_name not in desired:
            (patch_dir / old_name).unlink()
    for name, data in patches:
        (patch_dir / name).write_bytes(data)
    return True


def rebase_patch_series(
    repo_dir: Path,
    old_rev: str,
    new_rev: str,
    patches: list[Path],
    *,
    use_git_am: bool,
    target_hint: str,
    overlay_dir: Path | None = None,
) -> tuple[bool, list[str], str, list[tuple[str, bytes]]]:
    """Rebase `patches` from `old_rev` onto `new_rev` using a true 3-way git rebase.

    Returns `(ok, dropped_patch_names, detail_message, refreshed_patches)`.
    """
    env = git_env()
    subprocess.run(["git", "-C", str(repo_dir), "checkout", "-q", new_rev], check=True, env=env)
    collisions = check_overlay_collisions(repo_dir, overlay_dir)
    if collisions:
        sample = ", ".join(collisions[:4])
        return False, [], f"Overlay collision on upstream files: {sample}", []

    if not patches:
        return True, [], "no patches to rebase", []

    subprocess.run(["git", "-C", str(repo_dir), "checkout", "-q", old_rev], check=True, env=env)
    applied = apply_patches_as_commits(repo_dir, patches, use_git_am=use_git_am)

    rebase = subprocess.run(
        ["git", "-C", str(repo_dir), "rebase", "--onto", new_rev, old_rev],
        capture_output=True, text=True, env=env,
    )
    if rebase.returncode != 0:
        unmerged = subprocess.run(
            ["git", "-C", str(repo_dir), "diff", "--name-only", "--diff-filter=U"],
            capture_output=True, text=True, env=env,
        ).stdout.strip().splitlines()
        msg_file = repo_dir / ".git" / "rebase-merge" / "message"
        stopped_subj = ""
        if msg_file.is_file():
            first_line = msg_file.read_text(encoding="utf-8", errors="replace").splitlines()
            stopped_subj = first_line[0].strip() if first_line else ""
        subprocess.run(["git", "-C", str(repo_dir), "rebase", "--abort"], capture_output=True, env=env)
        files_str = f" ({', '.join(unmerged[:4])})" if unmerged else ""
        patch_label = stopped_subj or "patch series"
        return (
            False,
            [],
            f"Conflict in `{patch_label}`{files_str} — run `python tools/rebase_patches.py start {target_hint}`",
            [],
        )

    remaining_subjects = set(
        subprocess.check_output(
            ["git", "-C", str(repo_dir), "log", "--format=%s", f"{new_rev}..HEAD"],
            text=True, env=env,
        ).splitlines()
    )
    dropped = [name for name, subj in applied if subj not in remaining_subjects]
    refreshed = export_and_verify_patches(repo_dir, new_rev, use_git_am=use_git_am)

    # Check whether the old patch files still apply cleanly without refresh (for reporting).
    needs_refresh = bool(dropped)
    if not needs_refresh:
        with TemporaryDirectory(prefix="strict-check-") as tmp:
            strict_dir = Path(tmp) / "strict"
            subprocess.run(
                [
                    "git", "-c", "core.autocrlf=false", "-C", str(repo_dir),
                    "worktree", "add", "--detach", "-q", str(strict_dir), new_rev,
                ],
                check=True, env=env,
            )
            try:
                subprocess.run(["git", "-C", str(strict_dir), "config", "core.autocrlf", "false"], check=True, env=env)
                for p in patches:
                    res = subprocess.run(
                        ["git", "-C", str(strict_dir), "apply", "--whitespace=nowarn", str(p)],
                        capture_output=True, text=True, env=env,
                    )
                    if res.returncode != 0:
                        needs_refresh = True
                        break
            finally:
                subprocess.run(
                    ["git", "-C", str(repo_dir), "worktree", "remove", "--force", str(strict_dir)],
                    capture_output=True, env=env,
                )

    if needs_refresh:
        detail = f"rebased cleanly ({len(refreshed)} patches; context refreshed)"
    else:
        detail = f"all {len(patches)} patches applied cleanly without context drift"
    return True, dropped, detail, (refreshed if needs_refresh else [])


def _is_git_ancestor(repo_dir: Path, ancestor: str, descendant: str) -> bool:
    return (
        subprocess.run(
            ["git", "-C", str(repo_dir), "merge-base", "--is-ancestor", ancestor, descendant],
            capture_output=True,
            env=git_env(),
        ).returncode
        == 0
    )


def resolve_submodule_override(
    sub_dir: Path,
    sub_rev: str,
    old_submodule_rev: str | None,
    submodule_pin_key: str | None,
    submodule_rel: str,
) -> tuple[str, str | None, str | None, str | None]:
    """Resolve a submodule's recorded gitlink (`sub_rev`) against an existing pin (`old_submodule_rev`).

    Returns `(effective_rev, pin_update, note, conflict_msg)`:
    - Equal pin: no update, no note.
    - Explicit override ahead of `sub_rev` (`sub_rev` is an ancestor of `old_submodule_rev`):
      checks out `old_submodule_rev` to verify it resolves cleanly, keeps the pin unchanged, and
      logs a note so weekly sync never silently downgrades an intentional override.
    - Parent caught up / fast-forwarded (`old_submodule_rev` is an ancestor of `sub_rev`):
      advances the pin to `sub_rev`.
    - Diverged histories: fails closed with `conflict_msg`.
    """
    if not old_submodule_rev:
        return sub_rev, (sub_rev if submodule_pin_key else None), None, None
    if sub_rev == old_submodule_rev:
        return sub_rev, None, None, None

    key = submodule_pin_key or submodule_rel
    if subprocess.run(
        ["git", "-C", str(sub_dir), "cat-file", "-e", f"{old_submodule_rev}^{{commit}}"],
        capture_output=True,
        env=git_env(),
    ).returncode != 0 or subprocess.run(
        ["git", "-C", str(sub_dir), "cat-file", "-e", f"{sub_rev}^{{commit}}"],
        capture_output=True,
        env=git_env(),
    ).returncode != 0:
        sub_url = subprocess.check_output(
            ["git", "-C", str(sub_dir), "remote", "get-url", "origin"], text=True, env=git_env()
        ).strip()
        fetch_commits_with_history(sub_dir, sub_url, [old_submodule_rev, sub_rev])

    if _is_git_ancestor(sub_dir, sub_rev, old_submodule_rev):
        subprocess.run(
            ["git", "-C", str(sub_dir), "checkout", "-q", old_submodule_rev],
            check=True,
            env=git_env(),
        )
        note = (
            f"kept explicit {key} override {old_submodule_rev[:10]} "
            f"(ahead of {submodule_rel} {sub_rev[:10]})"
        )
        return old_submodule_rev, None, note, None

    if _is_git_ancestor(sub_dir, old_submodule_rev, sub_rev):
        return sub_rev, (sub_rev if submodule_pin_key else None), None, None

    conflict = (
        f"{submodule_rel}: explicit {key} override {old_submodule_rev[:10]} "
        f"diverged from submodule {sub_rev[:10]}"
    )
    return old_submodule_rev, None, None, conflict


def check_patched_git_repo(
    name: str,
    repo_url: str,
    old_rev: str,
    patch_dir: Path,
    *,
    use_git_am: bool = True,
    target_hint: str | None = None,
    overlay_dir: Path | None = None,
    submodule_rel: str | None = None,
    submodule_patch_dir: Path | None = None,
    submodule_pin_key: str | None = None,
    old_submodule_rev: str | None = None,
) -> RepoResult:
    try:
        new_rev = git_ls_remote_head(repo_url, "HEAD")
    except Exception as exc:
        return RepoResult(name, old_rev, old_rev, "error", f"fetch failed: {exc}")

    if new_rev == old_rev:
        return RepoResult(name, old_rev, new_rev, "up-to-date", "already at upstream HEAD")

    patches = sorted(patch_dir.glob("*.patch")) if patch_dir.is_dir() else []
    sub_patches = sorted(submodule_patch_dir.glob("*.patch")) if submodule_patch_dir and submodule_patch_dir.is_dir() else []

    with TemporaryDirectory(prefix=f"sync-{name}-") as tmp:
        repo_dir = Path(tmp) / name
        try:
            init_clean_git_repo(repo_dir)
            fetch_commits_with_history(repo_dir, repo_url, [old_rev, new_rev])
            extra: dict[str, str] = {}
            sub_note: str | None = None
            if submodule_rel:
                subprocess.run(["git", "-C", str(repo_dir), "checkout", "-q", new_rev], check=True, env=git_env())
                subprocess.run(
                    ["git", "-C", str(repo_dir), "submodule", "update", "-q", "--init", "--depth", "1", submodule_rel],
                    check=True, env=git_env(),
                )
                sub_dir = repo_dir / submodule_rel
                sub_rev = subprocess.check_output(["git", "-C", str(sub_dir), "rev-parse", "HEAD"], text=True).strip()
                effective_sub_rev, sub_pin_update, sub_note, sub_conflict = resolve_submodule_override(
                    sub_dir, sub_rev, old_submodule_rev, submodule_pin_key, submodule_rel,
                )
                if sub_conflict:
                    return RepoResult(name, old_rev, new_rev, "conflict", sub_conflict)
                if submodule_pin_key and sub_pin_update:
                    extra[submodule_pin_key] = sub_pin_update
                if sub_patches and old_submodule_rev and effective_sub_rev != old_submodule_rev:
                    sub_ok, _, sub_msg, _ = rebase_patch_series(
                        sub_dir, old_submodule_rev, effective_sub_rev, sub_patches,
                        use_git_am=True, target_hint="dxil-spirv",
                    )
                    if not sub_ok:
                        return RepoResult(name, old_rev, new_rev, "conflict", f"{submodule_rel}: {sub_msg}")

            ok, dropped, detail, refreshed = rebase_patch_series(
                repo_dir,
                old_rev,
                new_rev,
                patches,
                use_git_am=use_git_am,
                target_hint=target_hint or name,
                overlay_dir=overlay_dir,
            )
            if not ok:
                return RepoResult(name, old_rev, new_rev, "conflict", detail)
            if sub_note:
                detail = f"{detail}; {sub_note}" if detail else sub_note
            return RepoResult(
                name,
                old_rev,
                new_rev,
                "updated",
                detail,
                dropped_patches=dropped,
                extra_updates=extra,
                refreshed_patch_dir=patch_dir if refreshed else None,
                refreshed_patches=refreshed,
            )
        except Exception as exc:
            return RepoResult(name, old_rev, new_rev, "error", str(exc))


def check_simple_git_repo(name: str, pins: dict[str, str], repo_key: str, rev_key: str, *, sensitive: bool = False) -> RepoResult:
    old = pins.get(rev_key, "")
    repo = pins.get(repo_key, "")
    if not old or not repo:
        return RepoResult(name, old, old, "up-to-date", "not pinned")
    try:
        new = git_ls_remote_head(repo, "HEAD")
        if new == old:
            return RepoResult(name, old, new, "up-to-date", "already at upstream HEAD")
        status = "available" if sensitive else "updated"
        detail = "new upstream commit (manual/opt-in bump)" if sensitive else "new upstream commit"
        return RepoResult(name, old, new, status, detail, extra_updates={rev_key: new})
    except Exception as exc:
        return RepoResult(name, old, old, "error", str(exc))


def check_dxvk(pins: dict[str, str]) -> RepoResult:
    old = pins["DXVK_VERSION"]
    try:
        rel = github_api_json("https://api.github.com/repos/doitsujin/dxvk/releases/latest")
        tag = rel["tag_name"]
        new = tag.lstrip("v")
        if new == old:
            return RepoResult("dxvk", old, new, "up-to-date", "latest release")
        asset_name = f"dxvk-{new}.tar.gz"
        url = f"https://github.com/doitsujin/dxvk/releases/download/{tag}/{asset_name}"
        digest = sha256_url(url)
        return RepoResult("dxvk", old, new, "updated", f"release {tag}", extra_updates={"DXVK_VERSION": new, "DXVK_SHA256": digest})
    except Exception as exc:
        return RepoResult("dxvk", old, old, "error", str(exc))


def check_dxc(pins: dict[str, str]) -> RepoResult:
    old_tag = pins["DXC_TAG"]
    try:
        rel = github_api_json("https://api.github.com/repos/microsoft/DirectXShaderCompiler/releases/latest")
        tag = rel["tag_name"]
        if tag == old_tag:
            return RepoResult("dxc", old_tag, tag, "up-to-date", "latest release")
        zip_asset = next(
            (a for a in rel.get("assets", []) if re.fullmatch(r"dxc_\d{4}_\d{2}_\d{2}\.zip", a["name"])),
            None,
        )
        if not zip_asset:
            return RepoResult("dxc", old_tag, tag, "error", f"no dxc_YYYY_MM_DD.zip asset in {tag}")
        digest = sha256_url(zip_asset["browser_download_url"])
        return RepoResult(
            "dxc", old_tag, tag, "updated", f"release {tag} ({zip_asset['name']})",
            extra_updates={"DXC_TAG": tag, "DXC_ZIP": zip_asset["name"], "DXC_SHA256": digest},
        )
    except Exception as exc:
        return RepoResult("dxc", old_tag, old_tag, "error", str(exc))


def check_ps5_sdk(pins: dict[str, str], *, sensitive: bool = True) -> RepoResult:
    old_tag = pins.get("PS5_SDK_TAG", "")
    if not old_tag:
        return RepoResult("ps5-sdk", old_tag, old_tag, "up-to-date", "not pinned")
    try:
        rel = github_api_json("https://api.github.com/repos/ps5-payload-dev/sdk/releases/latest")
        tag = rel["tag_name"]
        if tag == old_tag:
            return RepoResult("ps5-sdk", old_tag, tag, "up-to-date", "latest release")
        asset = next((a for a in rel.get("assets", []) if a["name"] == "ps5-payload-sdk.zip"), None)
        if not asset:
            return RepoResult("ps5-sdk", old_tag, tag, "error", f"no ps5-payload-sdk.zip asset in {tag}")
        digest = sha256_url(asset["browser_download_url"])
        status = "available" if sensitive else "updated"
        detail = f"release {tag} (rebuilds Wine PRXs; use --only ps5-sdk or --include-sensitive)" if sensitive else f"release {tag}"
        return RepoResult(
            "ps5-sdk", old_tag, tag, status, detail,
            extra_updates={"PS5_SDK_TAG": tag, "PS5_SDK_SHA256": digest},
        )
    except Exception as exc:
        return RepoResult("ps5-sdk", old_tag, old_tag, "error", str(exc))


def check_wine_mono(pins: dict[str, str]) -> RepoResult:
    old = pins.get("WINE_MONO_VERSION", "")
    if not old:
        return RepoResult("wine-mono", old, old, "up-to-date", "not pinned")
    try:
        rel = github_api_json("https://api.github.com/repos/wine-mono/wine-mono/releases/latest")
        tag = rel["tag_name"]
        new = tag.removeprefix("wine-mono-")
        if new == old:
            return RepoResult("wine-mono", old, new, "up-to-date", "latest release")
        expected_name = f"wine-mono-{new}-x86.tar.xz"
        asset = next((a for a in rel.get("assets", []) if a["name"] == expected_name), None)
        if not asset:
            return RepoResult("wine-mono", old, new, "error", f"no {expected_name} asset in {tag}")
        digest = sha256_url(asset["browser_download_url"])
        return RepoResult(
            "wine-mono", old, new, "updated", f"release {tag}",
            extra_updates={"WINE_MONO_VERSION": new, "WINE_MONO_SHA256": digest},
        )
    except Exception as exc:
        return RepoResult("wine-mono", old, old, "error", str(exc))


def check_opus(pins: dict[str, str]) -> RepoResult:
    old = pins.get("OPUS_VERSION", "")
    if not old:
        return RepoResult("opus", old, old, "up-to-date", "not pinned")
    try:
        # Final releases only: names such as opus-1.6-rc1.tar.gz do not match.
        listing = fetch_text(OPUS_RELEASES_URL)
        versions = re.findall(r'href="opus-(\d+(?:\.\d+)+)\.tar\.gz"', listing)
        if not versions:
            return RepoResult("opus", old, old, "error", f"no opus-X.Y.Z.tar.gz in {OPUS_RELEASES_URL}")
        new = max(versions, key=version_key)
        if version_key(new) < version_key(old):
            return RepoResult("opus", old, old, "up-to-date", f"pin is newer than the latest listed release {new}")
        if new == old:
            return RepoResult("opus", old, new, "up-to-date", "latest release")
        digest = sha256_url(f"{OPUS_RELEASES_URL}opus-{new}.tar.gz")
        return RepoResult(
            "opus", old, new, "updated", f"release {new}",
            extra_updates={"OPUS_VERSION": new, "OPUS_SHA256": digest},
        )
    except Exception as exc:
        return RepoResult("opus", old, old, "error", str(exc))


def check_prospero_win_release(pins: dict[str, str]) -> RepoResult:
    old_rev = pins.get("PROSPERO_WIN_REV", "")
    old_tag = pins.get("PROSPERO_WIN_TAG", "")
    repo = pins.get("PROSPERO_WIN_REPO", "")
    if not old_rev or not repo:
        return RepoResult("prospero-win", old_rev, old_rev, "up-to-date", "not pinned")
    try:
        rel = github_api_json("https://api.github.com/repos/mpereiraesaa/prospero-win/releases/latest")
        tag = rel["tag_name"]
        if tag == old_tag:
            return RepoResult("prospero-win", old_tag, tag, "up-to-date", f"latest release ({old_rev[:10]})")
        out = subprocess.check_output(["git", "ls-remote", repo, f"refs/tags/{tag}", f"refs/tags/{tag}^{{}}"], text=True, timeout=30)
        lines = [l.split() for l in out.strip().splitlines() if l.strip()]
        peeled = [sha for sha, ref in lines if ref.endswith("^{}")]
        new_rev = peeled[0] if peeled else lines[0][0]
        patch_dir = ROOT / "patches/prospero-win"
        patches = sorted(patch_dir.glob("*.patch"))
        with TemporaryDirectory(prefix="sync-pw-") as tmp:
            repo_dir = Path(tmp) / "prospero-win"
            init_clean_git_repo(repo_dir)
            fetch_commits_with_history(repo_dir, repo, [old_rev, new_rev])
            ok, dropped, detail, refreshed = rebase_patch_series(
                repo_dir,
                old_rev,
                new_rev,
                patches,
                use_git_am=False,
                target_hint="prospero-win",
                overlay_dir=PROSPERO_WIN_OVERLAY_DIR,
            )
            if not ok:
                return RepoResult("prospero-win", f"{old_tag} ({old_rev[:8]})", f"{tag} ({new_rev[:8]})", "conflict", detail)
            extra = {"PROSPERO_WIN_TAG": tag, "PROSPERO_WIN_REV": new_rev}
            zip_asset = next((a for a in rel.get("assets", []) if a["name"].endswith(".zip")), None)
            if zip_asset:
                extra["PROSPERO_WIN_ZIP_SHA256"] = sha256_url(zip_asset["browser_download_url"])
            return RepoResult(
                "prospero-win",
                f"{old_tag} ({old_rev[:8]})",
                f"{tag} ({new_rev[:8]})",
                "updated",
                f"{detail}; rebuild runner/wineserver before cutting standalone .ffpkg",
                dropped_patches=dropped,
                extra_updates=extra,
                refreshed_patch_dir=patch_dir if refreshed else None,
                refreshed_patches=refreshed,
            )
    except Exception as exc:
        return RepoResult("prospero-win", old_tag, old_tag, "error", str(exc))


def render_markdown(results: list[RepoResult], applied: bool) -> str:
    lines = [
        "# Upstream Sync Report",
        "",
        "| Dependency | Current | Upstream | Status | Details |",
        "|---|---|---|---|---|",
    ]
    for r in results:
        old_short = r.old_rev[:10] if len(r.old_rev) == 40 else r.old_rev
        new_short = r.new_rev[:10] if len(r.new_rev) == 40 else r.new_rev
        detail = r.detail
        if r.dropped_patches:
            detail += f" (upstreamed/dropped: {', '.join(r.dropped_patches)})"
        lines.append(f"| `{r.name}` | `{old_short}` | `{new_short}` | **{r.status}** | {detail} |")
    lines.append("")
    if applied:
        lines.append("`pins.env` and rebased patch contexts were updated for all clean (`updated`) entries; conflicting or opt-in entries were kept at their current pins.")
    else:
        lines.append("Dry run (`--check`). Run `python tools/sync_upstream.py --apply` to update `pins.env` and refresh rebased patches.")
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Update pins.env and refresh/drop patches for clean updates")
    parser.add_argument("--check", action="store_true", help="Dry run (default)")
    parser.add_argument("--only", choices=ALL_TARGETS, help="Check a single dependency")
    parser.add_argument(
        "--include-sensitive",
        action="store_true",
        help="Also auto-apply sensitive toolchain bumps (ps5-sdk, boilerplate) when --apply is set",
    )
    parser.add_argument(
        "--no-refresh-patches",
        action="store_true",
        help="Do not rewrite patch files with refreshed context during --apply (only drop upstreamed patches)",
    )
    parser.add_argument("--report", type=Path, help="Write Markdown report to file")
    parser.add_argument("--json", type=Path, dest="json_out", help="Write JSON report to file")
    args = parser.parse_args()

    pins = read_pins(PINS_PATH)
    results: list[RepoResult] = []
    pin_updates: dict[str, str] = {}
    patches_to_drop: list[Path] = []
    patch_refreshes: list[tuple[Path, list[tuple[str, bytes]]]] = []

    def want(name: str) -> bool:
        return args.only is None or args.only == name

    def is_sensitive(name: str) -> bool:
        if args.include_sensitive or args.only == name:
            return False
        return name in SENSITIVE_TARGETS

    if want("ucl"):
        r = check_patched_git_repo(
            "ucl", pins["UCL_REPO"], pins["UCL_REV"], ROOT / "patches/ucl",
            use_git_am=True, target_hint="ucl",
        )
        results.append(r)
        if r.status == "updated":
            pin_updates["UCL_REV"] = r.new_rev
            if r.refreshed_patch_dir and r.refreshed_patches and not args.no_refresh_patches:
                patch_refreshes.append((r.refreshed_patch_dir, r.refreshed_patches))
            else:
                patches_to_drop.extend((ROOT / "patches/ucl" / p) for p in r.dropped_patches)

    if want("vkd3d"):
        r = check_patched_git_repo(
            "vkd3d-proton", pins["VKD3D_REPO"], pins["VKD3D_REV"], ROOT / "patches/vkd3d-proton",
            use_git_am=True,
            target_hint="vkd3d-proton",
            submodule_rel="subprojects/dxil-spirv",
            submodule_patch_dir=ROOT / "patches/dxil-spirv",
            submodule_pin_key="DXIL_SPIRV_REV",
            old_submodule_rev=pins.get("DXIL_SPIRV_REV"),
        )
        results.append(r)
        if r.status == "updated":
            pin_updates["VKD3D_REV"] = r.new_rev
            pin_updates.update(r.extra_updates)
            if r.refreshed_patch_dir and r.refreshed_patches and not args.no_refresh_patches:
                patch_refreshes.append((r.refreshed_patch_dir, r.refreshed_patches))
            else:
                patches_to_drop.extend((ROOT / "patches/vkd3d-proton" / p) for p in r.dropped_patches)

    if want("dxvk"):
        r = check_dxvk(pins)
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("dxc"):
        r = check_dxc(pins)
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("prospero-win"):
        r = check_prospero_win_release(pins)
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)
            if r.refreshed_patch_dir and r.refreshed_patches and not args.no_refresh_patches:
                patch_refreshes.append((r.refreshed_patch_dir, r.refreshed_patches))
            else:
                patches_to_drop.extend((ROOT / "patches/prospero-win" / p) for p in r.dropped_patches)

    if want("lapy"):
        r = check_simple_git_repo("lapy", pins, "LAPY_REPO", "LAPY_REV")
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("ps5-sdk"):
        r = check_ps5_sdk(pins, sensitive=is_sensitive("ps5-sdk"))
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("wine-mono"):
        r = check_wine_mono(pins)
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("opus"):
        r = check_opus(pins)
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("innoextract"):
        r = check_simple_git_repo("innoextract", pins, "INNOEXTRACT_REPO", "INNOEXTRACT_REV")
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("boilerplate"):
        r = check_simple_git_repo("boilerplate", pins, "BOILERPLATE_REPO", "BOILERPLATE_REV", sensitive=is_sensitive("boilerplate"))
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    if want("ufs2tool"):
        r = check_simple_git_repo("ufs2tool", pins, "UFS2TOOL_REPO", "UFS2TOOL_REV")
        results.append(r)
        if r.status == "updated":
            pin_updates.update(r.extra_updates)

    applied = False
    if args.apply and (pin_updates or patches_to_drop or patch_refreshes):
        if update_pins_file(PINS_PATH, pin_updates):
            applied = True
        for patch_dir, refreshed in patch_refreshes:
            if write_refreshed_patches(patch_dir, refreshed):
                applied = True
        for patch_path in patches_to_drop:
            if patch_path.exists():
                patch_path.unlink()
                applied = True

    md = render_markdown(results, applied=applied)
    print(md)
    if args.report:
        args.report.write_text(md, encoding="utf-8")
    if args.json_out:
        serializable = []
        for r in results:
            serializable.append({
                "name": r.name,
                "old_rev": r.old_rev,
                "new_rev": r.new_rev,
                "status": r.status,
                "detail": r.detail,
                "dropped_patches": r.dropped_patches,
                "extra_updates": r.extra_updates,
                "refreshed_patch_count": len(r.refreshed_patches),
            })
        payload = {
            "applied": applied,
            "updated": [r.name for r in results if r.status == "updated"],
            "available": [r.name for r in results if r.status == "available"],
            "conflicts": [r.name for r in results if r.status == "conflict"],
            "errors": [r.name for r in results if r.status == "error"],
            "results": serializable,
        }
        args.json_out.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
