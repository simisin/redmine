# SPDX-License-Identifier: GPL-2.0-or-later
"""Read a registered local Subversion repository at explicit imported revisions."""

import re
import time
from urllib.parse import quote
from xml.etree import ElementTree

import python_core_file_preview as files
from python_core_git_evidence import Refused
from python_core_projects import ProjectNotFound
from python_core_repository_git import MAX_BLOB, MAX_HISTORY, PAGE, worker
from python_core_sys_sources import Source, _run


def binding(path, root, repository):
    if path is None or path.as_uri() != repository.url:
        raise ProjectNotFound
    try:
        info = Source(path, "Subversion").validate(worker.MirrorRoot(root))
    except Refused as error:
        raise ProjectNotFound from error
    return path, info.st_dev, info.st_ino


class Subversion:
    def __init__(self, path, revision, checkpoint):
        self.deadline = time.monotonic() + 5
        self.path = path
        self.revision = revision
        self.checkpoint = checkpoint
        self.verify(revision)
        youngest = self._run(["/usr/bin/svnlook", "youngest", str(path)], 64)
        if int(youngest) < int(checkpoint):
            raise ProjectNotFound

    def verify(self, revision):
        if not re.fullmatch(r"[1-9][0-9]{0,18}", revision) or int(revision) > int(self.checkpoint):
            raise ProjectNotFound

    def _run(self, command, limit, scratch_limit=0):
        code, data = _run(command, timeout=worker._remaining_timeout(self.deadline, 5), output_limit=limit,
                          scratch_limit=scratch_limit)
        if code:
            raise ProjectNotFound
        return data

    def _svn(self, operation, path, *options, peg=None, limit=1024**2):
        url = self.path.as_uri() + ("/" + quote(path) if path else "")
        return self._run(["/usr/bin/svn", operation, "--non-interactive", "--no-auth-cache",
                          "--config-dir", "/nonexistent", *options, "--", url + "@" + (peg or self.revision)],
                         limit, MAX_BLOB if operation in ("blame", "diff") else 0)

    def _xml(self, operation, path, *options, limit=1024**2):
        data = self._svn(operation, path, "--xml", *options, limit=limit)
        if b"<!" in data:
            raise ValueError("Unexpected Subversion XML")
        try:
            return ElementTree.fromstring(data)
        except ElementTree.ParseError as error:
            raise ValueError("Invalid Subversion XML") from error

    def tree(self, path):
        # svn list also succeeds on a file, returning the file as its own child.
        if path and self._svn("info", path, "--show-item", "kind", "-r", self.revision, limit=32).strip() != b"dir":
            raise ProjectNotFound
        root = self._xml("list", path, "-r", self.revision)
        entries = []
        for row in root.findall("list/entry"):
            name = row.findtext("name")
            kind = {"dir": b"tree", "file": b"blob"}.get(row.get("kind"))
            if not name or "/" in name or not kind or len(entries) >= 2000:
                raise ValueError("Invalid Subversion directory")
            entries.append((kind, b"", name.encode(), row.findtext("size", "")))
        return sorted(entries, key=lambda entry: (entry[0] != b"tree", entry[2]))

    def blob(self, path):
        return self._run(["/usr/bin/svnlook", "cat", "-r", self.revision, "--", str(self.path), path], MAX_BLOB)

    def revisions(self, path, page):
        start = (page - 1) * PAGE
        if not path:
            top = int(self.revision) - start
            return [str(i) for i in range(top, max(0, top - PAGE), -1)], top > PAGE
        log = self._xml("log", path, "--quiet", "-r", self.revision + ":1",
                        "--limit", str(start + PAGE + 1), limit=8 * 1024**2)
        ids = [entry.get("revision", "") for entry in log.findall("logentry")[start:]]
        for revision in ids:
            self.verify(revision)
        return ids[:PAGE], len(ids) > PAGE

    def history_ids(self):
        if int(self.checkpoint) > MAX_HISTORY:
            raise ValueError("Subversion history too large")
        return {str(i) for i in range(1, int(self.checkpoint) + 1)}

    def diff(self, path, rev_to=None):
        if rev_to:
            self.verify(rev_to)
        base = rev_to or str(int(self.revision) - 1)
        options = ("--internal-diff", "--ignore-properties", "-r", base + ":" + self.revision)
        try:
            return self._svn("diff", path, *options)
        except ProjectNotFound:
            if not path or base == "0":
                raise
            # A deleted path is only addressable at the base revision.
            return self._svn("diff", path, *options, peg=base)

    def annotate(self, path, policy):
        data = self.blob(path)
        if not data or b"\0" in data or len(data) > policy.size:
            return []
        lines = data.removesuffix(b"\n").split(b"\n", files.MAX_LINES)
        if len(lines) > files.MAX_LINES:
            return []
        root = self._xml("blame", path, "-r", "1:" + self.revision, limit=8 * 1024**2)
        rows = root.findall("target/entry")
        if len(rows) != len(lines):
            return []
        text = files.decode(data.removesuffix(b"\n"), policy.codecs).split("\n")
        result = []
        for n, entry in enumerate(rows, 1):
            commit = entry.find("commit")
            if entry.get("line-number") != str(n) or commit is None:
                raise ValueError("Incomplete Subversion annotation")
            revision = commit.get("revision", "")
            self.verify(revision)
            result.append((revision, commit.findtext("author") or "", None, text[n - 1]))
        return result
