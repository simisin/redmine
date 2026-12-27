# SPDX-License-Identifier: GPL-2.0-or-later
"""Direct PostgreSQL and MySQL transactions for the standalone REST readers."""

from __future__ import annotations

import os
import re
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from functools import cache
from pathlib import Path

TOKEN_UPDATE = "UPDATE tokens SET updated_on=? WHERE id=? AND user_id=? AND action='api' AND value=?"
MAX_READ_ROWS = 4096
MAX_VALUE = 64 * 1024
MAX_RESULT = 8 * 1024 * 1024
SQL_SECONDS = 5


@dataclass(frozen=True)
class ServerDatabase:
    engine: str
    socket: Path
    database: str
    user: str

    def __post_init__(self):
        if (self.engine not in ("postgresql", "mysql") or not self.socket.is_absolute()
                or not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,63}", v) for v in (self.database, self.user))):
            raise ValueError("Invalid local database settings")


def configured_database() -> Path | ServerDatabase:
    prefix = "REDMINE_PYTHON_CORE_"
    keys = ("DB_ENGINE", "DB_SOCKET", "DB_NAME", "DB_USER")
    if not any(prefix + k in os.environ for k in keys):
        return Path(os.environ[prefix + "SQLITE_DB"])
    if prefix + "SQLITE_DB" in os.environ or any(not os.getenv(prefix + k) for k in keys):
        raise ValueError("Choose exactly one complete database configuration")
    engine, socket, database, user = (os.environ[prefix + k] for k in keys)
    return ServerDatabase(engine, Path(socket), database, user)


def _value(v):
    if type(v) is bool:
        return int(v)
    if type(v) is datetime:
        return v.isoformat(" ")
    if type(v) is date:
        return v.isoformat()
    if isinstance(v, (str, bytes)) and len(v if isinstance(v, bytes) else v.encode()) > MAX_VALUE:
        raise ValueError("Database value too long")
    return v


class Row(tuple):
    """Expose the positional and named column access used by shared readers."""

    def __new__(cls, values, columns):
        row = super().__new__(cls, map(_value, values))
        row.columns = columns
        return row

    def __getitem__(self, key):
        return super().__getitem__(self.columns[key] if isinstance(key, str) else key)

    def keys(self):
        return self.columns.keys()


class Result:
    def __init__(self, cursor):
        self.rowcount = cursor.rowcount
        self.rows = []
        if cursor.description:
            columns = {}
            for i, field in enumerate(cursor.description):
                columns.setdefault(field[0], i)
            size = 0
            for values in cursor:
                row = Row(values, columns)
                size += sum(len(v.encode()) if isinstance(v, str) else len(v) if isinstance(v, bytes) else 8
                            for v in row)
                if len(self.rows) >= MAX_READ_ROWS or size > MAX_RESULT:
                    raise ValueError("Result too large")
                self.rows.append(row)
        self.iterator = iter(self.rows)

    def __iter__(self):
        return self.iterator

    def fetchone(self):
        return next(self.iterator, None)

    def fetchall(self):
        return list(self.iterator)


class Reader:
    def __init__(self, connection, engine, token_use):
        self.connection = connection
        self.engine = engine
        self.token_use = token_use
        self.deadline = time.monotonic() + SQL_SECONDS

    def execute(self, sql, args=()):
        sql = sql.strip()
        if not sql.startswith("SELECT ") and not (self.token_use and sql == TOKEN_UPDATE):
            raise ValueError("Unsupported server statement")
        if ";" in sql or sql.count("?") != len(args) or time.monotonic() > self.deadline:
            raise ValueError("Invalid or expired query")
        # All SQL templates are internal. User values go only through driver bindings.
        if self.engine == "postgresql":
            sql = sql.replace(" LIKE ?", " ILIKE ?")
        else:
            sql = sql.replace(" ESCAPE '\\'", " ESCAPE '\\\\'")
        statement = sql.replace("%", "%%").replace("?", "%s")
        with self.connection.cursor() as cursor:
            cursor.execute(statement, tuple(args))
            return Result(cursor)


def _open(config):
    # Reuse the offline importer's socket boundary without loading optional drivers on SQLite.
    from python_core_import import _socket
    _socket(config.socket, config.engine == "postgresql")
    if config.engine == "postgresql":
        import psycopg
        return psycopg.connect(host=str(config.socket), port=5432, dbname=config.database, user=config.user,
                               connect_timeout=3, client_encoding="UTF8", cursor_factory=psycopg.ClientCursor,
                               options="-c search_path=pg_catalog,public,pg_temp -c timezone=UTC "
                                       "-c row_security=off -c statement_timeout=2000 -c lock_timeout=500"), psycopg.Error
    import pymysql
    return pymysql.connect(unix_socket=str(config.socket), database=config.database, user=config.user,
                           charset="utf8mb4", local_infile=False, connect_timeout=3,
                           read_timeout=3, write_timeout=3), pymysql.MySQLError


def _begin(db, engine, token_use):
    mode = "READ WRITE" if token_use else "READ ONLY"
    with db.cursor() as cursor:
        if engine == "mysql":
            cursor.execute("SET SESSION time_zone='+00:00', max_execution_time=2000, innodb_lock_wait_timeout=1")
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            cursor.execute("START TRANSACTION WITH CONSISTENT SNAPSHOT, " + mode)
        else:
            cursor.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, " + mode)


@cache
def _expected_migrations():
    root = Path(__file__).resolve().parents[1] / "db" / "migrate"
    return frozenset(int(path.name.split("_", 1)[0]) for path in root.glob("[0-9]*_*.rb"))


def _check_schema(reader):
    expected = _expected_migrations()
    versions = [row[0] for row in reader.execute("SELECT version FROM schema_migrations LIMIT 1024")]
    if (not expected or len(expected) != len(versions) or
            not all(isinstance(v, str) and re.fullmatch("[0-9]{1,14}", v) for v in versions)
            or {int(v) for v in versions} != expected):
        raise ValueError("Server migrations do not match this checkout")
    if reader.engine == "mysql":
        invalid = reader.execute("""
            SELECT 1 FROM information_schema.tables WHERE table_schema=DATABASE()
            AND (engine IS NULL OR engine<>'InnoDB') LIMIT 1
        """).fetchone()
    else:
        invalid = reader.execute("""
            SELECT 1 FROM pg_class WHERE relnamespace='public'::regnamespace
            AND (relrowsecurity OR relkind IN ('v','m','p','f')) LIMIT 1
        """).fetchone()
    if invalid:
        raise ValueError("Expected ordinary transactional tables")


@contextmanager
def server_snapshot(config, token_use):
    try:
        db, driver_error = _open(config)
    except Exception:
        raise ValueError("Server connection unavailable") from None
    try:
        with closing(db):
            _begin(db, config.engine, token_use)
            reader = Reader(db, config.engine, token_use)
            _check_schema(reader)
            try:
                yield reader
                if token_use:
                    db.commit()
            except BaseException:
                db.rollback()
                raise
            if not token_use:
                db.rollback()
    except driver_error:
        raise ValueError("Server transaction unavailable") from None
