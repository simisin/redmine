# SPDX-License-Identifier: GPL-2.0-or-later
"""Direct PostgreSQL and MySQL transactions for the standalone REST service."""

from __future__ import annotations

import os
import re
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from functools import cache
from itertools import islice
from pathlib import Path

SESSION_UPDATE = "UPDATE tokens SET updated_on=? WHERE id=? AND action='session'"
TOKEN_UPDATE = "UPDATE tokens SET updated_on=? WHERE id=? AND user_id=? AND action='api' AND value=?"
MAX_READ_ROWS = 4096
MAX_VALUE = 64 * 1024
MAX_RESULT = 8 * 1024 * 1024
SQL_SECONDS = 5
NAMED_BIND = re.compile(r"(?<!:):([a-zA-Z_]\w*)")


@dataclass(frozen=True)
class ServerDatabase:
    engine: str
    socket: Path
    database: str
    user: str
    writer: str | None = None

    def __post_init__(self):
        names = [self.database, self.user]
        if self.writer is not None:
            names.append(self.writer)
        if (self.engine not in ("postgresql", "mysql") or not self.socket.is_absolute()
                or self.writer == self.user or not all(re.fullmatch(r"[a-zA-Z0-9_-]{1,63}", v) for v in names)):
            raise ValueError("Invalid local database settings")


def configured_database(*, prefix="REDMINE_PYTHON_CORE_") -> Path | ServerDatabase:
    keys = ("DB_ENGINE", "DB_SOCKET", "DB_NAME", "DB_USER")
    writer = os.environ.get(prefix + "DB_WRITER")
    if writer is None and not any(prefix + k in os.environ for k in keys):
        return Path(os.environ[prefix + "SQLITE_DB"])
    if prefix + "SQLITE_DB" in os.environ or any(not os.getenv(prefix + k) for k in keys):
        raise ValueError("Choose exactly one complete database configuration")
    engine, socket, database, user = (os.environ[prefix + k] for k in keys)
    return ServerDatabase(engine, Path(socket), database, user, writer)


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
        self.lastrowid = getattr(cursor, "lastrowid", None)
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

    def fetchmany(self, size):
        return list(islice(self.iterator, size))

    def fetchall(self):
        return list(self.iterator)


def _numbered(sql, args):
    """Expand SQLite's repeated positional binds without interpolating values."""
    positions = []
    last = 0

    def placeholder(match):
        nonlocal last
        index = int(match[1]) if match[1] else last + 1
        if not 1 <= index <= len(args):
            raise ValueError("Invalid numbered argument")
        last = max(last, index)
        positions.append(index - 1)
        return "?"

    sql = re.sub(r"\?([0-9]*)", placeholder, sql)
    if last != len(args):
        raise ValueError("Unused numbered argument")
    return sql, tuple(args[i] for i in positions)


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
        return self._run(sql, args)

    def _run(self, sql, args):
        if isinstance(args, dict):
            args = tuple(args[name] for name in NAMED_BIND.findall(sql))
            sql = NAMED_BIND.sub("?", sql)
        elif re.search(r"\?[0-9]", sql):
            sql, args = _numbered(sql, args)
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


# These statements are internal templates. Database grants remain mandatory.
# Enforce the same per-operation permissions as the SQLite authorizer before
# dispatch, including for batched link and journal updates.
GENERATED_IDS = {"users", "projects", "issues", "journals", "members", "member_roles",
                 "attachments", "time_entries", "python_attachment_removals", "roles", "trackers", "issue_statuses",
                 "issue_categories", "versions", "issue_relations", "queries", "project_sprints",
                 "wiki_pages", "wiki_contents", "boards", "messages", "news", "comments", "documents",
                 "custom_fields", "enumerations", "git_host_connections", "git_host_deliveries",
                 "git_host_change_request_events", "git_host_change_request_issue_links",
                 "git_host_change_request_provider_snapshot_runs", "git_host_change_request_discovery_runs",
                 "git_host_push_head_applications", "git_host_push_head_application_reconciliations",
                 "changesets", "repositories"}
