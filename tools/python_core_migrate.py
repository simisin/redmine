# SPDX-License-Identifier: GPL-2.0-or-later
"""Copy and verify a stopped SQLite database between Rails and the standalone core."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sqlite3
import stat
import sys
from contextlib import ExitStack, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

import python_core_storage as storage
from python_catalog import _plugin_guard
from python_core_queue_schema import QUEUE_GROUPS
from python_core_twofa import CHALLENGE_LIFETIME, ENROLL_ACTION, SIGN_IN_ACTION
from python_project_route import _sqlite_file

MIGRATIONS = Path(__file__).resolve().parents[1] / "db" / "migrate"
DATABASE = "redmine.sqlite3"
READY = "READY"
REQUIRED = {"schema_migrations", "settings", "users", "tokens", "projects", "issues", "journals",
            "attachments", "versions", "wiki_pages", "wiki_contents", "sqlite_sequence"}
ACTIVE_STORAGE = ("active_storage_blobs", "active_storage_attachments", "active_storage_variant_records")


class CopyError(ValueError):
    """Only constant messages from this exception may appear in the command output."""


def _require(condition, message):
    if not condition:
        raise CopyError(message)


def _private(path):
    info = path.lstat()
    _require(path.is_absolute() and path.resolve(strict=True) == path and stat.S_ISDIR(info.st_mode)
             and info.st_uid == os.geteuid() and not info.st_mode & 0o077,
             "Use canonical, private, process-owned directories.")
    return info.st_dev, info.st_ino


class _Created:
    """Roll back only entries created by this run, in reverse creation order."""

    def __init__(self):
        self.paths = {}

    def track(self, path, info):
        self.paths[path] = info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)

    def mkdir(self, path):
        if path not in self.paths:
            path.mkdir(mode=0o700)
            self.track(path, path.lstat())
        _require(_private(path) == self.paths[path][:2], "Output directory changed.")

    def discard(self):
        for path, expected in reversed(self.paths.items()):
            try:
                if path.resolve(strict=True) != path:
                    continue
                info = path.lstat()
                if (info.st_dev, info.st_ino, stat.S_IFMT(info.st_mode)) != expected:
                    continue
                if stat.S_ISDIR(info.st_mode):
                    path.rmdir()
                elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                    path.unlink()
            except OSError:
                # Preserve unrecognized or busy entries and keep the original failure.
                continue


def _database_stamp(path):
    _private(path.parent)
    info = path.lstat()
    identity = storage._identity(info)
    for suffix in ("-wal", "-shm", "-journal"):
        _require(not os.path.lexists(str(path) + suffix), "Close and checkpoint the offline database first.")
    return identity, info.st_size, info.st_mtime_ns


def _integrity(db):
    _require(db.execute("PRAGMA integrity_check(1)").fetchone() == ("ok",), "SQLite integrity check failed.")
    _require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "Foreign key check failed.")


@contextmanager
def _offline(path):
    # Immutable reads never create a WAL or change a caller's checkpoint state.
    stamp = _database_stamp(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        _integrity(db)
        yield db
    _require(_database_stamp(path) == stamp, "A database changed during verification.")


def _catalog(db):
    return set(db.execute("SELECT type,name,tbl_name,sql FROM sqlite_schema"))


def _baseline(db, runtime=frozenset()):
    tables = {name for kind, name, _, _ in _catalog(db) if kind == "table"} - runtime
    _require(REQUIRED <= tables and not any(name.lower().startswith("python_") for name in tables),
             "Expected a Rails database without standalone runtime tables.")
    _plugin_guard(db)
    expected = {int(path.name.split("_", 1)[0]) for path in MIGRATIONS.glob("[0-9]*_*.rb")}
    versions = [row[0] for row in db.execute("SELECT version FROM schema_migrations")]
    _require(expected and len(versions) == len(expected)
             and all(isinstance(v, str) and re.fullmatch("[0-9]{1,14}", v) for v in versions)
             and {int(v) for v in versions} == expected, "Apply the matching Rails migrations to a disposable backup.")
    for name in ACTIVE_STORAGE:
        if name in tables:
            _require(db.execute(f"SELECT 1 FROM {name} LIMIT 1").fetchone() is None,
                     "Active Storage data requires the plugin runtime.")
    return tables, len(versions)


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _columns(db, name):
    # Explicitly include hidden row IDs on join tables, even when all their data columns repeat.
    info = db.execute("SELECT type,wr FROM pragma_table_list WHERE schema='main' AND name=?", (name,)).fetchone()
    _require(info and info[0] == "table", "Unsupported virtual or shadow table.")
    fields = db.execute("SELECT name,pk FROM pragma_table_xinfo(?) ORDER BY cid", (name,)).fetchall()
    names = [field for field, _ in fields]
    if info[1]:
        order = [_quote(field) for field, key in sorted(fields, key=lambda pair: pair[1]) if key]
        return names, ",".join(order)
    alias = next((v for v in ("rowid", "_rowid_", "oid") if v not in {n.lower() for n in names}), None)
    _require(alias, "Row identity is not accessible.")
    return [alias, *names], alias


def _same(before, after):
    return type(before) is type(after) and (before.hex() == after.hex() if isinstance(before, float) else before == after)


def _check_properties(source, target):
    for pragma in ("user_version", "application_id", "encoding"):
        _require(source.execute(f"PRAGMA {pragma}").fetchone() == target.execute(f"PRAGMA {pragma}").fetchone(),
                 "Database properties differ.")


def _compare(source, target, tables):
    with closing(sqlite3.connect(":memory:")) as schema:
        storage._create_schema(schema)
        expected = _catalog(source) | _catalog(schema)
    _require(_catalog(target) == expected, "Database schema differs.")
    _check_properties(source, target)
    _require(target.execute("SELECT count(*) FROM python_attachment_storage").fetchone() == (1,)
             and not target.execute("SELECT 1 FROM python_attachment_removals LIMIT 1").fetchone()
             and not target.execute("SELECT 1 FROM python_file_notifications LIMIT 1").fetchone(),
             "The new storage binding or queues have changed.")
    return _compare_rows(source, target, tables)


def _compare_rows(source, target, tables, *, exporting=False):
    total = 0
    for name in sorted(tables):
        columns, order = _columns(source, name)
        # File verification below checks every source and target digest against actual bytes.
        if name == "attachments" and not exporting:
            columns.remove("digest")
        query = f"SELECT {','.join(map(_quote, columns))} FROM {_quote(name)}"
        condition = ""
        if exporting and name == "sqlite_sequence":
            # Dropping the AUTOINCREMENT removal queue also removes its counter.
            condition = " WHERE name IS NOT 'python_attachment_removals'"
        if exporting and name == "tokens":
            # Every standalone action has already been checked against the browser lifetime.
            condition = " WHERE action IS NULL OR action NOT GLOB 'python_*'"
        before = source.execute(f"{query}{condition} ORDER BY {order}")
        after = target.execute(f"{query} ORDER BY {order}")
        for a, b in zip(before, after, strict=True):
            _require(all(_same(x, y) for x, y in zip(a, b, strict=True)), "A stored row differs.")
            total += 1
    return total


def _source_file(root, identity, directory, name, size, output):
    legacy = hashlib.md5(usedforsecurity=False)

    def collect(offset, data):
        legacy.update(data)
        if output is not None:
            output.write(data)

    with storage._directory(root, identity, directory) as parent:
        _, sha = storage._stream(parent, name, size, collect=collect)
    return sha, legacy.hexdigest()


def _file(source, destination, directory, name, size, created):
    src, src_id = source
    dst, dst_id = destination
    _require(isinstance(name, str) and storage.DISK_NAME.fullmatch(name), "Invalid storage name.")
    if created and directory:
        _require(isinstance(directory, str) and storage.DIRECTORY.fullmatch(directory), "Invalid storage directory.")
        created.mkdir((dst / directory).parent)
        created.mkdir(dst / directory)
    with storage._directory(dst, dst_id, directory) as parent:
        if created:
            fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=parent)
            with os.fdopen(fd, "wb") as output:
                created.track(dst / directory / name, os.fstat(fd))
                digests = _source_file(src, src_id, directory, name, size, output)
                output.flush()
                os.fsync(fd)
            os.fsync(parent)
        else:
            digests = _source_file(src, src_id, directory, name, size, None)
        storage._inspect(parent, name, size, digests[0])
    return digests


def _attachments(source, target, files, copied, *, created, allow_legacy=True):
    original = files, _private(files)
    destination = copied, _private(copied)
    previous = None
    stats = dict(attachments=0, files=0, bytes=0, upgraded=0)
    rows = source.execute("""
        SELECT id,coalesce(disk_directory,''),disk_filename,filesize,digest FROM attachments
        ORDER BY coalesce(disk_directory,'') COLLATE BINARY,disk_filename COLLATE BINARY,id
    """)
    for uid, directory, name, size, digest in rows:
        _require(type(uid) is int and uid > 0 and type(size) is int and isinstance(digest, str),
                 "Invalid attachment record.")
        if previous != (directory, name):
            sha, md5 = _file(original, destination, directory, name, size, created)
            previous = directory, name
            file_size = size
            stats["files"] += 1
            stats["bytes"] += size
        _require(file_size == size and digest in (sha, md5), "Attachment size or digest differs.")
        stats["attachments"] += 1
        if digest == md5:
            _require(allow_legacy, "Expected SHA-256 in standalone storage.")
            stats["upgraded"] += 1
            if created:
                target.execute("UPDATE attachments SET digest=? WHERE id=?", (sha, uid))
        _require(target.execute("SELECT digest FROM attachments WHERE id=?", (uid,)).fetchone() == (sha,),
                 "Destination attachment metadata differs.")
    _require(_private(files) == original[1] and _private(copied) == destination[1], "Attachment root changed.")
    return stats


def _check_files(root, count, *, bound=True):
    found = 0
    # Reject extra payloads as well as missing references. The marker is checked by the storage layer.
    for directory, subdirs, files in os.walk(root, onerror=_walk_error):
        for name in subdirs:
            _private(Path(directory) / name)
        for name in files:
            if bound and directory == str(root) and name == storage.MARKER:
                continue
            storage._identity((Path(directory) / name).lstat())
            found += 1
    _require(found == count, "Unexpected files in the copy.")


def _walk_error(error):
    raise error


def _expired_challenges(source, now):
    """Count only the standalone proofs that are no longer usable by the browser."""
    cutoff = now - CHALLENGE_LIFETIME
    count = 0
    rows = source.execute("""
        SELECT action,created_on,user_id,value FROM tokens
        WHERE action GLOB 'python_*' OR typeof(action) NOT IN ('text','null')
    """)
    for action, stamp, uid, verifier in rows:
        _require(action in (SIGN_IN_ACTION, ENROLL_ACTION), "Unknown standalone authentication action.")
        _require(type(uid) is int and uid > 0 and isinstance(verifier, str) and re.fullmatch(r"[0-9a-f]{40}", verifier),
                 "Invalid standalone authentication record.")
        _require(isinstance(stamp, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}", stamp),
                 "Invalid standalone authentication timestamp.")
        _require(datetime.fromisoformat(stamp).replace(tzinfo=UTC) <= cutoff,
                 "Resolve standalone authentication challenges before export.")
        count += 1
    return count


def _export_schema(source, template):
    """Only remove known runtime tables from a copy of a matching Rails schema."""
    _baseline(template)
    _check_properties(source, template)
    current = _catalog(source)
    expected = _catalog(template)
    with closing(sqlite3.connect(":memory:")) as schema:
        storage._create_schema(schema)
        expected.update(_catalog(schema))
        for create in QUEUE_GROUPS:
            before = _catalog(schema)
            create(schema)
            group = _catalog(schema) - before
            if group & current:
                expected.update(group)
    _require(current == expected, "Standalone schema does not match the Rails template and queue definitions.")
    runtime = {name for kind, name, _, _ in current if kind == "table" and name.startswith("python_")}
    _require(not source.execute("SELECT 1 FROM python_attachment_removals LIMIT 1").fetchone(),
             "Finish attachment cleanup first.")
    for table in runtime - {"python_attachment_removals", "python_attachment_storage"}:
        if table == "python_project_deletions":
            invalid = """completed_on IS NULL OR outcome IS NULL OR outcome NOT IN
                ('mail_destroy_project_successful','mail_destroy_project_with_subprojects_successful')"""
        elif table == "python_webhook_deliveries":
            invalid = "state NOT IN ('sent','skipped') OR finished_at IS NULL"
        else:
            invalid = "state NOT IN ('sent','skipped') OR (state='sent' AND sent_on IS NULL)"
        _require(not source.execute(f"SELECT 1 FROM {_quote(table)} WHERE {invalid} LIMIT 1").fetchone(),
                 "Resolve outstanding or unsuccessful standalone jobs before export.")
    return runtime


def _verify_export(source, files, output, tables, migrations, template):
    copied = output / "files"
    with _offline(output / DATABASE) as target:
        _require(_catalog(target) == _catalog(template), "Exported Rails schema differs.")
        _check_properties(source, target)
        _require(_baseline(target) == (tables, migrations), "Exported Rails tables differ.")
        rows = _compare_rows(source, target, tables, exporting=True)
        stats = _attachments(source, target, files, copied, created=None, allow_legacy=False)
        _check_files(files, stats["files"])
        _check_files(copied, stats["files"], bound=False)
    return dict(format="rails", tables=len(tables), rows=rows, migrations=migrations, **stats)


def _verify(source, files, output, tables, migrations):
    path, copied = output / DATABASE, output / "files"
    _sqlite_file(path)
    with _offline(path) as target:
        storage._check_binding(target, path, copied)
        rows = _compare(source, target, tables)
        stats = _attachments(source, target, files, copied, created=None)
        _check_files(copied, stats["files"])
    return dict(tables=len(tables), rows=rows, migrations=migrations, **stats)


def _copy(source, files, output, created, runtime=frozenset(), expired=0):
    path, copied = output / DATABASE, output / "files"
    created.mkdir(copied)
    path.touch(mode=0o600, exist_ok=False)
    created.track(path, path.lstat())
    with closing(sqlite3.connect(path)) as target:
        target.execute("PRAGMA trusted_schema=OFF")
        source.backup(target)
        _require(target.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",), "Cannot close the copied WAL.")
        with target:
            if runtime:
                target.execute("PRAGMA secure_delete=ON")
                target.execute("BEGIN IMMEDIATE")
                if expired:
                    result = target.execute("DELETE FROM tokens WHERE action GLOB 'python_*'")
                    _require(result.rowcount == expired, "Standalone challenge count changed.")
                for table in sorted(runtime):
                    target.execute(f"DROP TABLE {_quote(table)}")
            _attachments(source, target, files, copied, created=created, allow_legacy=not runtime)
    if runtime:
        return
    storage.initialize(path, copied)
    binding = copied / storage.MARKER
    created.track(binding, binding.lstat())


def migrate(database, files, output, *, verify=False, rails_template=None):
    _private(files)
    _private(output.parent)
    _require(not database.is_relative_to(files) and not output.is_relative_to(files)
             and not database.is_relative_to(output) and not files.is_relative_to(output),
             "Keep source database, files and output separate.")
    created = _Created()
    try:
        with ExitStack() as stack:
            source = stack.enter_context(_offline(database))
            runtime = frozenset()
            expired = 0
            if rails_template is not None:
                _require(rails_template != database and not rails_template.is_relative_to(output)
                         and not rails_template.is_relative_to(files), "Keep the Rails template separate.")
                template = stack.enter_context(_offline(rails_template))
                runtime = _export_schema(source, template)
                expired = _expired_challenges(source, datetime.now(UTC))
                storage._check_binding(source, database, files)
            tables, migrations = _baseline(source, runtime)
            if verify:
                _private(output)
                _require(_private(files) != _private(output / "files"), "Use a separate storage copy.")
            else:
                created.mkdir(output)
                _copy(source, files, output, created, runtime, expired)
            expected = {DATABASE, "files", READY} if verify else {DATABASE, "files"}
            _require({p.name for p in output.iterdir()} == expected, "Unexpected output directory contents.")
            if runtime:
                stats = _verify_export(source, files, output, tables, migrations, template)
                if expired:
                    stats["expired_challenges"] = expired
                storage._check_binding(source, database, files)
            else:
                stats = _verify(source, files, output, tables, migrations)
        marker = output / READY
        record = (json.dumps(stats, sort_keys=True) + "\n").encode()
        if verify:
            storage._identity(marker.lstat())
            with marker.open("rb") as saved:
                _require(saved.read(len(record) + 1) == record, "The completion record differs.")
        else:
            _require(_private(output) == created.paths[output][:2], "Output directory changed.")
            with marker.open("xb") as saved:
                created.track(marker, os.fstat(saved.fileno()))
                saved.write(record)
                saved.flush()
                os.fsync(saved.fileno())
        return stats
    except BaseException:
        created.discard()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("copy", "verify", "export-rails", "verify-rails"))
    parser.add_argument("database", type=Path)
    parser.add_argument("files", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--template", type=Path, help="Matching offline Rails SQLite schema reference")
    args = parser.parse_args()
    if args.operation.endswith("-rails") != (args.template is not None):
        parser.error("Use --template only and always with export-rails or verify-rails.")
    try:
        result = migrate(args.database, args.files, args.output, verify=args.operation.startswith("verify"),
                         rails_template=args.template)
    except CopyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, sqlite3.Error, OverflowError):
        print("Migration failed. Check the offline database, storage metadata and private paths.", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
