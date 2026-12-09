#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
"""Advance one operator-owned bare mirror head under the shared import lock."""

from __future__ import annotations

import argparse
import json
import os
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.git_host_sync_worker import (  # noqa: E402
    REF,
    SHA,
    LocalGit,
    MAX_COMMITS,
    SyncError,
    _absolute_unsymlinked,
    mirror_import_lock,
)


def current_head_locked(mirror: Path, ref: str, git: LocalGit) -> str:
    """Read the exact sole local branch while the caller holds the mirror lock."""
    git.check_capacity(mirror)
    code, _ = git._run(mirror, "check-ref-format", ref)
    if code != 0:
        raise SyncError("ref_missing")
    code, output = git._run(
        mirror, "for-each-ref", "--count=2", "--format=%(refname)",
        "refs/heads",
    )
    if code != 0 or output.splitlines() != [ref]:
        raise SyncError("ref_missing")
    code, output = git._run(
        mirror, "rev-parse", "--verify", "--end-of-options", f"{ref}^{{commit}}",
    )
    if code != 0 or not SHA.fullmatch(output.strip()):
        raise SyncError("ref_missing")
    return output.strip()


def require_empty_head_locked(mirror: Path, ref: str, git: LocalGit) -> None:
    """Require a bare mirror prepared for exactly this first branch."""
    if not REF.fullmatch(ref):
        raise SyncError("ref_missing")
    git.check_capacity(mirror)
    code, _ = git._run(mirror, "check-ref-format", ref)
    if code != 0:
        raise SyncError("ref_missing")
    code, output = git._run(mirror, "symbolic-ref", "HEAD")
    if code != 0 or output.strip() != ref:
        raise SyncError("ref_missing")
    code, output = git._run(mirror, "for-each-ref", "--count=1", "--format=%(refname)")
    if code != 0 or output.strip():
        raise SyncError("ref_missing")


def bootstrap_head_locked(mirror: Path, ref: str, new_sha: str, git: LocalGit) -> bool:
    """Create the first branch with a zero-SHA compare-and-swap under the shared lock."""
    if not SHA.fullmatch(new_sha):
        raise SyncError("commit_missing")
    require_empty_head_locked(mirror, ref, git)
    code, output = git._run(
        mirror, "rev-parse", "--verify", "--end-of-options", f"{new_sha}^{{commit}}",
    )
    if code != 0 or output.strip() != new_sha:
        raise SyncError("commit_missing")
    code, output = git._run(
        mirror, "rev-list", "--count", f"--max-count={MAX_COMMITS + 1}", new_sha,
    )
    if code != 0 or not output.strip().isdigit():
        raise SyncError("git_failed")
    if int(output.strip()) > MAX_COMMITS:
        raise SyncError("capacity_exceeded")
    code, _ = git._run(
        mirror, "-c", "core.hooksPath=/dev/null", "update-ref",
        "--no-deref", ref, new_sha, "0" * 40,
    )
    if code != 0:
        raise SyncError("ref_missing")
    if current_head_locked(mirror, ref, git) != new_sha:
        raise SyncError("ref_missing")
    return True


def advance_head_locked(mirror: Path, ref: str, new_sha: str, git: LocalGit) -> bool:
    """Fast-forward the sole branch while the caller holds the mirror lock."""
    if not REF.fullmatch(ref) or not SHA.fullmatch(new_sha):
        raise SyncError("ref_missing")
    old_sha = current_head_locked(mirror, ref, git)
    code, output = git._run(
        mirror, "rev-parse", "--verify", "--end-of-options",
        f"{new_sha}^{{commit}}",
    )
    if code != 0 or output.strip() != new_sha:
        raise SyncError("commit_missing")
    code, output = git._run(
        mirror, "rev-list", "--count", f"--max-count={MAX_COMMITS + 1}",
        new_sha,
    )
    if code != 0 or not output.strip().isdigit():
        raise SyncError("git_failed")
    if int(output.strip()) > MAX_COMMITS:
        raise SyncError("capacity_exceeded")
    if old_sha == new_sha:
        return False
    code, _ = git._run(
        mirror, "merge-base", "--is-ancestor", old_sha, new_sha,
    )
    if code != 0:
        raise SyncError("not_ancestor" if code == 1 else "git_failed")
    code, _ = git._run(
        mirror, "-c", "core.hooksPath=/dev/null", "update-ref",
        "--no-deref", ref, new_sha, old_sha,
    )
    if code != 0:
        raise SyncError("git_failed")
    return True


def advance_head(mirror: Path, ref: str, new_sha: str) -> bool:
    """Move an existing sole local head only when its commit is an ancestor."""
    if not REF.fullmatch(ref) or not SHA.fullmatch(new_sha):
        raise SyncError("ref_missing")
    mirror = _absolute_unsymlinked(mirror)
    info = mirror.stat()
    if (
        not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_mode & 0o022
    ):
        raise SyncError("mirror_unavailable")

    with mirror_import_lock(mirror):
        return advance_head_locked(mirror, ref, new_sha, LocalGit())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror", required=True, type=Path)
    parser.add_argument("--ref", required=True)
    parser.add_argument("--new-sha", required=True)
    args = parser.parse_args()
    try:
        updated = advance_head(args.mirror, args.ref, args.new_sha)
    except (OSError, SyncError) as exc:
        code = exc.code if isinstance(exc, SyncError) else "mirror_unavailable"
        print(f"Mirror update refused: {code}", file=sys.stderr)
        return 2
    print(json.dumps({"updated": updated}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
