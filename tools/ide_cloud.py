# SPDX-License-Identifier: MIT
"""Preview a UCL build locally. Only --submit and --list contact GitHub."""

import argparse
import os
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
REPO = "grzegorz2047/TrinityXSX"
WORKFLOW = "ps5-ide.yml"
SHARDS = (
    "t-core-host", "t-d3d12x-sparse", "t-d3d12x-vram", "t-d3d12x-real",
    "t-d3d12x-bind-pso", "t-d3d12x-misc", "t-recomp", "t-dxil",
)


def run(command, cwd):
    # Keep Git pointed at the selected checkout, even inside another Git task.
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k not in ("GH_DEBUG", "GH_REPO")}
    env.update(GIT_OPTIONAL_LOCKS="0", GIT_TERMINAL_PROMPT="0", GH_HOST="github.com",
               GH_PROMPT_DISABLED="1", GH_NO_UPDATE_NOTIFIER="1")
    try:
        result = subprocess.run(command, cwd=cwd, env=env, shell=False, timeout=60,
                                stdin=subprocess.DEVNULL, capture_output=True,
                                encoding="utf-8", errors="replace")
    except (OSError, subprocess.TimeoutExpired):
        raise RuntimeError(f"Cannot run {command[0]}. Check installation and connectivity.") from None
    if result.returncode:
        # Never echo Git diagnostics, remote URLs, file names or build logs.
        if command[0] == "gh":
            raise RuntimeError("GitHub CLI failed. Check authentication and workflow availability.")
        raise RuntimeError("Cannot verify the UCL checkout with Git.")
    return result.stdout.strip()


def source_sha(root, submit):
    def git(*args):
        return run(["git", *args], root)

    if Path(git("rev-parse", "--show-toplevel")).resolve() != root:
        raise RuntimeError("--ucl must point to the root of the UCL checkout.")
    origin = git("remote", "get-url", "origin")
    if not re.fullmatch(r"(?:https://github\.com/|ssh://git@github\.com/|git@github\.com:)"
                        r"grzegorz2047/ucl(?:\.git)?/?", origin, re.ASCII | re.I):
        raise RuntimeError("The UCL origin must be github.com/grzegorz2047/ucl.")
    sha = git("rev-parse", "--verify", "HEAD^{commit}")
    if not re.fullmatch("[0-9a-f]{40}", sha):
        raise RuntimeError("Expected a complete UCL commit SHA.")
    git("cat-file", "-e", f"{sha}:crates/ucl/Cargo.toml")
    if git("status", "--porcelain=v1", "--untracked-files=normal", "--ignore-submodules=none"):
        raise RuntimeError("UCL has local changes. Cloud builds require a clean checkout.")
    if submit and not git("for-each-ref", f"--contains={sha}", "--format=%(objectname)",
                          "refs/remotes/origin/"):
        raise RuntimeError("No local origin tracking ref contains this commit. Check sync first.")
    return sha


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--ucl", type=Path, default=ROOT.parent / "ucl")
    parser.add_argument("--mode", choices=("check", "test", "release"), default="check")
    parser.add_argument("--shard", choices=SHARDS, default="t-d3d12x-vram")
    action = parser.add_mutually_exclusive_group()
    action.add_argument("--submit", action="store_true", help="Request one build on GitHub Actions")
    action.add_argument("--list", action="store_true", help="Show the last ten manual jobs")
    args = parser.parse_args(argv)
    try:
        if args.list:
            print(run(["gh", "run", "list", "--repo", REPO, "--workflow", WORKFLOW,
                       "--event", "workflow_dispatch", "--limit", "10",
                       "--json", "databaseId,createdAt,status,conclusion,url",
                       "--jq", '.[] | [.createdAt, .databaseId, .status, .conclusion, .url] | @tsv'],
                      ROOT) or "No manual UCL jobs found.")
            return 0
        sha = source_sha(args.ucl.resolve(), args.submit)
        if not args.submit:
            print(f"Preview only. {REPO} / {WORKFLOW}  UCL {sha}  {args.mode}  {args.shard}")
            print("Use --submit to request a job. No files will be uploaded.")
            return 0
        run(["gh", "workflow", "run", WORKFLOW, "--repo", REPO,
             "-f", f"ucl_sha={sha}", "-f", f"mode={args.mode}", "-f", f"shard={args.shard}"], ROOT)
        print(f"Requested {args.mode} for UCL {sha}. Use --list to check progress.")
        return 0
    except (OSError, RuntimeError) as error:
        print(str(error) if isinstance(error, RuntimeError) else "Cannot resolve UCL path.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
