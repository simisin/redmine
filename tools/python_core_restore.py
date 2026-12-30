# SPDX-License-Identifier: GPL-2.0-or-later
"""Restore a verified offline Python return to a new Rails PostgreSQL or MySQL database."""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import sys
from contextlib import closing
from graphlib import TopologicalSorter
from pathlib import Path

import python_core_import as server
import python_core_migrate as offline
from python_core_migrate import _quote, _require

METADATA = {"ar_internal_metadata", "schema_migrations"}


def _native(value, kind):
    if value is None:
        return None
    if kind == "datetime":
        _require(isinstance(value, str) and re.fullmatch(
            r"[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,6})?", value),
            "Expected a UTC database timestamp with at most microsecond precision.")
        return datetime.datetime.fromisoformat(value)
    if kind == "date":
        _require(isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value),
                 "Expected a database date.")
        return datetime.date.fromisoformat(value)
    checked = server._convert(value, kind)
    return bool(checked) if kind == "boolean" else checked


def _rows(source, table, fields, order):
    names = ",".join(map(_quote, fields))
    ordering = ",".join(map(_quote, order))
    for row in source.execute(f'SELECT {names} FROM "{table}" ORDER BY {ordering}'):
        yield tuple(_native(v, k) for v, k in zip(row, fields.values(), strict=True))


def _counters(source, tables):
    # Never reuse the IDs of records deleted before the trial ended.
    counters = dict.fromkeys(tables, 0)
    seen = set()
    for table, seq in source.execute("SELECT name,seq FROM sqlite_sequence"):
        _require(table in counters and table not in seen and type(seq) is int and 0 <= seq < 2**63 - 1,
                 "Unexpected, duplicate or exhausted source sequence.")
        seen.add(table)
        counters[table] = seq
    for table, seq in counters.items():
        maximum = source.execute(f'SELECT coalesce(max(id),0) FROM "{table}"').fetchone()[0]
        _require(seq >= maximum, "Source sequence is behind existing IDs.")
    return counters


def _destination(snapshot, database, *, writing):
    if snapshot.mysql:
        identity = snapshot.query("SELECT DATABASE(),@@foreign_key_checks,@@unique_checks")
        _require(identity == [(database, 1, 1)], "Expected the requested MySQL database with constraints enabled.")
        if writing:
            _require(snapshot.query("SELECT GET_LOCK(concat('restore:',md5(database())),0)") == [(1,)],
                     "Another restore holds this database.")
        triggers = snapshot.query("""
            SELECT 1 FROM information_schema.triggers
            WHERE trigger_schema=DATABASE() AND event_manipulation='INSERT' LIMIT 1
        """)
    else:
        _require(snapshot.query("SELECT current_database(),current_setting('session_replication_role')")
                 == [(database, "origin")], "Expected the requested PostgreSQL database with constraints enabled.")
        if writing:
            _require(snapshot.query("SELECT pg_try_advisory_xact_lock(721349832)") == [(True,)],
                     "Another restore holds this database.")
        triggers = snapshot.query("""
            SELECT 1 FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            WHERE c.relnamespace='public'::regnamespace AND NOT t.tgisinternal AND t.tgtype & 4 <> 0 LIMIT 1
        """)
    _require(not triggers, "Unexpected server insert trigger.")


def _order(snapshot, plan, expected):
    if snapshot.mysql:
        links = snapshot.query("""
            SELECT table_name,column_name,referenced_table_name,referenced_column_name,
                   referenced_table_schema=DATABASE() AND ordinal_position=1
            FROM information_schema.key_column_usage
            WHERE table_schema=DATABASE() AND referenced_table_name IS NOT NULL
        """)
    else:
        links = snapshot.query("""
            SELECT child.relname,c.attname,parent.relname,p.attname,
                   parent.relnamespace=child.relnamespace AND cardinality(f.conkey)=1 AND f.convalidated
            FROM pg_constraint f JOIN pg_class child ON child.oid=f.conrelid
            JOIN pg_class parent ON parent.oid=f.confrelid
            JOIN pg_attribute c ON c.attrelid=f.conrelid AND c.attnum=f.conkey[1]
            JOIN pg_attribute p ON p.attrelid=f.confrelid AND p.attnum=f.confkey[1]
            WHERE child.relnamespace='public'::regnamespace AND f.contype='f'
        """)
    parents = {table: set() for table in plan if table not in METADATA}
    _require(len(links) == len(expected) and {row[:4] for row in links} == expected,
             "Destination foreign keys differ from the source.")
    for child, _, parent, _, local in links:
        _require(local and child in parents and parent in parents, "Unsupported foreign key target.")
        parents[child].add(parent)
    return tuple(TopologicalSorter(parents).static_order())


