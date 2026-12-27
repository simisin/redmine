# SPDX-License-Identifier: GPL-2.0-or-later
"""Redmine disk files and durable post-commit cleanup on a private POSIX copy."""

from __future__ import annotations

import argparse
import hashlib
import logging
import os
import re
import secrets
import sqlite3
import stat
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from python_catalog import MAX_VALUES, attachment_cleanup_snapshot
from python_core_server import Reader, ServerDatabase, Writer, _open
from python_project_route import _sqlite_file

MAX_UPLOAD = 64 * 1024 * 1024
DISK_NAME = re.compile(r"[0-9]{12,13}_[A-Za-z0-9_.-]{1,50}")
DIRECTORY = re.compile(r"[0-9]{4}/(?:0[1-9]|1[0-2])")
LOG = logging.getLogger(__name__)
MARKER = ".python-attachment-storage"


def _owned(info):
    if info.st_uid != os.geteuid() or info.st_mode & 0o022:
        raise ValueError("Unsafe attachment ownership or mode")
    return info.st_dev, info.st_ino


def _binding(path, root, nonce=None):
    if (root is None or not root.is_absolute() or root == root.parent or root.resolve(strict=True) != root
            or not root.is_dir() or root.stat().st_mode & 0o077):
        raise ValueError("Use a dedicated private attachment directory outside the database")
    if isinstance(path, ServerDatabase):
        socket_dir = path.socket if path.engine == "postgresql" else path.socket.parent
        if root.is_relative_to(socket_dir) or socket_dir.is_relative_to(root):
            raise ValueError("Attachment directory overlaps database socket")
        if not isinstance(nonce, str) or not re.fullmatch("[0-9a-f]{64}", nonce):
            raise ValueError("Invalid database binding")
        return (path.engine, str(path.socket), path.database, nonce, str(root), *_owned(root.stat()))
    if path.is_relative_to(root):
        raise ValueError("Use a dedicated private attachment directory outside the database")
    return (str(path), *_owned(path.stat()), str(root), *_owned(root.stat()))


