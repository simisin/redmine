# SPDX-License-Identifier: GPL-2.0-or-later
"""Bounded reads from pre-provisioned local repositories for the system service."""

import os
import re
import stat
import subprocess
import tempfile
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from xml.etree import ElementTree

import git_host_sync_worker as worker
import python_core_git_changesets as changesets
from python_core_git_events import require
from python_core_git_worker_common import stamp


def _run(argv, *, timeout, output_limit, memory_limit=512 * 1024**2, failure_code="git_failed", env=None,
         scratch_limit=0):
    # Never run a Python pre-exec callback in an ASGI thread or inherit service credentials.
    environment = {k: v for k, v in (env or {}).items() if k.startswith("GIT_")}
    environment.update(PATH="/usr/bin:/bin", HOME="/nonexistent", LC_ALL="C.UTF-8", GIT_ATTR_NOSYSTEM="1")
    command = ["/usr/bin/prlimit", f"--as={memory_limit}", "--cpu=20", "--core=0",
               f"--fsize={scratch_limit}", "--", *argv]
    # Subversion diff and blame materialize revisions in temporary files.
    with tempfile.TemporaryDirectory() if scratch_limit else nullcontext() as scratch:
        if scratch:
            environment["TMPDIR"] = scratch
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              cwd="/", env=environment, start_new_session=True) as process:
            return worker.bounded_output(process, timeout, output_limit, failure_code)


class LocalGit(worker.LocalGit):
    def _run(self, mirror, *args, limit=worker.MAX_GIT_BYTES, deadline=None):
        command = [str(worker.GIT), "-c", "protocol.allow=never", f"--git-dir={mirror}", *args]
        code, data = _run(command, timeout=worker._remaining_timeout(deadline, 20), output_limit=limit,
                          env=worker.safe_git_environment())
        return code, data.decode("ascii")


@dataclass(frozen=True)
class Source:
    path: Path
    vendor: str

    @property
    def url(self):
        return str(self.path) if self.vendor == "Git" else self.path.as_uri()

    def validate(self, root):
        if self.vendor == "Git":
            root.validate(self.path)
        else:
            require(self.vendor == "Subversion" and self.path.parent == root.path, 422)
            worker._absolute_unsymlinked(self.path)
            for path, directory in ((self.path, True), (self.path / "db", True), (self.path / "format", False)):
                info = path.lstat()
                require(info.st_uid == root.owner_uid and not info.st_mode & 0o022 and
                        (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)), 422)
        return self.path.lstat()

    def tip(self, deadline):
        if self.vendor == "Git":
            git = LocalGit()
            git.check_capacity(self.path, deadline=deadline)
            code, heads = git._run(self.path, "for-each-ref", "--count=2", "--format=%(refname) %(objectname)",
                                   "refs/heads", deadline=deadline)
            require(code == 0 and len(heads.splitlines()) <= 1, 409)
            if not heads:
                return None
            ref, sha = heads.strip().split(" ")
            require(worker.REF.fullmatch(ref) and worker.SHA.fullmatch(sha), 409)
            return ref, sha
        code, result = _run(["/usr/bin/svnlook", "youngest", str(self.path)],
                            timeout=worker._remaining_timeout(deadline, 10), output_limit=64)
        require(code == 0 and result.strip().isdigit(), 422)
        return int(result)

    def read(self, repo, tip, deadline):
        if self.vendor == "Subversion":
            return _svn_log(self.url, repo["last"], tip, deadline)
        checkpoint = repo["git_host_checkpoint_sha"]
        if tip is None:
            require(not checkpoint and not repo["last"], 409)
            return []
        ref, sha = tip
        LocalGit().verify_push(self.path, ref, sha, repo["git_host_checkpoint_ref"], checkpoint, deadline=deadline)
        return changesets.history(worker, self.path, sha, checkpoint, deadline, runner=_run)


def _svn_log(url, previous, youngest, deadline):
    require(0 <= youngest - previous <= 1000, 409)
    if previous == youngest:
        return []
    command = ["/usr/bin/svn", "log", "--xml", "--verbose", "--non-interactive", "--no-auth-cache",
               "--config-dir", "/nonexistent", "-r", f"{previous + 1}:{youngest}", "--", url + "@"]
    code, raw = _run(command, timeout=worker._remaining_timeout(deadline, 20), output_limit=8 * 1024**2)
    require(code == 0 and b"<!" not in raw, 503)
    log = ElementTree.fromstring(raw)
    require(log.tag == "log" and len(log) == youngest - previous, 503)
    revisions = []
    for number, entry in enumerate(log, previous + 1):
        require(entry.tag == "logentry" and entry.get("revision") == str(number), 503)
        date = datetime.fromisoformat(entry.findtext("date") or "")
        author = entry.findtext("author") or ""
        message = entry.findtext("msg") or ""
        require(date.tzinfo and len(author) <= 255 and len(message.encode()) <= 60 * 1024, 503)
        paths = []
        for node in entry.findall("paths/path"):
            action = node.get("action")
            source = node.get("copyfrom-path")
            revision = node.get("copyfrom-rev")
            require(action in ("A", "D", "M", "R") and node.text and node.text.startswith("/"), 503)
            require((source is None and revision is None) or
                    (source and source.startswith("/") and re.fullmatch(r"[0-9]+", revision or "")), 503)
            paths.append((action, node.text, source, revision))
        revisions.append((str(number), author, date, message, paths))
    return revisions


def save(db, repo, tip, revisions, *, effects=None):
    if not revisions:
        return
    if repo["type"] == "Repository::Git":
        changesets.save(db, repo, revisions, *tip, effects=effects)
        return
    keywords = changesets._keywords(db)
    for number, author, date, message, paths in revisions:
        uid = changesets._author(db, repo["id"], author) if author else None
        cid = db.execute("""INSERT INTO changesets
            (repository_id,revision,committer,committed_on,commit_date,comments,user_id)
            VALUES(?,?,?,?,?,?,?)""", (repo["id"], number, author, stamp(date), date.date().isoformat(),
                                       message, uid)).lastrowid
        db.executemany("INSERT INTO changes(changeset_id,action,path,from_path,from_revision) VALUES(?,?,?,?,?)",
                       [(cid, *path) for path in paths])
        revision = changesets.Revision(number, (), author, date, message, ())
        changesets._link(db, repo, revision, cid, keywords, subversion=True, effects=effects, uid=uid)