def _table(name, mysql):
    return f"`{name}`" if mysql else "public." + _quote(name)


def _empty(snapshot, tables):
    for table in tables:
        _require(not snapshot.query(f"SELECT 1 FROM {_table(table, snapshot.mysql)} LIMIT 1"),
                 "The destination already contains application data.")


def _compare(source, snapshot, plan, tables):
    count = 0
    for table in tables:
        fields, order = plan[table]
        with closing(snapshot.rows(table, fields, order)) as rows:
            for expected, actual in zip(_rows(source, table, fields, order), rows, strict=True):
                _require(all(offline._same(server._convert(v, k), a)
                             for v, k, a in zip(expected, fields.values(), actual, strict=True)),
                         "A restored server row differs.")
                count += 1
    return count


def _layout(source, snapshot):
    plan, current = server._plan(source, snapshot)
    _require(METADATA <= plan.keys(), "Missing Rails metadata.")
    expected = set(source.execute("""
        SELECT m.name,f."from",f."table",f."to"
        FROM sqlite_schema m,pragma_foreign_key_list(m.name) f WHERE m.type='table'
    """))
    tables = _order(snapshot, plan, expected)
    return plan, tables, current, _counters(source, current)


def _verify_database(source, snapshot, database):
    _destination(snapshot, database, writing=False)
    plan, tables, actual, expected = _layout(source, snapshot)
    _require(actual == expected, "Restored server sequences differ.")
    _compare(source, snapshot, plan, ["schema_migrations"])
    count = _compare(source, snapshot, plan, tables)
    _require(server._plan(source, snapshot) == (plan, expected), "Server schema or sequences changed.")
    return dict(tables=len(tables), rows=count, sequences=len(expected))


def _insert(source, snapshot, plan, tables):
    quote = (lambda name: f"`{name}`") if snapshot.mysql else _quote
    with snapshot.db.cursor() as cursor:
        for table in tables:
            fields, order = plan[table]
            columns = ",".join(map(quote, fields))
            markers = ",".join("%s" for _ in fields)
            sql = f"INSERT INTO {_table(table, snapshot.mysql)} ({columns}) VALUES ({markers})"
            for row in _rows(source, table, fields, order):
                cursor.execute(sql, row)


def _preflight(source, snapshot, plan, tables, widen):
    # Python writes microseconds even to fields that Rails originally defined at second precision.
    needed = set()
    for table in tables:
        fields, order = plan[table]
        for row in _rows(source, table, fields, order):
            if snapshot.mysql:
                needed.update((table, name) for name, value in zip(fields, row, strict=True)
                              if isinstance(value, datetime.datetime) and value.microsecond)
    if not needed:
        return []
    changes = []
    for table, column, kind, precision, nullable, default, extra, comment in snapshot.query("""
        SELECT table_name,column_name,data_type,datetime_precision,is_nullable,column_default,extra,column_comment
        FROM information_schema.columns WHERE table_schema=DATABASE() AND data_type IN ('timestamp','datetime')
    """):
        if (table, column) not in needed:
            continue
        needed.remove((table, column))
        if precision == 6:
            continue
        _require(widen, "Insufficient timestamp precision. Review --mysql-microseconds on a new target.")
        _require(kind in ("timestamp", "datetime") and precision == 0 and nullable in ("YES", "NO")
                 and default is None and not extra and not comment,
                 "Cannot widen a customized MySQL timestamp column.")
        null = "NULL DEFAULT NULL" if nullable == "YES" else "NOT NULL"
        changes.append(f"ALTER TABLE `{table}` MODIFY COLUMN `{column}` {kind}(6) {null}")
    _require(not needed, "Missing MySQL datetime columns.")
    if changes:
        _require(snapshot.query("SELECT @@explicit_defaults_for_timestamp") == [(1,)],
                 "Expected explicit MySQL timestamp defaults.")
    return changes


