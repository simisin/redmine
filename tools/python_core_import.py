# SPDX-License-Identifier: GPL-2.0-or-later
"""Import a restored, quiescent Rails PostgreSQL or MySQL backup for the standalone core."""

from __future__ import annotations

import argparse
import datetime
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing, contextmanager
from pathlib import Path

import python_core_migrate as offline
from python_core_migrate import _quote, _require

# Type families in the Rails migrations. Unknown mappings must not silently become text.
TYPES = {
    "integer": {"integer", "int", "bigint"},
    "bigint": {"bigint"},
    "varchar": {"varchar", "character varying"},
    "text": {"text", "mediumtext", "longtext"},
    "boolean": {"boolean", "tinyint"},
    "datetime": {"timestamp without time zone", "timestamp", "datetime"},
    "date": {"date"},
    "float": {"float", "double precision", "double"},
    "blob": {"bytea", "blob", "longblob"},
}


def _convert(value, kind):
    if value is None:
        return None
    if kind in ("integer", "bigint") and type(value) is int:
        return value
    if kind == "boolean" and type(value) in (int, bool) and value in (0, 1):
        return int(value)
    if kind in ("varchar", "text") and type(value) is str:
        return value
    if kind == "blob" and type(value) is bytes:
        return value
    if kind == "float" and type(value) is float and math.isfinite(value):
        return value
    if kind == "datetime" and type(value) is datetime.datetime and value.tzinfo is None:
        return value.isoformat(" ")
    if kind == "date" and type(value) is datetime.date:
        return value.isoformat()
    raise offline.CopyError("Invalid or unsupported server value.")


def _identifier(name):
    _require(re.fullmatch("[a-z_][a-z_0-9]*", name), "Expected standard Rails identifiers.")
    return name


class Snapshot:
    def __init__(self, db, engine):
        self.db = db
        self.mysql = engine == "mysql"

    def query(self, sql, args=None):
        with self.db.cursor() as cursor:
            cursor.execute(sql, args)
            return list(cursor)

    def layout(self):
        if self.mysql:
            _require(self.query("SELECT @@auto_increment_increment,@@auto_increment_offset") == [(1, 1)],
                     "Expected unit-step MySQL sequences.")
            schema = "DATABASE()"
            # Fresh InnoDB tables can report NULL until their counters have been opened.
            for table, column in self.query("""
                SELECT c.table_name,c.column_name FROM information_schema.columns c
                JOIN information_schema.tables t USING (table_schema,table_name)
                WHERE c.table_schema=DATABASE() AND t.engine='InnoDB' AND c.extra='auto_increment'
            """):
                _require(column == "id", "Expected an auto-increment ID column.")
                self.query(f"SELECT 1 FROM `{_identifier(table)}` LIMIT 1")
            tables = self.query("""
                SELECT table_name,engine,auto_increment FROM information_schema.tables
                WHERE table_schema=DATABASE()
            """)
            _require(all(engine == "InnoDB" for _, engine, _ in tables), "Expected transactional InnoDB tables.")
            counters = {name: value - 1 for name, _, value in tables if value is not None}
        else:
            schema = "'public'"
            tables = self.query("""
                SELECT relname,relkind,relrowsecurity FROM pg_class
                WHERE relnamespace='public'::regnamespace AND relkind IN ('r','v','m','p','f')
            """)
            _require(all(kind == "r" and not rls for _, kind, rls in tables),
                     "Expected ordinary tables without row security.")
            counters = self._sequences()
        columns = {table: {} for table, _, _ in tables}
        for table, field, kind in self.query(f"""
            SELECT table_name,column_name,data_type FROM information_schema.columns
            WHERE table_schema={schema}
        """):
            columns[table][field] = kind
        keys = {table: [] for table in columns}
        if self.mysql:
            primary = self.query("""
                SELECT table_name,column_name FROM information_schema.key_column_usage
                WHERE table_schema=DATABASE() AND constraint_name='PRIMARY'
                ORDER BY ordinal_position
            """)
        else:
            # information_schema.table_constraints omits keys for SELECT-only roles.
            primary = self.query("""
                SELECT t.relname,a.attname FROM pg_index i
                JOIN pg_class t ON t.oid=i.indrelid
                CROSS JOIN LATERAL unnest(i.indkey) WITH ORDINALITY AS k(num,pos)
                JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=k.num
                WHERE t.relnamespace='public'::regnamespace AND i.indisprimary AND k.pos<=i.indnkeyatts
                ORDER BY k.pos
            """)
        for table, field in primary:
            keys[table].append(field)
        return columns, keys, counters

    def _sequences(self):
        self.sequence_names = {}
        result = {}
        sequences = self.query("""
            SELECT t.relname,a.attname,s.relname,q.seqincrement,q.seqcycle,q.seqcache
            FROM pg_class t JOIN pg_depend d ON d.refobjid=t.oid
            JOIN pg_class s ON s.oid=d.objid
            JOIN pg_sequence q ON q.seqrelid=s.oid
            JOIN pg_attribute a ON a.attrelid=t.oid AND a.attnum=d.refobjsubid
            WHERE t.relnamespace='public'::regnamespace AND s.relnamespace=t.relnamespace
              AND d.classid='pg_class'::regclass AND d.refclassid=d.classid AND d.deptype IN ('a','i')
        """)
        for table, column, name, step, cycle, cache in sequences:
            _require(column == "id" and step == cache == 1 and not cycle and table not in result,
                     "Unsupported PostgreSQL sequence.")
            [(last, called)] = self.query(f'SELECT last_value,is_called FROM public."{_identifier(name)}"')
            self.sequence_names[table] = name
            result[table] = last if called else last - 1
        return result

    def rows(self, table, fields, order):
        # Server cursors avoid buffering all issues and Wiki history in the driver.
        if self.mysql:
            from pymysql.cursors import SSCursor
            cursor = self.db.cursor(SSCursor)
            source = f"`{table}`"
            # MySQL prints FLOAT with fewer digits than a lossless binary64 representation.
            columns = [f"CAST(`{n}` AS DOUBLE)" if k == "float" else f"`{n}`" for n, k in fields.items()]
            ordering = ",".join(f"`{n}`" for n in order)
        else:
            cursor = self.db.cursor(name="redmine_copy", binary=True)
            source = "public." + _quote(table)
            columns = list(map(_quote, fields))
            ordering = ",".join(_quote(n) + " NULLS FIRST" for n in order)
        with cursor:
            cursor.execute(f"SELECT {','.join(columns)} FROM {source} ORDER BY {ordering}")
            for row in cursor:
                yield tuple(_convert(v, k) for v, k in zip(row, fields.values(), strict=True))