SERVER_BROWSER_OPERATIONS = frozenset({
    "BROWSER_SESSION", "BROWSER_TOKENS", "BROWSER_KEYS", "BROWSER_LOGIN", "BROWSER_TWOFA", "BROWSER_PAIRING",
    "BROWSER_GENERAL_SETTINGS", "BROWSER_SECURITY_SETTINGS", "BROWSER_DISABLE_TWOFA",
    "BROWSER_REPOSITORY", "BROWSER_COMMITTERS", "BROWSER_CREATE_REPOSITORY", "BROWSER_DELETE_REPOSITORY",
    "BROWSER_PASSWORD", "BROWSER_SELF_DELETE", "BROWSER_REGISTER", "BROWSER_ACTIVATE", "BROWSER_SEND_LINK",
    "BROWSER_ACCOUNT", "BROWSER_DASHBOARD", "BROWSER_ADD_EMAIL", "BROWSER_TOGGLE_EMAIL", "BROWSER_DELETE_EMAIL",
    "CREATE_TIME_ENTRY", "UPDATE_TIME_ENTRY", "DELETE_TIME_ENTRY", "CREATE_TIME_ENTRY_UPLOAD", "UPDATE_TIME_ENTRY_UPLOAD",
    "LINK_CHANGESET", "UNLINK_CHANGESET", "UPLOAD_FILES", "REMOVE_FILE", "DOWNLOAD",
    "SAVE_WIKI", "UPLOAD_WIKI", "RENAME_WIKI", "PROTECT_WIKI", "DELETE_WIKI", "DELETE_WIKI_REVISION",
    "CREATE_NEWS", "UPDATE_NEWS", "UPLOAD_NEWS", "DELETE_NEWS", "CREATE_NEWS_COMMENT", "DELETE_NEWS_COMMENT",
    "CREATE_DOCUMENT", "UPDATE_DOCUMENT", "UPLOAD_DOCUMENT", "DELETE_DOCUMENT",
    "CREATE_BOARD", "UPDATE_BOARD", "DELETE_BOARD", "FOLLOW_FORUM", "CREATE_MESSAGE", "UPDATE_MESSAGE", "DELETE_MESSAGE",
    "CREATE_PROJECT", "UPDATE_PROJECT", "PROJECT_STATUS", "COPY_PROJECT", "SCHEDULE_PROJECT",
    "CREATE_USER_FORM", "UPDATE_USER_FORM", "LOCK_USER", "DELETE_USER",
    "CREATE_GROUP", "UPDATE_GROUP", "DELETE_GROUP", "ADD_GROUP_USERS", "REMOVE_GROUP_USERS",
    "CREATE_GIT_CONNECTION", "DELETE_GIT_CONNECTION", "LINK_GIT_REQUEST",
    "UPDATE_ATTACHMENT", "DELETE_ATTACHMENT",
    "STAGE_IMPORT", "RUN_ISSUE_IMPORT", "RUN_TIME_IMPORT", "RUN_USER_IMPORT",
    "CREATE_FIELD", "UPDATE_FIELD", "DELETE_FIELD", "CREATE_FIELD_CHOICE", "UPDATE_FIELD_CHOICES", "DELETE_FIELD_CHOICE",
    "CREATE_ENUMERATION", "UPDATE_ENUMERATION", "DELETE_ENUMERATION", "UPDATE_ACTIVITIES", "RESET_ACTIVITIES",
    "EDIT_WORKFLOWS",
    "CREATE_TRACKER", "UPDATE_TRACKER", "DELETE_TRACKER", "EDIT_TRACKER_FIELDS",
    "CREATE_ISSUE_STATUS", "UPDATE_ISSUE_STATUS", "DELETE_ISSUE_STATUS", "APPLY_DONE_RATIOS",
    "CREATE_ROLE", "UPDATE_ROLE", "UPDATE_PERMISSIONS", "DELETE_ROLE",
    "CREATE_MEMBERSHIP", "UPDATE_MEMBERSHIP", "DELETE_MEMBERSHIP",
    "CREATE_CATEGORY", "UPDATE_CATEGORY", "DELETE_CATEGORY",
    "CREATE_VERSION", "UPDATE_VERSION", "DELETE_VERSION", "CLOSE_VERSIONS",
    "CREATE_QUERY", "UPDATE_QUERY", "DELETE_QUERY", "UPDATE_GANTT_QUERY", "UPDATE_PROJECT_QUERY",
    "SAVE_PROJECT_PREFERENCES",
    "CREATE_ISSUE", "COPY_ISSUE", "UPDATE_ISSUE", "UPDATE_ISSUE_WITH_TIME", "DELETE_ISSUE", "UPLOAD",
    "CREATE_RELATION", "DELETE_RELATION", "ADD_WATCHER", "REMOVE_WATCHER",
    "ADD_REACTION", "REMOVE_REACTION", "UPDATE_JOURNAL",
    "CREATE_SPRINT", "EDIT_SPRINT", "TRANSITION_SPRINT", "ASSIGN_SPRINT", "SET_BOARD_LIMIT",
})
GIT_REFRESH_OPERATIONS = frozenset({
    "SAVE_GIT_PAGE", "SAVE_GIT_DISCOVERY", "SAVE_GIT_OBSERVATION", "UPDATE_GIT_REFRESH",
})
GIT_PUSH_OPERATIONS = frozenset({"UPDATE_GIT_PUSH", "IMPORT_GIT_PUSH", "RECOVER_GIT_PUSH"})
GIT_AUDIT_OPERATIONS = frozenset({"RESERVE_GIT_AUDIT", "ABORT_GIT_AUDIT", "COMMIT_GIT_AUDIT"})
GIT_APPROVAL_OPERATIONS = frozenset({"QUEUE_GIT_APPLICATION", "REOPEN_GIT_APPLICATION"})
GIT_IMPORT_OPERATIONS = frozenset({"UPDATE_GIT_APPLICATION", "IMPORT_GIT_APPLICATION"})
GIT_WORKERS = {
    "sys": frozenset({"SYS_REGISTER", "SYS_FETCH"}),
    "sys_apply": frozenset({"SYS_APPLY"}),
    "refresh": GIT_REFRESH_OPERATIONS, "push": GIT_PUSH_OPERATIONS, "audit": GIT_AUDIT_OPERATIONS,
    "approval": GIT_APPROVAL_OPERATIONS, "application": GIT_IMPORT_OPERATIONS,
}
GIT_WORKER_OPERATIONS = frozenset().union(*GIT_WORKERS.values())
MAIL_OPERATIONS = frozenset({"MAIL_CREATE", "MAIL_UPDATE"})


