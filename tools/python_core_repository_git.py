# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded reads of immutable Git objects from an operator-controlled bare mirror."""

import io
import subprocess
import time
from pathlib import Path

import git_host_sync_worker as worker
import python_core_file_preview as files
from python_core_projects import ProjectNotFound

MAX_BLOB = 2 * 1024**2
MAX_HISTORY = 100_000
PATCH = ("--no-color", "--no-ext-diff", "--no-textconv", "--no-renames", "--patch")
PAGE = 25


def mirror(mapping, root, repository):
    path = mapping.get(repository.id)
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
        self.checkpoint = checkpoint
        self.verify(revision)

    def verify(self, revision):
        if not worker.SHA.fullmatch(revision) or not worker.SHA.fullmatch(self.checkpoint):
            raise ProjectNotFound
        if revision != self.checkpoint:
            self.run("merge-base", "--is-ancestor", revision, self.checkpoint)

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

    def diff(self, path, rev_to=None):
        if rev_to:
            self.verify(rev_to)
            command = ("diff", *PATCH, rev_to, self.revision)
        else:
            command = ("show", "--format=", "--no-show-signature", "--no-notes", "--root",
                       "--diff-merges=first-parent", *PATCH, self.revision)
        return self.run(*command, "--", *([path] if path else []))

    def history_ids(self):
        data = self.run("rev-list", self.checkpoint, "--", limit=41 * MAX_HISTORY)
        ids = set(data.decode("ascii").splitlines())
        if not ids or not all(worker.SHA.fullmatch(sha) for sha in ids):
            raise ValueError("Invalid checkpoint history")
        return ids

    def annotate(self, path, policy):
        data = self.blob(path)
        if not data or b"\0" in data or len(data) > policy.size:
            return []
        lines = data.removesuffix(b"\n").split(b"\n", files.MAX_LINES)
        if len(lines) > files.MAX_LINES:
            return []
        raw = self.run("blame", "--line-porcelain", "--encoding=UTF-8", "--no-textconv",
                       self.revision, "--", path, limit=8 * 1024**2)
        text = files.decode(data.removesuffix(b"\n"), policy.codecs).split("\n")
        return _annotations(raw, lines, text)


def _annotations(raw, lines, text):
    """Read one porcelain record per source line, discarding all mail fields."""
    stream = io.BytesIO(raw)
    result = []
    for number, source in enumerate(lines, 1):
        fields = stream.readline().split()
        if len(fields) not in (3, 4) or fields[2] != str(number).encode():
            raise ValueError("Invalid annotation position")
        sha = fields[0].decode("ascii")
        if not worker.SHA.fullmatch(sha):
            raise ValueError("Invalid annotation revision")
        author, previous = "", None
        for row in stream:
            if row.startswith(b"\t"):
                if row[1:].removesuffix(b"\n") != source:
                    raise ValueError("Annotation does not match blob")
                break
            if row.startswith(b"author "):
                author = row[7:].strip().decode("utf-8", "replace")
            elif row.startswith(b"previous "):
                parent, _, name = row[9:].removesuffix(b"\n").partition(b" ")
                if worker.SHA.fullmatch(parent.decode("ascii")):
                    previous = (parent.decode("ascii"), name)
        else:
            raise ValueError("Incomplete annotation")
        result.append((sha, author, previous, text[number - 1]))
    if stream.read(1):
        raise ValueError("Trailing annotation data")
    return result