def _socket(path, postgres):
    directory = path if postgres else path.parent
    offline._private(directory)
    endpoint = directory / ".s.PGSQL.5432" if postgres else path
    _require(endpoint.is_socket() and endpoint.resolve(strict=True) == endpoint, "Expected a local socket.")
    if postgres:
        _require("," not in str(directory) and not any(os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE")),
                 "Use one PostgreSQL socket without connection overrides.")


@contextmanager
def _connection(args, password):
    sock = args.socket
    _socket(sock, args.engine == "postgresql")
    if args.engine == "postgresql":
        import psycopg
        db = psycopg.connect(host=str(sock), port=5432, dbname=args.database, user=args.user,
                             password=password, connect_timeout=10, client_encoding="UTF8",
                             options="-c search_path=pg_catalog -c timezone=UTC -c row_security=off")
    else:
        import pymysql
        db = pymysql.connect(unix_socket=str(sock), database=args.database, user=args.user, password=password,
                             charset="utf8mb4", local_infile=False, connect_timeout=10)
    with closing(db):
        if args.engine == "mysql":
            with db.cursor() as cursor:
                cursor.execute("SET SESSION time_zone='+00:00', information_schema_stats_expiry=0")
        yield db


@contextmanager
def _connect(args, password):
    with _connection(args, password) as db:
        snapshot = Snapshot(db, args.engine)
        with db.cursor() as cursor:
            if snapshot.mysql:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, READ ONLY")
            else:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        yield snapshot
        db.rollback()


def _plan(template, snapshot):
    tables, _ = offline._baseline(template)
    columns, keys, counters = snapshot.layout()
    _require(tables - {"sqlite_sequence"} == columns.keys(), "Server tables differ from the template.")
    plan = {}
    for table in sorted(columns):
        _identifier(table)
        info = template.execute("SELECT name,type,pk,hidden FROM pragma_table_xinfo(?) ORDER BY cid", (table,)).fetchall()
        fields = {_identifier(n): t.lower().split("(")[0] for n, t, _, hidden in info if not hidden}
        _require(len(info) == len(fields) and fields.keys() == columns[table].keys()
                 and all(columns[table][n] in TYPES.get(t, ()) for n, t in fields.items()),
                 "Server columns differ from the template.")
        key = [n for n, _, pk, _ in sorted(info, key=lambda r: r[2]) if pk]
        _require(keys[table] == key and len(key) <= 1, "Server primary key differs from the template.")
        _require(key or all(t == "integer" for t in fields.values()), "Expected integer join columns.")
        _require((key == ["id"]) == (table in counters), "Missing or unexpected sequence.")
        plan[table] = fields, key or list(fields)
    return plan, counters


def _load(db, snapshot, plan, counters):
    for table, (fields, order) in plan.items():
        names = ",".join(map(_quote, fields))
        params = ",".join("?" for _ in fields)
        with closing(snapshot.rows(table, fields, order)) as rows:
            db.executemany(f'INSERT INTO "{table}" ({names}) VALUES({params})', rows)
        if table in counters:
            (maximum,) = db.execute(f'SELECT coalesce(max(id),0) FROM "{table}"').fetchone()
            value = counters[table]
            _require(type(value) is int and max(maximum, 0) <= value < 2**63 - 1,
                     "Source sequence is exhausted or behind existing IDs.")
            db.execute("DELETE FROM sqlite_sequence WHERE name=?", (table,))
            db.execute("INSERT INTO sqlite_sequence(name,seq) VALUES(?,?)", (table, value))


def _readback(db, snapshot, plan, counters):
    _require(dict(db.execute("SELECT name,seq FROM sqlite_sequence")) == counters, "Sequence mismatch.")
    for table, (fields, order) in plan.items():
        # INTEGER PRIMARY KEY aliases rowid. Rails metadata and join tables
        # retain insertion order, including repeated rows without a key.
        names = ",".join(map(_quote, fields))
        actual = db.execute(f'SELECT {names} FROM "{table}" ORDER BY rowid')
        with closing(snapshot.rows(table, fields, order)) as rows:
            for before, after in zip(rows, actual, strict=True):
                _require(all(offline._same(a, b) for a, b in zip(before, after, strict=True)),
                         "Server row did not round trip.")


def _stage(template, snapshot, path):
    plan, counters = _plan(template, snapshot)
    ddl = template.execute("""
        SELECT type,sql FROM sqlite_schema WHERE sql IS NOT NULL AND name!='sqlite_sequence'
        ORDER BY rowid
    """).fetchall()
    path.touch(mode=0o600, exist_ok=False)
    with closing(sqlite3.connect(path)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN")
        db.execute("PRAGMA defer_foreign_keys=ON")
        with db:
            for kind, sql in ddl:
                if kind in ("table", "index"):
                    db.execute(sql)
            _load(db, snapshot, plan, counters)
            for kind, sql in ddl:
                if kind not in ("table", "index"):
                    _require(kind == "trigger", "Unsupported template object.")
                    db.execute(sql)
        _require(offline._catalog(db) == offline._catalog(template), "Template catalog changed.")
        offline._integrity(db)
        offline._baseline(db)
        _readback(db, snapshot, plan, counters)
        _require(_plan(template, snapshot) == (plan, counters), "Source schema or sequence changed.")


def import_backup(args, password):
    offline._private(args.files)
    offline._private(args.output.parent)
    _require(not args.output.is_relative_to(args.files) and not args.template.is_relative_to(args.output)
             and not args.template.is_relative_to(args.files), "Keep the template, output and attachments separate.")
    with tempfile.TemporaryDirectory(dir=args.output.parent) as folder:
        stage = Path(folder) / "stage.sqlite3"
        with offline._offline(args.template) as template, _connect(args, password) as snapshot:
            _stage(template, snapshot, stage)
        return offline.migrate(stage, args.files, args.output, verify=args.operation == "verify")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("copy", "verify"))
    parser.add_argument("engine", choices=("postgresql", "mysql"))
    parser.add_argument("template", type=Path)
    parser.add_argument("files", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--socket", type=Path, required=True)
    parser.add_argument("--database", required=True)
    parser.add_argument("--user", required=True)
    parser.add_argument("--password-stdin", action="store_true")
    args = parser.parse_args()
    try:
        password = sys.stdin.readline().rstrip("\r\n") if args.password_stdin else ""
        _require(not args.password_stdin or password, "Expected a password on standard input.")
        result = import_backup(args, password)
    except offline.CopyError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except Exception:
        # Drivers can include row contents and connection details in their errors.
        print("Import failed. Check the local snapshot, drivers, schema and private paths.", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