def check_incoming(incoming, operation, *, mixed):
    name = operation.name if operation is not None else None
    if incoming:
        if mixed or name not in (*MAIL_OPERATIONS, "CREATE_MESSAGE", "CREATE_NEWS_COMMENT", None):
            raise ValueError("Unsupported mail handler operation")
    elif name in MAIL_OPERATIONS:
        raise ValueError("Incoming mail requires a private transaction")


SERVER_OPERATIONS = {
    *MAIL_OPERATIONS, *SERVER_BROWSER_OPERATIONS, *GIT_WORKER_OPERATIONS,
    "RECEIVE_GIT_DELIVERY",
    "UPDATE_PERSONAL_ACCOUNT", "UPDATE_PERSONAL_FIELDS", "UPDATE_PERSONAL_EMAIL", "UPDATE_PERSONAL_EMAIL_FIELDS",
    "ADD_EMAIL", "TOGGLE_EMAIL", "DELETE_EMAIL",
    "CREATE_USER", "UPDATE_USER", "DELIVER_USERS",
    "CREATE_TIME_ENTRY_WITH_FILES", "UPDATE_TIME_ENTRY_WITH_FILES",
    "CLEAN_ATTACHMENT",
    "CREATE_FILES", "DELIVER_FILES", "ADD_WIKI_ATTACHMENTS", "DELIVER_WIKI",
    "ADD_DOCUMENT_ATTACHMENTS", "DELIVER_FORUM", "DELIVER_CONTENT",
    "DELETE_PROJECT", "DELIVER_PROJECT",
    "DELIVER_ISSUES", "DELIVER_ISSUE_UPDATES", "DELIVER_WEBHOOK",
}


