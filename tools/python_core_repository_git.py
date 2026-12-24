# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded reads of immutable Git objects from an operator-controlled bare mirror."""

import subprocess
import time
from pathlib import Path

import git_host_sync_worker as worker
from python_core_projects import ProjectNotFound

MAX_BLOB = 2 * 1024**2
PAGE = 25


def mirror(registry, root, repository):
    path = worker.read_registry(registry).get(repository.id)
    if path is None or str(path) != repository.url:
        raise ProjectNotFound
    worker.MirrorRoot(root).validate(path)
    info = path.stat()
    return path, info.st_dev, info.st_ino


class Git:
    def __init__(self, path: Path, revision: str, checkpoint: str):
        self.deadline = time.monotonic() + 5
        self.path = path
        self.revision = revision
        if not worker.SHA.fullmatch(revision) or not worker.SHA.fullmatch(checkpoint):
            raise ProjectNotFound
        if revision != checkpoint:
            self.run("merge-base", "--is-ancestor", revision, checkpoint)

    def run(self, *args, limit=1024**2):
        # The application is multi-threaded. Apply limits in prlimit, never in a fork callback.
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise ValueError("Git deadline exceeded")
        env = {k: v for k, v in worker.safe_git_environment().items() if k.startswith("GIT_")}
        env.update(PATH="/usr/bin:/bin", LC_ALL="C", GIT_ATTR_NOSYSTEM="1")
        command = ["/usr/bin/prlimit", "--as=536870912", "--cpu=5", "--core=0", "--fsize=0", "--",
                   str(worker.GIT), "--no-pager", "--literal-pathspecs", "-c", "core.hooksPath=/dev/null",
                   "-c", "core.quotePath=false", f"--git-dir={self.path}", *args]
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, start_new_session=True, cwd="/", env=env) as process:
            code, data = worker.bounded_output(process, remaining, limit, "git_failed")
        if code:
            raise ProjectNotFound
        return data

    def tree(self, path):
        target = self.revision + (":" + path if path else "")
        data = self.run("ls-tree", "-z", "-l", target)
        if data.count(b"\0") > 2000:
            raise ValueError("Directory too large")
        entries = []
        for item in data.split(b"\0"):
            if item:
                meta, name = item.split(b"\t", 1)
                mode, kind, _, size = meta.split()
                entries.append((kind, mode, name, size.decode("ascii")))
        return sorted(entries, key=lambda row: (row[0] != b"tree", row[2]))

    def blob(self, path):
        data = self.run("ls-tree", "-z", self.revision, "--", path)
        if data.count(b"\0") != 1:
            raise ProjectNotFound
        meta, name = data[:-1].split(b"\t", 1)
        _, kind, oid = meta.decode("ascii").split()
        if name != path.encode() or kind != "blob" or not worker.SHA.fullmatch(oid):
            raise ProjectNotFound
        return self.run("cat-file", "blob", oid, limit=MAX_BLOB)

    def revisions(self, path, page):
        data = self.run("rev-list", "--topo-order", f"--skip={(page - 1) * PAGE}",
                        f"--max-count={PAGE + 1}", self.revision, "--", *([path] if path else []))
        ids = data.decode("ascii").splitlines()
        if not all(worker.SHA.fullmatch(sha) for sha in ids):
            raise ValueError("Invalid Git history")
        return ids[:PAGE], len(ids) > PAGE

    def diff(self, path):
        return self.run("show", "--format=", "--no-show-signature", "--no-notes", "--no-color",
                        "--no-ext-diff", "--no-textconv", "--no-renames", "--root", "--diff-merges=first-parent",
                        "--patch", self.revision, "--", *([path] if path else []))