def _restore(source, snapshot, database, widen):
    _destination(snapshot, database, writing=True)
    plan, tables, current, counters = _layout(source, snapshot)
    migrations = _table("schema_migrations", snapshot.mysql)
    if snapshot.query(f"SELECT 1 FROM {migrations} LIMIT 1"):
        _compare(source, snapshot, plan, ["schema_migrations"])
    else:
        tables = ("schema_migrations", *tables)
    _empty(snapshot, tables)
    _require(all(0 <= current[t] <= n for t, n in counters.items()), "Destination counter is ahead of the source.")
    # Validate every value before any MySQL DDL, which commits independently.
    changes = _preflight(source, snapshot, plan, tables, widen)
    with snapshot.db.cursor() as cursor:
        if snapshot.mysql:
            cursor.execute("SET SESSION sql_mode='STRICT_ALL_TABLES,NO_AUTO_VALUE_ON_ZERO,NO_ENGINE_SUBSTITUTION'")
            for sql in changes:
                cursor.execute(sql)
            for table, value in counters.items():
                if value > current[table]:
                    cursor.execute(f"ALTER TABLE `{table}` AUTO_INCREMENT={value + 1}")
            cursor.execute("START TRANSACTION")
        else:
            for table, value in counters.items():
                name = snapshot.sequence_names[table]
                cursor.execute(f'ALTER SEQUENCE public."{name}" RESTART WITH {value + 1}')
    _empty(snapshot, tables)
    _insert(source, snapshot, plan, tables)
    _verify_database(source, snapshot, database)


def _verify_return(args):
    return offline.migrate(args.trial / offline.DATABASE, args.trial / "files", args.returned,
                           verify=True, rails_template=args.template)


def _restore_files(source, returned, output, created):
    input_files, files = returned / "files", output / "files"
    if created:
        created.mkdir(output)
        created.mkdir(files)
    stats = offline._attachments(source, source, input_files, files, created=created, allow_legacy=False)
    offline._check_files(files, stats["files"], bound=False)
    return stats


def restore(args, password):
    _require(len(args.database) <= 63 and re.fullmatch(r"[a-z][a-z0-9_]*_restore(_test)?", args.database),
             "Choose a new database ending in _restore or _restore_test.")
    _require(not args.mysql_microseconds or (args.engine == "mysql" and args.operation == "restore"),
             "Use --mysql-microseconds only when restoring MySQL.")
    offline._private(args.output.parent)
    offline._private(args.trial)
    for path in (args.trial, args.template, args.returned):
        _require(not path.is_relative_to(args.output) and not args.output.is_relative_to(path),
                 "Keep the server output separate from the source.")
    before = _verify_return(args)
    created = offline._Created() if args.operation == "restore" else None
    try:
        with offline._offline(args.returned / offline.DATABASE) as source:
            if created:
                _restore_files(source, args.returned, args.output, created)
                with server._connection(args, password) as db:
                    _restore(source, server.Snapshot(db, args.engine), args.database, args.mysql_microseconds)
                    _require(_verify_return(args) == before, "The source changed during restore.")
                    db.commit()
            # A fresh read-only connection catches changes not visible in the writer's transaction.
            with server._connect(args, password) as snapshot:
                result = _verify_database(source, snapshot, args.database)
            offline._private(args.output)
            expected = {"files"} if created else {"files", offline.READY}
            _require({p.name for p in args.output.iterdir()} == expected, "Unexpected output contents.")
            result.update(_restore_files(source, args.returned, args.output, None))
        _require(_verify_return(args) == before, "The source changed during verification.")
        result.update(engine=args.engine, database=args.database, migrations=before["migrations"])
        marker = args.output / offline.READY
        record = (json.dumps(result, sort_keys=True) + "\n").encode()
        if created:
            _require(offline._private(args.output) == created.paths[args.output][:2], "Output directory changed.")
            with marker.open("xb") as saved:
                created.track(marker, os.fstat(saved.fileno()))
                saved.write(record)
                saved.flush()
                os.fsync(saved.fileno())
        else:
            offline.storage._identity(marker.lstat())
            with marker.open("rb") as saved:
                _require(saved.read(len(record) + 1) == record, "The server restore record differs.")
        return result
    except BaseException:
        if created:
            created.discard()
        raise


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("operation", choices=("restore", "verify"))
    parser.add_argument("engine", choices=("postgresql", "mysql"))
    for name in ("trial", "template", "returned", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--password-stdin", action="store_true")
    parser.add_argument("--mysql-microseconds", action="store_true",
                        help="Widen necessary plain timestamp columns on an empty MySQL restore target")
    args = parser.parse_args()
    try:
        password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else ""
        _require(not args.password_stdin or password, "Expected a password on standard input.")
        result = restore(args, password)
    except offline.CopyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        print("Restore failed. Check the isolated destination, schema, data types and counters.", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