class Writer(Reader):
    def __init__(self, connection, engine, token_use, operation, *, browser=False):
        super().__init__(connection, engine, token_use and not browser)
        self.browser = browser
        self.savepoint = {"DELETE_PROJECT": "project_removal", "RUN_ISSUE_IMPORT": "issue_row"}.get(operation.name)
        if operation.name in ("IMPORT_GIT_PUSH", "RECOVER_GIT_PUSH", "SYS_FETCH", "SYS_APPLY"):
            # Match the bounded SQLite batch budget without extending the per-statement limits.
            self.deadline = time.monotonic() + 30
        self.permissions = operation.value
        self.storage_verified = False

    def _require(self, action, table, column=None):
        if table in ("attachments", "python_attachment_removals") and not self.storage_verified:
            raise ValueError("Attachment storage has not been verified")
        if (action, table, column) not in self.permissions:
            raise ValueError("Unsupported server mutation")

    def execute(self, sql, args=()):
        sql = sql.strip()
        if sql.startswith("SELECT ") or sql == TOKEN_UPDATE:
            return super().execute(sql, args)
        if self.browser and sql == SESSION_UPDATE:
            return self._run(sql, args)
        if self.savepoint and sql in (f"SAVEPOINT {self.savepoint}", f"ROLLBACK TO {self.savepoint}",
                                      f"RELEASE SAVEPOINT {self.savepoint}"):
            return self._run(sql, args)
        returning = False
        if match := re.match(r"INSERT INTO ([a-z_]+)\s*\(", sql):
            table = match[1]
            self._require(sqlite3.SQLITE_INSERT, table)
            if self.engine == "postgresql" and table in GENERATED_IDS:
                sql += " RETURNING id"
                returning = True
        elif match := re.fullmatch(r"UPDATE ([a-z_]+) SET (.+?)\s+WHERE\s+.+", sql, re.S):
            # An inner WHERE can hide later assignments from the simple template match.
            if "SELECT " in match[2]:
                from python_core_tracker_writes import APPLY_RATIOS, CLOSE_ISSUES

                if sql == APPLY_RATIOS:
                    columns = ("done_ratio", "lock_version")
                elif sql == CLOSE_ISSUES:
                    columns = ("closed_on",)
                else:
                    raise ValueError("Unsupported server update")
                for column in columns:
                    self._require(sqlite3.SQLITE_UPDATE, "issues", column)
                return self._run(sql, args)
            # The download counter is the only remaining expression containing a comma.
            assignments = match[2].replace("coalesce(downloads,0)", "downloads")
            for assignment in assignments.split(","):
                column, equal, _ = assignment.partition("=")
                if not equal:
                    raise ValueError("Invalid assignment")
                self._require(sqlite3.SQLITE_UPDATE, match[1], column.strip())
        elif match := re.match(r"DELETE FROM ([a-z_]+)\s+WHERE\s", sql):
            self._require(sqlite3.SQLITE_DELETE, match[1])
        else:
            raise ValueError("Unsupported server statement")
        result = self._run(sql, args)
        if returning:
            result.lastrowid = result.fetchone()[0]
        return result

    def executemany(self, sql, rows):
        for row in rows:
            self.execute(sql, row)


_LOCK_SQL = {
    "postgresql": ("SELECT pg_try_advisory_lock(734613, 1)", "SELECT pg_advisory_unlock(734613, 1)"),
    "mysql": ("SELECT GET_LOCK(CONCAT('redmine:', MD5(DATABASE())), 0)",
              "SELECT RELEASE_LOCK(CONCAT('redmine:', MD5(DATABASE())))"),
}


def _lock(db, engine):
    # Acquire a session lock before starting the snapshot.
    with db.cursor() as cursor:
        cursor.execute(_LOCK_SQL[engine][0])
        locked = cursor.fetchone()[0]
    db.rollback()
    if locked != 1:
        raise ValueError("Database writer busy")


def _unlock(db, engine, driver_error):
    # Closing a socket need not wait for the server to release session locks.
    # A following notification claim can arrive before the server sees EOF.
    try:
        with db.cursor() as cursor:
            cursor.execute(_LOCK_SQL[engine][1])
            cursor.fetchone()
    except driver_error:
        # The transaction already ended. Dedicated connection teardown is the
        # fallback and a committed mutation must not be reported as retryable.
        pass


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
                           charset="utf8mb4", client_flag=pymysql.constants.CLIENT.FOUND_ROWS, local_infile=False, connect_timeout=3,
                           read_timeout=3, write_timeout=3), pymysql.MySQLError


def _begin(db, engine, writing):
    mode = "READ WRITE" if writing else "READ ONLY"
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