def _create_schema(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS python_attachment_storage(
            id INTEGER PRIMARY KEY CHECK(id=1), db_path TEXT, db_device INTEGER, db_inode INTEGER,
            root TEXT, device INTEGER, inode INTEGER)
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS python_attachment_removals(
            id INTEGER PRIMARY KEY AUTOINCREMENT, disk_directory TEXT NOT NULL, disk_filename TEXT NOT NULL,
            digest TEXT NOT NULL, filesize INTEGER NOT NULL, device INTEGER NOT NULL, inode INTEGER NOT NULL,
            changed_ns INTEGER NOT NULL, UNIQUE(disk_directory,disk_filename))
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS python_file_notifications(
            id INTEGER PRIMARY KEY, project_id INTEGER NOT NULL, version_id INTEGER,
            author_id INTEGER NOT NULL, attachments TEXT NOT NULL, user_id INTEGER NOT NULL,
            address_id INTEGER NOT NULL, address TEXT NOT NULL, message_id TEXT NOT NULL UNIQUE,
            state TEXT NOT NULL DEFAULT 'pending', created_on TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            sent_on TEXT)
    """)
    db.execute("""
        CREATE INDEX IF NOT EXISTS python_file_notifications_pending ON python_file_notifications(id)
        WHERE state='pending'
    """)


def initialize(path, root):
    _sqlite_file(path)
    binding = _binding(path, root)
    with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("BEGIN IMMEDIATE")
        _create_schema(db)
        inserted = db.execute("INSERT OR IGNORE INTO python_attachment_storage VALUES(1,?,?,?,?,?,?)", binding)
        if inserted.rowcount:
            _write_marker(root, binding)
        _check_binding(db, path, root)
        db.commit()


def _write_marker(root, binding):
    with _directory(root, binding[-2:], "") as parent:
        try:
            fd = os.open(MARKER, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        except FileExistsError:
            # An interrupted initializer may already have written the same binding.
            pass
        else:
            with os.fdopen(fd, "wb") as marker:
                marker.write(_signature(binding))
                marker.flush()
                os.fsync(fd)
            os.fsync(parent)


def bind_server(config: ServerDatabase, root: Path):
    """Bind an offline server once. Never overwrite a pre-existing marker."""
    connection, _ = _open(config)
    with closing(connection):
        db = Reader(connection, config.engine, False)
        row = db.execute("SELECT * FROM python_attachment_storage WHERE id=1").fetchone()
        binding = _binding(config, root, row["nonce"] if row else secrets.token_hex(32))
        if not row:
            with _directory(root, binding[-2:], "") as parent:
                try:
                    os.stat(MARKER, dir_fd=parent, follow_symlinks=False)
                except FileNotFoundError:
                    pass
                else:
                    raise ValueError("Directory is already bound")
            with connection.cursor() as cursor:
                cursor.execute("INSERT INTO python_attachment_storage"
                               "(id,engine,endpoint,db_name,nonce,root,device,inode) VALUES(1,%s,%s,%s,%s,%s,%s,%s)",
                               binding)
            # An interrupted provisioning run can finish the same binding on retry.
            connection.commit()
        elif tuple(row)[1:] != binding:
            raise ValueError("Database is already bound")
        _write_marker(root, binding)
        _check_binding(db, config, root)


def _signature(binding):
    return hashlib.sha256(repr(binding).encode()).hexdigest().encode("ascii")


def _check_binding(db, path, root):
    row = db.execute("SELECT * FROM python_attachment_storage WHERE id=1").fetchone()
    expected = _binding(path, root, row["nonce"] if row and isinstance(path, ServerDatabase) else None)
    if not row or tuple(row)[1:] != expected:
        raise ValueError("Attachment storage does not match this database")
    with _directory(root, expected[-2:], "") as parent:
        fd = os.open(MARKER, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, "rb") as marker:
            _identity(os.fstat(fd))
            if marker.read(65) != _signature(expected):
                raise ValueError("Attachment directory belongs to a different database")
    if isinstance(db, Writer):
        db.storage_verified = True
    return expected[-2:]


@contextmanager
def _directory(root, expected, directory, *, create=False):
    if not isinstance(directory, str) or directory and not DIRECTORY.fullmatch(directory):
        raise ValueError("Invalid attachment directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as stack:
        parent = os.open(root, flags)
        stack.callback(os.close, parent)
        if _owned(os.fstat(parent)) != expected:
            raise ValueError("Storage root changed")
        for part in directory.split("/") if directory else ():
            if create:
                try:
                    os.mkdir(part, 0o700, dir_fd=parent)
                    os.fsync(parent)
                except FileExistsError:
                    pass
            parent = os.open(part, flags, dir_fd=parent)
            stack.callback(os.close, parent)
            _owned(os.fstat(parent))
        yield parent


def _identity(info):
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("Expected a regular attachment file")
    return (*_owned(info), info.st_ctime_ns)


def _inspect(parent, name, size, digest, *, data=None, collect=None):
    if not isinstance(digest, str) or not re.fullmatch("[a-f0-9]{64}", digest):
        raise ValueError("Unsupported attachment metadata")
    identity, actual = _stream(parent, name, size, data=data, collect=collect)
    if actual != digest:
        raise ValueError("Attachment digest or identity changed")
    return identity


def _stream(parent, name, size, *, data=None, collect=None):
    """Stream a stable file. Callers must verify the returned SHA-256 before using collected bytes."""
    if (not isinstance(name, str) or not DISK_NAME.fullmatch(name) or type(size) is not int
            or not 0 <= size <= MAX_UPLOAD):
        raise ValueError("Unsupported attachment metadata")
    identity = _identity(os.stat(name, dir_fd=parent, follow_symlinks=False))
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if info.st_size != size or _identity(info) != identity:
            raise ValueError("Attachment size or identity changed")
        sha = hashlib.sha256()
        offset = 0
        while chunk := stream.read(128 * 1024):
            if offset + len(chunk) > size or data is not None and chunk != data[offset:offset + len(chunk)]:
                raise ValueError("Attachment bytes differ")
            sha.update(chunk)
            if collect is not None:
                collect(offset, chunk)
            offset += len(chunk)
        if (offset != size or _identity(os.fstat(fd)) != identity
                or _identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) != identity):
            raise ValueError("Attachment digest or identity changed")
    return identity, sha.hexdigest()


def _unlink(parent, name, expected):
    if _identity(os.stat(name, dir_fd=parent, follow_symlinks=False)) != expected:
        raise ValueError("Attachment changed before cleanup")
    os.unlink(name, dir_fd=parent)
    os.fsync(parent)


def _referenced(db, name):
    return db.execute("SELECT 1 FROM attachments WHERE disk_filename=? LIMIT 1", (name,)).fetchone()


def clean_one(path, root, job_id=None):
    """Recheck the file under a writer lock. Leave changed files pending for manual review."""
    with attachment_cleanup_snapshot(path) as db:
        expected = _check_binding(db, path, root)
        if job_id is None:
            job = db.execute("SELECT * FROM python_attachment_removals ORDER BY id LIMIT 1").fetchone()
        else:
            job = db.execute("SELECT * FROM python_attachment_removals WHERE id=?", (job_id,)).fetchone()
        if not job:
            return False
        name = job["disk_filename"]
        if not _referenced(db, name):
            with _directory(root, expected, job["disk_directory"]) as parent:
                try:
                    current = _inspect(parent, name, job["filesize"], job["digest"])
                except FileNotFoundError:
                    # A previous attempt may have unlinked the file before the DB commit.
                    os.fsync(parent)
                else:
                    if current != (job["device"], job["inode"], job["changed_ns"]):
                        raise ValueError("Queued attachment changed")
                    _unlink(parent, name, current)
        db.execute("DELETE FROM python_attachment_removals WHERE id=?", (job["id"],))
        return True


def _disk_suffix(filename):
    if re.fullmatch(r"[A-Za-z0-9_.-]{1,50}", filename):
        return filename
    # Match ActiveSupport::Digest for disk naming only. File contents use SHA-256.
    suffix = hashlib.md5(filename.encode(), usedforsecurity=False).hexdigest()
    extension = re.search(r"\.[A-Za-z0-9]{1,17}$", filename)
    return suffix + (extension[0] if extension else "")


class FileChanges:
    """Own new files until commit and drain only this transaction's deletion jobs."""

    def __init__(self, path: Path, root: Path | None):
        self.path = path
        self.root = root
        self.jobs = []
        self.removal_count = 0
        self.created = None

    def __enter__(self):
        return self

    def __exit__(self, kind, error, traceback):
        if kind is not None:
            if self.created:
                self._rollback()
            return
        for job in self.jobs:
            try:
                clean_one(self.path, self.root, job)
            except (OSError, sqlite3.Error, ValueError):
                LOG.warning("Attachment cleanup job %d needs a retry", job)

    def _rollback(self):
        directory, name, identity = self.created
        # The database commit might have succeeded before the caller saw an exception.
        with attachment_cleanup_snapshot(self.path) as db:
            expected = _check_binding(db, self.path, self.root)
            if not _referenced(db, name):
                with _directory(self.root, expected, directory) as parent:
                    _unlink(parent, name, identity)

    def check(self, db):
        return _check_binding(db, self.path, self.root)

    def read_verified(self, db, row, start, stop):
        """Retain only the requested interval and verify the entire file before returning it."""
        expected = self.check(db)
        chunks = []

        def collect(offset, chunk):
            if start < offset + len(chunk) and offset < stop:
                chunks.append(chunk[max(0, start - offset):stop - offset])

        try:
            with _directory(self.root, expected, row["disk_directory"] or "") as parent:
                _inspect(parent, row["disk_filename"], row["filesize"], row["digest"], collect=collect)
        except FileNotFoundError:
            return None
        return chunks

    def inventory(self, db, ids):
        """Verify the distinct files referenced by a batch of attachment IDs."""
        if len(ids) > MAX_VALUES:
            raise ValueError("Too many attachments to verify")
        expected = self.check(db)
        files = {}
        total = 0
        for aid in ids:
            directory, name, size, digest = db.execute("""
                SELECT disk_directory,disk_filename,filesize,digest FROM attachments WHERE id=?
            """, (aid,)).fetchone()
            key = (directory, name, size, digest)
            if key in files:
                continue
            if type(size) is not int or size < 0 or total + size > MAX_UPLOAD:
                raise ValueError("Project attachment verification limit exceeded")
            total += size
            with _directory(self.root, expected, directory or "") as parent:
                files[key] = _inspect(parent, name, size, digest)
        return tuple(files.items())

    def store(self, db, filename, data, digest, now):
        expected = self.check(db)
        duplicate = db.execute("""
            SELECT disk_directory,disk_filename FROM attachments
            WHERE filesize=? AND digest=? ORDER BY id DESC LIMIT 1
        """, (len(data), digest)).fetchone()
        if duplicate:
            directory, name = duplicate
            with _directory(self.root, expected, directory or "") as parent:
                _inspect(parent, name, len(data), digest, data=data)
            return directory, name

        directory = now.strftime("%Y/%m")
        suffix = _disk_suffix(filename)
        stamp = int(now.strftime("%y%m%d%H%M%S"))
        with _directory(self.root, expected, directory, create=True) as parent:
            for offset in range(MAX_VALUES):
                name = f"{stamp + offset:012d}_{suffix}"
                if _referenced(db, name) or db.execute(
                    "SELECT 1 FROM python_attachment_removals WHERE disk_filename=?", (name,),
                ).fetchone():
                    continue
                try:
                    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
                except FileExistsError:
                    continue
                with os.fdopen(fd, "wb", buffering=0) as stream:
                    try:
                        pending = memoryview(data)
                        while pending:
                            written = stream.write(pending)
                            if not written:
                                raise OSError("Incomplete attachment")
                            pending = pending[written:]
                        os.fsync(fd)
                        os.fsync(parent)
                    finally:
                        self.created = directory, name, _identity(os.fstat(fd))
                return directory, name
        raise ValueError("Too many attachment name collisions")

    def remove_container(self, db, model, rid):
        rows = db.execute("""
            SELECT id FROM attachments WHERE container_type=? AND container_id=? ORDER BY id LIMIT ?
        """, (model, rid, MAX_VALUES + 1)).fetchall()
        self.remove(db, [r[0] for r in rows])

    def remove(self, db, ids):
        if not ids:
            return
        self.removal_count += len(ids)
        if self.removal_count > MAX_VALUES:
            raise ValueError("Too many attachment removals")
        expected = self.check(db)
        for aid in ids:
            row = db.execute("""
                SELECT disk_directory,disk_filename,filesize,digest FROM attachments WHERE id=?
            """, (aid,)).fetchone()
            if not row or db.execute("DELETE FROM attachments WHERE id=?", (aid,)).rowcount != 1:
                raise ValueError("Attachment missing during cleanup")
            directory, name, size, digest = row
            if _referenced(db, name):
                continue
            with _directory(self.root, expected, directory or "") as parent:
                identity = _inspect(parent, name, size, digest)
            job = db.execute("""
                INSERT INTO python_attachment_removals
                    (disk_directory,disk_filename,digest,filesize,device,inode,changed_ns)
                VALUES(?,?,?,?,?,?,?)
            """, (directory or "", name, digest, size, *identity)).lastrowid
            self.jobs.append(job)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("init", "clean-next"))
    parser.add_argument("database", type=Path)
    parser.add_argument("files", type=Path)
    args = parser.parse_args()
    if args.command == "init":
        initialize(args.database, args.files)
    else:
        print("Completed" if clean_one(args.database, args.files) else "Empty")