def check_git_constraints(db, *, deleting, expected):
    """Check the active session and the keys used for connection revocation."""
    if db.engine == "postgresql":
        if db.execute("SELECT current_setting('session_replication_role')").fetchone()[0] != "origin":
            raise ValueError("Git host writes require foreign keys")
        query = """
            SELECT child.relname,src.attname,parent.relname,dst.attname,
                   CASE fk.confdeltype WHEN 'c' THEN 'CASCADE' WHEN 'r' THEN 'RESTRICT' END
            FROM pg_constraint fk
            JOIN pg_class child ON child.oid=fk.conrelid
            JOIN pg_class parent ON parent.oid=fk.confrelid
            JOIN pg_attribute src ON src.attrelid=child.oid AND src.attnum=fk.conkey[1]
            JOIN pg_attribute dst ON dst.attrelid=parent.oid AND dst.attnum=fk.confkey[1]
            WHERE fk.contype='f' AND fk.convalidated AND cardinality(fk.conkey)=1
              AND child.relnamespace='public'::regnamespace AND parent.relnamespace='public'::regnamespace
              AND parent.relname IN ('git_host_connections','git_host_change_request_discovery_runs')
              AND EXISTS (SELECT 1 FROM pg_trigger t WHERE t.tgconstraint=fk.oid AND t.tgrelid=fk.confrelid
                          AND (t.tgtype & 8)<>0 AND t.tgenabled IN ('O','A'))
        """
    else:
        if db.execute("SELECT @@SESSION.foreign_key_checks").fetchone()[0] != 1:
            raise ValueError("Git host writes require foreign keys")
        query = """
            SELECT k.TABLE_NAME,k.COLUMN_NAME,k.REFERENCED_TABLE_NAME,k.REFERENCED_COLUMN_NAME,r.DELETE_RULE
            FROM information_schema.KEY_COLUMN_USAGE k
            JOIN information_schema.REFERENTIAL_CONSTRAINTS r
              ON r.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND r.CONSTRAINT_NAME=k.CONSTRAINT_NAME
              AND r.TABLE_NAME=k.TABLE_NAME
            WHERE k.TABLE_SCHEMA=DATABASE() AND k.REFERENCED_TABLE_SCHEMA=DATABASE()
              AND k.REFERENCED_TABLE_NAME IN ('git_host_connections','git_host_change_request_discovery_runs')
              AND k.ORDINAL_POSITION=1 AND NOT EXISTS (
                  SELECT 1 FROM information_schema.KEY_COLUMN_USAGE other
                  WHERE other.CONSTRAINT_SCHEMA=k.CONSTRAINT_SCHEMA AND other.TABLE_NAME=k.TABLE_NAME
                    AND other.CONSTRAINT_NAME=k.CONSTRAINT_NAME AND other.ORDINAL_POSITION>1)
        """
    if deleting and not expected.issubset(set(db.execute(query))):
        raise ValueError("Incomplete Git host schema")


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


def check_git_worker(git_worker, operation, *, mixed):
    allowed = GIT_WORKERS.get(git_worker)
    if not allowed or mixed or (operation is not None and operation.name not in allowed):
        raise ValueError("Unsupported Git worker operation")


@contextmanager
def server_snapshot(config, token_use, operation=None, *, browser=False, git_worker=None, incoming=False):
    check_incoming(incoming, operation, mixed=token_use or browser or git_worker is not None)
    if git_worker is not None:
        check_git_worker(git_worker, operation, mixed=token_use or browser)
    elif operation is not None and operation.name in GIT_WORKER_OPERATIONS:
        raise ValueError("Git worker operation requires a private transaction")
    if not browser and operation is not None and operation.name in (
            "BROWSER_GENERAL_SETTINGS", "BROWSER_SECURITY_SETTINGS", "BROWSER_DISABLE_TWOFA",
            "BROWSER_REPOSITORY", "BROWSER_COMMITTERS", "BROWSER_CREATE_REPOSITORY", "BROWSER_DELETE_REPOSITORY"):
        raise ValueError("These settings require a local browser")
    if browser and (operation is None or operation.name not in SERVER_BROWSER_OPERATIONS):
        raise ValueError("Unsupported local server operation")
    if operation is not None:
        if not config.writer or operation.name not in SERVER_OPERATIONS:
            raise ValueError("Server operation unavailable")
        config = replace(config, user=config.writer, writer=None)
    writing = token_use or operation is not None
    try:
        db, driver_error = _open(config)
    except Exception:
        raise ValueError("Server connection unavailable") from None
    try:
        with closing(db):
            if operation is not None:
                _lock(db, config.engine)
            try:
                _begin(db, config.engine, writing)
                reader = (Reader(db, config.engine, token_use) if operation is None
                          else Writer(db, config.engine, token_use, operation, browser=browser))
                _check_schema(reader)
                yield reader
                if writing:
                    db.commit()
            except BaseException:
                db.rollback()
                if operation is not None:
                    _unlock(db, config.engine, driver_error)
                raise
            if operation is not None:
                _unlock(db, config.engine, driver_error)
            elif not writing:
                db.rollback()
    except driver_error:
        raise ValueError("Server transaction unavailable") from None
