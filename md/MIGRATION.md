# Redmine Python Migration and Git Host Synchronization

## Status and completion criteria

The official Redmine 7.0.4 source and GPL-2.0-or-later license are the reference. The current application still runs on Rails. A Python source percentage, a proxy, or read-only shadow comparisons do not prove a migration. Completion requires the same externally observable behavior, data, authorization, and supported plugin behavior for every supported route and background operation.

The final architecture has a Python ASGI application as the public core. A private Ruby/Rails compatibility process remains available for unchanged Ruby plugins, their routes, hooks, Active Record extensions, and views. Routes move to Python only after differential tests cover success, denial, side effects, and plugin extensions. The Ruby process cannot be removed while unchanged Ruby plugins are required. A Python route that cannot preserve plugin behavior remains on the Ruby path until its compatibility bridge passes the same tests.

## Prepare and verify an offline SQLite copy

Use a **trusted, stopped Rails backup** and its matching Redmine attachment
directory. Keep an independent backup. On a disposable source copy, apply
the Rails migrations from this checkout, close all writers and finish any
SQLite checkpoint. Never remove a journal, WAL or shared memory file to
make this check pass. The command rejects databases with any such sidecar.

Use absolute canonical paths under the application account on POSIX.
The database parent, attachment root and output parent must be private
(mode 0700). Use a new output directory outside the web root and outside
the source directories. Reserve space for the database, its journal and
all referenced attachments. The output contains the original authentication
records and private data. Keep it isolated from production and public source.

```sh
umask 077
python3 tools/python_core_migrate.py copy "$SOURCE_DB" "$SOURCE_FILES" "$OUTPUT"
python3 tools/python_core_migrate.py verify "$SOURCE_DB" "$SOURCE_FILES" "$OUTPUT"
```

Both commands must succeed before use. The output contains
`redmine.sqlite3`, `files/` and a `READY` file with counts. A copy never
overwrites an existing directory. Discard interrupted copies and start
with a fresh path. Keep the output at its original location. Its file
store is bound to the database path and filesystem identity.

Verification compares the Rails catalog, indexes, constraints, triggers,
migration versions, typed rows, row identities and sequences. It checks
database integrity and foreign keys and rereads both sets of referenced
attachments. Each shared disk file is copied once. A legacy MD5 digest
is checked against the source bytes and replaced by SHA-256 only on the
copy. The command adds the Python attachment storage binding and empty
cleanup and file notification queues. It skips caches and unreferenced
source files. The current file store requires standard Redmine disk
names and files up to 64 MiB. Missing files, unsafe links, plugin markers,
nonempty Active Storage tables and existing standalone tables stop migration.

Run `verify` before the first API request or additional queue setup. Even
a download can change the database. A successful comparison applies to
that snapshot only. For an isolated trial, use `$OUTPUT/redmine.sqlite3`
and `$OUTPUT/files` with the [standalone core](#standalone-python-core).
Keep outgoing delivery disabled. To roll back the trial, stop Python
and resume from the unchanged Rails backup. Reconcile any trial writes
separately. Use the separate importer below for PostgreSQL and MySQL.
Plugin compatibility requires independent verification.

## Return a standalone SQLite trial to Rails

Use this procedure to retain Python changes on a **new disposable SQLite
copy**. Keep the original Rails backup and the complete Python trial,
including queue history and private files. Stop both applications and all
workers. Do not merge independent edits or run this against a live database.

1. Use the unchanged Rails SQLite backup that seeded the trial as
   `$TEMPLATE`. It must have the same migrated schema, indexes, triggers,
   database properties and no standalone tables. The command uses its
   schema for comparison. All exported rows come from the trial.
2. Finish attachment cleanup, project deletions, mail and webhooks before
   stopping workers. Investigate failed, uncertain and in-flight work.
   Complete outstanding Python authentication challenges or let their
   two-minute lifetime elapse. Check the system clock before export. Never
   edit queue states to force an export. Stop writers and checkpoint SQLite.
3. Keep the private paths and ownership described above. Use the trial's
   bound database and attachment directory at their original paths.
   Choose a new output directory outside the source trees and web root.

```sh
umask 077
for action in export-rails verify-rails
do
  python3 tools/python_core_migrate.py "$action" \
    "$TRIAL/redmine.sqlite3" "$TRIAL/files" "$RETURN" \
    --template "$TEMPLATE" || exit 1
done
```

Both passes check the retained schema, typed rows, row IDs, sequence
counters, integrity, foreign keys and every referenced file against its
SHA-256 digest. The export omits the Python storage marker and known
standalone tables including completed queue records. The Python source
retains these records. The export also omits expired Python sign-in and
enrollment proofs. The result and `READY` include `expired_challenges`
when any are omitted. Live, future-dated, malformed or unrecognized
standalone proofs block the export. Other tokens, including API keys
and backup codes, must match exactly. Unexpected schema objects or unsupported queue
definitions stop the export. Investigate any unreferenced files in the
trial store before retrying. A rejected export must not be used.

Keep the verified `$RETURN/redmine.sqlite3`, `$RETURN/files` and `READY`
together. Test another copy in isolated Rails with delivery disabled.
Check authentication, permissions, edited issues, history and downloads
before switching writers. The verification compares snapshots and must
run before opening the export for writes. To abandon the return, keep
Rails stopped and resume the unchanged Python trial. Server database
restoration and plugin data require separate procedures.

Run the following regression test on a disposable SQLite test environment
with the matching migrations. It boots a fresh Rails process on a second
copy, checks private issue access, history and attachment downloads,
updates the issue through the Rails API and reads the changes back through
Python. It also rechecks the original export after the rehearsal.

```sh
RAILS_ENV=test bundle exec rails test test/integration/api_test/python_core_test.rb -i /offline_data_copy/
```

## Import PostgreSQL and MySQL backups

Use `tools/python_core_import.py` to convert a **trusted offline restore**
to the standalone SQLite format. PostgreSQL 18 and MySQL 8.4 have been
exercised with generated Rails fixtures. This procedure creates a SQLite copy. No server database is updated by this command.

1. Restore the backup on an isolated server with its matching attachment
   directory. Apply the Rails migrations from this checkout on the disposable
   restore. Freeze all writers, jobs, sequence users and schema changes until
   verification finishes. Keep an independent backup. Use a dedicated
   application database with no plugins. Keep the original server offline.
2. Create a fresh, private SQLite template with the same checkout using
   `bin/rails db:migrate` in a separate disposable environment configured
   for SQLite. Start without a schema dump from another adapter. Close
   the database and checkpoint it. The importer uses the template's schema,
   indexes and triggers. No template rows or server-specific SQL objects
   are copied. Review custom constraints, indexes, collations and triggers
   separately before attempting any cutover.
3. Follow the [private path and attachment rules](#prepare-and-verify-an-offline-sqlite-copy).
   Allow space for both a temporary conversion database and a complete
   output copy. Use the same application account for the private socket
   directory and the import. Use a local server with no other clients.
   PostgreSQL uses the socket **directory** on port 5432 and the public
   schema. MySQL uses the socket **file** and requires InnoDB with a
   unit auto-increment step and offset.
4. Install the optional drivers using
   `python3 -m pip install -r requirements-python-import.txt`.
   Psycopg requires a local libpq installation. Grant the reader visibility
   of the entire schema and read access to every table and PostgreSQL
   sequence. Clear unrelated database connection environment overrides.
   Use local socket authentication or supply a single password line through
   standard input with `--password-stdin`. Never put a password in arguments.

For PostgreSQL, run both commands with the same restored source.

```sh
umask 077
for action in copy verify
do
  python3 tools/python_core_import.py "$action" postgresql \
    "$TEMPLATE" "$SOURCE_FILES" "$OUTPUT" --socket "$PG_SOCKET_DIR" \
    --database "$DATABASE" --user "$READER" || exit 1
done
```

For MySQL, use a fresh output path and the local socket file.

```sh
umask 077
for action in copy verify
do
  python3 tools/python_core_import.py "$action" mysql \
    "$TEMPLATE" "$SOURCE_FILES" "$OUTPUT" --socket "$MYSQL_SOCKET" \
    --database "$DATABASE" --user "$READER" || exit 1
done
```

Each invocation reads a new repeatable, read-only snapshot. It checks
table and column names, compatible types, primary keys, Rails migrations,
constraints on the SQLite copy and sequence positions. It reads each server
row twice to check converted values, including duplicate join rows, binary
Wiki history, dates, UTC timestamps and booleans. Source sequence counters
must be valid and cannot lag behind the highest ID. PostgreSQL requires
standard noncycling unit-step sequences with a cache of one. Server
sequences are outside transactional snapshot guarantees, so a running
source is unsafe even with repeatable reads.

The final SQLite copy uses the same independent row and file checks as
the offline SQLite procedure. Its table and row counts include SQLite's
sequence table. Verify before starting the application. Keep delivery
disabled during trials. To roll back, stop the trial application and
resume from the original server backup after reconciling any trial writes.

For a local regression test, prepare a **disposable** Rails test database
ending in `_test` on each server with socket authentication. Use the matching
test configuration and an isolated SQLite template. This test loads fixtures,
replaces test attachment records with a generated binary attachment, imports
the committed rows, downloads the file with an API key and checks that
verification detects the resulting write. It also returns the changed
trial to a separate Rails SQLite copy using the same template and checks
the file bytes, issue fields and sequence counter there. Run this test alone.
To also test native recovery, set `REDMINE_RESTORE_TEST_DATABASE` to a
separate schema-only target ending in `_restore_test` as described below.
The Rails test user must have access to both databases. The optional
`REDMINE_RESTORE_TEST_WRITER` selects a separate restore account. This
test writes to the restored database and consumes it for the next run.

```sh
REDMINE_IMPORT_TEST_READER="$READER" \
REDMINE_IMPORT_TEST_TEMPLATE="$TEMPLATE" \
REDMINE_IMPORT_TEST_PYTHON="$VIRTUAL_ENV/bin/python" \
  bin/rails test test/integration/api_test/python_core_import_test.rb
```

## Restore a Python trial to PostgreSQL or MySQL

Use `tools/python_core_restore.py` on a dedicated offline server. First
[export and verify a Rails SQLite return](#return-a-standalone-sqlite-trial-to-rails).
For a trial imported from a server, use the same SQLite template as the
import. Keep the stopped trial, template, verified return and original
backups intact. Only plugin-free data is supported.

1. Prepare a **new** local database ending in `_restore` or
   `_restore_test`. Load a trusted native schema-only dump from a clean
   instance migrated with this checkout on the same engine. Preserve
   foreign keys, indexes, sequences, functions and triggers. For example,
   use PostgreSQL `pg_dump --schema-only` or MySQL `mysqldump --no-data`
   on that reference. Inspect the dump before loading it into the new
   database. Running migrations alone creates seed records and the
   restore will refuse that destination. Never clear an existing database
   to make it qualify.
2. Use the private socket, optional drivers, UTC clock and path rules for
   offline imports. Stop all other clients and jobs. Use a dedicated
   account with full visibility of the target schema, read and insert
   access to all application tables, and permission to restart PostgreSQL
   sequences or alter MySQL table counters. Keep constraints enabled.
   Allow space for a complete second copy of the attachment store.
3. Choose `postgresql` and the socket directory or `mysql` and the socket
   file. Use a fresh private output path outside all source directories.
   Use socket authentication or add `--password-stdin` and provide one
   password line to each invocation through a protected pipe.

```sh
umask 077
for action in restore verify
do
  python3 tools/python_core_restore.py "$action" "$ENGINE" \
    "$TRIAL" "$TEMPLATE" "$RETURN" "$OUTPUT" \
    --socket "$SOCKET" --database "$TARGET" --user "$WRITER" || exit 1
done
```

On MySQL, Python edits can require more precision than the original
second-resolution columns allow. The default preflight rejects such a
restore before changing the schema. After reviewing the destination,
append `--mysql-microseconds` to the **restore command only** to change
the necessary plain DATETIME or TIMESTAMP columns to precision 6. This
requires explicit timestamp defaults. Customized columns need separate
review. Verify the resulting schema before use.

The tool inserts into empty application tables in foreign key order.
It loads an empty migration ledger or checks an existing one. Rails
environment metadata stays local to the target. It checks the foreign
key column pairs against SQLite, mapped types,
every application row, duplicate joins, counters including deleted IDs,
and attachment bytes. A fresh read-only connection verifies committed
data before the tool writes `$OUTPUT/READY`. Both commands must succeed
before opening Rails against the target and `$OUTPUT/files`. Keep jobs
and external deliveries disabled during the rehearsal. Check the target
environment, schema-specific constraints and permissions separately.

MySQL precision and counter changes can survive rollback. A late failure on either
engine can leave committed data without a completion record. Quarantine
the failed target and output and start again with a new pair. Never
retry against an occupied target. Preserve the verified input for
recovery. Verification compares stopped snapshots and will fail after
Rails writes, including changes to download counts.

## Direct PostgreSQL and MySQL reads

The standalone core can serve the 39 [public REST paths](#standalone-python-core)
directly from PostgreSQL 18 or MySQL 8.4. Each GET or HEAD opens a fresh
repeatable-read transaction. Use this mode with a trusted, plugin-free test
database at the migrations in this checkout. Use the [separate writer](#direct-project-and-issue-writes) for project and issue saves.
See [time and file operations](#direct-time-entries-and-file-transfers) and
[personal account edits](#direct-personal-account-edits) for additional modes.
For local sign-in, see [direct browser accounts](#direct-browser-accounts). A connection or
schema failure returns 503 without switching to SQLite or Rails. The health
endpoint only checks the process.

Install the optional drivers alongside the core. Use a canonical absolute
socket directory owned by the process user with mode 0700. PostgreSQL uses
the directory on port 5432. For MySQL set the engine to `mysql` and supply
the full socket filename in that directory. Use local authentication and
a dedicated account with SELECT on the application tables. Use the public
schema on PostgreSQL and InnoDB on MySQL. Match Rails and database sessions
to UTC, including MySQL's `time_zone` setting. Set `TZ=UTC` for the Rails
test process. If the MySQL server uses local time, add
`variables: { time_zone: "+00:00" }` to the Rails test connection before
loading fixtures. The Python adapter sets UTC on its own session.

```sh
python3 -m pip install -r requirements-python-front-controller.txt -r requirements-python-import.txt
unset REDMINE_PYTHON_CORE_SQLITE_DB
export REDMINE_PYTHON_CORE_DB_ENGINE=postgresql
export REDMINE_PYTHON_CORE_DB_SOCKET=/private/redmine/socket
export REDMINE_PYTHON_CORE_DB_NAME=redmine_test
export REDMINE_PYTHON_CORE_DB_USER=redmine_reader
export REDMINE_PYTHON_CORE_PUBLIC_HOST=redmine.example
export REDMINE_PYTHON_CORE_FILES=/private/redmine/files
umask 077
python3 -m uvicorn --app-dir tools python_core:create_app --factory \
  --uds "$(mktemp -d)/core.sock" --no-proxy-headers --no-access-log --ws none
```

Enable the REST API in Rails. Mount matching attachment storage read-only
for attachment detail requests. For authenticated reads, enable each
resource's credential mode separately and follow the [HTTPS requirements](#authenticated-account-reads).
Only API key accounting requires an extra grant, UPDATE on the
`updated_on` column of `tokens`. A valid key can record usage on a denied
project request. Rendering errors roll the transaction back. Grant no other
write privileges. Leave browser, download and write modes off.

The adapter checks migration IDs, table types and plugin markers. It stops
starting queries after five seconds and requests a two-second SELECT timeout.
It rejects results over 4,096 rows or 8 MiB and text or binary values over
64 KiB. Test large projects, collations and custom fields separately.

To compare responses with Rails, run the following test alone on each
disposable, migrated server database ending in `_test`. Configure Rails
to use the matching local socket and an account that can load fixtures.
The test commits fixture changes so Python can read them independently.
The separate reader needs the timestamp grant for this test.

```sh
REDMINE_SERVER_TEST_PYTHON="$(command -v python3)" REDMINE_SERVER_TEST_READER=redmine_reader \
  bundle exec rails test test/integration/api_test/python_core_server_test.rb
```

## Direct project and issue writes

The local [server connection](#direct-postgresql-and-mysql-reads) also
supports the operations below on an isolated, plugin-free database. All
three switches default to `off`. Each accepts `oauth` or `oauth+api-key`.
Follow the [HTTPS requirements](#authenticated-account-reads).

| Switch after `REDMINE_PYTHON_CORE_` | REST operations with JSON or XML suffixes |
| --- | --- |
| `PROJECT_WRITE_MODE` | Create a project, update its fields or hierarchy, close, reopen, archive and unarchive |
| `ISSUE_WRITE_MODE` | Create a ticket or subtask, including watcher and custom field assignments |
| `ISSUE_UPDATE_MODE` | Edit a ticket, change its parent and add journal notes |

Use an exclusive test copy. Stop Rails, other writers and external workers
on this database before switching. All Python saves take a nonblocking
database session lock before opening a repeatable-read snapshot. This
serializes tree and board capacity checks across Python processes. Rails
does not acquire this lock. A busy writer returns 503. Check persisted
state before retrying an interrupted request. Supply the last observed
`lock_version` when editing issues to detect stale updates. See the
[issue copy and deletion controls](#direct-issue-copies-and-deletions)
before extending privileges. File operations and inline time logging need separate switches.

1. Back up the original database and files. Set the socket, database,
   engine and reader as described above. With the server offline to
   application traffic, initialize the queue and storage tables. Use a local
   provisioning account for this command only.

   ```sh
   unset REDMINE_PYTHON_CORE_DB_WRITER
   REDMINE_PYTHON_CORE_DB_USER=redmine_setup python3 tools/python_core_server_queues.py init
   ```

2. Give a separate writer SELECT on the application tables. Grant only
   the mutations in the enabled operations in `tools/python_catalog.py`
   (`CREATE_PROJECT`, `UPDATE_PROJECT`, `PROJECT_STATUS`, `CREATE_ISSUE`,
   `UPDATE_ISSUE`). Omit `attachments` and `python_attachment_removals`.
   Limit UPDATE to the listed columns. PostgreSQL also needs USAGE on
   sequences for inserted rows. Grant UPDATE on `tokens.updated_on` for
   API keys. The service needs no DDL privileges. Verify the grants on a
   disposable database before use.

   ```sh
   export REDMINE_PYTHON_CORE_DB_WRITER=redmine_writer
   export REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE=oauth
   export REDMINE_PYTHON_CORE_ISSUE_WRITE_MODE=oauth
   export REDMINE_PYTHON_CORE_ISSUE_UPDATE_MODE=oauth
   ```

3. Start the standalone service. A save queues eligible notifications and
   webhooks in the same transaction as the change. A failed queue insert
   or render rolls the change back. Run workers separately with SELECT
   access and only the queue UPDATE columns in `DELIVER_ISSUES`,
   `DELIVER_ISSUE_UPDATES` and `DELIVER_WEBHOOK`. Keep the REST API enabled
   for the service and the workers. The workers recheck
   eligibility, commit the claim, then contact the configured local relay
   or approved webhook endpoint. Investigate uncertain deliveries before
   retrying. These commands process one delivery at a time.

   ```sh
   export REDMINE_PYTHON_CORE_DB_WRITER=redmine_worker
   python3 tools/python_core_server_queues.py issue --smtp-port 2525
   python3 tools/python_core_server_queues.py update --smtp-port 2525
   python3 tools/python_core_server_queues.py webhook --policy /private/redmine/webhooks.json
   ```

For integration tests only, give the test writer both sets of permissions,
use empty queues and add `REDMINE_SERVER_TEST_WRITER=redmine_writer` to the
Rails comparison command above. Tests use committed fixtures and replace
SMTP and webhook transport with local mocks. Keep the original backup
separate. The offline Rails importer expects an unmodified Rails schema
without these extra queue tables.

### Direct administrative projects and copies

On a plugin-free PostgreSQL or MySQL test copy, use the [administrator
list and forms](#project-directory-and-creation) with header authentication.
Enable `REDMINE_PYTHON_CORE_PROJECT_ADMIN_MODE` for reads. For copy and
status actions, also enable `REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE` for the
same credential, use the dedicated writer and grant the required operations
in `tools/python_catalog.py` (`COPY_PROJECT` and `PROJECT_STATUS`). Include
sequence usage for generated IDs on PostgreSQL. Use [browser project administration](#browser-project-administration)
for local sessions. Keep the browser deletion workflow on Rails.

Before copying attachments, [bind the server storage](#direct-project-and-release-files)
and enable `REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE` for the same credential.
A copy that needs attachment rows fails as a unit if that permission or
binding is missing. Verify access to shared backing files before changing
visibility. Set up notification and webhook queues before copying. The
notification checkbox controls email, independently of webhooks.

Run the server integration tests with `-i /direct_project_administration/`
on each adapter. Compare selections, tree links, role grants and files
against Rails. Reload stale forms after an upgrade. To disable these
administrative forms, turn off the admin switch and restart. Previously
committed projects remain in the database.

### Direct project settings

On an exclusive PostgreSQL or MySQL test copy, review existing project
switches before upgrading. They now cover HTML settings as well as REST.
For [local sessions](#direct-browser-projects), configure the browser switches
separately. For header authentication, use one HTTPS credential accepted by
every required switch.

- Enable `REDMINE_PYTHON_CORE_PROJECT_MODE` for an active project with
  `edit_project`. Open `/projects/{key}/settings` or `/projects/{key}/edit`
  for project information. Select `info` or `issues` with a path suffix
  such as `/settings/issues` or a single query such as `/settings?tab=issues`.
  Issue settings require the issue tracking module.
- To save [project fields and issue defaults](#project-settings-and-role-administration),
  enable `REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE` and provision the
  [project writer](#direct-project-and-issue-writes) with `UPDATE_PROJECT`
  privileges. Send a same-origin form to `/projects/{key}` with its tab and
  revision. Use PATCH, PUT or POST with the form's method override.
  Reload after HTTP 409 and review changes before resubmitting.
- Removing inherited roles can revoke access immediately. A nonadministrator
  with permission to disable inheritance must confirm the change. The
  [Members tab](#direct-group-and-member-forms) has separate switches.
  [Versions and categories](#direct-roadmaps-and-release-management) use
  the roadmap switches. The [Activities tab](#direct-custom-fields-and-enumerations)
  uses the field administration switches. Keep unsupported fields on Rails.

### Direct roadmaps and release management

Use the [server connection](#direct-postgresql-and-mysql-reads) on an
exclusive plugin-free copy. For [local sessions](#direct-browser-projects),
configure browser roadmaps separately. All switches
below use the prefix `REDMINE_PYTHON_CORE_`, default to `off` and accept
`oauth` or `oauth+api-key` over HTTPS.

| Switch | Access |
| --- | --- |
| `CATEGORY_WRITE_MODE` | [Issue category API](#issue-category-writes) including reassignment on deletion |
| `VERSION_WRITE_MODE` | [Version API](#project-version-writes) including sharing, custom fields and project defaults |
| `ROADMAP_MODE` | [Roadmap and version pages](#roadmaps-versions-and-issue-categories), text exports, grouping and authorized project settings |
| `ROADMAP_WRITE_MODE` | HTML editing and closing completed versions with a credential accepted by both roadmap switches |

The project must have issue tracking enabled. Check `manage_categories`
and `manage_versions` separately on the active project. JSON and XML
reads retain their own `CATEGORY_MODE` and `VERSION_MODE` controls.
The settings tabs accept `/projects/{key}/settings/versions` and
`/projects/{key}/settings/categories`, or the corresponding `tab` parameter.
Submit same-origin forms with a fresh revision. Reload after a conflict.
Use the [file API](#direct-time-entries-and-file-transfers) for uploads.

Configure a [dedicated writer](#direct-project-and-issue-writes) before
enabling writes. Grant the tables and columns for the corresponding
`WriteOperation` entries in `tools/python_catalog.py`. Category writes use
`CREATE_CATEGORY`, `UPDATE_CATEGORY` and `DELETE_CATEGORY`. Version writes
use `CREATE_VERSION`, `UPDATE_VERSION` and `DELETE_VERSION`. HTML editing
needs both sets and `CLOSE_VERSIONS`. Include sequence privileges on
PostgreSQL. Grant attachment cleanup only with verified storage and the
matching attachment write credential.

Review related issues before deleting categories or reducing version
sharing. These changes may update issue locks, create journals and queue
notifications. Review pending deliveries before starting workers. Remove
release files explicitly before deleting a version.

### Direct issue dependencies and schedules

On an exclusive, plugin-free [server database](#direct-postgresql-and-mysql-reads),
enable only the required switches below. Each uses the prefix
`REDMINE_PYTHON_CORE_` and accepts `oauth` or `oauth+api-key` over HTTPS.
All default to `off`.

| Switch | Access |
| --- | --- |
| `ISSUE_MODE` | [Gantt](#standalone-gantt-pages) HTML, PDF and PNG and [calendar](#standalone-issue-calendars) HTML, globally or within a project |
| `PREFERENCE_WRITE_MODE` | [Save Gantt defaults](#saving-gantt-defaults) with a credential also accepted by `ISSUE_MODE` |
| `RELATION_MODE` | Read issue relations through the REST API |
| `RELATION_WRITE_MODE` | [Create and delete relations](#issue-relation-writes) independently of issue edits and relation reads |

Use the [dedicated writer and queue setup](#direct-project-and-issue-writes)
for either write switch. Grant the mutations in `CREATE_RELATION` and
`DELETE_RELATION` for relation writes and `SAVE_PROJECT_PREFERENCES` for
Gantt defaults. Include PostgreSQL sequence usage for inserted rows.
A precedence link can reschedule successors and update journals. Check
working days, dates, locks and queued deliveries before accepting a copy.
Reload the chart after a stale preference response (409).

Use [issue actions](#direct-issue-actions) on the Gantt chart and calendar.
For local sessions, use [browser issue settings](#direct-browser-issues).
For header-based query edits, enable the [query editor](#direct-lists-reports-and-saved-queries).
To exercise both adapters, run
the server integration suite above with its reader and writer accounts and
the filter `-i /direct_schedule/`.

### Direct lists, reports and saved queries

Use the [server connection](#direct-postgresql-and-mysql-reads) on an
exclusive plugin-free database. The following switches use the prefix
`REDMINE_PYTHON_CORE_`, default to `off` and accept `oauth` or
`oauth+api-key` over HTTPS.

| Switch | Access |
| --- | --- |
| `ISSUE_MODE` | [Global and project issue lists](#authenticated-issue-reads), CSV, PDF, issue and change feeds, [project reports](#project-issue-reports) and their CSV detail exports |
| `TIME_ENTRY_MODE` | [Global and project time lists](#time-list-exports-and-saved-queries), CSV, Atom and [time reports](#time-entry-forms-and-reports) |
| `QUERY_MODE` | Saved query menus and REST indexes |
| `QUERY_WRITE_MODE` | Query forms for an enabled domain, including Gantt and calendar filters |

A saved list uses its domain's read permissions. The editor requires the same
credential to pass the domain, query read and query write checks. Forward
the original HTTPS Origin on form writes. Use the [dedicated writer](#direct-project-and-issue-writes)
with the grants for `CREATE_QUERY`, `UPDATE_QUERY`, `UPDATE_GANTT_QUERY`
and `DELETE_QUERY`. Include PostgreSQL sequence usage for `queries`.
Changing public queries to private or role visibility clears affected
project defaults. Reload the editor after a stale revision response (409).

Server lists support GET and HEAD. Issue and time REST writes remain
independent. For local sessions, see [browser issues](#direct-browser-issues)
and [browser time tracking](#direct-browser-time-tracking). Run the server integration suite with
`-i /direct_queries/` to check both adapters with restricted accounts.

### Direct issue pages and forms

Use an exclusive, plugin-free [PostgreSQL or MySQL copy](#direct-postgresql-and-mysql-reads)
and a trusted same-origin HTTPS gateway that supplies header credentials.
Enable `REDMINE_PYTHON_CORE_ISSUE_MODE` for [issue reads](#authenticated-issue-reads).
Open `/issues/:id` or `/issues/:id.html` from a list or board. Use
`/issues/:id.atom` for journal entries and `/issues/:id.pdf` for a printable
report. Each format applies issue visibility and private note permissions.
File links require [bound storage and downloads](#direct-time-entries-and-file-transfers).

For [new and copied issues](#new-and-copied-issues), enable
`REDMINE_PYTHON_CORE_ISSUE_WRITE_MODE` for the same credential and configure
the [dedicated writer and delivery queues](#direct-project-and-issue-writes).
Use `CREATE_ISSUE` and, for copies, `COPY_ISSUE` grants. Project previews use
`POST /issues/preview?project_id=:id`. POST JSON to `/issues` or
`/projects/:key/issues` to save. Supply the source lock version for a copy.
Reload on 409. Existing issue edits and previews require the separate
[issue update switch](#direct-kanban-and-scrum).

Run the server integration tests with `-i /direct_issue_pages/` on both
adapters. Test the project list, private issues, journal visibility and
stale copies before enabling form writes.

### Direct issue actions

Enable `REDMINE_PYTHON_CORE_ISSUE_MODE` on an exclusive, plugin-free
[server database copy](#direct-postgresql-and-mysql-reads). Select up to
100 visible issues on a list, Gantt chart or calendar. The [context
menu](#issue-context-menu) checks every selected issue. Each mutation
also requires the same HTTPS header credential to pass its own switch,
project permissions and OAuth scopes where applicable.

Use the [dedicated writer and queues](#direct-project-and-issue-writes).
The switches below use the prefix `REDMINE_PYTHON_CORE_`, default to
`off` and accept `oauth` or `oauth+api-key`.

| Action | Switch | Writer operations |
| --- | --- | --- |
| Quick change or [bulk edit](#bulk-issue-editing) | `ISSUE_UPDATE_MODE` | `UPDATE_ISSUE` |
| [Bulk copy](#bulk-issue-copying) | `ISSUE_WRITE_MODE` | `COPY_ISSUE` |
| [Review and delete](#bulk-issue-deletion) | `ISSUE_DELETE_MODE` | `DELETE_ISSUE` |
| [Watchers](#issue-watcher-writes) | `WATCHER_MODE` | `ADD_WATCHER`, `REMOVE_WATCHER` |

Forward the original HTTPS Origin for URL-encoded form submissions.
Include PostgreSQL sequence usage for inserts. Review the lock versions
again after a 409. A 422 can mean some edits or copies succeeded. Retry
only the issues linked in the result. For attachments, configure
[verified storage](#direct-time-entries-and-file-transfers) and attachment
writes. Copies share the original bytes. Removing the last reference
schedules physical cleanup after commit.

Confirm deletion with POST to `/issues/bulk_delete`. Check the affected
subtasks and logged time before confirming. The separate JSON and XML
DELETE endpoints remove records immediately. Run the server suite with
`-i /direct_selection/` on each adapter.

### Direct Kanban and Scrum

On an exclusive, plugin-free PostgreSQL or MySQL copy, use the
[server connection](#direct-postgresql-and-mysql-reads) with HTTPS header
credentials. Set each required switch after `REDMINE_PYTHON_CORE_` to
`oauth` or `oauth+api-key`. All default to `off`.

- Enable `ISSUE_MODE` for [boards and backlogs](#standalone-kanban-and-scrum).
  Project editors can also read sprint history and WIP limits.
- Add `AGILE_WRITE_MODE` for sprint planning, assignments and limits.
  Grant the [dedicated writer](#direct-project-and-issue-writes) the operations
  `CREATE_SPRINT`, `EDIT_SPRINT`, `TRANSITION_SPRINT`, `ASSIGN_SPRINT` and
  `SET_BOARD_LIMIT`. Include PostgreSQL sequence usage for inserted rows.
  Send URL-encoded forms with the original HTTPS Origin. POST new sprints.
  For existing records, POST with `_method=patch` and the form revision,
  or PATCH directly. Include the revision on PATCH to reject stale changes.
- Enable `ISSUE_UPDATE_MODE` independently for card edits. GET
  `/issues/:id/edit` and POST changes with the displayed `lock_version`.
  Use `POST /issues/preview?issue_id=:id` for previews. Apply the same
  workflow permissions, writer grants and delivery queues as REST issue
  updates. Hidden issues count toward the project limit.

The same credential must pass the read and applicable write checks.
For local sessions, use [browser issue settings](#direct-browser-issues).
Run the server suite with `-i /direct_agile/` on each adapter to
compare card order, persisted history, stale writes and WIP enforcement.

## Direct custom fields and enumerations

Use a separate plugin-free PostgreSQL or MySQL test copy behind HTTPS and
the [dedicated writer](#direct-project-and-issue-writes). Enable REST.
Set `REDMINE_PYTHON_CORE_FIELD_ADMIN_MODE` to `oauth` or `oauth+api-key`
for HTML reads. Enable `REDMINE_PYTHON_CORE_FIELD_ADMIN_WRITE_MODE` for
the same credentials to edit. Both switches default to `off`. Restart
the service after changes. These switches control header credentials only.
Local sessions use the independent browser settings below.

Require administrator access, including the OAuth `admin` scope for
bearer tokens, except for [project activities](#custom-fields-enumerations-and-project-activities).
Delegated edits require `manage_project_activities` on a project with time
tracking enabled. Use only the required grants in `tools/python_catalog.py`
and include PostgreSQL sequence usage for inserts.

| Area | Writer operations |
| --- | --- |
| Field definitions and copies | `CREATE_FIELD`, `UPDATE_FIELD`, `DELETE_FIELD` |
| Enumeration choices on a field | `CREATE_FIELD_CHOICE`, `UPDATE_FIELD_CHOICES`, `DELETE_FIELD_CHOICE` |
| Shared priorities, document categories and activities | `CREATE_ENUMERATION`, `UPDATE_ENUMERATION`, `DELETE_ENUMERATION` |
| Activity overrides | `UPDATE_ACTIVITIES`, `RESET_ACTIVITIES` |

Compare role, project and tracker assignments with Rails before use.
Turning off multiple values requires confirmation when values exist.
The editor keeps the highest value ID per owner. Back up the database
before confirming a collapse, reassignment or removal. A reset stops
if a role still uses the project activity. Resolve the default and retry.
Keep unsupported formats and attachment-backed edits on Rails.

Run the [server integration suite](#direct-postgresql-and-mysql-reads)
with `REDMINE_SERVER_TEST_WRITER` and `-i /direct_field_administration/`
on both adapters. Test stale forms, revocation, hidden values, linked
records and blocked resets. To roll back, turn off both modes and restart.
Disabling the editor leaves committed changes in place.

## Browser custom fields and activities

Enable [local sign-in](#direct-browser-accounts) on a plugin-free test copy.
The following switches use the `REDMINE_PYTHON_CORE_BROWSER_` prefix.
All default to `off`. Local sessions work with REST disabled. Requests
with authorization headers still follow the header access policy.

| Switch | Values | Access |
| --- | --- | --- |
| `FIELD_ADMIN_MODE` | `read`, `edit` | Administrators can open custom fields and enumerations from My account. Editing includes copies and choice management. |
| `FIELD_DELETE_MODE` | `delete`, `delete+files` | Enable confirmed field, choice and shared enumeration deletion with field editing. |
| `PROJECT_ACTIVITY_MODE` | `read`, `edit` | Requires browser project access, time tracking and the Manage project activities permission on an active project. |
| `PROJECT_ACTIVITY_RESET_MODE` | `reset`, `reset+files` | Enable confirmed resets with project activity editing. Time entries return to shared activities. |

Open `/projects/<identifier>/settings/activities` directly or use the
Activities tab when browser project settings are enabled. Project access
is independent of global administration. Each global write requires the
administrator's current password. Reload stale forms and review dependent
records before retrying. Use the writer grants in the preceding table.

Both file variants require [bound storage](#direct-project-and-release-files).
Without the corresponding file switch, removal of an enumeration or
override with attached files rolls back. Keep populated attachment field
definitions and Ruby regular expressions on Rails. Back up data and files
before enabling removal. Disable the relevant switches and restart to
withdraw access. Already committed transfers and removals persist.

## Browser site administration

Set `REDMINE_PYTHON_CORE_BROWSER_MODE=local` and
`REDMINE_PYTHON_CORE_BROWSER_SITE_ADMIN_MODE=read` to open **Administration**
from **My account** as an active administrator. The `/admin` menu links to
site settings and the management areas enabled separately for this
browser. The REST API can remain disabled. Use a plugin-free standalone
database with no concurrent Rails writers.

Set the site administration mode to `edit` to save **General**, **Display**,
**Authentication**, **Integrations**, **Projects**, **Users**, **Issue tracking**,
**Time tracking**, **Attachments**, **Email notifications**, **Incoming mail**
and **Repositories**.
In addition to the local browser grants, give the server writer permission
to insert `settings` rows and update only their `value` and `updated_on`
columns. PostgreSQL also needs usage of the settings ID sequence. Do not
add these grants to readers or queue workers. Review the title, welcome
message, page sizes, search limit, activity window, feed size, text format,
Rails cache preference, Wiki compression and reactions at `/settings`.
The site address and protocol are read-only. Keep plugin configuration and initial data loading on Rails.

Initialize the user mail queue and run the local user mail worker before
editing **Authentication**, **Integrations**, **Incoming mail** or
**Repositories**, or queuing test email. The server writer needs
insert access to `python_user_notifications` and usage of its PostgreSQL
sequence. Saving a change to a security-notified setting queues the changed
setting names and actor for active administrators in the same transaction.
The worker rechecks each recipient and skips stale or demoted accounts.
The notification omits request IP addresses and setting values.

Use **Email notifications** for sender, delivery format, events, header
and footer. Save first, then confirm your password again to queue a test
to your own primary address. A queued message does not confirm SMTP
delivery. The worker checks the address and administrator status again.

**Incoming mail** configures Rails and the optional
[private Python mail handler](#private-incoming-mail). Python checks enabled
patterns with its own regular expression syntax. Check compatibility
with Ruby before enabling processing. For both service APIs, leave the
key blank to keep the existing value. Replacement keys require 20 to
255 visible ASCII characters. The editors never display saved keys.

**Repositories** controls file history length and commit formatting in
the Python Git browser. Formatted messages use the isolated renderer
without Wiki or attachment context. Unavailable formatters fall back to
escaped text. The editor supports up to 32 commit rules and 256 keywords.
Python can update status, progress and time from explicitly trusted
local imports. Host sync stays reference-only. Rails still handles
automatic fetching on repository page visits.
For local registration and explicit imports see
[Repository web services](#repository-web-services).

Use **Authentication** for access, registration, password and session
policies. Missing `login_required` rows require sign-in locally. Select
public access explicitly to allow visitors. Registration and recovery
also require the standalone registration mode. The editor accepts password
lengths from 1 through 1024. Rails can use the saved automatic login and
longer session settings. Local sessions still expire after at most 24
hours or one idle hour. Require two-factor authentication only after
enabling `REDMINE_PYTHON_CORE_BROWSER_TWOFA_MODE=totp+manage`.

Disabling two-factor authentication with existing pairings requires the
same writer grants as authenticator removal, user administration in
`edit` mode, and a paired administrator. Check the count and confirm with
your password and a fresh authenticator or backup code. This clears all
reviewed pairings, backup codes and interactive login tokens and signs you
out. The standalone editor supports up to 256 TOTP pairings. Use Rails
for other schemes or larger sets.

Use **Integrations** for REST access, outgoing webhook delivery and the
Rails JSONP preference. Python continues to reject script callbacks.
Existing route permissions, credentials and worker requirements apply.
Git host ingress has separate controls.

Use **Display** for the language, date, time and user formats, avatars,
thumbnail preferences, creation menu and Wiki sorting. The local theme
variants use built-in styles on the home page, Display tab, project overview
and individual Wiki pages. The overview offers creation links for enabled
actions. Disabling attachment previews removes preview links in the issue
file list while retaining authorized downloads. Sorting links work on
simple tables in current browser Wiki pages with a header, 2 to 511 data
rows and up to 64 columns. Only the first 64 top-level tables are eligible.
Downloads and historical versions keep the source order.

Use **Projects** to set visibility, modules, trackers, creator role and
sequential identifiers for future projects. Choose all current and future
trackers or a fixed set. Uncheck all options to select none. Number the
directory columns in the desired order and choose a layout and optional
public global project query. Reload if the available choices change.

Use **Users** for additional email limits (0 to 255), allowed and denied
domains, self-deletion and new account defaults. Use ASCII domains or
Punycode. A leading dot matches subdomains. Denials take precedence.
The local self-deletion mode and last-administrator checks still apply.
New users inherit the selected notification, privacy, time zone and
automatic watching defaults. Choose a Rails time zone or keep the existing
IANA zone. Existing saved preferences stay intact.

Use **Time tracking** to require an issue or comment, limit hours per day
(0 disables the limit) and control zero hours, future dates and closed
issues. Order columns and select optional totals for hours or numeric
time entry and project fields. The settings form offers visible fields
supported by the local list. The global list includes Project first.
Totals cover matching visible entries across pages. A numeric project
value counts once per matching project within each group and once in
the overall total. Explicit saved totals override site defaults.

Use **Issue tracking** for copy and relation policies, assignee grouping,
progress, parent calculations, non-working days, dates and list defaults.
A blank due date offset leaves the date unset. Zero means today. The local
editor accepts offsets through 365000 days and requires at least one working
day. Export limits run from 0 to 5000 issues. Gantt limits run from 0 to
500 items and 1 to 24 months. The default query must be public and global.
Choose visible global custom fields and number columns in display order.
Subtasks and related issues always include the tracker and linked subject.
Their additional columns and table headers are optional.

HTML issue lists total the filtered issues across all pages. Saved query
totals override site defaults, including an explicitly empty selection.
Estimates and remaining hours use stored estimates and progress. Spent
hours use time entry permissions. Numeric custom fields contribute only
where the field is visible for the project and tracker. The assignee
display order does not grant project membership or assignment rights.

Use **Attachments** to set upload and ZIP limits in KiB, allowed and denied
extensions, the text display limit in KiB, the diff line limit and the ordered
list of character encodings. Enter one extension per comma-separated item.
A leading dot is optional, case is ignored and denials override allowances.
An empty allow list permits any extension that is not denied. Local storage
limits still apply. Zero sets a limit of zero.

The preview reader tries up to 16 listed encodings in order, such as
`UTF-8, Windows-31J, EUC-JP`. It falls back to UTF-8 with replacement for
invalid bytes. The editor lists supported names. Choose a matching encoding
for the entire text file or annotation. Diffs use a separate choice for each
line. Raw downloads and patch downloads always retain their original bytes.

Submit the complete form to `/settings/edit` with your current password.
A stale review returns 409. Reload before resubmitting. A successful save
changes only the edited settings in one transaction. Existing
formatted content uses the selected formatter on subsequent reads.
The cache preference is stored for Rails. Restart Rails or clear its
settings cache before switching back to it. Set the mode to `read` to
stop edits or `off` (default) to remove these routes. Revoke the extra
grants when no longer needed. Changing the mode preserves saved values.

## Browser role administration

Use [local sign-in](#direct-browser-accounts) on a plugin-free test copy of
SQLite, PostgreSQL or MySQL. Sign in as an administrator and open **Manage
roles and permissions** from the account page. Both switches default to
`off` and are independent of API keys and OAuth.

- `REDMINE_PYTHON_CORE_BROWSER_ROLE_ADMIN_MODE=read` enables the directory at
  `/roles`, the permissions report and its CSV export. Select up to 32 roles
  to compare on screen. Treat exports as private data.
- Set the same switch to `edit` for role creation, copying, ordering, visibility,
  delegation, tracker restrictions and permission changes. Grant `CREATE_ROLE`,
  `UPDATE_ROLE` and `UPDATE_PERMISSIONS` using the
  [server writer setup](#direct-project-and-issue-writes). Select the workflow
  source when creating a role. The workflow editor has separate controls.
- To remove unused roles also grant `DELETE_ROLE` and set
  `REDMINE_PYTHON_CORE_BROWSER_ROLE_DELETE_MODE=delete`. Review the role and
  confirm before saving. Removal deletes its workflow rules and links to
  custom fields, saved queries and managed roles. Built-in roles and roles
  assigned to members cannot be deleted. Enable the
  [membership pages](#browser-project-settings-and-members) to follow links
  to projects using the role.

Enter your current password to save. The permission report saves exactly
the displayed roles. Clearing every checkbox in a column removes its
explicit grants. After a conflict, reload the form and review the current
permissions. Role policy changes also invalidate open browser membership
and group assignment forms.

## Browser workflow administration

Use [local sign-in](#direct-browser-accounts) on a plugin-free SQLite,
PostgreSQL or MySQL test copy. Sign in as an administrator and open
**Manage workflows** from the account page. These switches use the
`REDMINE_PYTHON_CORE_BROWSER_` prefix and default to `off`. They are
independent of OAuth and API key access. Use the
[server writer setup](#direct-project-and-issue-writes) for changes.

| Switch | Access | Additional writer operations |
| --- | --- | --- |
| `WORKFLOW_MODE=read` | Workflow summary, transitions, field permissions, trackers and statuses | None |
| `WORKFLOW_MODE=edit` | Save transitions and field rules, review and copy workflows | `EDIT_WORKFLOWS` |
| `WORKFLOW_CATALOG_MODE=edit` | Create and edit trackers and statuses, configure tracker fields | `CREATE_TRACKER`, `UPDATE_TRACKER`, `EDIT_TRACKER_FIELDS`, `CREATE_ISSUE_STATUS`, `UPDATE_ISSUE_STATUS` |
| `WORKFLOW_DELETE_MODE=delete` | Confirm deletion of unused trackers and statuses | `DELETE_TRACKER`, `DELETE_ISSUE_STATUS` |
| `WORKFLOW_RATIO_MODE=apply` | Apply status percentages to existing issues | `APPLY_DONE_RATIOS` |

Catalog editing requires workflow editing. Deletion and progress updates
each require catalog editing. Enable [roles](#browser-role-administration)
separately to navigate between roles and workflows.

Select trackers and roles at `/workflows/edit` or `/workflows/permissions`.
Use **No change** to preserve differences across selections. Enter your
current password to save. Reload the form if the selection or rules change.

At `/workflows/copy`, choose a source and targets, then review the rule
counts for each replacement. A source with zero rules clears the target.
Matching pairs stay unchanged. Confirm only after reviewing every pair.
The review covers up to 2,048 target combinations.

Closing a status can populate missing closing dates on existing issues.
Review the affected count before saving. Applying percentages from
`/issue_statuses` requires status-based progress and increments the lock
version on every affected issue. Review the count again after a conflict.

## Direct role and workflow administration

Use the [dedicated writer setup](#direct-project-and-issue-writes) on an
exclusive, plugin-free PostgreSQL or MySQL copy. Both read switches now
include HTML administration. `ROLE_MODE` also enables the permissions CSV.
Use an active administrator over HTTPS with the OAuth `admin` scope or
an enabled administrator API key. Every switch defaults to `off` and
accepts `oauth` or `oauth+api-key` after the `REDMINE_PYTHON_CORE_` prefix.

| Read switch | Additional write switch | Writer operations in `tools/python_catalog.py` |
| --- | --- | --- |
| `ROLE_MODE` | `ROLE_WRITE_MODE` | `CREATE_ROLE`, `UPDATE_ROLE`, `UPDATE_PERMISSIONS`, `DELETE_ROLE` |
| `WORKFLOW_MODE` | `WORKFLOW_WRITE_MODE` | `EDIT_WORKFLOWS`, `CREATE_TRACKER`, `UPDATE_TRACKER`, `EDIT_TRACKER_FIELDS`, `DELETE_TRACKER`, `CREATE_ISSUE_STATUS`, `UPDATE_ISSUE_STATUS`, `DELETE_ISSUE_STATUS`, `APPLY_DONE_RATIOS` |

Grant only the listed mutations and required sequence access.
[Role changes](#project-settings-and-role-administration) can copy or delete
workflow rules even when the workflow editor is off. Reload the new role form
if workflow rules changed before submission. Check existing grants
before changing the permission matrix. Role assignments are managed on the
[member pages](#direct-group-and-member-forms).

Use the same credential for reads and writes. Submit forms with the current
revision and matching HTTPS Origin. Reload and review after HTTP 409.
[Workflow administration](#workflow-tracker-and-issue-status-administration)
includes tracker fields and issue statuses. Closing a status can fill in
missing closure dates. Applying status percentages updates affected issues
and increments their lock versions. Confirm the scope before submission.
Large rule sets are read in primary key order within one snapshot and remain
subject to the server query limits.

## Direct group and membership writes

On a disposable, plugin-free PostgreSQL or MySQL copy, follow the
[separate writer setup](#direct-project-and-issue-writes). Enable only the
operations you need. Each switch defaults to `off` and accepts `oauth` or
`oauth+api-key` over HTTPS. Reads have separate switches.

| Switch after `REDMINE_PYTHON_CORE_` | REST contract | Writer operations in `tools/python_catalog.py` |
| --- | --- | --- |
| `GROUP_WRITE_MODE` | [Group administration and user links](#group-writes) | `CREATE_GROUP`, `UPDATE_GROUP`, `DELETE_GROUP`, `ADD_GROUP_USERS`, `REMOVE_GROUP_USERS` |
| `MEMBERSHIP_WRITE_MODE` | [Project role assignments](#project-membership-writes) | `CREATE_MEMBERSHIP`, `UPDATE_MEMBERSHIP`, `DELETE_MEMBERSHIP` |

Grant only the mutations in those operations, including the listed UPDATE
columns and PostgreSQL sequence access for inserts. Group records share
the `users` table with individual accounts. Restrict writer credentials to
the service. These switches do not enable user account administration.
If group deletion would remove a custom field attachment, configure
[bound storage and cleanup](#direct-time-entries-and-file-transfers) first.

Group changes propagate inherited roles even when membership writes are
off. Removing a group keeps independent grants. Edit inherited roles at
their source. Test on an exclusive copy with no competing writers and
check the resulting memberships on child projects before retrying a request.

### Direct group and member forms

The server adapters also serve these pages on exclusive, plugin-free copies.
Review existing read switches before upgrading. They now cover HTML pages and
member CSV exports as well as REST reads. For [local sessions](#direct-browser-projects),
configure browser memberships separately.

- `GROUP_MODE` enables the [administrator directory and group profiles](#group-administration-in-the-browser).
  Profiles at `/groups/{id}` follow anonymous access and principal visibility
  settings. Administration requires an administrator and the OAuth `admin`
  scope when using OAuth. Editing groups and user links requires `GROUP_WRITE_MODE`.
- `MEMBERSHIP_MODE` enables [member settings and CSV](#member-administration-and-csv).
  Project managers can use `/projects/{key}/settings/members` or
  `/projects/{key}/settings?tab=members`. [Project settings](#direct-project-settings) use separate switches.
  CSV requires `view_members`. To change roles, enable `MEMBERSHIP_WRITE_MODE`.
- The group Projects tab needs both read switches. Assigning roles from
  this tab also requires both write switches.

Use a trusted HTTPS client with a single credential accepted by each required
switch. Submit forms with the matching Origin and current revision. Review
the selected users before confirming removal. Reload after HTTP 409.

## Browser group administration

Enable [local sign-in](#direct-browser-accounts) on a plugin-free test copy.
These switches default to `off` and are independent of header authentication.
Use the prefix `REDMINE_PYTHON_CORE_BROWSER_` for each switch.

- `GROUP_ADMIN_MODE=read` enables signed-in group profiles subject to visibility
  rules. Administrators can browse `/groups` and inspect members.
- `GROUP_ADMIN_MODE=edit` adds creation, editing, custom fields, group
  two-factor requirements where supported, and member changes. Grant
  `CREATE_GROUP`, `UPDATE_GROUP`, `ADD_GROUP_USERS` and `REMOVE_GROUP_USERS`.
  Built-in groups cannot be renamed or populated manually. To assign groups
  from the account editor also enable `USER_ADMIN_MODE=edit`.
- For deletion also grant `DELETE_GROUP` and set `GROUP_DELETE_MODE=delete`.
  Use `delete+files` with bound storage and attachment cleanup when a group
  owns custom field files. Built-in groups cannot be deleted.
- For the Projects tab on users or groups, enable `PROJECT_MODE=read`,
  `MEMBERSHIP_MODE=read` and the corresponding administrator directory.
  Changing grants requires both the relevant administrator mode and
  `MEMBERSHIP_MODE` set to `edit`, plus the
  [membership writer grants](#browser-project-settings-and-members).
  Inherited roles remain controlled by their source.

Enter your own current password to save. Before removing members, review
the selected accounts and type the displayed confirmation. Group deletion
also requires typed confirmation. Reload stale forms before retrying.
See [registered authenticator sign-in](#registered-authenticator-sign-in) for existing TOTP accounts.

## Browser user administration

Enable local browser sign-in on a disposable, plugin-free SQLite, PostgreSQL
or MySQL copy. Set `REDMINE_PYTHON_CORE_BROWSER_USER_ADMIN_MODE` to `read`
or `edit` and restart. Browser administration, address management and
deletion default to `off`. Sign in as an active administrator and open **My account → Manage users**.

- `read` allows directory searches, filters, saved queries, CSV export and
  **Details** with group and project roles. Treat exports as private data.
- Set `REDMINE_PYTHON_CORE_BROWSER_QUERY_MODE=edit` to create, edit and
  delete global user searches from **Manage users**. This also works in
  `read` mode. Server databases require the `CREATE_QUERY`, `UPDATE_QUERY`
  and `DELETE_QUERY` grants. User searches always require a current
  administrator, including searches marked public or shared with roles.
- Apply filters and choose **Save query**. Select **Use default columns**
  to follow the current user name format, or clear it to choose ordered
  columns for the list and CSV. Open a saved search and choose **Edit query**
  to update it or confirm deletion. An unsupported definition permits
  metadata edits without replacing its filters, options or columns.
- `edit` adds account creation, editing, preferences, lock and activation.
  Provision the [user writer and notifications](#direct-user-administration)
  first. Grant the form operations `CREATE_USER_FORM`, `UPDATE_USER_FORM`
  and `LOCK_USER`. Account editing includes administrator privileges.
  Enter your own current password to save. Changing your own password or
  primary email revokes your login. Sign in again.
- For permanent removal, also grant `DELETE_USER` and set
  `REDMINE_PYTHON_CORE_BROWSER_USER_DELETE_MODE=delete`. Use `delete+files`
  only with bound storage and attachment cleanup when ownership transfers
  or custom field file removal are needed. Review every selected account,
  type the displayed confirmation and enter your current password.
  Bulk operations exclude your own account. Restart the review after a
  conflict or a change in selection.
- With REST disabled, an operator can add `--local-user-mail` to
  `tools/python_core_user_mail.py deliver-next` on SQLite or
  `tools/python_core_server_queues.py user-mail` on the server databases.
  Check the entire queue first. The option covers all pending user notices,
  including those from earlier sessions.

### User details

With [browser issues](#direct-browser-issues) enabled, **Details** shows
open, closed and total counts for reported and assigned issues, including
group assignments. Follow a count to review the matching visible issues.
Counts remain visible without links when the assignee filter would exceed
100 IDs or the query size limit. With [browser projects](#direct-browser-projects)
enabled, the same page shows the ten most recent visible events by this
user, grouped by day in your time zone. Active users have a link to the
filtered activity page. See [browser group administration](#browser-group-administration)
for group assignment and project grants. Imports still require separate
authenticated tools or Rails.

### Manage another user's additional addresses

Set `REDMINE_PYTHON_CORE_BROWSER_USER_EMAIL_MODE=edit` alongside browser
user editing and restart. Enable the `BROWSER_ADD_EMAIL`,
`BROWSER_TOGGLE_EMAIL` and `BROWSER_DELETE_EMAIL` grants and the user
notification queue. Open **Additional email addresses** from the user's
details or editor. Check the target login and primary mailbox. Enter
your own current password for each change. Reload after a conflict.

Deleting an alias revokes the target's interactive, automatic login and
recovery tokens. The administrator's session stays unchanged when editing
someone else. The [self-service flow](#local-browser-authentication)
renews the current session on removal and remains available independently.
Queue failures roll back changes. The worker checks recipients again before
delivery. To disable management of other users' aliases, turn the email
switch off and restart. This leaves committed changes and queued notices
in place.

## Direct user administration

Use the [server writer setup](#direct-project-and-issue-writes) on an
exclusive, plugin-free PostgreSQL or MySQL test copy. Run the queue
`init` command offline even if the other queues already exist. The following
switches default to `off` and accept `oauth` or `oauth+api-key` over HTTPS.
Use an active administrator. OAuth requires the `admin` scope.

| Switch after `REDMINE_PYTHON_CORE_` | REST contract | Writer operations in `tools/python_catalog.py` |
| --- | --- | --- |
| `USER_WRITE_MODE` | [Create and edit accounts](#administrator-user-writes) | `CREATE_USER`, `UPDATE_USER` |
| `USER_DELETE_MODE` | [Lock or remove accounts](#administrator-user-deletion) | `LOCK_USER`, `DELETE_USER` |

Limit the writer to the enabled operations, including only the listed
UPDATE columns and required sequence grants. Protect this account as an
administrator. Group replacement also requires `GROUP_WRITE_MODE` for the
same credential. Updating account status can lock a user independently
of the DELETE switch. The standalone profile omits the API key and does
not generate one on read.

Finish pending project removals before deleting their owner. To transfer
attachment authorship or remove custom field files, enable
`ATTACHMENT_WRITE_MODE` for the caller and configure
[bound storage and cleanup](#direct-time-entries-and-file-transfers).
An unavailable binding rolls back the deletion. Existing Rails imports
are preserved.

Run the worker with the server connection settings and a separate account
with SELECT and the `DELIVER_USERS` updates on `python_user_notifications`.
Use a local test relay. Each invocation rechecks recipients, skips stale
notices and sends at most one message.

```sh
REDMINE_PYTHON_CORE_DB_WRITER=redmine_mail python3 tools/python_core_server_queues.py user-mail --smtp-port 2525
```

Check the relay before recovering a job left in `sending`. Never replay an
uncertain delivery automatically. Treat the queue as private account data.

### Direct user directory and forms

On these server copies, `USER_INDEX_MODE` now also enables the administrator
directory at `/users` and CSV export at `/users.csv`. Restrict access to
trusted HTTPS clients that supply the same authorized credential on each
request. For local sessions, configure [browser accounts](#direct-browser-accounts)
and [direct CSV imports](#direct-csv-imports) separately.

- For [account forms](#administrator-user-forms), add `USER_WRITE_MODE` and
  the `CREATE_USER_FORM` and `UPDATE_USER_FORM` grants. These operations
  include preference updates. Use the mail worker above for queued notices.
- To view the Projects tab, enable `MEMBERSHIP_MODE`. Changing roles also
  requires `USER_WRITE_MODE`, `MEMBERSHIP_WRITE_MODE` and the membership grants.
- For [bulk actions](#administrator-user-selection-and-bulk-actions), add
  `USER_BULK_MODE`. Lock and unlock require `USER_WRITE_MODE` and the
  `LOCK_USER` grants. Removal requires `USER_DELETE_MODE`, `DELETE_USER`
  and a separate confirmation. The acting administrator is excluded.

Use the same credential for every required switch. Submit the matching HTTPS
Origin and the revision supplied by the form when present. Review changed
data again after HTTP 409. A failed deletion rolls back the entire selection.

## Direct browser accounts

Use an exclusive, plugin-free PostgreSQL or MySQL test copy with the
[separate writer](#direct-project-and-issue-writes). Initialize the
[user notification queue](#direct-user-administration) and run the server
`user-mail` worker under a separate account. Give the writer only the
mutations in the `BROWSER_*` entries of `WriteOperation` in
`tools/python_catalog.py`, plus PostgreSQL sequence access for inserts.
Even reading a page can refresh the session. Keep the database clock in UTC.

Follow the [HTTPS, proxy, rate limit and cookie requirements](#local-browser-authentication)
before enabling sign-in on a dedicated origin.

```sh
export REDMINE_PYTHON_CORE_BROWSER_MODE=local
export REDMINE_PYTHON_CORE_BROWSER_DASHBOARD_MODE=edit
```

Check guest access to `/` and `/robots.txt` against the site's login policy.
Use `/login` for local accounts, `/my/account` for profile, password,
addresses and keys, and `/my/page` for the [dashboard](#personal-dashboard).
Use `read` for a fixed dashboard or `off` to hide it. These pages work
with REST disabled except for API key management. Header authentication
remains independent. Enable [projects](#direct-browser-projects),
[issues](#direct-browser-issues) and [time tracking](#direct-browser-time-tracking)
separately. Existing TOTP accounts can use [registered authenticator sign-in](#registered-authenticator-sign-in).
Enable [authenticator management](#authenticator-management) separately. Keep external sign-in and plugin traffic on Rails.

Run the server integration suite with `-i /direct_browser/` to check the
account flow on each isolated database. To disable these pages, set both
switches to `off` and restart the Python service. Drain pending user mail.
Disabling the routes does not revoke existing session rows.

## Issue reminders

Run the Python equivalent of `redmine:send_reminders` as a local scheduled
command on a plugin-free database. Configure the same absolute
`REDMINE_PYTHON_CORE_SQLITE_DB` or socket-based PostgreSQL or MySQL reader
as the standalone core. No writer, web login or REST switch is needed.

```sh
python3 tools/python_core_reminders.py --dry-run --days 7 --users "2, 3"
python3 tools/python_core_reminders.py --smtp-port 2525 --days 7 --project ecookbook
```

Choose one mode. The dry run builds messages and prints only their count.
Delivery uses a trusted SMTP relay on IPv4 loopback. The command sends one
message per active user to their default and notification addresses. The
`--users` filter selects user or group IDs before expanding group members.
Optional filters include `--project` (ID or identifier), `--tracker` (ID)
and `--version` (case-insensitive name). Open issues on active projects
qualify through the end of the UTC cutoff date, including overdue issues.
The default horizon is seven days. Each message uses current visibility,
the user's local date for relative labels and an independent count of all
visible open assignments. Filters do not restrict that count.

Runs stop on invalid filters or when a bounded result exceeds 256 rows
(including recipients or issues per message). Use narrower filters for large
sites. Delivery is synchronous and has no retry queue or deduplication
across runs. Avoid overlapping schedules, including the Rails task. Check
the relay for partial delivery before rerunning a failed job.

## Private incoming mail

The optional `python_core_incoming:create_app` ASGI factory serves
`/mail_handler` separately from the core. Use a plugin-free database,
a single worker and a private listener restricted to a trusted relay.
**The relay must verify sender identity** before forwarding raw messages.
The service uses the supplied From address to select an active account.
It cannot authenticate the origin of email or detect duplicate deliveries.
Do not expose it to the public, forward arbitrary Internet mail or retry
ambiguous results automatically. Disable access logs and request capture
at every layer. Require protected transport.

Set `REDMINE_PYTHON_INCOMING_HOST` to the exact authority and use the
same prefix with `SQLITE_DB` or `DB_ENGINE`, `DB_SOCKET`, `DB_NAME`,
`DB_USER` and `DB_WRITER`. Use dedicated database roles with read access
and grant the writer only the mutations in `MAIL_CREATE`, `MAIL_UPDATE`,
`CREATE_MESSAGE` and `CREATE_NEWS_COMMENT` plus required sequence use.
Initialize queues and optionally bind attachment storage and set
`REDMINE_PYTHON_INCOMING_FILES`. Enable incoming mail with a unique key.
Run from the repository root using the core environment.

```sh
python -m uvicorn --app-dir tools --factory python_core_incoming:create_app \
  --host 127.0.0.1 --port 8021 --no-access-log --no-proxy-headers
```

Use the official `extra/mail_handler/rdm-mailhandler.rb` with `--key-file`
and `--project`, a Project keyword or `--project-from-subaddress`.
POST a URL-encoded form with the key and raw email. A trusted operator
can use the GET form with the `X-Redmine-Mail-Handler-API-Key` header.
The service rejects query strings. A successful submission returns 201. Invalid keys
or disabled processing return 403. Rejected mail returns 422. Inspect
the result before resubmitting after an outage.

The service handles issue creation and replies, private journal replies
without files or attribute changes, forum replies and news comments
without attachments. It supports active users and aliases, eligible
To/Cc watchers, standard defaults, selected keyword overrides, visible
shared versions, typed custom fields and notification suppression.
It rejects automatic mail, ambiguous senders and unsupported Redmine
reply targets. Preserve native issue notification rows for reply routing.
References absent from both the queues and the optional archive are rejected.
Mail without reply headers can
use subject-based routing, which cannot restore journal privacy. Ensure
the relay preserves reply headers and rejects stripped private replies.
MIME parsing and configured expressions run in a bounded
Linux subprocess. Limits include 8 MiB of mail, 100 parts, 20 files and
32 KiB of decoded text. Ordinary field, file and workflow limits also apply.
Keep Rails for plugin behavior, direct mailbox polling, anonymous senders,
account creation, permission bypass, custom attachment fields, Ruby regular
expressions and nested messages. Check language, markup and expression behavior
against representative messages before switching a relay.

### Issue keywords in incoming mail

Use `allow_override` to specify the fields an authenticated sender may set.
For example, with `assigned_to,fixed_version,platforms` enabled, a message
can contain these lines alongside the issue description or reply.

```text
Assigned to: Jane Smith
Target version: Spring release
Platforms: Web, mobile, CLI
```

The sender's language and site language are both accepted for standard
labels. Lines outside the override list stay in the message. Creation defaults
do not apply to replies. The target version must be open, visible and available
to the project. The service matches eligible assignees by login, visible
primary address, full name or configured display name. Group assignment
requires the site setting. The reserved keyword `me` selects only the sender.
If the sender is ineligible, the service rejects the assignment even when
another account has that login.

Custom fields use the effective project, tracker, workflow and role permissions.
Specify users, versions, lists and enumerations by name. For multiple selections,
the longest matching comma-separated label wins. For example, if the choices
include `Web`, `Web, mobile` and `CLI`, the example selects the latter two.
Unknown choices, ambiguous matches and restricted fields reject the submission
with 422. Check the selected values and resulting journal before enabling a
relay. Private journal replies still accept notes only.

### Replies to archived Rails issue mail

To accept replies to pre-migration Rails issue notifications, set
`REDMINE_PYTHON_INCOMING_RAILS_ARCHIVE` to an absolute path to a dedicated,
private directory of original outgoing `.eml` files. Use only trusted copies
of Redmine 7.0.4 issue creation and journal messages from the sending system.
Keep this directory separate from incoming mail, uploads and web content.
An administrator must verify the source of these files. A Message-ID alone
does not prove delivery. Keep sender verification at the relay enabled.

Use a service-owned directory (0700) and regular files (0600), without
links. At startup the service reads headers only and keeps the index in
memory. Supply at most 100,000 files, 64 KiB per header block and 64 MiB of
headers overall. An empty archive, invalid header or conflicting copies of
one message prevent startup. Restart after replacing or removing the archive.
Unset the variable and restart to return to queue-only matching for native IDs.

The service checks the original recipient ID and address membership, sender,
site, project, issue, UTC creation times and thread references in the current
database. An alias of the same active user can reply. Current permissions
still apply. Private journal replies must remain private. Public journals
with evidence of editing are rejected because their original visibility is
uncertain. Missing targets and conflicting parents cannot redirect replies
through the subject. Use the Rails handler for unsupported history, including
renamed sites, changed sender addresses and missing original mail. Verify
public and private examples against a disposable database before switching.

## Direct browser projects

Start with [local accounts](#direct-browser-accounts) and a
[dedicated writer](#direct-project-and-issue-writes) on an exclusive,
plugin-free PostgreSQL or MySQL test copy. Set
`REDMINE_PYTHON_CORE_BROWSER_PROJECT_MODE=read`, restart the service and
open **Projects**. Check the board, list, saved queries, CSV and Atom
exports, project overview and activity as a nonadministrator. Compare
private projects and activity before and after revoking membership.
REST can remain disabled.

Use the [project modes](#browser-projects) below to enable bookmarks,
activity preferences or creation. The remaining switches each accept
`read` or `edit` independently and require browser projects. All switches
use the prefix `REDMINE_PYTHON_CORE_BROWSER_` and default to `off`.

| Switch | Feature | Additional writer operations for changes |
| --- | --- | --- |
| `PROJECT_MODE` | `read+preferences`, `read+create` or `read+preferences+create` | `SAVE_PROJECT_PREFERENCES` for preferences and `CREATE_PROJECT` for projects and subprojects |
| `PROJECT_ADMIN_MODE` | [Administrative list, status changes and copies](#browser-project-administration) | `PROJECT_STATUS` for transitions and `COPY_PROJECT` for copies |
| `PROJECT_SETTINGS_MODE` | [Project information and issue defaults](#browser-project-settings-and-members) | `UPDATE_PROJECT` |
| `MEMBERSHIP_MODE` | [Memberships and CSV exports](#browser-project-settings-and-members) | `CREATE_MEMBERSHIP`, `UPDATE_MEMBERSHIP`, `DELETE_MEMBERSHIP` |
| `ROADMAP_MODE` | [Roadmap, versions and categories](#browser-roadmaps-and-release-files) | `CREATE_VERSION`, `UPDATE_VERSION`, `DELETE_VERSION`, `CLOSE_VERSIONS`, `CREATE_CATEGORY`, `UPDATE_CATEGORY`, `DELETE_CATEGORY` |

Grant only the selected mutations in `WriteOperation` in
`tools/python_catalog.py`, including PostgreSQL sequence usage for
inserts. Preserve HTTPS Origin and form tokens. Reload after a conflict
(409) and check inherited roles after changes. Run the server integration
suite with `-i /direct_browser_projects/` on each adapter. To roll back,
disable these switches together, restart and drain pending deliveries.

Enable [search and Git history](#direct-search-and-git-history) separately.
Enable [project and release files](#direct-project-and-release-files)
only after binding storage. Enable the [Wiki](#direct-wiki) independently.
Enable [news, documents and forums](#direct-news-documents-and-forums)
separately. Configure [browser project administration](#browser-project-administration)
for status changes and copies.
Existing activity events can appear without enabling the corresponding editor.

## Direct news, documents and forums

On a disposable, plugin-free PostgreSQL or MySQL copy, configure
[local project sessions](#direct-browser-projects) and the
[renderer](#wiki-navigation-and-exports). Before enabling edits, rerun
the offline queue initializer to create `python_content_notifications`
and `python_forum_notifications`. Grant read access to these tables to
the application and delivery roles. Include the existing webhook queue
for news. Use the operation grants in `tools/python_catalog.py` and grant
sequence usage for PostgreSQL inserts.

Follow [browser content settings](#browser-news-documents-and-forums).
Use the `REDMINE_PYTHON_CORE_` prefix for each switch. Local sessions
can work with REST disabled. Header clients require REST and separate
read and write modes. Keep unneeded switches off.

| Area | Header modes | Writer operations |
| --- | --- | --- |
| News | `NEWS_MODE`, `NEWS_WRITE_MODE`, `NEWS_COMMENT_MODE` | `CREATE_NEWS`, `UPDATE_NEWS`, `DELETE_NEWS`, `CREATE_NEWS_COMMENT`, `DELETE_NEWS_COMMENT` |
| Documents | `DOCUMENT_MODE`, `DOCUMENT_WRITE_MODE`, `DOCUMENT_ATTACHMENT_MODE` | `CREATE_DOCUMENT`, `UPDATE_DOCUMENT`, `DELETE_DOCUMENT`, `ADD_DOCUMENT_ATTACHMENTS` |
| Forums | `FORUM_MODE`, `FORUM_WRITE_MODE` | `CREATE_BOARD`, `UPDATE_BOARD`, `DELETE_BOARD`, `FOLLOW_FORUM`, `CREATE_MESSAGE`, `UPDATE_MESSAGE`, `DELETE_MESSAGE` |

For browser reactions, grant `ADD_REACTION` and `REMOVE_REACTION` with
`BROWSER_CONTENT_REACTION_MODE=edit`. Subscriptions use `ADD_WATCHER`
and `REMOVE_WATCHER`. For file modes, first [bind the store](#direct-time-entries-and-file-transfers).
Grant the applicable upload operations (`UPLOAD_NEWS`, `UPLOAD_DOCUMENT`,
`UPLOAD`), downloads and cleanup. Restart the HTTPS service after changes.

With REST enabled, use separate delivery grants for `DELIVER_CONTENT`,
`DELIVER_FORUM` and `DELIVER_WEBHOOK`. These commands each process up to
one notice through a local test relay.

```sh
REDMINE_PYTHON_CORE_DB_WRITER=redmine_worker python3 tools/python_core_server_queues.py content --smtp-port 2525
REDMINE_PYTHON_CORE_DB_WRITER=redmine_worker python3 tools/python_core_server_queues.py forum --smtp-port 2525
```

For integration tests, combine the three delivery grants on the test
worker and use a separate bound directory per adapter. Run the server
suite with `-i '/direct_content/'`. Verify persisted comments, board
counters, attachments, rollback and permission changes before delivery.
To roll back, disable the modes, restart and drain remaining mail,
webhook and cleanup jobs before detaching storage.

## Direct Wiki

Use an isolated, plugin-free PostgreSQL or MySQL copy with
[local project sessions](#direct-browser-projects) and the
[Wiki renderer](#wiki-navigation-and-exports). Run the offline queue
initializer again as the provisioning role before enabling edits. It
creates `python_wiki_notifications` alongside the webhook queue.
Grant application and worker roles read access to the new table.

Set `REDMINE_PYTHON_CORE_BROWSER_WIKI_MODE` to `read`, `edit`,
`read+files` or `edit+files` as described under [Browser Wiki](#browser-wiki).
Use `REDMINE_PYTHON_CORE_BROWSER_WIKI_ADMIN_MODE=manage` only with an
editing mode. Restart the HTTPS service after changes. These settings
default to `off`. Browser requests work with REST disabled.

| Feature | Additional operations on the writer |
| --- | --- |
| Watch and unwatch | `ADD_WATCHER`, `REMOVE_WATCHER` |
| Create pages and revisions | `SAVE_WIKI` |
| Upload and remove files | `UPLOAD`, `CLEAN_ATTACHMENT` and the attachment columns in the save or removal operation |
| [Manage pages](#browser-wiki-management) | `PROTECT_WIKI`, `RENAME_WIKI`, `DELETE_WIKI_REVISION`, `DELETE_WIKI` |

Use only the required grants from `tools/python_catalog.py` and include
sequence usage for PostgreSQL inserts. For either file mode, first
[bind the matching file store](#direct-time-entries-and-file-transfers).
Header clients use separate `REDMINE_PYTHON_CORE_` switches.
Enable `WIKI_MODE` for authenticated reads, `WIKI_WRITE_MODE` for page
writes and `WIKI_ACTION_MODE` for protection, renaming, attaching staged
files (`ADD_WIKI_ATTACHMENTS`) and deleting individual revisions.
Keep the header upload and download grants separate.

Use a dedicated worker with `DELIVER_WIKI` and the existing
`DELIVER_WEBHOOK` worker. Delivery requires REST enabled. For a local
test relay, run one mail delivery with the following command.

```sh
REDMINE_PYTHON_CORE_DB_WRITER=redmine_worker python3 tools/python_core_server_queues.py wiki --smtp-port 2525
```

For the disposable integration suite, give `REDMINE_SERVER_TEST_WORKER`
both `DELIVER_WIKI` and `DELIVER_WEBHOOK` grants. The test uses one role
for both queues with simulated email and HTTP delivery. Set
`REDMINE_SERVER_TEST_FILES` to a separate bound directory for each engine.
Run the tests with `-i '/direct_(browser_)?Wiki/'` on both adapters.
Check compressed history, stale revisions, parent
changes, attachment cleanup and permission revocation. To roll back,
disable the Wiki modes, restart and drain outstanding notices, webhooks
and cleanup jobs before detaching storage.

## Direct project and release files

On PostgreSQL or MySQL, use a disposable, plugin-free database and
[bind its private attachment store](#direct-time-entries-and-file-transfers).
Enable [local browser projects](#direct-browser-projects), set
`REDMINE_PYTHON_CORE_BROWSER_PROJECT_FILE_MODE=read` and restart.
The default is `off`. Grant the writer `DOWNLOAD` even in read mode
because verified project and version downloads update counters.
Open **Files** to sort and download files. Enable the roadmap separately
to see release links. Keep REST disabled for session-only access.

For uploads and confirmed removals, set the same switch to `edit`.
Grant `UPLOAD_FILES`, `REMOVE_FILE` and `CLEAN_ATTACHMENT`, including
sequence usage for inserts on PostgreSQL. Check the files module,
`view_files` and `manage_files` on the active project. Review the
[limits and conflict handling](#browser-roadmaps-and-release-files).
Browser uploads can queue notices with REST disabled. The separate
`DELIVER_FILES` worker requires REST to be enabled for delivery. Shared
bytes remain until the last reference is removed.

For header-authenticated HTML forms, enable `REDMINE_PYTHON_CORE_FILE_MODE`
for the intended credential type. Downloads require `DOWNLOAD_MODE`.
Writes require both `FILE_WRITE_MODE` and `ATTACHMENT_WRITE_MODE` for
that credential type, plus the file grants above. These three switches
also use the `REDMINE_PYTHON_CORE_` prefix. Check project and version
uploads, sorted lists, download counters and a denied removal as a
read-only member. Run the server integration suite with
`-i '/direct_browser_project_files|direct_project_file_forms/'` on each
adapter. To roll back, disable the selected switches, restart and
drain outstanding notices and cleanup jobs before detaching storage.

## Direct search and Git history

On a plugin-free PostgreSQL or MySQL test copy, start with
[local project sessions](#direct-browser-projects). Set
`REDMINE_PYTHON_CORE_BROWSER_SEARCH_MODE=read` and restart. Check
[global and project search](#browser-search) with a nonadministrator.
Enable [browser issues](#direct-browser-issues) for issue suggestions,
shortcuts and the issue list filter. Enable [Wiki reads](#direct-wiki)
for page suggestions within a project.
Compare counts, ordering, pagination and literal matches under the target
database collation. Search terms appear in URLs.

To read Git history on Linux, configure the
[operator registry and mirror root](#standalone-repository-browser).
Use an existing imported checkpoint and a complete bare mirror. Review
existing repository switches before upgrading. These routes now accept
the following independent modes on both server databases.

| Client | Read | Change issue links |
| --- | --- | --- |
| [Local HTTPS session](#browser-git-repositories) | `BROWSER_REPOSITORY_MODE=read` with browser projects | `BROWSER_REPOSITORY_MODE=read+links` with browser issue reads |
| [Header credential](#related-issues-on-git-revisions) | `REPOSITORY_MODE` | Enable `REPOSITORY_WRITE_MODE` and `ISSUE_MODE` for the same credential |

Prefix the table entries with `REDMINE_PYTHON_CORE_`. Header modes accept
`oauth` or `oauth+api-key`. Local sessions work with REST disabled.
For link changes, give the [dedicated writer](#direct-project-and-issue-writes)
the `LINK_CHANGESET` and `UNLINK_CHANGESET` operations on
`changesets_issues`. Keep the mirror read-only. Browsing and linking do
not fetch commits or advance synchronization.

Run the server suite on each isolated adapter with
`-i '/direct_(browser_search|Git_history)/'`. The Git fixture requires
Linux, Git and prlimit. It simulates the separate worker UID. Verify actual
ownership and permissions before deployment. To roll back, set the search
and repository switches to `off` and restart. Existing links persist.

## Direct browser issues

Start with [local browser accounts](#direct-browser-accounts) on an
exclusive, plugin-free PostgreSQL or MySQL test copy. Configure the
[writer and delivery queues](#direct-project-and-issue-writes). Enable
`REDMINE_PYTHON_CORE_BROWSER_ISSUE_MODE=read` and restart the service.
Open **Issues** from **My account** or **My page** to check the list,
reports, history and exports. Test private issues and notes with a
nonadministrator. Use `read+schedule` for Gantt and calendar views in
projects with those modules enabled.

The switches below use the prefix `REDMINE_PYTHON_CORE_BROWSER_` and
default to `off`. Grant only the required mutations from `WriteOperation`
in `tools/python_catalog.py`, including PostgreSQL sequence usage for
inserts. Each operation also needs permission to refresh the session.

| Browser switch | Controls | Additional writer operations |
| --- | --- | --- |
| `ISSUE_WRITE_MODE` | [Create, copy and edit](#browser-issue-changes) with `create`, `update` or `create+update` | `CREATE_ISSUE`, `COPY_ISSUE`, `UPDATE_ISSUE`, plus `UPDATE_ISSUE_WITH_TIME` for [inline hours](#direct-browser-time-tracking) |
| `ISSUE_ACTIONS` | [Selection menu](#browser-issue-actions) with optional watches and deletion | Corresponding issue operations, `ADD_WATCHER`, `REMOVE_WATCHER`, `DELETE_ISSUE` |
| `ISSUE_FILE_MODE` | [Attachments](#browser-issue-files) with `read` or `read+write` | `UPLOAD` for staging, plus [bound storage and cleanup](#direct-time-entries-and-file-transfers) |
| `JOURNAL_MODE` | `edit` for existing notes | `UPDATE_JOURNAL` |
| `REACTION_MODE` | [Reactions](#browser-issue-reactions) with `read` or `edit` | `ADD_REACTION`, `REMOVE_REACTION` |
| `WATCHER_MODE` | [Watchers](#browser-issue-watchers) with `read` or `edit` | `ADD_WATCHER`, `REMOVE_WATCHER` |
| `RELATION_MODE` | [Dependencies](#browser-issue-relations) with `read` or `edit` | `CREATE_RELATION`, `DELETE_RELATION` |
| `QUERY_MODE` | `edit` for [saved filters](#browser-saved-queries) | `CREATE_QUERY`, `UPDATE_QUERY`, `UPDATE_GANTT_QUERY`, `DELETE_QUERY` |
| `GANTT_PREFERENCE_MODE` | `edit` for defaults with `read+schedule` | `SAVE_PROJECT_PREFERENCES` |
| `AGILE_MODE` | [Boards and sprints](#browser-kanban-and-scrum) with `read` or `edit` | `CREATE_SPRINT`, `EDIT_SPRINT`, `TRANSITION_SPRINT`, `ASSIGN_SPRINT`, `SET_BOARD_LIMIT` |

Preserve the original HTTPS Origin and form tokens. Do not inject API
credentials into browser requests. Reload stale forms after a conflict.
Run the server integration suite with `-i /direct_browser_issues/` on both
adapters. To roll back, disable the dependent browser switches and issue
mode together, restart and drain pending notifications and file cleanup.

## Direct personal account edits

On an exclusive, plugin-free PostgreSQL or MySQL test copy, configure
the [separate writer](#direct-project-and-issue-writes). Start with these
settings for the [profile, preferences and editable custom fields](#my-account).

```sh
export REDMINE_PYTHON_CORE_ACCOUNT_MODE=oauth+api-key
export REDMINE_PYTHON_CORE_ACCOUNT_WRITE_MODE=api-key
```

Use a trusted client that supplies a single HTTPS `X-Redmine-API-Key`
header only to the intended origin. Open `/my/account` for the form or
PUT changes to `/my/account.json` or `/my/account.xml`. Grant the writer
the mutations in `UPDATE_PERSONAL_ACCOUNT` and `UPDATE_PERSONAL_FIELDS`
from `tools/python_catalog.py`. These switches do not enable [browser
sessions](#direct-browser-accounts). OAuth cannot submit these edits.

To change the primary mailbox or manage additional addresses, first
initialize the [user notification queue and separate mail worker](#direct-user-administration).
Grant the writer `UPDATE_PERSONAL_EMAIL`, `UPDATE_PERSONAL_EMAIL_FIELDS`,
`ADD_EMAIL`, `TOGGLE_EMAIL` and `DELETE_EMAIL`. Limit UPDATE to the listed
columns. Give the writer PostgreSQL sequence access for inserts.

```sh
export REDMINE_PYTHON_CORE_ACCOUNT_EMAIL_MODE=api-key
```

Use the link from My account to `/users/{id}/email_addresses`.
Administrators managing another account also need both `USER_INDEX_MODE`
and `USER_WRITE_MODE` set to `oauth+api-key` under the same prefix.
Both edit switches default to `off`. Submit forms with the current revision
and matching HTTPS Origin. Reload the form after HTTP 409.

Changing the primary address or deleting an alias revokes interactive login
and recovery tokens while preserving the API key. Notice creation shares
the transaction. If the queue is missing, the address and token changes
roll back. Test with a local relay before using any real addresses.

## Direct issue copies and deletions

Use only an isolated server copy with the exclusive writer and HTTPS
controls above. Run `python3 tools/python_core_server_queues.py init` again
as the offline provisioning account to add the project job and notification
tables. Reapply the intended grants after creating the tables. The service
and worker must see the complete application schema, including any new
tables. Use database-wide SELECT on the dedicated MySQL test database for
dependency checks. Neither runtime role needs DDL.

- With `ISSUE_WRITE_MODE` and the `COPY_ISSUE` grants, use the existing
  [copy options](#copying-issues) on the JSON or XML creation endpoints.
  Copying ordinary attachments also requires attachment write mode and
  [bound storage](#direct-time-entries-and-file-transfers). Copies share
  verified file bytes and get distinct attachment records.
- Set `REDMINE_PYTHON_CORE_ISSUE_DELETE_MODE` to `oauth` or
  `oauth+api-key` and grant `DELETE_ISSUE` for [issue deletion](#issue-deletion).
  This switch defaults to `off`. A successful DELETE immediately removes
  the selected issues and descendants. Check time reassignment or retention
  before submission. Use the webhook worker for eligible deletion events.
- For direct project REST deletion, both `PROJECT_WRITE_MODE` and
  `PROJECT_DELETE_MODE` must accept the same credential. Leave the latter
  off unless scheduling is intended. Grant `SCHEDULE_PROJECT` to the
  service. Keep `DELETE_PROJECT` and `DELIVER_PROJECT` on separate worker
  accounts. Grant the appropriate attachment permissions and
  `CLEAN_ATTACHMENT` for verified file removals. Enable attachment writes
  for the scheduling credential if the tree contains files.

An empty DELETE to `/projects/{key}.json` or `/projects/{key}.xml` returns
204 after scheduling. Status 10 marks the affected tree. Keep the REST API
enabled and use the worker commands below with the same socket and database.
Omit `--files` only for trees without attachments.

```sh
REDMINE_PYTHON_CORE_DB_WRITER=redmine_removal python3 tools/python_core_server_queues.py delete-project \
  --files "$REDMINE_PYTHON_CORE_FILES"
REDMINE_PYTHON_CORE_DB_WRITER=redmine_mail python3 tools/python_core_server_queues.py project-mail --smtp-port 2525
```

The worker rechecks the actor, tree, dependent rows and disk inventory.
Changed or unsupported data leaves the job pending. A rejected removal
rolls back to a savepoint and records a failure notice. Confirm the cause
before retrying the latest failed job with the scheduling role. For example,
run the following for job 42 and then process the queue again.

```sh
REDMINE_PYTHON_CORE_DB_WRITER=redmine_writer python3 tools/python_core_server_queues.py retry-project \
  --job-id 42 --files "$REDMINE_PYTHON_CORE_FILES"
```

Check the [dependency restrictions and outcomes](#optional-deletion-queue).
The serialized project tree must fit in 65,535 UTF-8 bytes for scheduling.
Server query limits also apply, including 4,096 rows and 8 MiB per result.
Keep larger trees, browser operations and plugin callbacks on Rails.
For the disposable integration suite only, set `REDMINE_SERVER_TEST_WORKER`
to a third account with the removal, cleanup, retry, project mail and
[Wiki delivery grants](#direct-wiki).
The fixture owner needs permission to create and drop a test constraint
table. Start with empty queues and a distinct bound root per database.

## Direct CSV imports

On an exclusive, plugin-free PostgreSQL or MySQL copy, configure the
[dedicated writer](#direct-project-and-issue-writes) and the server queues.
For header clients, use the same HTTPS credential throughout. Preserve the
original Origin on each POST. The switches below use the
`REDMINE_PYTHON_CORE_` prefix. Grant `STAGE_IMPORT` and the applicable
batch operations, including PostgreSQL sequence usage for inserted rows.

| Upload form | Required modes | Batch operation |
| --- | --- | --- |
| [Issues](#issue-csv-imports) at `/issues/imports/new` | `ISSUE_MODE` and `ISSUE_WRITE_MODE` | `RUN_ISSUE_IMPORT` |
| [Time entries](#time-feeds-and-csv-imports) at `/time_entries/imports/new` | `TIME_ENTRY_MODE` and `TIME_ENTRY_WRITE_MODE` | `RUN_TIME_IMPORT` |
| [Users](#user-csv-imports) at `/users/imports/new` | `USER_INDEX_MODE` and `USER_IMPORT_MODE` | `RUN_USER_IMPORT` |

For header clients, issue links and automatic category or version creation require
`RELATION_WRITE_MODE`, `CATEGORY_WRITE_MODE` or `VERSION_WRITE_MODE`
respectively and the corresponding project permissions. User imports
require an active administrator and a private [encryption key](#user-csv-imports).
Use the [server mail worker](#direct-user-administration) for queued
account notices. Do not run the SQLite queue initializer on server databases.

For [local sign-in](#direct-browser-accounts) on a plugin-free copy, enable
only the required browser imports. Each defaults to `off`. These settings
work with REST disabled and use the same prefix and batch operations.

| Set to `import` | Required browser access |
| --- | --- |
| `BROWSER_ISSUE_IMPORT_MODE` | Issue reads and `BROWSER_ISSUE_WRITE_MODE=create` or `create+update` |
| `BROWSER_TIME_IMPORT_MODE` | `BROWSER_TIME_MODE=edit` or `edit+files` |
| `BROWSER_USER_IMPORT_MODE` | `BROWSER_USER_ADMIN_MODE=edit` and the private user import key |

Issue relations require `BROWSER_RELATION_MODE=edit`. Creating categories or
versions requires `BROWSER_ROADMAP_MODE=edit`. Project permissions still apply.
Submit the original same-origin forms, including their hidden tokens. Each
user batch requires the current administrator password. Resume through the
same channel (local session or header client) as the upload. A new upload
replaces the owner's unfinished upload of that type across both channels.

Upload a CSV with headers, verify the format and mapping, then confirm up
to five rows at a time. A failed issue row rolls back its new category and
version. Valid rows can still succeed. A failed batch transaction rolls
back its records and progress together. Reopen the import URL as the
original owner to check progress after an interruption or a 409. Review
the final row counts and errors before starting another upload.

Protect the database, backups and logs. Unfinished issue and time imports
store reversible Base64 data in `imports.settings`. User uploads are encrypted.
Completing, cancelling or replacing an upload removes the staged data from
the current record. Previously committed rows remain. Finish or cancel
imports before switching back to Rails or rotating the key. Run the
server suite with `-i /direct_.*CSV_imports/` on each adapter to verify
authorization, recovery, row errors and persisted data.

## Direct browser time tracking

On an exclusive, plugin-free PostgreSQL or MySQL copy, configure
[local browser accounts](#direct-browser-accounts) and the dedicated
writer first. Set `REDMINE_PYTHON_CORE_BROWSER_TIME_MODE` to `read` and
restart the Python service. Open **Spent time** from **My account** or
**My page**. Filter the list, open a report or export CSV or Atom.
A local session can refresh its timestamp even when the list is read-only.
REST switches and API credentials are independent.

- For [time entry forms](#browser-time-tracking), set the time mode to
  `edit`. Grant the writer `CREATE_TIME_ENTRY`, `UPDATE_TIME_ENTRY` and
  `DELETE_TIME_ENTRY` from `WriteOperation` in `tools/python_catalog.py`.
  Include PostgreSQL sequence access for inserts. Use **Log time** on
  the list or open `/issues/{id}/time_entries/new` for a specific issue.
  Reload a stale selection after a 409. A bulk edit can save some entries
  and return 422 for others. Review the result before retrying.
- To use attachment fields, first [bind the matching private file store](#direct-time-entries-and-file-transfers)
  and configure cleanup. Grant `CREATE_TIME_ENTRY_UPLOAD` and
  `UPDATE_TIME_ENTRY_UPLOAD` and set the time mode to `edit+files`.
  Only individual entries accept uploads. This mode does not grant access
  to issue attachments.
- To edit [saved time queries](#browser-saved-queries), grant
  `CREATE_QUERY`, `UPDATE_QUERY` and `DELETE_QUERY` and set
  `REDMINE_PYTHON_CORE_BROWSER_QUERY_MODE=edit`. This works with read-only
  time entries. Issue queries require [browser issue reads](#direct-browser-issues).

Use same-origin HTTPS forms. Run the server integration suite with
`-i /direct_browser_time/` on both databases. Set both browser switches
above to `off` and restart to disable these routes. Finish pending file
cleanup before retiring the worker.

## Direct time entry forms

On PostgreSQL and MySQL, enable `REDMINE_PYTHON_CORE_TIME_ENTRY_MODE`
and `REDMINE_PYTHON_CORE_TIME_ENTRY_WRITE_MODE` for the same header
credential. Use the [dedicated writer and file setup](#direct-time-entries-and-file-transfers)
and forward the original HTTPS Origin. Read access alone keeps lists,
reports and exports available without the action menu.

Use [Log time](#time-entry-forms-and-reports) from an issue or spent time
list. The [selection menu](#time-entry-list-and-context-menu) supports
single and bulk edits, activity changes and confirmed deletion. Reload a
stale selection after a 409. Check which rows failed after a 422 because
valid bulk edits can commit separately from invalid rows. Deletion
requires its own review token and checks permissions again at submission.

For multipart forms, enable `REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE`
for the same credential and grant `CREATE_TIME_ENTRY_UPLOAD` and
`UPDATE_TIME_ENTRY_UPLOAD` in addition to the relevant cleanup operations.
Only individual entries accept uploads to visible attachment fields.
Reselect files after a validation error. For cookie sessions, see
[direct browser time tracking](#direct-browser-time-tracking).
Run the server suite with `-i /direct_time_forms/` to check both
adapters against a private test directory.

## Direct time entries and file transfers

Use the same exclusive writer and HTTPS restrictions as for project and
issue saves. Each mode defaults to `off` and accepts `oauth` or
`oauth+api-key`. Enable only the operations needed by this service.

| Switch after `REDMINE_PYTHON_CORE_` | REST behavior |
| --- | --- |
| `TIME_ENTRY_WRITE_MODE` | Create, edit and delete time entries. Combine with `ISSUE_UPDATE_MODE` to log time in the same transaction as an issue edit. |
| `ATTACHMENT_WRITE_MODE` | Stage binary uploads, edit metadata, remove attachments and bind staged uploads to issues or supported custom fields on saves. |
| `FILE_WRITE_MODE` | Add staged files to a project or version. |
| `DOWNLOAD_MODE` | Retrieve authenticated files, including HEAD and range requests. Project and version transfers update download counts. |

For time alone, grant the writer the operations `CREATE_TIME_ENTRY`,
`UPDATE_TIME_ENTRY` and `DELETE_TIME_ENTRY` without file privileges.
Include `UPDATE_ISSUE_WITH_TIME` for inline logging. Time entries with
attached custom values require the matching storage to remove them.

For transfers, prepare a separate private POSIX directory with mode 0700,
owned by the service account. Keep it outside the database, web root and
socket directory. Use an empty directory for a new instance or an isolated
copy of the matching Redmine files with SHA-256 digests. Do not bind
production files or reuse a directory across databases. With applications
stopped, run the queue initializer above, then bind once under the same
OS account using the provisioning database role.

```sh
unset REDMINE_PYTHON_CORE_DB_WRITER
export REDMINE_PYTHON_CORE_FILES=/private/redmine/files
REDMINE_PYTHON_CORE_DB_USER=redmine_setup python3 tools/python_core_server_queues.py bind \
  --files "$REDMINE_PYTHON_CORE_FILES"
```

The database records the engine, socket, database name, random binding
and directory identity. The private marker must match on each verified
transfer. An interrupted bind can be retried with the same inputs. A
foreign marker, changed directory identity or missing binding requires
operator review. Do not overwrite the marker. The runtime roles need
SELECT on the storage binding and no permission to change it.

Grant only the enabled operations from `WriteOperation`, including the
applicable attachment columns in issue and time saves. For file-backed
time saves use `CREATE_TIME_ENTRY_WITH_FILES` and
`UPDATE_TIME_ENTRY_WITH_FILES`. For attachment operations use `UPLOAD`,
`UPDATE_ATTACHMENT`, `DELETE_ATTACHMENT`, `DOWNLOAD` and `CREATE_FILES`.
Grant `CLEAN_ATTACHMENT` for post-commit removal. Use a dedicated worker
with `DELIVER_FILES` for file notices. Confirm the reader and writer can
read the newly provisioned tables. Example service settings follow.

```sh
export REDMINE_PYTHON_CORE_DB_WRITER=redmine_writer
export REDMINE_PYTHON_CORE_TIME_ENTRY_WRITE_MODE=oauth
export REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE=oauth
export REDMINE_PYTHON_CORE_FILE_WRITE_MODE=oauth
export REDMINE_PYTHON_CORE_DOWNLOAD_MODE=oauth
```

Deletion records the expected file identity in the same transaction as
the row removal. Cleanup reacquires the writer lock and rechecks remaining
references, the marker, file identity and digest. Changed files stay
pending for investigation. Process a pending removal or a file notice
with the corresponding role. Use a local test relay for mail.

```sh
python3 tools/python_core_server_queues.py clean-next --files "$REDMINE_PYTHON_CORE_FILES"
REDMINE_PYTHON_CORE_DB_WRITER=redmine_worker python3 tools/python_core_server_queues.py files --smtp-port 2525
```

For the committed fixture tests, also set `REDMINE_SERVER_TEST_FILES`
to a freshly bound test directory for each engine. Run with empty queues.
The tests use real files and mock SMTP. Plugin storage,
legacy file digests and issue moves that would strand a custom attachment
on a retired custom value ID remain outside direct server support.

## Standalone Python core

`tools/python_core.py` runs independently of Ruby, Puma and the compatibility front. It serves GET and HEAD for the following paths, each with an explicit `.json` or `.xml` suffix.

- `/issue_statuses`
- `/trackers`
- `/enumerations/issue_priorities`
- `/enumerations/document_categories`
- `/enumerations/time_entry_activities`
- `/projects`
- `/projects/{id-or-identifier}`
- `/projects/{id-or-identifier}/memberships`
- `/memberships/{id}`
- `/roles`
- `/roles/{id}`
- `/groups/{id}`
- `/users/{id}`
- `/search`
- `/projects/{id-or-identifier}/search`
- `/projects/{id-or-identifier}/issue_categories`
- `/issue_categories/{id}`
- `/projects/{id-or-identifier}/wiki/index`
- `/projects/{id-or-identifier}/wiki`
- `/projects/{id-or-identifier}/wiki/{title}`
- `/projects/{id-or-identifier}/wiki/{title}/{version}`
- `/projects/{id-or-identifier}/versions`
- `/versions/{id}`
- `/queries`
- `/issues`
- `/projects/{id-or-identifier}/issues`
- `/issues/{id}`
- `/issues/{id}/relations`
- `/relations/{id}`
- `/time_entries`
- `/projects/{id-or-identifier}/time_entries`
- `/time_entries/{id}`
- `/news`
- `/projects/{id-or-identifier}/news`
- `/news/{id}`
- `/projects/{id-or-identifier}/documents`
- `/documents/{id}`
- `/projects/{id-or-identifier}/files`
- `/attachments/{id}`

Use a plugin-free Redmine SQLite database under the application account. Start with a disposable copy in a private directory. Public reads require both `rest_api_enabled=1` and `login_required=0` as explicit rows in `settings` and a single anonymous principal. Preserve the database and its WAL sidecars as a consistent set when using WAL mode. A private local example using Python 3.11 or newer follows.

```sh
python3 -m pip install -r requirements-python-front-controller.txt
umask 077
runtime_dir="$(mktemp -d)"
export REDMINE_PYTHON_CORE_SQLITE_DB=/absolute/path/to/redmine.sqlite3
export REDMINE_PYTHON_CORE_PUBLIC_HOST=redmine.example
python3 -m uvicorn --app-dir tools python_core:create_app --factory \
  --uds "$runtime_dir/core.sock" --no-proxy-headers --no-access-log --ws none &
core_pid=$!
curl --fail --retry 5 --retry-delay 1 --retry-all-errors \
  --unix-socket "$runtime_dir/core.sock" http://redmine.example/trackers.json
kill "$core_pid"
wait "$core_pid"
```

`/up`, `/up.html` and `/up.json` report the Python process state. Verify a catalog request separately to check database availability. The anonymous catalog reads policy and rows in the same read-only transaction and checks policy again on each conditional request. It includes shared inactive entries, visible enumeration custom fields, tracker field selections and linked default statuses. The current limits are 256 rows, 2,048 custom values, 4 KiB per text value and 1 MiB per encoded document.

The project index defaults to active projects visible to the caller in tree order. Filter by numeric IDs with `id=1%7C5` or exclude IDs with `id=!1%7C5`. Use `is_public=0` for private projects or `is_public=1` for public projects. For example, `/projects.json?status=1%7C5&limit=10&page=2` returns the second page of active and closed projects. Use `status=5` for closed projects. Redmine treats `status=*` as a literal and returns an empty list. The default page size is 25 and the maximum is 100. An explicit `offset` takes precedence over `page`. Use `nometa=1` or the `X-Redmine-Nometa` header to omit pagination metadata. The `sort` parameter accepts up to three comma-separated fields with optional `:asc` or `:desc` suffixes. Supported fields are `name`, `status`, `short_description`, `homepage`, `identifier`, `is_public`, `created_on` and `updated_on`.

The REST project list also accepts `name`, `description`, `parent_id`, `created_on`, `updated_on` and up to 16 visible filterable project fields such as `cf_12`. For example, `/projects.json?created_on=lw&name=~Release` finds active projects created last week with Release in their name. Parent comparisons use only parents visible to the caller, including when computing totals.

Project JSON and XML lists also accept Rails filter arrays. A request without a field list defaults to active projects. An explicit list replaces that default, and `f[]=` selects all visible active and closed projects. For example:

- `/projects.json?f[]=id&op[id]=%3D&v[id][]=mine&v[id][]=3` selects the caller's projects and project 3, subject to current access.
- `/projects.xml?fields[]=parent_id&operators[parent_id]=!&values[parent_id][]=1` excludes children of project 1 and keeps projects without a visible parent.
- `/projects.json?f[]=name&op[name]=~&v[name][]=Release&group_by=is_public&sort=name` groups the flat list by visibility before paging.

Supply one operator per field and repeat the value parameter for each operand. Use `mine` and `bookmarks` in ID or parent selections. The API also accepts `id=mine` and `id=bookmarks` with the active-project default. Do not combine arrays with a saved query ID, short filters or duplicate aliases. Array requests allow 8,192 encoded bytes, 300 parameter pairs and 100 operands per field. Project directories and exports accept both array spellings and preserve repeated operands. Admin-only statuses remain confined to the administrator directory.

Use `/projects.xml?query_id=12` to run an accessible global `ProjectQuery`. The API checks access on every request and ignores browser default searches. Saved filters can include closed projects. A missing or wrong-type ID returns 404. Combining a saved ID with direct filters returns 400. Sorting, includes and pagination remain available.

Both project routes accept a comma-separated `include` list of `trackers`, `issue_categories`, `time_entry_activities`, `enabled_modules` and `issue_custom_fields`. Python resolves the caller's roles, visible project fields and enabled modules for each project in the same snapshot. Detail responses include the default assignee and version when configured. A default version must belong to a visible project and be shared with the requested project if owned elsewhere. Unsupported tracker permission settings or unresolved default versions return 503. Timestamps without a time zone are interpreted as UTC.

Public project memberships follow the built-in `view_members` read permission for active and closed projects. Lists include locked accounts and groups in membership ID order. Use `offset` or `page` with `limit` (25 by default, up to 100). Suppress pagination metadata with `nometa=1` or `X-Redmine-Nometa`. Group labels use the bundled translations and membership responses vary by `Accept-Language`. Each page preserves separate direct and inherited grants, up to 2,048 assignments.

The role list returns up to 256 non-built-in roles in position order. Role details also accept built-in role IDs and expose the stored permission order, assignability and visibility settings. A detail supports up to 256 permissions in 16 KiB of stored data. Role routes and individual memberships accept no query parameters.

User profiles require an active account visible to the anonymous user. A locked account can appear on a project membership list even though its profile returns 404. Check profile visibility independently on each request, including conditional reads. Use `include=memberships` for up to 256 visible public projects and 2,048 role assignments. The anonymous response omits groups, authentication sources and administrative fields. The user list requires administrator access. The current profile requires login.

Read public user custom fields from `Principal` values. If a preference is missing, use `default_users_hide_mail` without creating a row. With Gravatar enabled, Rails includes an avatar URL derived from the default address even when the address itself is hidden. Python constructs this URL locally. Set `REDMINE_PYTHON_CORE_AVATAR_SERVER` to match the Rails `avatar_server_url` if it differs from `https://www.gravatar.com`.

Category reads require issue tracking and permission to view issues or manage categories. The category list includes a total unless suppressed with `nometa=1` or `X-Redmine-Nometa`. The wiki index requires the wiki module and permission to view wiki pages. It returns page titles, parent titles, versions, project references and timestamps. Each list is limited to 256 entries. Oversized lists and ambiguous wiki records return 503 without a partial response.

Wiki page reads use the configured start page when no title is given. Send a normalized title or a canonically encoded path segment for spaces and Unicode. Use `include=attachments` for page attachment metadata. Explicit versions in the path or the `version` query require `view_wiki_edits` in addition to `view_wiki_pages`. Always load the stored revision for a numbered request, even when the version matches the current page number. Those texts can differ. The path version takes precedence.

The standalone reader limits wiki text to 48 KiB of UTF-8 after decompression. Redmine labels zlib streams as `gzip`. Truncated, oversized or ambiguous records return 503. Old titles redirect once to visible targets. The HTML destination retains a path version and drops the format and query string. Keep those HTML routes, editing, exports and plugin hooks on Rails.

Version lists require issue tracking and permission to view issues in the requested project. They include local and shared versions, up to 256 entries. Use `nometa=1` or `X-Redmine-Nometa` to omit the count. As in Redmine, a system-wide version can appear with its owner's name and ID even when the owner is private or scheduled for deletion. Archiving the owner removes the shared entry. The owner's roles determine custom field visibility.

Version details require direct access to the owning project and permission to view its issues. Only viewers with time entry access there receive hour totals. Estimated hours cover visible issues. Spent hours include all time entries linked to issues in the version, including private issues. Unsupported tracker restrictions or more than 256 projects to evaluate for estimates return 503.

Issue lists default to open issues in descending ID order. For example, `/issues.json?project_id=1&status_id=*&limit=10` returns up to ten visible issues across statuses. The project path and `project_id` are mutually exclusive. Use `subproject_id=!*` for the project alone or `subproject_id=*` to include descendants. Use `subproject_id=3%7C4` for selected descendants or `subproject_id=!3%7C4` to exclude them. Both forms retain the current project, respect its subtree and also work on project time entry lists. Without that parameter the server follows `display_subprojects_issues`. Pagination and metadata suppression work as on project lists.

The standalone issue and time entry JSON and XML lists accept Rails filter arrays, including project-scoped lists. For example:

- `/issues.json?f[]=tracker_id&op[tracker_id]=%3D&v[tracker_id][]=1&v[tracker_id][]=2` selects both trackers across all statuses. Add `&f[]=status_id&op[status_id]=o` for open issues only.
- `/projects/1/time_entries.xml?fields[]=spent_on&operators[spent_on]=%3E%3C&values[spent_on][]=2026-01-01&values[spent_on][]=2026-01-31` selects January entries using an inclusive date range.

Each field needs one operator. Repeat the value parameter for multiple operands. Omit it for presence tests. An explicit list replaces the default filters, so `f[]=` includes closed issues. Use the supported saved filter fields and operators. Use a `project_id` filter on a global list or `subproject_id` inside a project. Permissions still apply before totals and pagination.

Keep sort, pagination, metadata and issue includes outside the arrays. Do not combine arrays with short filters, duplicate aliases, `from`, `to` or a saved query ID. Requests with arrays accept up to 8,192 encoded bytes, 300 parameter pairs and 100 values per field. Detail endpoints do not take filter arrays.

Authenticated issue and time entry pages accept the same arrays. Each operand appears in a separate input. Apply keeps the operator and the order of the values. Reset returns to the ordinary controls. Array selections bypass default issue queries. With browser query editing enabled and permission to save queries, choose **Save query** on the list, calendar or Gantt. Enter a name, select visibility and save. The editor stores individual operands in the Rails query, including literal pipes and range bounds. An empty selection stays empty. Schedule bounds are saved with the filters. The displayed month is temporary.

On edit, the ordinary controls appear when they can reproduce the saved conditions. Otherwise each supported operand has its own input. Unsupported definitions and selections that have lost field or project access allow metadata changes only. Reload after a conflict. The editor checks the query revision, current permissions and selected roles on submission. The serialized filter definition must fit the reader's 4,096-byte limit.

- Issue pages carry the selection through paging, previous and next issue links, Atom feeds, CSV, PDF, calendar and Gantt. Schedule bounds can narrow a different field. A bound that repeats an array field returns 400.
- Time entry pages carry it through paging, grouping, CSV, Atom and the report. For example, `/time_entries/report?criteria[]=project&f[]=hours&op[hours]=%3E%3C&v[hours][]=1&v[hours][]=2` totals visible entries between one and two hours per project.

Issue filters include `status_id` (open, closed, `*` or numeric IDs), `tracker_id`, `priority_id`, `author_id`, `assigned_to_id` and `fixed_version_id`. Separate numeric alternatives with `|` and prefix exclusions with `!`. Sort by up to three fields from `id`, `subject`, `project`, `tracker`, `status`, `priority`, `created_on`, `updated_on`, `start_date`, `due_date`, `category`, `done_ratio` and `estimated_hours`.

Use `issue_id=12,34` for a list of up to 100 IDs. Use `>=12`, `<=34` or `><12|34` for inclusive bounds. For example, `/issues.json?issue_id=%3E%3C12%7C34` selects visible issues numbered 12 through 34. Use `*` for any ID and `!*` for none. In the browser, a plain list of IDs keeps the bulk selection. Enter `=12,34` in the Issue ID box to save an editable list.

Anonymous issue counts and rows exclude private issues and honor anonymous role and tracker grants. The core evaluates up to 256 public projects with issue or time tracking enabled. It accepts the two tracker maps written by `Role#set_permission_trackers` and returns 503 for unsupported role settings. Custom fields must apply to the project and tracker and be visible to the viewer. Subtree estimates use visible issues. Logged hours use time entry visibility independently. See [authenticated issue reads](#authenticated-issue-reads) for caller-specific visibility. Keep writes on Rails.

Document lists and details require the documents module and `view_documents` in an active or closed project visible to the caller. Lists use descending creation time and ID with project-style pagination and metadata suppression. The response includes the category and visible document custom fields. The last attachment determines `updated_on`, even if it predates the document. Without an attachment the reader uses the document creation time. Descriptions support up to 16 KiB of UTF-8 text. Use `/documents/1.xml?include=attachments` for up to 256 attachments.

Project file lists require the files module and `view_files` independently. They contain project uploads first, followed by uploads for versions owned by that project. Undated versions come first, then dated versions from latest to earliest. Equal dates use descending version name and ID. Each file includes its digest and download count. Use `/projects/1/files.json?sort=downloads:desc,filename` to order files within each group. The default is ascending filename. Up to three keys from `filename`, `created_on`, `size` and `downloads` are supported. Lists are unpaged. More than 256 files returns 503.

News lists and details require the news module and `view_news` in an active or closed project visible to the caller. Anonymous access to the global list also requires the built-in anonymous role to grant `view_news`. The reader checks up to 256 eligible projects containing news. Use `/projects/ecookbook/news.xml` or `/news.json?project_id=1` to list only that project's articles. Pagination and metadata suppression follow the project list. Articles appear newest first. For equal creation times the reader uses descending IDs globally and ascending IDs within one project, matching the observed Rails SQLite order.

Use `/news/1.json?include=attachments,comments` to include attachment metadata and comments in chronological order. Each collection is limited to 256 records. Lists retain blank summaries and details omit them. News descriptions support up to 48 KiB of UTF-8 text. Oversized content returns 503 without a partial response.

Anonymous time entry lists and details require time tracking in an active or closed public project. The same anonymous role must grant `view_time_entries` and visibility of all entries. An own-only role grants no anonymous rows, even for details assigned to the shared anonymous account. Rails can allow that detail. Time entry custom fields follow project role grants. As in Redmine, the response can contain the ID of a private issue linked to a visible time entry. It includes no issue title or description.

Use `/time_entries.json?project_id=1&activity_id=9` for work logged under an activity and its project overrides. Project scope, subprojects, pagination and metadata suppression work as on issue lists. Use `user_id` for the person who spent the time and `author_id` for the person who recorded it. These fields and `activity_id` accept numeric alternatives separated by `|` and exclusions prefixed with `!`. Use `issue_id=1` for one issue, `issue_id=~1` for its whole subtree, or `issue_id=!*` for entries without an issue.

Use `/time_entries?issue.fixed_version_id=9` to see work on visible issues in a release. The list, report, exports, REST and saved time queries also accept `issue.status_id` and `issue.tracker_id`. Separate IDs with `|` or exclude them with `!`. Project queries additionally accept `issue.category_id`, including `*` for assigned and `!*` for unassigned. Use `issue.parent_id=1,2` for direct children or `issue.parent_id=~1` for descendants excluding the root. Use `issue.subject=~review` for a text search.

These filters require current access to both the time entry and its linked issue, including for exclusions and missing values. The project must match. A parent or subtree lookup also requires access to that parent or root. Use `issue.parent_id=*` for a visible parent or `issue.parent_id=!*` for no visible parent. This is stricter than Rails when the viewer can read time but cannot read the issue. Entries without an issue remain available on unfiltered time lists.

Filter by `spent_on`, `hours` and `comments` with the date, duration and text operators below. For example, `/projects/1/time_entries.xml?hours=%3E%3D1:30` returns entries of at least 90 minutes. Use `from` and `to` for inclusive spent date bounds, such as `/time_entries.json?from=2026-01-01&to=2026-01-31`. Sort by up to three keys from `project`, `spent_on`, `created_on`, `activity`, `user`, `author` and `hours`. Both user and author sorting follow the joined user and the site name format, matching Redmine. The default order is descending spent date, descending creation time and ascending ID. Returned hours are rounded to two decimal places. Reports and writes require their respective opt-in modes.

For spent dates and project creation or update dates, use `w` for this week, `lw` for last week or `l2w` for the two complete weeks before this one. Eligible custom dates also accept `nw` for next week. Relative dates use the viewer's time zone or server local time when unset. Weeks follow the effective language, including any enforced site language, independently of the calendar display preference. On REST requests, `from` and `to` take precedence over `spent_on`.

#### Saved query catalog

Use `/queries.json` or `/queries.xml` to list saved searches by name. The default is `IssueQuery`. Use `type=ProjectQuery` for project searches or `type=TimeEntryQuery` for time entries. Anonymous requests list public searches only. Issue and time searches can also belong to a project where the viewer has access to the relevant module. The catalog filters rows before counting and pagination. Use `nometa=1` to omit pagination metadata.

The catalog also accepts `ProjectAdminQuery` and `UserQuery`. Both return empty lists to non-administrators, even for searches marked public. An administrator can list every search of these two types. For other types the list excludes other users' private searches even for administrators. The built-in types also accept their singular and plural snake_case names, such as `project_admin_query` and `project_admin_queries`.

The project sidebar follows list visibility. Opening a known project search or applying a personal default checks that individual search again. An administrator can open a private search by ID even if it is absent from the sidebar. If a personal default becomes inaccessible, the project directory tries the public site default. An explicit ID still requires access.

Use `/projects/1/time_entries.xml?query_id=10` to run a public saved time entry query. Global queries also work on `/time_entries.json`. Project queries require the matching project scope. The reader accepts the time entry filters above, project inclusion and exclusion, and project subtree switches. For anonymous requests, `me` resolves to zero in user and author filters. A grouped query sorts by project, activity, user or spent date before paging the flat list. The group key defaults to ascending except for spent date, which defaults to descending. Override the order with `sort`.

Combining a saved time query with direct filters returns 400. For anonymous requests, private, role-restricted, wrong-type and out-of-scope query IDs return 404. Unsupported stored filters, groups and sorts return 503. Keep unsupported issue attributes and plugin-specific filters on Rails.

Issue and time entry searches can follow a filterable user or version field by one step. For example, `/issues.json?cf_12.status=open&cf_12.due_date=2026-01-02` matches issues whose referenced version is open and due on that date. Use `cf_12.cf_13=~London` to search a visible, filterable text field on the referenced record. Other supported target formats are string, list, boolean, integer, float and date. Direct user, version and enumeration filters accept IDs. A signed-in viewer can use `me` for a user field.

The issue list, schedules and query editor offer record filters. The time list, reports and editor also support them on time entries. Forms suggest up to 64 custom filters and retain active conditions. The reader rechecks project and tracker grants, version sharing, active user visibility and field permissions on each request. Restricted version fields require a role grant in the version's project or administrator access. Hidden profile fields require administrator access. Results can be narrower than in Rails. Association prefixes such as `issue.cf_12` do not support further chaining.

To find issues by target version, use `fixed_version_id=9|15`, `fixed_version.status=open` or `fixed_version.due_date=2026-01-02`. Version status accepts `open`, `locked` and `closed`. Excluding a status also returns issues without a target version. The empty date filter `fixed_version.due_date=!*` includes both undated versions and unplanned issues. Global attribute searches check issue access in the version's project. Project searches also require sharing with the query project.

Use `project.status=1` for active projects or `project.status=5` for closed projects in global searches and projects with descendants. Search filterable scalar fields with `project.cf_12`, `author.cf_13`, `assigned_to.cf_13` or `fixed_version.cf_14`. Profile searches require a visible active user. Restricted version fields use the version owner's grants. Saved filters are checked again when displayed or run. The same keys work on the issue list, schedules and query forms.

Use `parent_id=12,34` to select direct children or `parent_id=~12,34` to search all descendants. Use `child_id=56,78` to select direct parents and `child_id=~56` for the ancestors of one issue. Use `*` for a visible parent or direct child and `!*` for none.

Search relations with `relates`, `duplicates`, `duplicated`, `blocks`, `blocked`, `precedes`, `follows`, `copied_to` and `copied_from`. For example, `blocks=42,57` finds issues blocking either issue. Use `!` to exclude specific links, `*` or `!*` for any or no links and `*o` or `!o` for any or no open peers. Use `=p3` for a link to project 3, `=!p3` for a link outside project 3 and `!p3` for no links to project 3. In a URL, `relates=%3Dp3` selects links to project 3. Relations and tree searches apply the viewer's current issue permissions to both endpoints, including for exclusions. This can differ from Rails when related issues are hidden.

Within a project use `category_id=1|2` for current categories, `!1` to exclude one, `*` for assigned and `!*` for unassigned. Use `ev1` for current or previous membership, `!ev1` for never and `cf1` for changes from category 1. Only visible journal changes count. As in Rails, a missing current category does not match `!ev`. These filters work on issue lists, schedules and saved queries.

History searches also support `status_id`, `tracker_id`, `priority_id`, `assigned_to_id` and `fixed_version_id`. For example, `status_id=cf1|5` finds changes from either status, including on closed issues. Use `ev` to include the current value or `!ev` to exclude current and previous matches. A missing current value never matches `!ev`. Only changes visible to the caller count. `assigned_to_id=evme` checks the caller and their current groups each time the search runs.

Filter authors with `author.group=22` or `author.role=9`. Use `member_of_group=22` or `assigned_to_role=9` for assignees. Separate IDs with `|` and prefix the list with `!` to exclude matches. Group searches include assignments to the group itself and its members. They respect principal visibility. Role searches use membership in the issue's project, including inherited roles. For assignees, `*` checks for any visible group or project membership and `!*` includes nonmembers and unassigned issues.

Use `spent_time` to compare visible hours logged directly on the issue. For example, `spent_time=%3E%3D1:30` selects at least 90 minutes. The sum is rounded to two decimal places. Use `*` for positive hours and `!*` for zero. Projects without time access are excluded even for zero, and viewers restricted to their own entries search only those hours.

Pass `query_id` to an issue list to run a public saved issue query. A project query requires the matching project path or `project_id`. Global queries work in either scope. A saved query without a status filter includes closed issues. You can override the sort order and set pagination or includes. Combining `query_id` with ad hoc filters returns 400.

The reader accepts simple Redmine filter lists with numeric inclusion or exclusion for project, subproject, status, tracker, priority, author and assignee. Saved issue and time queries expand `mine` and `bookmarks` for the current viewer. Project routes intersect the result with the current project scope. It also supports open, closed and all statuses, assigned and unassigned issues, and up to three supported sort keys. For anonymous callers, private, role-restricted and out-of-scope query IDs return 404. Unsupported stored filter encodings return 503 without partial results.

A grouped saved query returns a flat issue list. The group key sorts first, before pagination. Its first explicit direction wins. Otherwise priority and timestamp days default to descending. The other groups default to ascending. Group by project, tracker, status, priority, author, assignee, target version, privacy, category, start date, due date, creation day, update day, closure day, done ratio or an authorized single-valued list, boolean, integer, date, user, version, enumeration or progress bar issue field. For example, `/issues.json?query_id=6&sort=id:asc,tracker:desc` orders a tracker-grouped search by descending tracker position and then ascending issue ID.

A saved query can use up to 16 public, filterable issue fields with up to 100 literal values per filter. For direct requests, use a field ID such as `cf_1=MySQL`. Supported formats are list, string, text, boolean, integer, float and date. For list, string and boolean fields, equality matches any selected value. Exclusion removes the entire issue if any value matches. Presence and absence checks distinguish blank or missing values from fields outside the issue's project or tracker. Grouping by a custom field excludes issues where it does not apply, including from the total count. Applicable issues without a value remain in the blank group.

Use `subject`, `description`, `notes`, `attachment` (filename), `attachment_description` or a filterable string or text field in direct and saved searches. For example, `/issues.json?subject=~%22print%20recipes%22` matches a phrase. Use `~` for all terms, `*~` for any term, `!~` to exclude matches, `^` for prefixes and `$` for suffixes. Use `*` or `!*` alone to check presence or absence. A negative filename filter excludes issues with a matching attachment. A negative description filter requires an attachment with a nonempty description that does not match.

The reader keeps the first five distinct eligible terms. A one-character term must belong to the Han script (Ruby 3.3, Unicode 15.0). If no term qualifies, the reader searches for the original value. Percent signs and underscores are literal. Send one expression per text search.

Use `updated_by` for any visible journal author and `last_updated_by` for the author of the visible journal with the greatest ID. For example, `/issues.xml?updated_by=1%7C2` accepts either author. For anonymous users, note searches and both author filters require `view_private_notes` in the issue project to consider a private journal. The standalone reader applies this rule even when the shared anonymous account authored the note. Rails can allow that author to see it.

Issue lists and saved searches accept comparisons on `done_ratio`, `estimated_hours`, `start_date`, `due_date`, `created_on`, `updated_on`, `closed_on` and supported numeric and date custom fields. Use `=`, `>=`, `<=` or `><` for an inclusive range. Separate range endpoints with `|`. Use `*` and `!*` to test presence and absence. For `updated_on`, `*` selects issues updated after creation and `!*` selects issues whose timestamps are equal. Float and hour equality use a tolerance of 0.00001. Examples include `/issues.json?estimated_hours=2:30` and `/issues.xml?due_date=%3E%3C2026-01-01%7C2026-01-31`.

Date filters use whole local calendar days, matching this repository's Active Record local storage setting. Run Python and Rails in the same time zone. Use `t`, `ld` and `nd` for today, yesterday and tomorrow, `m`, `lm` and `nm` for monthly periods, or `y` for this year. For example, `/issues.json?updated_on=%3E%3Ct-7` includes the last seven days and today. Encode positive offsets with `%2B`. Creation, update and closure timestamps do not accept future relative operators.

Issue date filters accept `w` for the current week, `lw` for last week and `l2w` for the previous two complete weeks. Use `nw` for next week on start, due and eligible custom dates. Saved searches keep these operators and recalculate dates each time. The viewer's language determines the first weekday, independently of the calendar display setting. Signed-in searches use the viewer's time zone to determine the current week. On Calendar and Gantt, use either a date expression or the From and Through controls for each date.

Unavailable fields and unsupported direct conditions return 400. Keep restricted fields, explicit time-of-day bounds, unsupported grouping keys and advanced time entry queries on Rails.

Issue lists accept `include=attachments,relations`. Issue details also accept `children`, `journals`, `changesets`, `watchers` and `allowed_statuses`. For example, request `/issues/1.xml?include=changesets,watchers,allowed_statuses` to inspect linked revisions, subscribers and workflow options.

The standalone relation list follows the Rails controller's additional `manage_issue_relations` check on the requested issue's project. The default anonymous role lacks that permission. A closed project disallows the list even with the grant. A relation detail and the issue's `include=relations` use issue visibility. Check both ends, including tracker restrictions. An existing cross-project link remains readable after cross-project creation is disabled. If one issue is missing, Rails omits the link from the list and checks the remaining issue for detail access.

Relation routes take no query parameters. They retain the stored direction and signed or null delay. The list sorts by relation type order and ID. Top-level XML uses child elements while embedded relations use attributes. A selection over 2,048 visible relation entries returns 503 without truncating the list.

- Both ends of a relation must be visible. Children follow tree order and require a visible path from the requested issue.
- Journals follow creation time and ID. Private notes require `view_private_notes`. The core filters custom field and relation changes and omits journals with no visible changes or notes.
- Changesets follow commit time and ID. Each repository must belong to a visible active or closed project with its repository module enabled and `view_changesets` granted there. A repository can belong to a different project from the issue.
- The core omits `watchers` without `view_issue_watchers` in the issue project. With that permission, an issue with no watchers returns an empty array.
- Allowed statuses follow workflow transitions for roles with `add_issues` or `edit_issues`. The current status appears only when a transition matches. Open descendants or blockers prevent closure. Closed ancestors prevent reopening. These constraints apply even when the related issues are hidden. The endpoint only reports options and cannot change the status.

A page can include up to 256 attachments and 2,048 relation entries. A detail request can read up to 256 issues in the subtree including the root, 32 descendant levels, 256 journals and 2,048 journal details. Linked repository projects, visible changesets, watchers and candidate statuses each have a limit of 256. Exceeding a limit returns 503 without a partial response.

Issue, news, document, file, wiki page, attachment detail and time entry responses use the bundled Redmine translations in `config/locales` for anonymous names, including journal and attachment authors. Keep this directory with the standalone reader. A supported account language takes precedence. Otherwise, unless `force_default_language_for_anonymous` is enabled, the reader tries the highest-weight `Accept-Language` tag and its base language before using `default_language` (English if unset). Public responses include `Vary: Accept-Language` on both 200 and 304 responses. Restart the reader after updating the bundled translations.

For standalone attachment details, set `REDMINE_PYTHON_CORE_FILES` to the absolute path of the matching Redmine attachment store. Mount it read-only for retrieval tests. Use a separate private copy for [write tests](#binary-uploads-and-attachment-writes). This route requires POSIX descriptor-relative file access and returns 503 without configured storage. It accepts regular files at the root or in Redmine's `YYYY/MM` directories. Missing files and symlinks inside the store return 404. The reader checks file readability before parent visibility and ETag revalidation. Embedded metadata on other routes needs no storage mount.

The detail route accepts no query parameters. It checks the issue, document, news item, message board, wiki page or project that owns the file. Version attachments use the owning project's file permission even for shared versions. Only the original author can read an unassigned upload, including the anonymous user for anonymous uploads. Attachment custom fields require a matching value, a visible field and a visible issue, time entry, project, version or document. The time entry owner check follows the individual entry rule, which can differ from the list scope. Keep other custom field owners and plugin containers on Rails.

Python returns attachment metadata. Keep anonymous file transfers on Rails. Enable [authenticated downloads](#authenticated-attachment-downloads) separately. Links use `REDMINE_PYTHON_CORE_PUBLIC_HOST` and the ASGI request scheme. Set `REDMINE_PYTHON_CORE_PUBLIC_SCHEME` to `https` when TLS terminates at the proxy. The override accepts `http` or `https`. Match `REDMINE_PYTHON_CORE_THUMBNAILS` to the serving application's capabilities. Use `none` (default) to omit thumbnail links, `images` for raster files or `images_and_pdf` for first-page previews of PDF and PDF-compatible Illustrator files. See [authenticated thumbnails](#authenticated-thumbnails).

Public readers reject credentials, cookies, writes and unsupported input. Wiki pages, user profiles, issue, news, document, time entry and project lists and details, project membership and file lists, saved query lists, version lists and category lists accept query parameters. Unsupported filters and duplicate parameters return 400. A disabled or unspecified API policy returns 403. Required login returns 401 when the API is enabled. Unexpected plugin entries, plugin migration records, plugin settings or unavailable data prevent database reads. Keep customized and plugin-backed installations on Rails. No automatic traffic switch occurs. The default front's route ledger still tracks Rails ownership.

### Personal dashboard

#### Browser sessions

After setting up [local browser sign-in](#local-browser-authentication), set
`REDMINE_PYTHON_CORE_BROWSER_DASHBOARD_MODE` to `read` or `edit`. It defaults
to `off` and requires `REDMINE_PYTHON_CORE_BROWSER_MODE=local`. Open **My page**
from **My account** or visit `/my` or `/my/page`. Both modes enable the built-in
blocks below, subject to project membership, role permissions and query
visibility. Enable [browser issue reads](#browser-issue-reads) to follow
issue links. Other records appear as text when their detail pages still
require a credential header. Use Rails for plugin blocks.

In `edit` mode use **Add block** and **Customize block** to change your layout
and block settings. Each form uses the current session, an action-specific
token and a page revision. Reload after a conflict or a session change.
Layout changes require no password re-entry. Signing in and editing the
dashboard work with REST disabled. The browser setting is independent of the
header and API resource modes. Never send credential headers with a cookie.

#### Header credentials

Set `REDMINE_PYTHON_CORE_MY_PAGE_MODE` to `oauth` or `oauth+api-key` to serve
`/my` and `/my/page` as authenticated HTML. The default is `off`. Use the same
HTTPS header credentials as the other standalone pages. OAuth needs
`view_project` and the relevant resource scopes. These routes use a plugin-free
SQLite database. Keep the Rails runtime for plugin blocks.

Enable the issue, query, time entry, news, document and activity modes for
the corresponding blocks. Enable `REDMINE_PYTHON_CORE_PREFERENCE_WRITE_MODE`
for the same credential to change the page.

#### Blocks and layout

The default columns show assigned and reported
open issues in active projects. The other blocks show updated and watched
issues, up to three saved issue queries, the current week, recent news,
documents, personal hours by day and project, and the user's activity.
The query picker lists up to 256 visible queries. It supports the same filters
as the standalone issue list and standard columns. An unavailable block or
query does not remove the saved layout.

The controls submit same-origin HTTPS forms to
`/my/add_block`, `/my/remove_block`, `/my/order_blocks` and `/my/page`.
Choose a section and a one-based position to move a block. A full
`blocks[]` order must include every block in the destination. Settings
include the query ID, issue columns, sort order and a time range of 1 to 365
days. A stale form returns 409. Reload before retrying. Updates retain unrelated
Rails preference sections and remove settings for deleted blocks. Unsupported
serialized structures stop the request before any layout write. Turn off the
page mode to revert to Rails with the saved preferences intact.

### Authenticated account reads

Set `REDMINE_PYTHON_CORE_ACCOUNT_MODE` before starting the standalone process. The default is `off`. Both enabled modes support GET and HEAD on `/my/account`, `/users/current` and `/users/{own-numeric-id}` with a `.json` or `.xml` suffix. The REST API must be enabled. Login may be required. Use HTTPS directly or set `REDMINE_PYTHON_CORE_PUBLIC_SCHEME=https` only behind a trusted TLS terminator on a private socket.

- `oauth` accepts one `Authorization` header with a Bearer token. Python checks the Doorkeeper token hash, application, owner, expiry, revocation and active user in a read-only transaction. OAuth responses never issue or return a permanent API key, including on administrator profiles.
- `oauth+api-key` also accepts one `X-Redmine-API-Key` header. Successful key requests return the presented key and update only its `tokens.updated_on` value at most once per minute. This mode requires a writable database for key requests.

Keep credentials and response bodies out of logs. Responses use `private, no-store` without validators. Leave cookies, Basic authentication and delegation on Rails. Requests with multiple credentials are rejected.

The account route takes no query parameters. Profiles accept `include=memberships,groups,auth_source`. Memberships can include private and closed projects. Ordinary OAuth callers need `view_members` for memberships. Groups and authentication sources require administrator privileges, which also require the `admin` scope for OAuth.

The standalone process serializes SQLite snapshots because closing a separate file descriptor during a header check can release process locks. Contention can return 503. WAL key tracking requires Python's SQLite module to expose `SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE` so the short-lived writer preserves the sidecars. Otherwise key requests return 503 before writing. Use rollback journaling on a disposable copy or use OAuth for read-only testing.

### Local browser authentication

On a dedicated HTTPS origin with a disposable plugin-free copy, set
`REDMINE_PYTHON_CORE_BROWSER_MODE=local` to enable browser accounts. The
default is `off`. Before enabling it, initialize the [SQLite user notification
queue](#user-csv-imports) or follow the [server setup](#direct-browser-accounts)
and run the corresponding worker with a local relay.
Configure the trusted reverse proxy to enforce HTTPS, preserve Host and Origin,
rate-limit sign-in and credential checks across all workers, and exclude
request bodies, cookies and credential responses from logs and caches.
Each Python process also allows at most five failed checks per login and
200 total in a rolling minute. Restarting the process clears its counters.

Open `/` for the home page. Local browser mode enables GET and HEAD on
`/` and `/robots.txt` even with REST disabled. **Check the site's login
policy before enabling local mode.** With `login_required=0`, visitors can
read the site title and formatted welcome text. Enabling browser news also
shows each visitor the latest five items their project roles allow them
to read. Follow the article or project news links as a guest. Sign in for
workspace pages and visible issue references. The global news link requires
access to the index. A missing
login policy requires sign-in. Crawler rules always use anonymous visibility
and disallow all paths on a private site. They do not enforce access control.

The home page uses the isolated Wiki formatter. It advertises the
[news feed](#news-atom-feeds) when the visitor can open the global feed.
Signed-in users with browser projects enabled also get discovery for
`/activity.atom`. Project-specific Wiki expansions and plugin view hooks
still require Rails. The default traffic owner remains Rails.

Open `/login` with an active local account. The browser can edit the profile,
custom fields, primary email and preferences at `/my/account`, change its
password at `/my/password` and sign out at `/logout`. An expired password or
mandatory reset restricts access to password change and logout. Enter the
current password to save account settings or to show or reset a key at
`/my/api_key` or `/my/atom_key`. Showing a missing key generates it. API key
management requires the REST API to be enabled. Browser sign-in does not.
Protect displayed keys and update all clients when rotating them. Resetting a
key also rotates the current browser cookie without extending its lifetime.
Reload older forms before submitting them again.

Open **Additional email addresses** from **My account** to manage your
own addresses at `/users/{user_id}/email_addresses`. Enter your current
password in the form for the action you want to perform. You can add an
address, enable or disable its notifications, or remove it. Removing an
address invalidates other interactive logins, automatic logins and recovery
tokens, then renews your current browser session. Reload the list after a
conflict or a session change. These forms work with the REST API disabled.

This mode accepts only its own secure host cookie on the account pages above.
Do not combine it with Rails cookies or credential headers. Each form requires
a matching token and same-origin POST. Python creates a separate session and
stores a verifier in a Redmine session row. Password or primary email changes
invalidate existing interactive logins and recovery tokens, then issue a
fresh session for this browser. The session limit is ten per user. Shorter
site limits apply within a maximum 24-hour lifetime and 60-minute idle timeout.

To allow local users to delete their own accounts, set
`REDMINE_PYTHON_CORE_BROWSER_SELF_DELETE_MODE=delete` and enable the Redmine
account deletion setting. This does not enable user administration. Choose
`delete+files` with the bound attachment directory for accounts that authored
attachments or have file custom fields. Keep the user notification worker
available for administrator removals. Finish pending project deletions first.

Open **Delete my account** on **My account** to review `/my/account/destroy`.
The last active administrator cannot leave. Confirm with the current password
and, if enrolled, a fresh authenticator or backup code. The operation removes
credentials and memberships, clears assignments and preserves shared history
under the anonymous account. It is irreversible. Set the mode back to `off`
(the default) to disable future requests. Restoring deleted data requires a
consistent database and file backup.

Enable [registration and password recovery](#registration-and-password-recovery) separately.
Use Rails for external authentication, plugin traffic
and other session-based pages. Use Rails or the authorized API key flow below
to edit another user's addresses. The [personal dashboard](#personal-dashboard)
and [issue pages](#browser-issue-reads) have separate browser settings.
Browser mode does not grant cookie access to REST resources or project settings.

#### Registration and password recovery

With local browser authentication, set
`REDMINE_PYTHON_CORE_BROWSER_REGISTRATION_MODE=local` to expose registration,
activation and recovery. The default is `off`. Set Redmine's protocol to
HTTPS and its host name to the public browser host, including the port if
present. Disable URL query and request body logging at every proxy and server.
Run Uvicorn with `--no-access-log`. Keep password forms, cookies, mail bodies
and link query parameters out of traces and analytics. Rate-limit each public
account route across instances. The application also limits requests per
address and process.

Grant the browser writer `BROWSER_REGISTER`, `BROWSER_ACTIVATE`,
`BROWSER_SEND_LINK` and `BROWSER_PASSWORD`. Initialize the user notification
queue, upgrade the local mail worker and check mail delivery before exposing
the routes. The worker rechecks the recipient, settings and current token at
delivery. Superseded messages are skipped. The queue stores a digest for the
delivery check. Only the Redmine token table and the email link need the original
token. Protect database backups and the mail relay accordingly.

Open **Register** on the sign-in page. The live Redmine self-registration
setting selects disabled (0), email activation (1), administrator approval (2)
or automatic activation (3). The form follows the site language, password,
email domain, privacy and supported user custom field settings. Use the existing
user editor to approve pending users. For automatic activation with mandatory
two-factor authentication, enable [authenticator management](#authenticator-management)
first. Registration cannot start a regular session before required enrollment.

Use **Resend activation email** for a pending email registration. Use **Lost
password** when Redmine permits recovery. The response does not disclose account
status. An eligible local user can request recovery at a registered address.
The latest link for each purpose is valid for one day. Opening a link displays
a confirmation page without consuming the link. Confirm within 15 minutes in
a signed-out browser. Password entry takes place at a URL without the token.
A successful reset invalidates interactive sessions and recovery links.
The next sign-in still requires any configured second factor.

These flows use isolated, plugin-free databases. Keep external authentication
and registration hooks on Rails. To roll back, turn the registration mode off,
restart the service and review outstanding user mail and Redmine tokens.

#### Registered authenticator sign-in

Set `REDMINE_PYTHON_CORE_BROWSER_TWOFA_MODE=totp` with local browser mode to
enable sign-in for active local users already enrolled in Redmine's TOTP
scheme. The default is `off`. Use the dependencies from
`requirements-python-front-controller.txt`. Include the `BROWSER_TWOFA`
writer grants, initialize the user notification queue and run the local
user mail worker. Upgrade the worker before enabling this option.
Sign-in alone does not enable enrollment. Other schemes still need Rails.

Plain Base32 keys work directly. For encrypted keys, point
`REDMINE_PYTHON_CORE_TWOFA_KEY_FILE` to an absolute private regular file
owned by the application user with mode 0600. Provision the 32 ASCII bytes
of `Redmine::Ciphering.cipher_key` without a newline through your secret
manager. This derived key can decrypt other protected Redmine fields.
Restrict access accordingly and keep it separate from the Git host key.
Do not log form submissions, cookie contents, keys or codes.

After password verification, open `/account/twofa/confirm` and submit
the authenticator or backup code to `/account/twofa` using the form.
Only the latest pending challenge for each account can be used.
It permits three attempts within two minutes. A failed attempt rotates the
cookie without extending the deadline. The browser accepts the current
or previous 30-second period and persists the most recent accepted period.
A backup code is consumed in the same transaction as the security notice
and session. The notice is delivered asynchronously. Keep the application
clocks synchronized and rate-limit both steps across all instances.
Keep the Python and Rails writers on separate database copies during
validation. Use **Start over** to cancel an outstanding challenge.
Sign out before disabling the option. Opening `/login` after disabling
the option replaces an old factor cookie with a new sign-in form.

#### Authenticator management

Set `REDMINE_PYTHON_CORE_BROWSER_TWOFA_MODE=totp+manage` to include pairing,
backup code replacement and removal for local TOTP users. Add the
`BROWSER_PAIRING` grants and update the local mail worker first. Supply the
private Rails key file described above. Only for installations that already
store unencrypted secrets, explicitly set `REDMINE_PYTHON_CORE_TWOFA_STORAGE=plain`
instead of providing a key file. This stores readable Base32 keys in the
database and its backups. Keep the database and backups private.

Open **My account** and select **Two-factor authentication**. When enrollment
is required, a successful password check permits only a required password
change and setup. The account cannot enter the workspace until verification
succeeds. Optional setup requires password confirmation and ends the current
session. Scan the locally generated QR code or enter the key manually.
Complete verification within two minutes and three attempts. A new setup
replaces any unfinished key. Cancel to erase it and return to sign-in.
An expired proof cannot retrieve the unfinished key. Only the latest proof
per account is accepted.

To replace all ten backup codes or remove the authenticator, confirm with
the current password and a fresh authenticator or backup code. Save the new
codes immediately. Replacement invalidates the submitted form without extending
the session. Codes are shown only in the creation response and stored
in the standard Redmine token table. Enrollment and removal invalidate prior
interactive logins and backup codes. Site, administrator and group requirements
still apply on the next sign-in. Browser user administration in `edit` mode
also lets an administrator reset another active local user's authenticator
after confirming their own password. Pairing, removal and backup events enqueue
security notices. Keep all authentication forms and responses out of logs.
Revert to `totp` to stop management while retaining registered sign-in.

### My account

On a disposable, plugin-free SQLite database, enable both
`REDMINE_PYTHON_CORE_ACCOUNT_MODE=oauth+api-key` and
`REDMINE_PYTHON_CORE_ACCOUNT_WRITE_MODE=api-key` (default `off`).
Use one HTTPS `X-Redmine-API-Key` header per request. OAuth cannot edit accounts.
The standalone page assumes a trusted client that supplies the header for this origin.
Keep Rails session and sudo flows on Rails.

Open `/my/account` directly or from My page. The form requires a same-origin
POST with its revision and method override. Reload after a 409 conflict.
Use PUT on `/my/account.json` or `/my/account.xml` for partial API updates.
A successful PUT returns 204. For example, this JSON selects notifications
for project 1 and changes the caller's time zone.

```json
{
  "user": {"mail_notification": "selected", "notified_project_ids": [1]},
  "pref": {"time_zone": "Tokyo", "hide_mail": true}
}
```

The editor supports up to 256 non-archived memberships and API bodies up to 8 KiB.
Supply only the caller's non-archived membership IDs. An empty list clears
the selection. The editor also supports first and last names, language unless
forced, automatic watching, notification preferences, editor font, history tab,
comment order, the unsaved changes warning and the recent project count.
Choose default issue and project queries from public global queries or your
own global queries. Use `pref.default_issue_query` and `pref.default_project_query`
in the API. Pass an ID to select a query or an empty string to clear it.
Each selector supports 256 choices. A larger set requires Rails. Changes to
the choices invalidate open forms. An unavailable selection is preserved until
you explicitly replace or clear it.

Set `pref.toolbar_language_options` to comma-separated code languages. The editor
removes spaces and ignores unknown names using the Rouge 5.1.0 tags and Redmine
aliases. An empty value restores the defaults. In the CommonMark Wiki editor,
select text, choose a language and press **Insert code block** to wrap the
selection in a fence. This also works at an empty cursor position.

See [local browser authentication](#local-browser-authentication) for local login and credential management. Use Rails for unsupported preference documents.

#### Personal custom fields

**My account** shows supported user fields marked editable, including private
fields the owner can change. Public profile visibility is independent. Read-only
fields cannot be changed here, even by administrators. Use the administrator
user editor to manage those fields.

Submit `user.custom_fields` as an array of ID and value pairs or
`user.custom_field_values` as an object keyed by field ID. Use strings for
scalar values and arrays of strings for multiple choices. For example, if field
4 is a phone number and field 12 allows multiple choices, this update changes
the number and clears the choices.

```json
{"user": {"custom_field_values": {"4": "555-0199", "12": []}}}
```

Field changes are saved with profile and preference updates in one transaction.
A stale form returns 409. Reload to see updated choices or permissions. Text,
numbers, dates, links, booleans (`"1"` or `"0"`), progress, lists and
enumerations use the shared field checks. Floating-point fields accept the
decimal separator of the current request language. The editor supports up to
256 editable definitions and 2,048 stored principal values per user.
Use Rails for fields with Ruby
regular expressions, attachments, user or version references, and multiple
values without a choice list.

#### Personal email addresses

On a disposable plugin-free SQLite copy, stop old workers and initialize or
upgrade the [user notification queue](#user-csv-imports) before enabling edits.

```sh
python3 tools/python_core_user_mail.py init "$REDMINE_PYTHON_CORE_SQLITE_DB"
```

Start the updated worker with the local SMTP relay. For the separate API key
flow, in addition to the personal account settings above, set `REDMINE_PYTHON_CORE_ACCOUNT_EMAIL_MODE=api-key`.
The default is off. With a single API key over HTTPS, change the primary address
in **My account** or submit `user.mail` to `PUT /my/account.json` or its XML
equivalent. Open **Additional email addresses** to add, mute, enable or remove
addresses at `/users/{user_id}/email_addresses`. Administrators editing another
account also need both `REDMINE_PYTHON_CORE_USER_INDEX_MODE` and
`REDMINE_PYTHON_CORE_USER_WRITE_MODE` set to `oauth+api-key`. These forms
require the current revision and a same-origin request. Reload after HTTP 409.
The configured additional address limit defaults to five and is capped at 255.

Changing the primary address or removing an additional address revokes existing
sessions, automatic logins and password recovery tokens. API keys remain valid.
API key requests do not create a browser session. Rails retains its own session and sudo confirmation flows.
Saving and queuing notices are atomic. The worker checks ownership again before
delivery. The primary and affected mailboxes receive details. Former primary
addresses and unrelated notified aliases receive a generic warning. The worker
skips reassigned recipients and legacy addresses it cannot encode as mail headers.
New addresses must be representable as mail headers.

### Authenticated user profiles

Set `REDMINE_PYTHON_CORE_PROFILE_MODE` to `oauth` or `oauth+api-key` for GET and HEAD on another user's `/users/{id}.json` or `/users/{id}.xml`. The default is `off`. Apply the [account transport rules](#authenticated-account-reads). Both profile modes can be configured independently. After authentication the numeric ID determines which grant applies. Reading your own numeric profile still requires `REDMINE_PYTHON_CORE_ACCOUNT_MODE`. An unknown API key on a directory read uses the current anonymous access policy.

Ordinary callers see active accounts according to role visibility and visible projects. A restricted OAuth caller needs `view_project` to establish visibility through a shared project. Returning memberships separately requires `view_members`. Hidden mail stays private. The same avatar and visible custom field rules apply as on public profiles.

Administrators with the appropriate grant can read locked and registered accounts, hidden mail, status, administrator and two-factor flags, groups and the authentication source. OAuth requires the `admin` scope for these privileges. **Compatibility exception** — Rails can create and return the subject's API key in this response. Python never creates or returns another user's key. The Rails comparison substitutes a fixed marker for that field and checks every other byte.

### Authenticated catalogs and user list

Both switches default to `off`. Enable each independently with `oauth` or `oauth+api-key` under the [account transport and credential rules](#authenticated-account-reads). These GET and HEAD routes accept JSON and XML suffixes. Responses to requests with credentials use `private, no-store` and omit API keys and cache validators.

- `REDMINE_PYTHON_CORE_CATALOG_MODE` covers `/issue_statuses`, `/trackers` and the three `/enumerations/` lists above. They accept no query parameters. Rails allows API callers without an administrator scope. Shared inactive entries remain visible and project overrides stay out of the list. Hidden enumeration values stay hidden for administrators too. An unknown API key falls back to the current anonymous policy.
- `REDMINE_PYTHON_CORE_USER_INDEX_MODE` covers `/users`. The caller must be an administrator and OAuth also requires the `admin` scope. The list includes each user's default mail address regardless of profile privacy, so keep this grant separate from self-service reads. Only visible user custom fields are returned. Use `include=auth_source` to add the authentication source.

The user list defaults to active accounts ordered by login. Use `limit` (default 25, maximum 100), `offset`, `page` and `nometa` for pagination. Use up to three comma-separated `sort` terms with optional `:asc` or `:desc`. The supported columns are `login`, `firstname`, `lastname`, `mail`, `admin`, `status`, `created_on`, `updated_on`, `last_login_on`, `passwd_changed_on`, `auth_source.name` and `twofa_scheme` when two-factor authentication is enabled.

- Use `name` to search login, first name, last name and email addresses, including secondary addresses. Individual string filters accept Redmine short operators such as `login=~smith` and `mail=!*`.
- Filter by `status`, `admin`, `auth_source_id`, `is_member_of_group`, `group_id` or the enabled `twofa_scheme`. For example, `status=1%7C3` includes both active and locked users.
- Use `created_on` or `last_login_on` for date ranges, relative periods and presence checks in the administrator’s time zone. Weekly filters use the first weekday of the effective Rails locale. The signed-in language override takes precedence over the account language.
- Apply a global saved `UserQuery` with `query_id`. Legacy `name` and `group_id` and an explicit sort can override the saved settings. Filter by up to 16 filterable user custom fields such as `cf_41=A` or `cf_90=lw`. Keep grouped queries on Rails. Unsupported filters are rejected to avoid returning an unfiltered page.

#### Structured user filters

On **Manage users**, open **Advanced filters** to narrow the directory by account attributes, group, authentication source, dates and eligible custom fields. Use `~` for partial text and `|` between IDs. Applying filters does not require permission to edit accounts. To remove one condition from a structured search, use its removal link. **Reset** restores the active-account default.

The HTML, JSON, XML and CSV user lists accept Rails filter arrays. For example, `/users.json?f[]=status&op[status]=%3D&v[status][]=1&v[status][]=3` returns active and locked accounts. The long names `fields[]`, `operators[field]` and `values[field][]` also work. Repeat the value parameter for multiple values. A presence test such as `f[]=last_login_on&op[last_login_on]=!*` needs no value.

An explicit field list replaces the active-account default. Use `f[]=` for all statuses. Legacy `name` and `group_id` override their corresponding filters. Do not mix an explicit list with short filters, a saved query ID or duplicate aliases. The list accepts up to 300 parameter pairs, 8,192 encoded bytes and 100 values per field. Paging and CSV keep the selected filters. The browser offers **Save query** only when its editor can represent the filters without changing their meaning.

### Custom field definitions

Set `REDMINE_PYTHON_CORE_CUSTOM_FIELD_MODE` independently to `oauth` or `oauth+api-key` under the [account transport and credential rules](#authenticated-account-reads). The default is `off`. Only administrators may read `/custom_fields.json` and `/custom_fields.xml`. OAuth also requires the `admin` scope. Use GET or HEAD without query parameters.

Definitions include hidden fields and their visibility rules. Issue fields list projects and trackers. Issue, time entry, project and version fields list roles. Date offsets retain the stored number of days. Boolean labels follow the caller's locale. Enumeration options include active entries in position order. Version options use system sharing, issue tracking, project state and the field's status filter. User choices require project context and are absent from this global list.

The standalone reader accepts Redmine's literal string lists, UTF-8 binary list entries and flat date and version settings. It supports up to 256 definitions, 2,048 combined options and associations, 4 KiB per text value including serialized lists and 1 MiB per response. Unsupported encodings or exceeded limits return 503. Keep plugin-defined formats and larger installations on Rails until verified.

### Authenticated project reads

Set `REDMINE_PYTHON_CORE_PROJECT_MODE` independently of account reads. It defaults to `off`. Use `oauth` or `oauth+api-key` with the same HTTPS, REST, header, cache and SQLite requirements as [account reads](#authenticated-account-reads). This switch covers GET and HEAD on `/projects` and `/projects/{id-or-identifier}` in JSON and XML. Nested issue, time entry and membership lists have separate switches. Keep other authenticated nested resources on Rails.

Apply visibility before pagination and totals. A private project requires a direct or inherited member role or administrator access. Check the parent independently before returning its ID and name. For a public project, personal roles take precedence over a non-member group override and then the built-in non-member role. Archived projects are excluded. Administrators see hidden project fields but disabled modules still limit includes.

An ordinary OAuth caller needs `view_project`. Without it the list is empty and an existing detail returns 403. Issue and time includes also require their respective `view_issues` and `view_time_entries` scopes and role permissions. Apply tracker restrictions within each project. An administrator using OAuth needs the `admin` scope to exercise administrator rights.

Project responses never include the key. Redmine tracks a valid key even when project access returns 403 or 404. The Python reader commits that timestamp at most once per minute and rolls back on rendering errors. For an unknown well-formed key or an inactive owner, reopen a read-only anonymous snapshot and recheck public access. This matches Rails when login is optional. Required login returns 401. A revoked OAuth token returns 401.

### Browser projects

Enable [local browser authentication](#local-browser-authentication) on a
dedicated HTTPS origin, set `REDMINE_PYTHON_CORE_BROWSER_PROJECT_MODE` and
restart the standalone Python service. The default is `off`.

| Mode | Available actions |
| --- | --- |
| `read` | Browse the project directory, overviews, activity and exports |
| `read+preferences` | Also add or remove bookmarks and save activity event types |
| `read+create` | Also create projects and subprojects |
| `read+preferences+create` | Enable all of the above |

Open **Projects** from **My account** or **My page**. Filter by name,
membership or bookmarks, open saved project queries, switch between
board and list views, or export CSV or Atom. Select a project for its
overview and activity. Both project directories let you enter dates or
choose relative periods for creation and update dates. The overview links to enabled issue, schedule,
agile and time pages when project access allows them.

Use **New project** or **New subproject** to review the parent, visibility,
module and custom field choices. Creation and preference changes require
a same-origin form, an active session and current permissions. Review
the current choices again on a conflict (409). Use the directory name
filter for project lookup. REST can stay off.

### Browser project administration

On a plugin-free SQLite, PostgreSQL or MySQL copy, enable browser projects
and set `REDMINE_PYTHON_CORE_BROWSER_PROJECT_ADMIN_MODE` to `read` or
`edit`. Restart the standalone service. The default is `off`.

- In either mode, administrators can open **Manage projects** from the
  project directory. Select **All statuses** to include archived projects.
- In `edit` mode, administrators and members with `close_project` can close
  and reopen a project from its overview. Closing affects active descendants.
  Reopening affects closed descendants. Archived projects stay archived.
- Administrators can also archive a tree or restore a project and its
  archived parents from the administrative list. External issues assigned
  to a version in the tree can prevent archiving. After a conflict (409),
  reload and review the project tree before resubmitting.
- To enable **Copy**, also enable project creation in the browser project
  mode. Review visibility, selected records, notifications and webhook
  setup before submitting. A copy that includes attachments requires
  `REDMINE_PYTHON_CORE_BROWSER_PROJECT_FILE_MODE=edit` and a bound file
  store. The destination shares the original backing files.

To disable the administrative routes, set the browser project admin mode
to `off` and restart. Header authentication and deletion are independent.

### Browser project deletion

Use a disposable, plugin-free copy only. Initialize the [deletion queue](#optional-deletion-queue)
and provision separate removal and notification workers before enabling
scheduling. Check all existing jobs first. On a site with REST disabled,
pass `--local-projects` explicitly to each project worker invocation.
This option covers **all jobs in the queue**, including older submissions.

- SQLite uses `tools/python_core_project_jobs.py` with `run-next`,
  `retry-failed` or `deliver-next`.
- PostgreSQL and MySQL use `tools/python_core_server_queues.py` with
  `delete-project`, `retry-project` or `project-mail`.

Enable browser projects and set `REDMINE_PYTHON_CORE_BROWSER_PROJECT_DELETE_MODE=schedule`.
Restart the service. The default is `off`. Deleting attachments also
requires browser project file mode `edit`, a bound file store and worker
access to the same files.

1. Open **Delete project** on the overview. Members need `delete_project`
   on a leaf. Administrators can select a tree. For bulk selection, enable
   browser project admin mode `edit` and open **Manage projects**.
2. Review the listed projects and descendants. Type the project identifier
   or `Yes` for bulk deletion, then enter the current local password. Review
   any changes before submitting again.
3. Scheduling marks the tree for deletion (status 10). The worker checks
   the account, permissions and inventory again before removal. Check the
   outcome and process notifications. Disabling scheduling leaves queued
   jobs intact.

### Browser project settings and members

Enable [browser projects](#browser-projects) first. Each option below
defaults to `off`. Choose `read` or `edit` independently and restart the
standalone service. REST can remain disabled.

| Option | Read | Additional actions in edit mode |
| --- | --- | --- |
| `REDMINE_PYTHON_CORE_BROWSER_PROJECT_SETTINGS_MODE` | Review project information, permitted modules and issue tracking settings | Update details, parent, inheritance, visibility, modules, custom fields, trackers and issue defaults |
| `REDMINE_PYTHON_CORE_BROWSER_MEMBERSHIP_MODE` | Review project memberships and export CSV with the applicable permissions | Search users and groups, add members, change roles and confirm removals |

Open **Settings** or **Members** from the active project overview. Each
link requires its own project permission. Disabling issue tracking hides
the issue settings tab. Check inherited permissions before changing the
parent or turning off inheritance. Members with inherited or restricted
roles retain them. Removing an eligible membership also revokes grants
inherited from that membership.

Changes require a same-origin POST from the appropriate form. Reload
after a conflict (409) and review the current values. Site-wide user
and role administration remain separate. Set either option to `off` and
restart to disable that browser feature.

### Browser roadmaps and release files

Enable [browser projects](#browser-projects) first. Set each option to
`read` or `edit` independently on the local HTTPS service and restart.
Both default to `off`. Project modules and permissions still apply.

| Option | Read | Additional actions in edit mode |
| --- | --- | --- |
| `REDMINE_PYTHON_CORE_BROWSER_ROADMAP_MODE` | Browse roadmaps, filter trackers and subprojects, group issues by status or assignee, export version text and review authorized settings | Create, edit and remove versions and categories, close completed versions and reassign affected issues |
| `REDMINE_PYTHON_CORE_BROWSER_PROJECT_FILE_MODE` | Sort project and version files and download verified content | Upload files to a project or version and confirm individual removals |

Open **Roadmap** on the project overview. Choose a version to review
progress, related issues and available release files. Enable browser
issue reads for issue links. Calendar milestones link to version pages
when roadmap access is enabled. Use the group selector on the version
page to change the report. Enable [browser Wiki](#browser-wiki) to show authorized Wiki
content on roadmap and version pages.

For SQLite, pair the database copy and the matching
`REDMINE_PYTHON_CORE_FILES` directory as described in
[binary uploads and attachment writes](#binary-uploads-and-attachment-writes).
For PostgreSQL or MySQL, follow the [server file setup](#direct-project-and-release-files).
Project and version downloads update counters, including HEAD requests
and cache hits. The file switch grants no access to issue attachments.
Upload up to 32 files and 64 MiB total within site limits. Remove release
files explicitly before deleting their version. Reload after a conflict
(409) and check the latest project data before submitting a new form.

### Browser Wiki

Enable [browser projects](#browser-projects) and install the
[Wiki renderer](#wiki-navigation-and-exports) on a disposable, plugin-free
copy. For PostgreSQL and MySQL, follow the [server setup](#direct-wiki).
Set `REDMINE_PYTHON_CORE_BROWSER_WIKI_MODE` and restart the
local HTTPS service. The default is `off`. Browser sessions work with
the REST API disabled.

| Mode | Available actions |
| --- | --- |
| `read` | Open **Wiki** from a project, browse by title or date, review versions, compare changes, inspect line authors and export pages |
| `edit` | Also create pages, select parents, preview changes, edit sections and restore a previous version |
| `read+files` | Read pages and download Wiki attachments |
| `edit+files` | Edit pages, upload and preview files and remove permitted attachments |

Project, module, protected page, history and export permissions apply.
Enable browser issue reads for issue references. For either file mode,
pair the database and the matching [file store](#binary-uploads-and-attachment-writes).
Project files have a separate switch. Before enabling edits, follow
[Wiki page writes](#wiki-page-writes) for notification and webhook setup.
The standalone mail and webhook workers require REST access to deliver
queued events. Browser edits can still queue events when REST is disabled.
Deploy `tools/python_core_wiki_editor.js` with the service. Preview and
save require JavaScript. On conflict, copy the draft and reopen the
latest page before retrying. To restore an older revision, select
**History**, **View v…** and **Restore this version**, then save.

With `edit+files`, select **Add files** on the current page to attach files
without editing the text or running JavaScript. The local session form at
`/projects/{project}/wiki/{title}/add_attachment` accepts up to 32 files
(64 MiB combined) with one optional description. Site limits and the
256-attachment page limit also apply. The whole batch must pass validation.
If the page or its attachments change during upload, reopen the form.
Adding files alone creates no content revision, notification or page webhook.

### Browser Wiki management

Set `REDMINE_PYTHON_CORE_BROWSER_WIKI_ADMIN_MODE=manage` with browser Wiki
mode `edit` or `edit+files` and restart. Management defaults to `off`.
The session must have the relevant project and Wiki permissions. The
header-authenticated API keeps its own settings.

- From a current page, choose **Rename or move** to edit its title or
  parent, keep a redirect or select a different destination project.
  Choose the destination before editing the title. Review the new
  parent options and confirm the move. Descendant branches with
  conflicting titles stay in the original Wiki. Moving a branch with
  protected pages requires protection rights in both projects. Wiki managers can
  designate the start page.
- Use **Protect** or **Unprotect** to change editing restrictions.
- Under **History**, choose **Delete v…** to review a revision. Removing
  the latest revision restores the preceding one. Removing the only
  revision also deletes the page and its attachments.
- **Delete page** offers to keep child pages at the top level, reassign
  them to another parent or delete the whole branch. Removing attached
  files requires `edit+files` and the matching file store.

All changes use same-origin forms. If a review becomes stale, reopen
the form and check the current data before retrying. To disable
management, set its mode to `off`. To disable all browser Wiki access,
set both modes to `off` and restart.

### Browser news, documents and forums

Enable [browser projects](#browser-projects) on a disposable, plugin-free
SQLite copy or follow the [server setup](#direct-news-documents-and-forums).
Configure each area separately and restart the service.

| Variable | Pages and actions |
| --- | --- |
| `REDMINE_PYTHON_CORE_BROWSER_NEWS_MODE` | Global and project news, articles and comments |
| `REDMINE_PYTHON_CORE_BROWSER_DOCUMENT_MODE` | Project documents, categories, sorting and supported custom fields |
| `REDMINE_PYTHON_CORE_BROWSER_FORUM_MODE` | Forums, topics, replies, quotes, previews, watches and moderation |

Each variable defaults to `off`. Use `read` for browsing or `edit` for
permission-checked changes. Use `read+files` or `edit+files` with
[bound attachment storage](#binary-uploads-and-attachment-writes) for
downloads belonging to that area. Uploads and deletion of records with
attached files require `edit+files`. Wiki inclusions follow the separate
[browser Wiki](#browser-wiki) setting.

**Public news** is available with browser news enabled and an explicit
`login_required=0`, even with REST disabled. Anonymous readers can open
project lists, articles and comments where they have `view_news`. The
global list also requires the built-in anonymous role to grant that
permission. Guest pages omit editing controls, issue links and Wiki
expansions. Both news modes ending in `+files` also expose attachments
of readable news to guests. The server checks the parent on each request.
Documents, forums and unassigned uploads still require sign-in.

Open a project overview and follow **News**, **Documents** or **Forums**.
Forms use same-origin HTTPS POSTs and session tokens bound to the action
and revision. Reload after a 409. API clients still need their own header
modes. Leave unmarked API routes and plugin traffic on their existing
authentication paths.

Before enabling writes, prepare [content notifications](#news-and-document-notifications),
[news webhooks](#news-webhooks) and [forum mail](#project-forums-in-html)
as applicable. Local edits can enqueue events with REST disabled. Check
worker requirements and verify delivery separately before relying on it.

### Browser repository settings

Enable browser projects and set
`REDMINE_PYTHON_CORE_BROWSER_REPOSITORY_ADMIN_MODE=read` or `edit`.
Restart the Python service. The default is `off`. On an active project
with the repository module enabled, administrators and members with
**Manage repository** can open **Repository settings** on the overview.
This page works with REST and the Git file browser disabled. No mirror
registry is needed to read the database records.

- Open **Committers** to see 25 committer identities per page. Keep the
  existing assignments, clear them, or assign all matching changesets
  in this repository to an active project member. Mixed mappings and
  former users are preserved by default. The database collation determines
  which names match. New commits may use the chosen account for attribution
  and time logging. Automatic matching by login or email still applies
  after clearing a mapping.
- Select **Edit** to set a blank identifier once or change the project
  default. Choosing a new default clears the previous default. Review
  any project-based importer approvals before changing the default.
- Reload after a stale form conflict. The list accepts up to 256 repositories.
  Mapping forms support up to 256 active members and 256 grouped assignment
  rows including the next committer used to detect another page.

For editing on PostgreSQL or MySQL, add column-level UPDATE privileges on
`repositories.identifier`, `repositories.is_default` and `changesets.user_id`
to the local browser writer. The service keeps metadata and assignment
writes in separate transactions with distinct permission lists. Paths,
authentication material, encodings, host bindings and import checkpoints
are outside the metadata editor. Registration and removal each require
additional configuration.

#### Register or remove a repository

On Linux, enable browser repository editing and configure the actions
below independently. Restart the Python service after changing settings.

For **New repository**, set `REDMINE_GIT_SYNC_MIRROR_ROOT` and one or both
of `REDMINE_PYTHON_CORE_REPOSITORY_GIT_PROJECTS` and
`REDMINE_PYTHON_CORE_REPOSITORY_SVN_PROJECTS`. Use separate owner-only
registry files with the mirror registry format, keyed by numeric **project**
ID. Each entry authorizes one local source for that project and SCM.
Use a distinct path per project. A source listed for multiple projects
in the same file is unavailable for registration.
Provision a single-branch bare Git repository or a Subversion repository
under the operator-owned root. Use an absolute directory path even for
Subversion. The service derives the file URL. Keep these approvals separate
from the mirror and commit effect registries.

A manager can choose an enabled SCM, identifier and default status. Only
the server reads the path and probes the source. No remote access is
required. The first registration becomes the default. To register another
source of the same type, replace that project's registry entry. Initial
history import, trusted commit actions and host synchronization still
require their own approvals. Do not reuse provider mirrors as local sources.

For **Remove**, set `REDMINE_PYTHON_CORE_REPOSITORY_DELETE_MODE=confirm`
and use the importer's `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR`. Review
the counts and confirm removal. This permanently deletes the Redmine
registration, changesets, file changes, parent links and issue links.
The source, issues, time entries and operator registries remain intact.
Remove obsolete registry entries separately. Reference-only repositories,
host dependencies, external child changesets, unsupported repository
or changeset references and inventories over 32,768 history rows prevent removal.
Reload the confirmation after changes. Restore `off` to disable removal.

On PostgreSQL and MySQL set `REDMINE_PYTHON_CORE_REPOSITORY_DB_WRITER`
to a dedicated role on the same database with schema reads and UPDATE
on `tokens.updated_on`. For creation grant INSERT on `repositories`,
sequence access on PostgreSQL and UPDATE on `repositories.is_default`.
For removal grant DELETE on `repositories`, `changesets`, `changes`,
`changeset_parents` and `changesets_issues`. PostgreSQL row locks also
require UPDATE on a repository column such as `is_default`. Keep lifecycle
grants separate from the normal browser writer and fetch writer.
Leave the writer setting unset on SQLite.

### Browser Git repositories

Enable [browser projects](#browser-projects) on a plugin-free SQLite copy
or use [direct server sessions](#direct-search-and-git-history).
Configure the [standalone Git mirror registry](#standalone-repository-browser)
on Linux. Set `REDMINE_PYTHON_CORE_BROWSER_REPOSITORY_MODE=read` and restart.
The default is `off`. This local HTTPS session mode works with REST disabled.
Header clients still need separate repository and issue settings.

Open **Repository** to view the default mirror. When no default is set,
the browser selects the first repository by ID. The selected repository
must be eligible for synchronized browsing. Use **Switch repository** to select another registered mirror in the same
project. The list checks up to 256 other imported repositories. Open a
revision to compare files, inspect changes, download patches or follow
the history. Source access and changeset access use distinct project
permissions. The browser follows the last completed import even if the
mirror already contains newer commits. Provider mirrors never trigger a
fetch from a browser request.

Enable [browser issue reads](#browser-issue-reads) for links in both
directions. To let users with `manage_related_issues` add or remove
references on an active project, select `read+links`. Open **Commit**,
enter a visible issue number and select **Link issue**. A stale list
returns 409. Reload the revision before resubmitting. Local forms require
same-origin POSTs and an action-specific token. The JSON and XML write
routes remain header-only. Restore `read` to disable manual changes or
`off` to disable browser repository access, then restart.

#### Browse local Subversion history

The same repository read modes also support local Subversion repositories.
Install `svn`, `svnlook` and `prlimit` on Linux. Register a whole repository
directly under the operator-owned root. Set both Redmine URLs to its
canonical file URI and import its history with the private repository
service. In the browser service's `REDMINE_GIT_SYNC_REGISTRY`, map the
numeric **repository** ID to the absolute directory path. Keep the Git
sync worker's registry separate and Git-only.

Open **Repository** or `/projects/:project/repository/:identifier`.
Files, downloads, annotations, history, diffs and statistics use the
last imported numeric revision or an earlier imported revision. Related
issues use the same visibility and write controls as Git. Refresh history
through the private service. The browser never imports newer SVN revisions.

Use a private temporary directory for the service. Only Subversion diff
and blame need scratch files, limited to 2 MiB per file and removed after
each command. Large files or histories may exceed the browser limits.
Remote repositories, subdirectory roots and Git host bindings are
unsupported for this adapter. Preserve the identity of each registered
repository across imports and remove its approval before replacing it.

#### Refresh trusted local Git history

To opt in, first import an ordinary single-branch bare Git repository
through the private repository service with commit effects enabled.
Keep the mirror under exclusive operator control. A refresh can change
issues and log time based on commit messages. Do not approve repositories
with untrusted commit authors. In addition to the browser settings above:

- Set `REDMINE_PYTHON_CORE_FETCH_REGISTRY` to a separate protected
  repository registry in the same format as `REDMINE_GIT_SYNC_REGISTRY`.
  Include only approved IDs. Both registries must agree on the path.
- Set `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR` to the same private directory
  as the importer. Use the same service account for shared locks.
- On PostgreSQL and MySQL set `REDMINE_PYTHON_CORE_FETCH_DB_WRITER` to a
  distinct role with schema reads and the private importer's `SYS_APPLY`
  grants. Keep those grants off the normal browser accounts. Leave this
  variable unset for SQLite. Restart the browser service.

With **Fetch commits automatically** enabled (the default), a signed-in
user with source access refreshes the current repository on a GET of
the latest file tree root. With it disabled, members with source access
and **Manage repository** can select **Fetch changesets** on that page.
Reload after a stale form conflict. The importer reads the local mirror
only. It does not contact a remote or use the system API key. It rejects
paths shared with host connections or reference-only repositories.
Historical views, subdirectories, HEAD requests, API clients and search
do not start imports. Use the direct repository URL for a non-default
local repository. Remove the fetch registry and writer settings and
restart to disable local repository access.

### Browser search

Enable [browser projects](#browser-projects) and set
`REDMINE_PYTHON_CORE_BROWSER_SEARCH_MODE=read` on the standalone HTTPS
service. Restart the service and open **Search** from the project
navigation or **Search project** from a project overview. The default
is `off`. REST can stay disabled.

Use `/search` or `/projects/{id-or-identifier}/search` to search all
projects, memberships, bookmarks, the current project or its subtree.
Filter by type, match all or any words, restrict to titles or open
issues, or include or isolate attachment names and descriptions.
Project file matches require the files module and file visibility.
Search terms appear in the URL. Avoid entering secrets.

Each page rechecks the session and permissions. Type counts and
pagination use the same visible records. The page size follows
`search_results_per_page` with a default of 10 and a maximum of 100.
Queries accept up to 256 characters and five search terms within the
2,048-byte query string limit, including space for pagination.
Enter a visible issue number with or without `#` to open it when
browser issue reads are enabled.

Authorized matches remain visible as text when their browser reader
is disabled. Revision links require a registered, synchronized Git
repository with a recorded checkpoint and full commit ID. The
destination rechecks repository access.

With browser issue reads enabled, select **Apply issues filter** to
open matching issues sorted by most recent update. The link appears
when there are issue matches and attachments are excluded. It accepts
the filter parameters generated by Rails search. Refine the scope,
field, word matching and status on the issue list. Pagination, exports,
Gantt and calendar views reapply these filters with current grants.
Use **Reset** to leave the search. With browser query editing enabled
and permission to save queries, use **Save query** on the list, Gantt
or calendar to keep these filters. Saved searches use Rails issue query
fields. My projects and Bookmarks are evaluated for each viewer when
the query runs. Project searches can explicitly include or exclude
subprojects. The editor preserves advanced definitions it cannot
represent, including negative searches and mixed text filters.

Type `#` or `##` for issue references and `[[` for Wiki pages in the
current project. Use the arrow keys and Enter, or select a suggestion.
Escape dismisses the list. Suggestions require the corresponding
browser reader. The session-only `/issues/auto_complete` and
`/wiki_pages/auto_complete` routes return up to ten recent matches,
plus an exact issue number when applicable. The search form remains
usable without JavaScript. Plugin search providers remain separate.

### Project issue reports

Select **Reports** on a project issue list to open
`/projects/{project}/issues/report`. Use the same local browser session or
HTTPS issue credentials as the list. The project must have issue tracking
enabled and the caller must have `view_issues`. Each request checks current
permissions, tracker restrictions and private issue visibility.

Open **Details** for `tracker`, `priority`, `assigned_to`, `author`, `version`,
`subproject` or `category`. Select a count to inspect its issue list.
Expand a chart row to see the distribution by status or by the selected
dimension. Workflow transitions determine the status columns. Totals include
visible issues even when a former author or a status has no displayed row
or column. The subproject report counts issues in descendants only, even
when other reports exclude subprojects.

Append `.csv` to a detail path to download the matrix. The export form
selects UTF-8 with a BOM. The bare CSV path uses the English Rails default
of ISO-8859-1. Use `encoding=UTF-8` for multilingual names. The supported
`field_separator` values are comma, semicolon and period. Report output
is limited to 20,000 matrix cells and 8 MiB. This implementation runs on
plugin-free SQLite. It does not execute the Rails report view hooks.

### Browser issue reads

After setting up [local browser sign-in](#local-browser-authentication), set
`REDMINE_PYTHON_CORE_BROWSER_ISSUE_MODE=read`. The default is `off`. This
setting requires `REDMINE_PYTHON_CORE_BROWSER_MODE=local` and works with the
REST API disabled. It is independent of OAuth and API key settings.
For PostgreSQL and MySQL, check the [server grants](#direct-browser-issues) first.

Open **Issues** from **My account** or **My page**. Visit `/issues`,
`/projects/{id-or-identifier}/issues` or `/issues/{id}` using GET or HEAD.
The HTML pages also accept `.html`. The lists support filtering, paging,
ordered columns, saved queries and the CSV and PDF exports described below.
The personal dashboard carries filters such as `author_id=me` and up to three
sort fields into the list. Issue details include visible subtasks and history.
Each request rechecks the session and current permissions before reading data.

When browser Wiki reads are enabled, descriptions, history notes and
editor previews resolve Wiki links and included pages in the viewer's
authorized snapshot. The editor uses the saved project for an existing
issue and the selected project for a new one. Each included page uses its
own images. Set the browser Wiki mode to `read+files` or `edit+files` for
those images. Issue file access remains a separate setting.

### Navigating issue results

After a successful local browser GET of the HTML issue list, the standalone
application remembers that session's latest list options. Issue pages repeat
the authorized query in the detail snapshot. The first 500 matches can link
to adjacent issues, including a 501st match. For fewer than 500 matches the
position links to the corresponding page with the original filters, order
and columns. A successful edit can preserve the previous neighbors once
if the same query still permits both targets. HEAD requests and exports
do not change this state.

Each process holds up to 256 list contexts keyed by a digest of the host and
session secret. Contexts expire after one hour and are purged on the next
navigation store access. Restart, eviction, or a normalized URL over
the query limit can remove navigation. Use session affinity across workers
for continuity. Direct issue access does not require a previous list.

### News Atom feeds

Open **News Atom** from a global or project news list. GET and HEAD on
`/news.atom` and `/projects/{key}/news.atom` accept the same HTTPS header
credentials as the news pages. A local session works with REST disabled.
Feed discovery links never include credentials. URL keys are rejected.

**Public visibility** applies when browser news is enabled and the site
explicitly sets `login_required=0`. Guests can then read complete news
descriptions in Atom even when REST is disabled. Anonymous project grants
apply. Global feeds also require the global news permission. Guest feeds
omit author email addresses and issue links. Signed-in feeds respect
email privacy and only resolve issue references with issue reads enabled
and the corresponding permission.

Supply a positive `page` or scope the global URL with `project_id`. Each
page covers ten authorized news items before applying `feeds_limit`.
For example, with a limit of three, page two contains items 11 through 13.
The isolated formatter handles descriptions without Wiki inclusions or
embedded attachments. Keep Rails for subscriptions that require URL keys.

### Issue Atom feeds

Use **Issues Atom** on a global or project list to follow the selected issues
at `/issues.atom` or `/projects/{key}/issues.atom`. The server applies the
query order and `feeds_limit` before sorting those events by creation time.
**Changes Atom** opens `/issues/changes.atom` with the current filters and
optional `project_id`. It returns the latest 25 matching journals across all
pages. **History Atom** at `/issues/{id}.atom` follows the viewer's comment
order and the same visible history as the issue page.

Use GET or HEAD with the local browser session or configured issue read
credentials in headers. URL keys are rejected. Links retain filters and saved
query IDs and omit page numbers and column choices. The isolated renderer
formats descriptions and notes. Change summaries use the Python history
presentation and omit previous and new values for descriptions and long text. Wiki includes and embedded attachments are unavailable in feeds.
The standalone limits of 256 rows and 8 MiB of output apply.

### Issue PDF export

Select **PDF** on an issue or request `GET /issues/{id}.pdf` with the
configured issue read credentials. HEAD returns the same download headers.
Local browser sessions work with REST disabled. The filename combines the
project identifier and issue number.

The portrait report includes visible ancestors, subtasks, related issues,
fields and history. Dates in the history use the viewer’s time zone. The
report follows the viewer’s comment order and omits before and after values
for long text. Associated revisions require repository reads and permission
to see changesets. Attachment listings and inline images require file reads.
Wiki links and included pages require Wiki reads and permission to view the
target pages. With the corresponding file reads enabled, the report embeds
referenced images from the issue and each included page using verified
local storage and matching SHA-256 digests. All sources share a 4 MiB image
budget. The isolated worker limits output to 8 MiB and cannot fetch external
images. Use the same renderer installation as for Wiki
exports and install fonts for the languages used by the project.

### Browser Gantt and calendar

Set `REDMINE_PYTHON_CORE_BROWSER_ISSUE_MODE=read+schedule` to add schedule
pages to [browser issue reads](#browser-issue-reads). The `read` setting
keeps schedules disabled. Open **Gantt** or **Calendar** from the issue list.
Use GET or HEAD on `/issues/gantt` and `/issues/calendar`, optionally prefixed
with `/projects/{id-or-identifier}`. Both support the `.html` suffix. Gantt
also supports `.pdf` and `.png`.

The browser rechecks issue visibility, the corresponding schedule permission,
and the project module for project pages. Calendar and Gantt links carry
filters, including **Reported by me**, between views. You can select saved
queries, change the displayed dates and open visible issues. Changing the
display does not update saved queries or preferences.

Configure issue changes, file transfers and saved query editing separately.
To allow [saving Gantt defaults](#saving-gantt-defaults), set
`REDMINE_PYTHON_CORE_BROWSER_GANTT_PREFERENCE_MODE=edit` with
`read+schedule`. The default is `off`. The form uses the local session
and a token bound to the action and revision. Saving rechecks the current
schedule permission and saved query visibility. REST can stay disabled.
Do not send a cookie together with a credential header.

### Browser issue relations

After enabling [browser issue reads](#browser-issue-reads), set
`REDMINE_PYTHON_CORE_BROWSER_RELATION_MODE` and restart the Python service.
The default is `off`. REST can stay disabled.

- `read` shows visible **Related issues** on issue pages. Each link shows
  the relation from the current issue's perspective and any delay in days.
- `edit` adds **Manage relations** when the user can add or remove links.
  Open `/issues/{id}/relations`, choose a relation type and enter up to
  100 comma-separated issue numbers. **Precedes** and **Follows** can
  reschedule issues. A negative delay permits overlap.

Adding links requires **Manage issue relations** on the active source
project. Removing a link requires that permission on either active endpoint
project. Both issues must be visible. Removing a link preserves the issues
and their current dates. The editor shares validation, journals, scheduling
and notification handling with the [issue relation API](#issue-relation-writes).

If another edit changed the visible relations, reload after HTTP 409.
For a partially valid batch, HTTP 422 shows how many links were saved
and which entries failed. Review the current list before retrying.

### Browser issue reactions

Enable [browser issue reads](#browser-issue-reads), set
`REDMINE_PYTHON_CORE_BROWSER_REACTION_MODE` and restart the Python service.
The default is `off`. Disabling reactions in Redmine hides them in both modes.

- `read` shows likes on the issue and visible history entries. Counts include
  only users visible to you. Hover over the count for up to ten recent names.
- `edit` lets you choose **Like** or **Liked** on an active project.
  Confirm the action on a separate page to add or remove your own like.
  Closed projects remain read-only.

The confirmation page checks access again when saving. If the subject, history
entry or your reaction changed, HTTP 409 asks you to review the issue again.
This setting does not enable REST writes or reactions on news and forums.

### Browser news and forum reactions

Enable browser projects and at least one of the browser news and forum
readers. Set `REDMINE_PYTHON_CORE_BROWSER_CONTENT_REACTION_MODE` to `read`
or `edit` and restart the Python service. The default is `off`.

- `read` shows likes on news, comments, topics and replies in the enabled
  readers. The count and recent names include only users visible to you.
- `edit` lets you add and remove your own likes on active projects.
  Select **Like** or **Liked**, check the excerpt and confirm. You can
  react to a locked topic without permission to reply. After a reply
  reaction, the browser returns to the page containing that reply.

Content editing, issue reactions and REST access can stay disabled.
Closing the project leaves counts visible. Disabling reactions in Redmine
hides the controls and counts. If content changes during confirmation,
reload the page after HTTP 409.

### Personal subscriptions

On a plugin-free SQLite site with local HTTPS login, use **Watch** or
**Unwatch** and confirm on the **Notifications** page. Local subscriptions
and queueing work with REST disabled. Delivery workers require REST access.
Enable the corresponding browser mode for each area.

| Source | Browser mode | Subscription |
| --- | --- | --- |
| Project news list | News edit | New articles in this project |
| News article | News edit | Comments on this article |
| Wiki title or date index | Wiki edit | New and updated Wiki pages |
| Current editable Wiki page | Wiki edit | Updates to this page |

The news and Wiki controls also work in file-enabled edit modes. The global
news list, anonymous pages, historical Wiki revisions and exported files
have no subscription controls. A direct subscription is independent of
group watches, author notifications and project membership. Unwatching
leaves those other sources intact. Mail requires the relevant event,
recipient settings, continued visibility and a running notification worker.

The local browser uses `/watchers/watch` with `object_type` and `object_id`
in the query. It recognizes `enabled_module` for the actual news module ID,
`news`, `wiki` and `wiki_page`. The same route accepts `issue` with browser
issue watcher editing enabled, plus `board` and `message` (root topics)
with forum editing enabled. Existing issue and forum controls remain available.

GET and HEAD only read the selection. Use the confirmation form for a
same-origin POST or DELETE with a current revision and session token.
A POST with `_method=delete` also removes a direct subscription. Use
repeated `object_id[]` for up to 32 distinct records of one type. A
selection with any directly watched item offers **Unwatch** for the set.
Every project must be active and every record visible at submission.
Reload after a conflict. The server commits the selection atomically and
accepts only the current user as the subscriber.

### Managing Wiki page and forum topic watchers

On a plugin-free SQLite copy, sign in locally and open a current Wiki page
or forum topic in an active project. The respective browser Wiki or forum
mode controls access. In `read` mode, **Watchers** shows the list with the
corresponding view permission. In `edit` or `edit+files` mode, **Manage
watchers** allows additions with the add permission and removals with
both view and delete permissions. Use **Watch** or **Unwatch** for yourself.

The form at `/watchers/new?object_type=wiki_page&object_id=2` manages one
object. Use `message` for the topic's root message or `issue` for an issue
with [browser issue watchers](#browser-issue-watchers) enabled. Search by
name with `q`. The same query on `/watchers/autocomplete_for_user` returns
checkboxes for visible groups and eligible users. Only viewers of the
watcher list can see which candidates already watch the object.

Submit up to 100 selections as repeated `watcher[user_ids][]` fields to
`POST /watchers` with the same object query. To remove a listed watcher,
append `&user_id={id}` and use `DELETE` or the form's method override.
Keep the form's CSRF token, revision and page fields. The service checks
access and all selections in one transaction. Reload on a conflict.
Changing watchers sends no mail by itself. Subsequent notifications
remain subject to recipient eligibility checks.

### Browser issue watchers

Enable [browser issue reads](#browser-issue-reads), set
`REDMINE_PYTHON_CORE_BROWSER_WATCHER_MODE` and restart the Python service.
The default is `off`. This setting is independent of REST and the issue
selection menu.

- `read` shows whether you watch the issue directly. **View watchers**
  also shows the list of users and groups. Use **Next watchers** and
  **Previous watchers** to browse the list in pages of 100.
- `edit` adds **Manage watchers** on active projects. Open
  `/issues/{id}/watchers` to watch or unwatch for yourself. This works
  without access to the list.
- With **Add watchers**, search by name and select up to 100 eligible
  users and groups per submission. Project members appear initially
  when you can view members. The picker hides existing subscriptions
  only when you can see them. Adding an existing watcher has no effect.
- With **View watchers** and **Delete watchers**, remove individual
  users or groups. A warning identifies users who can no longer view
  the issue. Removing a subscription leaves project membership intact.

Reload after HTTP 409 if the visible list changed. Submissions recheck
the current session, issue visibility and permissions. A batch with an
ineligible selection is rejected in full. The existing REST watcher API
continues to skip ineligible entries.

### Comparing changes and quoting replies

[Browser issue reads](#browser-issue-reads) expose **View changes** on
description and visible long text field changes. Open
`/journals/{id}/diff` for a description or use the link containing the
specific `detail_id`. The comparison checks access to the issue, note
and field again. Inline additions are underlined and removals struck out.
If a repeated passage exceeds the word comparison limit, the page shows
the complete before and after text.

With browser issue updates enabled and permission to add notes, select
**Quote** on a description or visible note. The reply starts with the
author and, for a journal, the original note number. Full quotes replace
preformatted blocks with `[...]`. Select a passage or trim the original
text to a contiguous excerpt and choose **Rebuild quote** before editing
your draft. This replaces the draft without publishing it. Only **Post
reply** writes the new note. Keep the complete reply within 48 KiB of UTF-8.

Replies to private notes require permission to set private notes and stay
private. Reload the issue after a conflict if the source or issue changed.
The reply uses the normal issue update transaction and notification rules.
These actions use local sessions on plugin-free SQLite.
### Editing issue notes

Enable [browser issue reads](#browser-issue-reads) and set
`REDMINE_PYTHON_CORE_BROWSER_JOURNAL_MODE=edit` to show **Edit note**
in issue history. Open `/journals/{id}/edit` to edit a visible entry
on an active project. Select **Private** or **Issue readers** if you
can change visibility. Reload after a conflict (HTTP 409). Clearing
the text keeps the journal ID, author and change details.

For independent API access set `REDMINE_PYTHON_CORE_JOURNAL_WRITE_MODE`
to `oauth` or `oauth+api-key`. Both settings default to `off`. Restart
the Python service after changing them. PUT or PATCH
`/journals/{id}.json` or `/journals/{id}.xml` with a `journal` object
containing `notes`, `private_notes` or both. A successful update returns
HTTP 204. Notes are limited to 48 KiB of UTF-8. The 292 KiB request limit allows
for encoded text and browser line endings.

Issue visibility and **Edit notes** or **Edit own notes** are required.
Other authors' private notes require **View private notes**. Without
**Set notes private**, the API preserves the current visibility even
if a flag is supplied. OAuth scopes must also allow these operations.
Editing leaves the issue version unchanged and sends no new notification.
The mail worker skips pending notifications for an earlier note revision.
These settings apply to plugin-free SQLite. Plugin hooks still require Rails.

### Browser issue actions

Enable [browser issue reads](#browser-issue-reads) on a dedicated HTTPS origin.
Set `REDMINE_PYTHON_CORE_BROWSER_ISSUE_ACTIONS` and restart the Python service.
The default is `off`. REST can stay disabled.

- `menu` adds **Actions** to issues and selection controls to lists and enabled
  schedules. Select up to 100 issues. Quick changes and bulk edits require
  `update` in the browser issue write mode. Copies require `create`. The
  **Log time** link opens the browser time editor when enabled.
- `menu+watch` also enables watching, unwatching and adding eligible watchers.
- `menu+delete` enables permanent deletion after review, including subtasks.
  Review the attachment counts and choose how to handle logged time.
  Removing issue files requires browser issue file mode `read+write`.
  Destroying time entry files requires browser time mode `edit+files`.
- `menu+watch+delete` enables both optional actions.

Every submission requires a same-origin form and a current session. Project
permissions are checked again on save. On a conflict (409), reopen the
selection. On a validation error (422), check which issues succeeded before
retrying a batch edit or copy.

### Browser saved queries

Enable [browser issue reads](#browser-issue-reads), [browser time tracking](#browser-time-tracking), [browser projects](#direct-browser-projects) or browser user administration
on a dedicated HTTPS origin. Set `REDMINE_PYTHON_CORE_BROWSER_QUERY_MODE=edit`
and restart the Python service. The default is `off`. Users can save their
filters without enabling REST, issue changes or time entry changes.

- On **Projects**, apply your filters and choose **Save query**. The editor
  opens with the applied filters, display, grouping, sort and columns.
  Use `~text` for a partial name, `mine` or `bookmarks` for dynamic project
  selection, and `!*` for projects with no visible parent. Use the field
  labels to enter project custom field filters. Select **Site default** and
  **Use site columns** to follow future site changes. Clear **Use site columns**
  to save a specific selection instead. Choose **Edit query** on
  a saved search to change it or confirm deletion. Unsupported definitions
  allow metadata changes while preserving the stored definition.
- On **Manage projects**, administrators can save separate list searches
  that include archived projects and projects scheduled for deletion.
  This requires the browser project administration mode to be enabled.
  These searches never appear in the regular project directory or REST list.
- Both project query types use browser sessions and global `/queries`
  routes. Grant `CREATE_QUERY`, `UPDATE_PROJECT_QUERY` and `DELETE_QUERY`
  for server databases. A regular user needs `save_queries` or
  `manage_public_queries` to maintain their own private project searches.
  Only administrators may share global searches. A changed record or
  role assignment returns 409. Reload the editor before resubmitting.
- Choose **Save query** on an issue or time list. Schedule queries also
  require `read+schedule`. The issue editor keeps **Reported by me** and
  up to three supported sort fields from the dashboard. Gantt and calendar
  queries keep date ranges. Gantt queries also keep drawing options.
- Choose **Include selected** or **Exclude selected** under **Project scope**
  and expand the project list to pick up to 100 entries. A project query
  always includes the parent. **Site default** follows the current setting
  for subprojects. Global queries can combine projects with **My projects**
  and **Bookmarks**. For full-text searches Rails uses the first dynamic
  choice to scope matching when it comes first in a mixed selection.
- Enter a name, review the filters, order and columns, then choose **Save**.
  A private query belongs to its creator. Project managers with
  `manage_public_queries` can share it with selected roles or everyone.
  Only administrators can share global queries.
- Select a saved query and choose **Edit query** to change it or expand
  **Delete query** to confirm removal. Forms use separate session tokens
  for each view and action. Reload after a 409 response and review the
  current definition and role assignments before trying again.

Permissions are checked again when saving. Editing metadata preserves
advanced definitions that the form cannot represent. Changes to sharing,
role assignments and affected project defaults commit together.

### Browser issue changes

Prepare the [issue mail and webhook queues](#issue-creation) on a disposable
SQLite copy first. Leave the header credential switches off for session-only use.
On the dedicated HTTPS origin, enable [browser issue reads](#browser-issue-reads)
and set `REDMINE_PYTHON_CORE_BROWSER_ISSUE_WRITE_MODE` to `create` for new
issues and copies, `update` for edits and notes, or `create+update` for both.
The default is `off`. Project permissions and workflow rules still apply.

Use **New issue** on an issue list or open an issue to see available actions.
JavaScript refreshes the fields when the project, tracker or status changes.
Previews and saves require same-origin JSON POST requests with separate
session tokens. If a revision conflicts, copy your draft and reload the issue
before retrying. Normal copy permissions apply to existing attachments.

Browser issue changes do not enable REST, bulk actions, file transfers or
time logging. Configure [browser issue actions](#browser-issue-actions), file transfers and time tracking separately.

### Browser attachment management

On an exclusive plugin-free database copy, configure [local sign-in](#direct-browser-accounts)
and [bound attachment storage](#binary-uploads-and-attachment-writes). Enable file
access on each relevant parent. Set `REDMINE_PYTHON_CORE_BROWSER_ATTACHMENT_MODE`
to `read` for attachment details and ZIP files, `edit` to also change filenames and
descriptions, or `edit+delete` to also allow confirmed removal. The default is `off`.
Existing upload and removal controls on parent forms retain their own switches.

| Parent | Additional browser settings required for changes |
| --- | --- |
| Issues | `ISSUE_FILE_MODE=read+write` and `ISSUE_WRITE_MODE=update` or `create+update` |
| Projects and versions | `PROJECT_FILE_MODE=edit` |
| Wiki pages, news, documents and messages | Set the matching `WIKI_MODE`, `NEWS_MODE`, `DOCUMENT_MODE` or `FORUM_MODE` to `edit+files` |

The table uses the `REDMINE_PYTHON_CORE_BROWSER_` prefix. On server databases
grant the corresponding `UPDATE_ATTACHMENT` and `DELETE_ATTACHMENT` operations.
Deletion uses the same journal, webhook and verified last-reference cleanup
as direct attachment writes. Retain the cleanup worker for pending removals.
Custom field files remain managed by their parent editors.

Open **Attachment details** on a record to review its files. The current
user needs access to the parent. Editing and deletion each check their own
permissions. Submit the same-origin forms with their original tokens and
revisions. Changes to the file list invalidate a pending batch edit. Reload
after a conflict. Forms support up to 256 files and 768 KiB of encoded data.

Use **Preview** on a recognized text file to view escaped content at
`/attachments/{id}` in the signed-in browser. This requires attachment
management and access to the parent file. It does not enable thumbnails or
increment download counters. Text previews respect the site display size.
Patch and diff files show inline changes up to the configured line limit.
The viewer checks file integrity and applies local caps of 512 KiB and
12,000 lines. Download the original for oversized or binary files.

**Download all as ZIP** includes files from that record only. It requires
a signed-in session even for public news. The smaller of the site's
`bulk_download_max_size` (KiB) and 100 MiB applies before compression.
Each file must pass the 64 MiB storage limit and integrity checks. Missing
or invalid files prevent a partial archive. Duplicate names receive numeric
suffixes. ZIP requests do not increment individual project download counts.

### Browser issue files

Enable [browser issue reads](#browser-issue-reads) on a dedicated HTTPS
origin. Follow step 1 of [binary uploads and attachment writes](#binary-uploads-and-attachment-writes)
to bind a private disposable file store to its SQLite copy. Keep the REST
switches off for browser-only use. Set `REDMINE_PYTHON_CORE_BROWSER_ISSUE_FILE_MODE`
to one of the following values and restart the Python service.

- `off` is the default.
- `read` enables downloads on visible issues and their visible file fields.
  For image and PDF previews, install the [thumbnail dependencies](#authenticated-thumbnails)
  and set `REDMINE_PYTHON_CORE_THUMBNAILS` to `images` or `images_and_pdf`.
- `read+write` also requires [browser issue changes](#browser-issue-changes).
  Attach files to a new issue or edit, replace file fields or select files to
  remove when permitted. A user with permission to add notes can attach files
  to a note. Removing existing issue files requires permission to edit fields.

The editor stages a file when you preview or save the draft. Each binary
POST uses a separate token for that project or issue. The service checks
permissions before receiving the file and again before storing it. Only the
author can preview an unbound upload in write mode. Saving binds the staged
files in the issue transaction. Abandoned drafts can leave unbound uploads.
Use the same [storage limits and removal procedures](#binary-uploads-and-attachment-writes)
as for other attachment writes. Automatic removal, rollback and the local
`clean-next` command also work when REST is disabled. Keep legacy digests
and unsupported files on Rails until the stored files have been verified.

### Browser time tracking

Enable [local browser authentication](#local-browser-authentication), set
`REDMINE_PYTHON_CORE_BROWSER_TIME_MODE` and restart the Python service.
The default is `off`. Browser time tracking works with REST disabled.
For PostgreSQL and MySQL, see the [server grants and file setup](#direct-browser-time-tracking).

- `read` adds **Spent time** to My account, My page and issue details
  when those pages are enabled. Open `/time_entries` to filter visible
  entries, read saved queries, group reports or export CSV and Atom.
- `edit` also enables **Log time**, activity shortcuts, single and bulk
  edits, destination review and confirmed deletion. With [browser issue
  updates](#browser-issue-changes), an issue edit and its hours commit
  together. Project permissions and entry visibility still apply.
- `edit+files` also enables uploads, downloads, replacement and removal
  for visible attachment fields on individual time entries. First bind
  the [private file store](#binary-uploads-and-attachment-writes) to the
  disposable database. Issue file access has a separate switch.

Use same-origin forms over HTTPS. A POST requires a session token for
its action. Reload the selection after a revision conflict. If a file
submission fails validation, select the files again. Enable [saved query
editing](#browser-saved-queries) separately. Imports and REST clients retain
their own authentication settings.

### Browser Kanban and Scrum

Enable [browser issue reads](#browser-issue-reads) with either `read` or
`read+schedule`. On that same dedicated HTTPS origin, set
`REDMINE_PYTHON_CORE_BROWSER_AGILE_MODE` to `read` or `edit`. It defaults to
`off` independently of the header-based agile write setting.

- Open a project issue list and choose **Kanban** or **Backlog**. Filter
  cards by sprint or unassigned work. Users with project editing rights can
  inspect sprint history and WIP limits on active projects.
- In `edit` mode, project editors can create, rename, reschedule, start,
  close and reopen sprints. Use **WIP limits** to set or clear each status
  limit. Issue editors can change the sprint of eligible work in the backlog.
  Enable [browser issue updates](#browser-issue-changes) separately to open
  **Edit issue** from a card and change status within the workflow and WIP limits.
- Browser changes require a same-origin POST with a token for the form action.
  Existing records also require the displayed revision. On a conflict, reload
  the page and check for changes before submitting again.

See [standalone Kanban and Scrum](#standalone-kanban-and-scrum) for paging,
permission and WIP counting rules.

### Authenticated issue reads

Set `REDMINE_PYTHON_CORE_ISSUE_MODE` to `oauth` or `oauth+api-key` to enable GET and HEAD on `/issues`, `/projects/{id-or-identifier}/issues` and `/issues/{id}` in JSON and XML. It defaults to `off` independently of project and account reads. Use the [account transport and database requirements](#authenticated-account-reads) and the [project rules for key usage and anonymous fallback](#authenticated-project-reads). Standalone relations and [attachment details](#authenticated-project-content) have separate switches.

For an authenticated HTML list, open `/issues` or `/projects/{id-or-identifier}/issues` with the same issue read mode. Both routes also accept `.html` and HEAD. Use a trusted same-origin gateway that supplies the credential for navigation and form submissions. The list defaults to open issues, newest first. Search subjects with `q` (up to 128 characters), choose a tracker, priority, status or assignee filter, restrict results to watched issues, select a sort order and page through the results. The smallest configured page size is the default (normally 25), with a maximum of 100. Filters live in the URL. Avoid sensitive search terms.

The list uses the same visibility and saved query checks as the issue API. Enable `REDMINE_PYTHON_CORE_QUERY_MODE` for the same credential to show links to the first 100 visible global and current-project issue queries. Opening a query replaces the manual filters. Built-in and supported custom groups display headings on each results page. The list displays timestamp cells as UTC dates. Creation links require issue creation mode and an eligible project and tracker. The collection POST still submits the new issue form. Session filters remain on Rails.

The standalone HTML list and CSV/PDF exports use the first applicable saved
issue query from the caller, the current project and the site, in that order.
Project and site defaults must be public. Personal and site defaults must be
global. The list rechecks visibility on each request. An explicit query ID,
manual filter, `set_filter=1` or `without_default=1` skips automatic selection.
Use **Reset** to bypass defaults. API reads, Calendar and Gantt do not apply
these defaults automatically. Standalone requests do not use a Rails session.

Choose **Group by** on an unsaved list, then select **Sort within groups** after applying the grouping. For example, `?group_by=assigned_to&sort=due_date,id` orders by assignee, then due date and issue ID. Saved queries keep their grouping when you override the sort. Sort by up to three comma-separated keys, each with an optional `:asc` or `:desc`. People follow the configured user name order. The last editor uses the most recent journal visible to the current user. Time, estimate and privacy ordering respects the corresponding access rules. Exports and next or previous issue links use the same ordering.

Use `cf_42` for a single-valued issue field. For example, `?group_by=cf_42&sort=cf_51:desc,id` groups by field 42 and orders each group by field 51, then issue ID. String, long text, link, list, boolean and date fields sort by stored value. Integer and float fields use numeric order. Lists, booleans, dates, integers, user references, versions, enumerations and progress bars support grouping. A field does not need to be a filter. Sorting keeps issues with missing or inaccessible values together. Grouping excludes issues outside the field's permitted projects and trackers from the result and count. The list and query editor use the viewer's current field permissions. Multi-value and attachment fields are unavailable for ordering.

User fields follow the configured name order. Version fields sort by effective date, name and ID. Enumerations use their configured position, including retired choices still attached to that field. Different records with the same display name keep separate groups. The list, Gantt and exports resolve active visible users and versions shared with the issue project. Missing or unavailable targets appear blank and have no influence on sort order beyond their blank group. Multiple record values display in stored order. The REST API keeps its stored value format. Progress fields sort numerically and display a bar with a percentage in HTML and a number in exports.

Creation, update and closure groups use the viewer's local day, with UTC as the fallback. MySQL requires populated time zone tables for named zones. If a requested zone cannot be resolved, the query fails instead of silently combining unrelated days.

Open **Columns**, select the fields to display, adjust their order and press **Apply**. Repeated `c[]` parameters preserve the column order through pagination. The ID remains first. Without an explicit selection the list reads the authorized saved query's columns, then the site defaults. Global defaults include the project. Column changes affect the URL until you save a query. Use **Reset** to return to the unfiltered list. A browser without JavaScript can select fields and apply filters.

The list supports standard summary fields, estimates, progress, direct spent hours, scalar custom values (string, long text, link, list, integer, float, date and boolean), record fields and progress bars. The picker omits unavailable fields, and row values respect each owning project's role, tracker and time visibility. The tracker filter uses permitted trackers from the project tree. Priority choices include inactive priorities for historical issues. The **Files** column lists ordinary attachments in upload order. Single attachment fields have separate columns. Both export file names, one per line. Other custom field formats remain on Rails.

List fields show each selection in lexical order, including historical selections. URL patterns apply separately to each value. Python percent-encodes reserved characters in substituted components, including slashes and commas that Rails can leave literal. Check patterns that rely on a selection supplying multiple path segments before switching. Selecting a full-width list places it beneath the issue. Boolean, date, integer and decimal fields use English labels, US dates, normalized integers and two decimal places. Their links use the typed value, such as `false` or `2024-02-29`. HTML numbers and totals support the thousands delimiter option. Linked numeric labels omit the delimiter. CSV and PDF use plain labels with ungrouped decimal values. The API keeps the original stored values.

Long text, string, link and list fields support full-width rows. Select these rows explicitly. `all_inline` and the Gantt table omit them. The issue list renders plain long text as paragraphs and uses the isolated formatter for full text formatting on long text and string fields. Gantt and related tables keep rich text as source text. Long text is limited to 48 KiB per value and 1 MiB per page or export batch.

Link labels longer than 40 characters are shortened. Direct links accept HTTP and HTTPS and default to HTTP for bare hosts. Link, string, list, boolean, date and numeric URL patterns accept a fixed HTTP(S) host or a site path starting with one slash. Use `%value%`, `%id%`, `%project_id%` and `%project_identifier%` in the path, query or fragment. Unsupported schemes, capture patterns and unrecognized serialized settings display as text. CSV and PDF keep text and link fields without URL substitution or label shortening.

**Parent task** links to an accessible parent. For a parent you cannot view, the list shows only its number and **Parent task subject** stays blank. Exports use numeric parent IDs. Sorting by **Parent task** orders root issues and keeps descendants after each ancestor, including when the newest roots come first. **Private** is available to users with permission to set issues or their own issues private.

**Total estimated hours** sums estimates for the current issue and its visible descendants. **Total spent hours** uses time entry permissions independently, so a permitted entry can count even if its issue is private. Both columns include work outside the current page and filters. Neither is a list-wide total option. When browser time tracking is enabled, positive spent values link to direct or subtree time entries for the project.

**Last updated by** uses the author of the newest visible journal, including changes without a comment. **Last notes** uses the newest visible nonempty comment. Each follows journal ID order. **Watchers** requires permission to view watchers on the issue's project. The list and Gantt can show both people columns. CSV and PDF list watcher names on separate lines.

Select **Description** or **Last notes** to display formatted text below each issue. Select both to show field captions. These fields require explicit selection or a saved or site preference. `c[]=all_inline` alone excludes them. The list resolves visible issue references without expanding project Wiki pages or attachment references. CSV and PDF use the stored text.

The **Related issues** column (`c[]=relations`) shows each visible peer from the current row's perspective, including nonzero delays. A peer can fall outside the search or page. Both issues must be visible to the viewer. The list and Gantt column link to issue numbers. CSV and PDF use plain numbers and relation labels. The separate [browser issue relations](#browser-issue-relations) switch controls the detail panel and management forms.

Open **Totals** and select estimated hours, estimated remaining hours, spent hours or available numeric custom fields. Apply the selection to total the full filtered list before pagination, independently of the displayed columns. Spent hours include only visible time entries. Repeat `t[]` for multiple fields, for example `?t[]=estimated_hours&t[]=spent_hours`. Use `?t[]=` to clear all totals. Without an override, saved query totals take precedence over the site defaults. **Save query** and **Edit query** store the selection with the issue query. Totals appear on the HTML list. Exports contain the selected rows and columns.

Choose **CSV** or **PDF** to export the current filters, sort order and checked columns across all pages. The global and project lists support authenticated GET and HEAD with an `.csv` or `.pdf` suffix. Saved queries use the same visibility checks as the list. The site setting `issues_export_limit` defaults to 500 rows. The form warns when more rows match. Use Rails for site limits above 5,000. The standalone exporter allows up to 100,000 cells including headings and 8 MiB of output.

CSV defaults to UTF-8 with a BOM. Select `encoding=ISO-8859-1` for the Rails English default, which replaces unsupported characters with question marks. Supported field separators are comma, semicolon and period. Other `field_separator` values fall back to comma. Spreadsheet formula prefixes in labels and text cells receive a quoted tab prefix. Use `query_name` to override the saved query's download name. Both formats use English captions and US dates with UTC times. Use the [renderer installer](#temporary-pillow-restriction) and suitable fonts for PDF. The offline renderer repeats the ID across groups of seven columns. Use Rails for other locales, advanced columns and plugin formats.

To manage saved issue queries, enable `REDMINE_PYTHON_CORE_QUERY_WRITE_MODE` (`oauth` or `oauth+api-key`, default `off`) together with the issue and query readers for the same credential. The gateway must forward the browser's original HTTPS Origin on write requests. Never fill in a missing Origin. For local sessions, see [browser saved queries](#browser-saved-queries). Keep plugin traffic on Rails.

Choose **Save query** from the global or project list, enter a name and save. The form carries the active filters, order, selected columns and totals. A selection matching the site defaults follows future default changes. Choose **Reset columns to site defaults on save** to restore this behavior. Open a saved list and choose **Edit query** to update it or confirm deletion. The forms use `/queries/new`, `/projects/{key}/queries/new` and `/queries/{id}/edit`. They submit URL-encoded forms to the corresponding collection or member. Refresh after a 409 response to review concurrent changes. The owner and project remain fixed.

The editor requires issue access and query saving or management permission. Private queries belong to the creator. Project managers with `manage_public_queries` can share queries publicly or with selected roles. Only administrators can share global queries. OAuth scopes must cover the same operations. Changing visibility or deleting a query also updates its role assignments and affected project defaults in the same transaction. Advanced filters and column sets that the editor cannot reproduce remain unchanged during metadata edits. Other query types, moving a query between scopes and individual default query preferences remain on Rails.

The issue read switch `REDMINE_PYTHON_CORE_ISSUE_MODE` enables authenticated GET and HEAD on `/issues/{id}` and `/issues/{id}.html`. This read-only summary shows visible fields, direct subtasks, descriptions, history and file links when downloads are enabled. It requires a valid credential even for a public issue. Descriptions and notes use the configured CommonMark, Textile or plain text formatter. Use the [renderer installer](#temporary-pillow-restriction) for CommonMark and Textile. Missing formatters return 503. The HTML reader allows 48 KiB per prose field, 1 MiB for visible descriptions and notes including description changes, and 8 MiB of rendered output. JSON and XML retain their existing limits and raw text. The history shows visible changes and keeps the original note numbers when comments are hidden or sorted newest first. Links to `#change-{journal_id}` and `#note-{number}` reach the same entry. The [issue editor](#issue-editor-and-preview) needs the update switch. Full Rails screen parity remains pending.

The issue reader resolves inline issue references and supported macros in the same database snapshot as the visible notes. Wiki links, page includes and recent pages require the Wiki read mode and permission. Inline images, thumbnails and `attachment:` links require enabled downloads. Descriptions and comments share the latest matching issue file. Included Wiki pages use their own images. Attachment links open supported previews or a named download. A single offline worker formats the visible text after the snapshot closes. Heading IDs cannot replace journal targets.

Check `view_issues` independently of `view_project`. Apply the tracker and issue visibility restrictions of each role together before combining grants. Otherwise a broad privacy grant on one tracker could extend to another tracker. Count and page only visible issues. The reader considers up to 256 visible active or closed projects with issue or time tracking enabled. Check logged hours separately, including own-only access.

Use `me` with author, assignee, watcher and journal user filters. Assignee and watcher matching includes the user's groups. Looking up another user's subscriptions requires `view_issue_watchers` in each project. Rails ignores the short `is_private` filter without permission to mark issues private. Supported saved filters also work with personal and role-shared queries. Global sharing excludes memberships on archived projects, while closed projects still count.

Users can read their own private notes. Reading other private notes requires `view_private_notes`. Apply the same rule to journal searches. Check linked changesets in their repository project. Test workflow transitions with both credential modes because the SQLite authorizer for key tracking requires direct joins in the status lookup.

### Issue creation

Use a disposable plugin-free SQLite copy and the [account transport requirements](#authenticated-account-reads). Set `DATABASE` to the absolute database path. Initialize the mail queue before enabling creation because Redmine sends issue notifications by default. If webhooks are enabled, initialize the shared webhook queue and update the worker before writing.

```sh
python3 tools/python_core_issue_mail.py init "$DATABASE"
python3 tools/python_core_webhooks.py init "$DATABASE"
export REDMINE_PYTHON_CORE_ISSUE_WRITE_MODE=oauth
```

The switch defaults to `off`. Select `oauth+api-key` to accept either credential. POST to `/issues.json` or `/projects/{id-or-identifier}/issues.json`. Both routes also accept an XML suffix. Supply an explicit content length and up to 8 KiB of UTF-8 JSON, XML or form data. For example, send `{"issue":{"project_id":1,"subject":"Review release","assigned_to_id":"me"}}` to the global route. Omit the project field on project routes or use the same key. Successful requests return 201 with the issue and a Location header. Use `include=attachments,watchers` for optional collections.

The caller needs `add_issues` in an active project with issue tracking enabled. Check tracker restrictions on the roles granting creation. The initial workflow uses old status zero and the reporter as author. Check field permissions across applicable roles and apply tracker, category, project, date and custom field defaults. The author always comes from authentication. Explicit watchers require `add_issue_watchers` and accept up to 100 IDs. For staged uploads enable [attachment writes](#binary-uploads-and-attachment-writes) for the same credential and bind the verified files directory.

Count all issues in the destination column, including private issues. Keep the capacity checks, tree bounds, initial lock version (one for a root and zero for a child), custom values, watcher rows, upload claims and queued events in the same immediate transaction. Compare stored rows as well as response bytes. Test competing requests for the last slot and rollback with a missing queue. A rejected WIP or field validation returns 422. A storage or queue failure returns 503.

For Rails comparisons, record the delivery count before POST and drain only `Mailer::DeliveryJob` after each request. A prior test may leave the mail adapter in inline mode. Counting from after POST would miss those deliveries. Compare new recipients and subjects even on validation failures.

Run the mail worker against a local test relay until it reports an empty queue. It checks current visibility, address, preferences and the issue timestamp before sending. Investigate any unresolved `sending` state before retrying. The queue accepts up to 256 candidate addresses per write.

```sh
python3 tools/python_core_issue_mail.py deliver-next "$DATABASE" --smtp-port "$SMTP_PORT"
```

For `issue.created`, use the [shared webhook policy and delivery command](#news-webhooks). Compare the stored payload with Rails for each subscriber. The worker skips stale snapshots when the visible data or access changes. For parent assignments, follow the [subtask checks](#parent-and-child-issues). For multiple issues, see [bulk issue copying](#bulk-issue-copying). Keep additional includes, Ruby-only field validation, full mail template rendering and plugin callbacks on Rails. Complex mention syntax and mail formatting still need broader comparisons. This switch does not change default routing.

#### Copying issues

Enable [issue creation](#issue-creation) on a disposable plugin-free SQLite database. Initialize both issue mail queues and, when enabled, the webhook queue. To copy issue 42 into project 7, POST to `/projects/7/issues.json` with the following body.

```json
{
  "copy_from": 42,
  "link_copy": "1",
  "copy_attachments": "1",
  "copy_subtasks": "1",
  "issue": {"subject": "Follow-up"}
}
```

Place copy options outside `issue`. Use top-level JSON or form fields, or query parameters with any supported body format. Supply each option once. The caller needs `view_issues` and `copy_issues` on the source and `add_issues` on the destination. A hidden source returns 404. Missing copy permission on a visible source returns 403. The caller becomes the author. Check the new tracker, initial status, category mapping by name, valid assignees, destination version, custom fields and explicit overrides.

- Settings `link_copied_issue` and `copy_attachments_on_issue_copy` accept `yes`, `no` and `ask`. With `ask`, pass the string `"1"` to request the option. Links use `copied_to` from the original and require cross-project relations when projects differ. Each ordinary issue attachment gets a new record with zero downloads and shares the existing file.
- [File fields](#issue-attachment-fields) start empty on copies, even when **Copy attachments** is checked. The original file stays with the source issue. To fill a file field on the new issue, choose a new file or submit a fresh upload token. A required field needs a new file. This also applies when copying between projects. Bulk and project copies cannot supply individual uploads.
- Use the project route or a top-level project query parameter to inherit active visible watchers. Rails makes that decision before applying `issue.project_id`. The caller needs `add_issue_watchers` on the destination. Explicit `watcher_user_ids` replace the inherited selection. Automatic subscriptions still apply.
- Omit `copy_subtasks` to copy a single issue. A nonempty string requests descendants, including the string `"0"`. Hidden or invalid branches are skipped. Verify a full destination column rejects the root with 422. Keep copies above 256 descendants, trees above 2,048 nodes or depth above 32 on Rails.

The 201 response and queued creation event use the initial issue fields. Read the new issue again to verify dates, priority, progress and total hours after child rollups. Check relation journals before the parent journals and verify the message order within each independent [creation](#issue-creation) and [update](#issue-updates) queue. The webhook worker rechecks current data and skips stale events, including snapshots changed by rollups. A queue write failure rolls back the entire copy, including attachment records and journals on the originals.

### Issue updates

Use a disposable plugin-free SQLite database and the [account transport requirements](#authenticated-account-reads). Run the issue mail initializer again after an upgrade to create the separate update queue. If webhooks are enabled, initialize their queue and upgrade the [webhook worker](#news-webhooks) before enabling edits.

```sh
python3 tools/python_core_issue_mail.py init "$DATABASE"
python3 tools/python_core_webhooks.py init "$DATABASE"
export REDMINE_PYTHON_CORE_ISSUE_UPDATE_MODE=oauth
```

The switch defaults to `off` and is independent of issue creation and reads. Select `oauth+api-key` for both credential types. Send PUT or PATCH to `/issues/{id}.json` or `/issues/{id}.xml` with no query parameters. Use the [creation](#issue-creation) body formats and size limit. For example, send `{"issue":{"subject":"Review release","notes":"Tests passed","lock_version":1}}` with the current lock version. A successful update returns 204. Stale locks, validation failures and WIP rejections return 422. A failed transaction leaves no partial history or pending delivery.

The caller must see the issue in an active project. Check tracker grants for `edit_issues`, `edit_own_issues` and `add_issue_notes` separately. An unauthorized field can be ignored on a successful request. Only request private notes with `set_notes_private` because Rails can discard the flag and save the note publicly. Verify the stored values and journals, including a public change paired with a private note. Compare the lock version after a custom-field-only change and after resubmitting the same value. Enable [attachment writes](#binary-uploads-and-attachment-writes) with the same credential and files directory before binding uploads or removing attachments.

Drain update mail separately from creation mail using the local relay. Keep the [creation worker checks](#issue-creation) for unresolved deliveries. Update delivery rechecks the current recipient, issue timestamp and journal visibility. A later edit can suppress mail for an earlier snapshot. Compare `issue.updated` payloads for subscribers with and without private note access. The webhook worker skips changed payloads.

```sh
python3 tools/python_core_issue_mail.py deliver-update-next "$DATABASE" --smtp-port "$SMTP_PORT"
```

#### Issue context menu

With authenticated issue reads enabled, open **Actions** on the issue list or use the row menu, right-click or Shift+F10. A checked row uses the current selection. An unchecked row starts a new selection. The row link and selection form also work without JavaScript. Use **Filter** to show selected issues across statuses, or copy the link to share a view subject to the recipient's permissions.

With header credentials, GET, HEAD and same-origin form POST to `/issues/context_menu` accept up to 100 distinct `ids[]`. All must be visible. Write actions require the corresponding mode and permissions. Field shortcuts submit the selected IDs and lock versions to the bulk update form. Its validation, partial success and notification rules apply. Deletion opens the review page only from list, calendar or Gantt paths. Subtask creation checks the parent and project before prefilling the form. Time logging uses the issue time entry API with header credentials. With [browser issue actions](#browser-issue-actions), use GET or HEAD to open the menu and follow **Log time** to the time entry form.

Watcher changes require same-origin POST to `/issues/context_menu/watchers`. OAuth self-watch and unwatch require the add and delete watcher scopes respectively. Adding another watcher by ID checks eligibility and the caller's permission across all selected issues before any change. Rails plugin menu hooks remain on Rails.

#### Bulk issue editing

Enable the issue reader and update mode for the same credential and initialize the update mail and webhook queues as described above. Select editable issues on the global or project list and choose **Edit selected issues**. The selection covers one page, up to 100 issues. The editor requires permission to edit attributes on every selected issue. Permission to add notes alone is insufficient.

Use **Review destination** before entering changes to preview project and tracker options. Review the displayed destination on the save form. Project or tracker changes can clear fields and affect subtasks. The form shows shared options for the selected issues. Leave a field blank to keep its current value. Use **Clear** to remove a value. Notes apply to each saved issue. The server checks the final workflow and permissions again on save.

GET or HEAD `/issues/bulk_edit` accepts repeated `ids[]`. The destination preview posts to the same path. Submit URL-encoded changes by POST or PATCH to `/issues/bulk_update` with one `lock_versions[id]` per selected issue. Forward the browser's original HTTPS Origin on form submissions. Reopen the selection after a 409 conflict. A denied edit or unexpected failure rolls back the batch. A 422 validation result lists failed issues and links to a fresh selection of those issues only. Successfully saved issues retain their journals and queued notifications. Use Rails for plugin hooks and selections exceeding the standalone transaction limits.

#### Bulk issue copying

Enable the issue reader and creation mode for the same credential. Choose **Copy selected issues** on an issue list. The copy form uses the [bulk editor](#bulk-issue-editing) paths, Origin checks and source locks with `copy=1`. The caller needs permission to view and copy every selected issue and create issues in each destination. Editing the originals is not required. Review the destination before entering changes. If a source project or tracker is unavailable for creation, choose an allowed destination and review it before saving. Copies start with the destination workflow's initial status. Notes on copies are public to readers of those issues. Use Rails for private notes.

Review the checked options before saving. Attachment and link policies apply to the entire selection. Watcher copying requires permission to add watchers at both ends and preserves only visible, eligible watchers. Copying subtasks includes selected descendants once under the new parent. The snapshot is limited to 256 issues including descendants. As with single copies, hidden or invalid children and their branches are skipped. A failed root can be retried from the results page. **Copy and follow** opens a single new root or the destination issue list. Repeating a successful submission can create additional copies because copying need not change the source lock.

#### Temporary Pillow restriction

Use a dedicated Linux virtual environment with Python headers, a C compiler
and the development libraries listed below. On Ubuntu 24.04, run these
commands from the repository root with the virtual environment active.

```sh
sudo apt-get install libjpeg-dev zlib1g-dev libfreetype-dev libraqm-dev libwebp-dev libavif-dev libtiff-dev libopenjp2-7-dev liblcms2-dev
python tools/install_python_wiki.py
python -m pip check
```

Installing `requirements-python-wiki.txt` alone can install the affected
PyPI build. The installer verifies the Pillow 13.0.0 source archive and the
[upstream fix](https://github.com/python-pillow/Pillow/commit/f1d7ae17507a9131ee5f7599dd045a6ef4d40e08),
applies only the ImageMath division and modulo changes, and verifies the
resulting C file before compilation. The local build is
`13.0.0+redmine.f1d7ae1`. Rebuild existing environments and restart the
service. Both isolated renderers continue to block `PIL.ImageMath` and
`PIL._imagingmath` before reading input.

The installer makes up to three attempts per source download for HTTP
502, 503 or 504, timeouts and connection resets. It waits one second
before the second attempt and two before the third. A short numeric
`Retry-After` can extend either wait to 30 seconds. Longer, repeated or
unsupported server delays stop the download. A size or digest mismatch stops the
build immediately. Investigate the source before changing any pin.

The public base pin remains visible to Dependabot and pip-audit.
CI checks the exact local version and reports
[CVE-2026-137940](https://github.com/advisories/GHSA-rr9w-vmjp-9cg9).
The temporary exception expires January 15, 2027 UTC. Both strict audits
must return identical package versions and only this advisory with no
published fix. A clean audit requires a matching installed stable release
above 13.0.0.

Dependabot checks the root pip requirements on a daily schedule. Review update PRs against the advisory and the WeasyPrint dependency. When a fixed release is available, update the pin, remove the backport and temporary audit exception and rerun thumbnail, Gantt, PDF and Wiki tests. Keep the alert open until GitHub verifies the updated default branch.

#### New and copied issues

Enable the issue reader and issue creation for the same HTTPS credential. Open `/issues/new`, `/projects/{key}/issues/new` or `/projects/{key}/issues/{source}/copy`. The global form chooses the first permitted project by default. The project, tracker and status selectors refresh the draft. The browser retains compatible edits and files. Project previews use `POST /issues/preview?project_id={id}`. Staging files also requires the attachment write switch.

Submit to `POST /issues` or `POST /projects/{key}/issues`. A successful form write returns 201 and the new issue URL in `Location`. The browser opens the issue or starts another draft in the same project. Existing JSON and XML endpoints retain their response bodies. Copy forms require the original issue's lock version and copy permission. A stale source returns 409. Available options follow project permissions and the settings for links, attachments and subtasks. Cross-project copies omit custom values hidden on the source. The Watchers panel lists visible inherited watchers and the current user. With permission to add watchers and view members, search teams larger than 20 by first name, last name or group name. Search results show up to 20 active project members per page. Checked names remain available across searches. Project, tracker and status changes refresh the available choices. If a selection becomes unavailable, the editor keeps the previous draft. The server rechecks access when saving. The existing limits of 100 watcher IDs per submission and 2 KiB per refresh query apply.

#### Issue editor and preview

Enable both the authenticated issue reader and issue updates for the same HTTPS credential on a plugin-free SQLite or [server database copy](#direct-issue-pages-and-forms). Use a trusted same-origin gateway that supplies the credential on the form, preview, upload and save requests. The page never embeds API keys or bearer tokens. Use the [renderer installer](#temporary-pillow-restriction) for rich previews.

- Open `/issues/{id}/edit` from a visible issue in an active project. Tracker and author grants control issue fields and notes independently. Workflow rules and derived parent values restrict the available controls. Membership lists require `view_members`. The issue author, current assignee and eligible current user can still appear.
- Send a POST, PUT or PATCH to `/issues/preview?issue_id={id}` with `text` in JSON or a form. An optional `project_id` must match the issue. Preview accepts up to 48 KiB of text. Wiki and file downloads retain their own gates. An upload initiated for preview stays staged until a successful save.
- POST changes to `/issues/{id}/edit` with the current `issue[lock_version]`. The editor accepts requests up to 128 KiB, including JSON escaping and attachment metadata. Changed descriptions and notes use the existing 8 KiB write limit per field. The JSON and XML readers still reject prose above 4 KiB. Internal notification snapshots support longer descriptions within their existing payload budgets. Existing API body limits remain unchanged. The browser retains the draft after a conflict (409), a rejected field (403) or failed validation (422). Copy the draft before reloading. A successful save returns 204 and the browser opens the issue again.
- The attachment write switch enables uploads and, for attribute editors, removal of issue files. The time entry write switch and project permission enable a combined time entry. A stale lock, a revoked private-note grant or a full WIP column prevents the whole submission.

Changing the project, tracker or status refreshes the form with the original lock version. The browser retains compatible changes and selected files. If the new workflow would discard a change, the editor keeps the original draft. Review the destination fields before saving. Previews still resolve Wiki links in the saved project. Users with `manage_subtasks` can enter a parent issue number or clear it to detach the issue.

Editable custom fields include text, links, dates, numeric fields, progress, booleans, lists, enumerations, users and versions. Multiple selections use arrays. Clearing all selections sends an empty array. Fields with Ruby regular expressions and plugin-specific formats require Rails. Default traffic and plugin-enabled editing stay on Rails.

#### Issue attachment fields

Issue details, lists, saved queries and notification messages show the current file name for visible attachment fields. A field update in the history or notification identifies the changed field without displaying attachment IDs. JSON and XML retain the stored IDs. HTML offers named downloads when file storage and download mode are enabled for the current credential. Configured image and PDF previews have a separate link. The service checks access again when opening a link.

Enable the issue writer and `REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE` for the same credential and initialize [private file storage](#physical-cleanup). Choose a file in the new issue or edit form. Changing another field keeps the current file. Select **Remove** to clear an optional file. The form stages field files on save.

For an API write, first upload each file to `/uploads.json` as the same user. Pass the returned token once in the field value, replacing the example field ID and token below.

```json
{"issue":{"custom_field_values":{"42":{"token":"UPLOAD_TOKEN"}}}}
```

Use the same shape for replacement. Omit the field to keep it, or send an empty string to clear it. XML accepts a nested `token` in the custom field's `value`. Forms accept `issue[custom_field_values][42][token]`. The stored filename determines extension validation. Check the issue lock, field visibility, workflow rules, custom value link and journal after a write. Replaced files are removed after commit when no other attachment shares their bytes. Keep bulk assignment and plugin storage on Rails.

#### Log time with an issue update

Enable both issue updates and [time entry writes](#time-entry-writes) for the same credential. Send a JSON body such as `{"issue":{"notes":"Reviewed","lock_version":1},"time_entry":{"hours":"25m","comments":"Review","activity_id":9}}` or use form fields such as `issue[notes]` and `time_entry[hours]`. Both response formats are supported. XML request bodies remain single-record issue edits. The server rejects conflicting issue or project IDs and a combined write without the time write mode with 400. The default activity comes from the original project. Check the destination activity after a move.

Blank hours and comments skip time logging. Rails also skips logging without the destination `log_time` grant or OAuth scope, so check the resulting time entries even after a 204. Time limits apply to the worker and work day. A closed issue can accept time during the closing edit even when logging against an already closed issue is disabled. Invalid time, a stale edit or queue failure must leave both records, custom values, journals and notifications unchanged. Expect `time_entry.created` before `issue.updated` even when only logging time. Check the new totals through authenticated issue reads. The Rails issue webhook omits hour totals. Delivery rechecks time visibility and skips changed snapshots.

Issue descriptions, notes and Wiki content use Redmine mention boundaries, including punctuation next to login names. The scanner skips quoted CRLF lines and the configured CommonMark fences or Textile preformatted blocks. Edits compare the new and previous login strings before looking up active users visible to the author. The limit is 100 distinct login names per text. Issue mail workers recheck recipient access, private notes and notification preferences before delivery.

#### Multiple attachments on an issue update

Before upgrading a standalone copy, stop writers and workers. Run `python3 tools/python_core_webhooks.py init "$DATABASE"` on SQLite or `python3 tools/python_core_server_queues.py init` as the provisioning account on PostgreSQL or MySQL. This adds a nullable `issue_snapshot` column to the Python webhook queue. Existing events keep their delivery checks. Upgrade the queue before exporting an older SQLite copy with webhooks.

An ordinary issue edit records uploads in request order and removals by creation time and ID. The first removal saves pending field changes. With a private note, later removals belong to the private journal. When the issue row itself does not change, expect an `issue.updated` webhook for each removal and one more on commit. Three removals alone produce four events with 1, 2, 3 and 3 details. The worker checks intermediate events against the final journal visible to the subscriber and skips changed snapshots. This differs from deleting an attachment directly.

#### Issue update mail

Check the delivered `Message-ID` and `References` headers against Rails. New creation notices use the issue ID, creation time in UTC, recipient user ID and sender domain. Updates use the journal ID and its creation time, and reference the issue. The queued domain stays fixed on retry even if the configured From address changes. Different notification addresses of one user share a thread ID. Existing opaque IDs remain deliverable without adding a new reference.

Keep both issue queues for [incoming replies](#private-incoming-mail). The worker requires a matching recipient and one unambiguous target for the 14-digit timestamp and numeric recipient format. This includes replies to Rails messages in that format. For earlier Rails deliveries without queue records, configure the [trusted mail archive](#replies-to-archived-rails-issue-mail) or retain the Rails handler. Check private journal replies with the original headers intact before switching relays.

The worker formats the visible journal for each recipient when claiming the notification. Check the localized changes in both the plain text and HTML parts. Compare status names, dates, grouped list additions and removals, private notes and file changes with Rails. In HTML, an added file links to its attachment page only while it belongs to this issue. Removed files keep their historical names without links. Description and long text field changes use a summary and a link to the authorized journal diff. File fields use only a change summary in the journal. The issue summary below the journal can still show current visible values.

Creation and update messages share the issue heading, status badge, enabled fields, visible custom values, description and current attachment list. Check the parent in its own project as the recipient. Verify that a hidden parent is absent from both parts and that a disabled assignee has no mail header. Compare attachment order, localized sizes and download links independently from the journal.

The HTML part uses the isolated formatter for descriptions and notes. It receives only current issue files and authorized issue references. It excludes Wiki inclusions and external images. If formatting is unavailable, the worker escapes the source text. Plain-only delivery skips the formatter. Mail rendering does not add detail IDs to webhook payloads. Full template, custom format and plugin parity remain unverified. Default routing and plugin callbacks stay on Rails.

#### Parent and child issues

On plugin-free SQLite, use the [creation](#issue-creation) or [update](#issue-updates) switch. Set `parent_issue_id` to a visible issue ID or a string such as `"#42"`. For example, PATCH `/issues/57.json` with `{"issue":{"parent_issue_id":42,"lock_version":2}}`. To detach the subtree, send `null` for the parent with the current lock version. Omitting the field keeps the existing parent. Check the stored parent after success because the actor needs `manage_subtasks` and the tracker and workflow must allow the field.

Verify the cross-project subtask policy, closed parents, invalid ancestors and scheduling conflicts. A move preserves sibling order by ID, removes relations that now connect descendants to ancestors and recalculates both ancestor chains. Check tree bounds before and after the move. Keep trees exceeding 2,048 issues or 32 levels below the root on Rails.

For derived fields, compare the earliest start, latest due date and highest priority among open children. If all children are closed, check the default priority. Progress uses total estimated hours as weights, substitutes the average positive estimate for missing weights and counts closed children as complete. Compare manual settings and status-based progress separately.

Initialize both mail queues with the [creation command](#issue-creation) even when only creating children. Run both mail workers. Compare the child's `parent_id` history on moves and each visible parent's `child_id` entry. Check [webhook](#news-webhooks) ordering for a parent journal, the child event and any ancestor updates. A failed queue write must roll back the hierarchy, locks, history and pending deliveries together. See [dependent dates](#dependent-dates) for scheduling across parent and child issues. Keep plugin callbacks on Rails.

#### Closing duplicates

With [issue updates](#issue-updates) enabled, choose an open issue and a closed status allowed by the caller's workflow. For example, if status 5 closes issues, PATCH `/issues/42.json` with `{"issue":{"status_id":5,"notes":"Fixed","lock_version":2}}`. When `close_duplicate_issues` is enabled (the default), issues marked as duplicates of 42 close with it. Closing a duplicate does not close its original. The callback follows incoming `duplicates` links recursively, stops at closed issues and saves each reachable open issue once. Nested saves use the original transition without a new workflow check per duplicate.

Compare the closure timestamp, lock version, status history and [ancestor progress](#parent-and-child-issues) under manual and status-based progress settings. Private notes have separate journal entries from the public changes. Blank notes create no separate entries. In a chain, the deepest duplicate records its history first. Webhooks follow the opposite order, starting with the original issue. Verify watcher and mail recipients for each issue.

A full board column in another project can leave that duplicate open. If nested saves take the original issue's last slot, the request returns 422 and rolls back the entire update. Cycles among open issues, more than 256 traversed links, depth beyond 32 levels below the original or a failed queue write abort the transaction with 503. Verify that no partial history or queued deliveries remain.

#### Dependent dates

Use the [issue update switch](#issue-updates) on a disposable plugin-free SQLite database with existing `precedes` relations. For example, PATCH `/issues/42.json` with `{"issue":{"due_date":"2026-12-18"}}`. With Saturday and Sunday off and a delay of one, the earliest start for a direct successor is Tuesday, December 22. Scheduling uses the predecessor's due date, falling back to its start date, and preserves the successor's working duration. If neither date is present, that predecessor supplies no new schedule.

Compare both earlier and later edits. The latest applicable predecessor constraint sets the minimum start. With derived parent dates, this includes constraints on the parent and its ancestors. An explicitly changed start before the minimum returns 422. Check the date in the error against the site's format and the account language. Test new subtasks and changes of parent as well as direct edits.

When the successor is a derived parent, compare the affected leaves, any later leaves that stay in place and the recomputed ancestor dates. An independent parent moves without moving its children. Check disabled tracker fields, locks, watcher rows, date details and delivery order. Direct successors can receive their own journals. Automatic parent recalculation and movement of leaves through a derived parent do not create equivalent user edit journals.

Scheduling shares the [relation traversal limits](#issue-relation-writes) across one write. An excessive cascade or a delivery queue failure rolls back the edit, scheduled dates, journals and queued events together. A successful issue update does not change the notification restrictions on the separate relation write endpoint.

#### Project and tracker changes

Use the [issue update switch](#issue-updates) for a single issue or a [branch of subtasks](#parent-and-child-issues) on plugin-free SQLite. For example, PATCH `/issues/42.json` with `{"issue":{"project_id":"support","tracker_id":2,"lock_version":3}}`. Use the current lock version and confirm the result by reading the issue and its journals with an account that can see the destination. A successful response can omit changes to fields outside the actor's permissions.

The caller needs edit access on the original issue. Moving to a different project requires an active destination with issue tracking, at least one tracker and permission to add issues. An unavailable project is ignored. Check the destination role and OAuth scopes for further edits. A move may succeed even if the caller cannot change the subject in the destination. The Python core checks a supplied lock version on moves even when the destination grants only creation.

When the old tracker is unavailable, Redmine selects the first destination tracker in position order. Explicit tracker changes use the permitted tracker list. Check the resulting status against the destination workflow. A move consumes a board slot even if the status stays the same. Compare categorized issues, local and shared versions, disabled fields and custom values before and after the move. Categories are matched by name. The previous assignee stays unless explicitly changed or disabled by the tracker.

The move updates related time entries, clears the issue's sprint assignment and deactivates Git change request links in the old and new projects. Each affected link records its version at the move. With cross-project relations disabled, both incoming and outgoing relations are removed. These writes share a transaction with the lock increment, journals and delivery queues. Test a failed queue write and verify that all dependent rows remain unchanged. Keep moves involving unmapped legacy values on Rails.

A project or tracker change keeps files in fields that still apply. If a file field no longer applies, Redmine removes its custom value on save. The attachment record and stored bytes remain with the old owner ID. The old URL stops working and moving back does not restore the file. This also applies to bulk edits and subtasks that move with their parent. To avoid reusing an old owner ID, the Python core requires the Rails SQLite auto-increment sequence for populated fields that leave the issue. It rejects inconsistent file ownership and plugin storage. A move alone does not need attachment writes. Uploading a file into a destination field requires [attachment writes](#issue-attachment-fields).

When moving a branch, check the original parent against the destination's cross-project subtask policy. The selected issue keeps an eligible parent and detaches from an ineligible one. A project move includes children from the same source project and repeats this rule at each level. Traversal stops at a child in another project, including when that child's descendants belong to the original project. A tracker-only edit affects the selected issue.

Each following child keeps its tracker. If that tracker is unavailable in the destination, the entire move fails with HTTP 422. Validate each child's fields before checking the destination column's WIP limit. Include the selected issue and previously accepted children when counting slots. Compare the nested error messages and verify that the original projects, locks, tree bounds and queued events remain intact after a rejection.

Check custom values, categories, versions, time entries, sprint assignments and Git links for every moved issue. Recalculate parent fields from the bottom up. Compare the selected issue's journal and any affected parent history with Rails. Automatically moved children can produce update webhooks without separate user edit journals.

### Issue deletion

Use a disposable plugin-free SQLite copy and the [authenticated transport](#authenticated-account-reads). Initialize the [issue update mail queue](#issue-updates) and the [webhook queue](#news-webhooks) if subscriptions are enabled. Set `REDMINE_PYTHON_CORE_ISSUE_DELETE_MODE=oauth` or `oauth+api-key` to opt in. The default is `off`. Read, create and update switches do not enable deletion.

**DELETE removes the entire subtree, including descendants in other projects.** Rails checks visibility and tracker-level `delete_issues` on the requested issue in an active project. Descendant removal runs as a model callback without a separate delete permission check on each child. OAuth also needs the corresponding scopes, including `view_issues`.

Send DELETE to `/issues/{id}.json` or `/issues/{id}.xml`. For example, `DELETE /issues/42.json?todo=reassign&reassign_to_id=57` moves the logged time to issue 57 and deletes issue 42 and its descendants. Pass each option once using query parameters, top-level JSON or form fields. A successful request returns 204. Repeating it returns 404.

| Time option | Effect when the subtree has positive total hours |
| --- | --- |
| Omitted or `todo=destroy` | Delete time entries and their custom values. |
| `todo=nullify` | Keep entries on their projects and clear the issue links. The site must allow time without an issue. |
| `todo=reassign` | Move entries to `reassign_to_id` in the requested issue's project. The target must be outside the deleted subtree. |

As in Rails, a nonpositive total bypasses the time choices and entries are deleted with their issues. Required issue links and invalid reassignment destinations return 406 without changes. The standalone API returns an empty body for this status. Unknown options and malformed identifiers return 400.

Verify the surviving tree, parent progress, child removal journals and mail. Check that relations, changeset associations, reactions, watchers, journal details, sprint assignments and Git host issue links disappear only for deleted records. For ordinary attachments enable [attachment writes](#binary-uploads-and-attachment-writes) with the same credentials and verified storage. Shared files remain until the last reference is gone. [Physical cleanup](#physical-cleanup) follows commit.

Time entries destroyed with an issue also emit [time deletion callbacks](#time-entry-webhooks). Nullifying or reassigning retained entries uses bulk SQL and emits no time events. Count visible issue and time deliveries together against the batch limit. Check at most 256 distinct time projects. Each issue registers its deletion before its children and dependent time callbacks after its children.

For `issue.deleted` compare per-subscriber snapshots and event order with Rails. The [worker](#news-webhooks) checks the active subscription, endpoint, current issue and field permissions and absence of the deleted ID before delivery. Protect queue data because it can include deleted content. An unsuccessful database write rolls back tree changes, time handling, attachment jobs and deliveries together.

Keep larger operations on Rails. Limits include 256 issues per deletion, 2,048 nodes in the original tree, 32 levels below its root, 2,048 attachments including files on custom values, 32,768 dependent records and 256 deletion deliveries totaling at most 8 MiB. Inconsistent trees, unsupported Active Storage, inconsistent attachment ownership and missing required queues return 503.

#### Bulk issue deletion

Enable issue reading and deletion for the same credential. Choose **Delete selected issues** from an issue list. Review the total number of issues and attachments, including subtasks in other projects. The review lists only the selected subjects. It counts issue field attachments with ordinary issue files and shows time entry attachments separately. With positive total hours, choose whether to delete time, retain it on the projects or move it to another issue. Reassignment requires a single source project across the explicit selection and a surviving target in that project. The site setting for required issue links controls whether you can retain project time.

GET or HEAD `/issues/bulk_delete` accepts repeated `ids[]`. The confirmation posts to that path. On SQLite, DELETE `/issues` also accepts the same URL-encoded confirmation. Forward the original HTTPS Origin. Submit the reviewed IDs, `revision`, `confirm=1`, `todo` and any replacement ID. If the selection, subtree locks, time entries or attachment membership change, review again after a 409. Invalid time choices return a 422 form.

**API requests delete immediately.** Send DELETE to `/issues.json` or `/issues.xml` with repeated `ids[]` in the query or form, or a top-level JSON `ids` array. The [single issue time options](#issue-deletion) apply to the aggregate hours of the entire selection. The default deletes time entries. Require visibility and delete permission on each explicitly selected issue, including selected descendants. Submit up to 100 distinct IDs. The subtree and callback limits apply across the whole request. Overlapping branches are removed once. Permission, validation and callback failures roll back the entire operation. File cleanup follows commit.

### Issue watcher writes

Set `REDMINE_PYTHON_CORE_WATCHER_MODE` to `oauth` or `oauth+api-key` independently of the read switches. The default is `off`. Apply the [account transport rules](#authenticated-account-reads) and use a writable, plugin-free SQLite database or a [dedicated server writer](#direct-issue-actions). SQLite requires checkpoint control for WAL writes. These routes require one valid credential and never fall back to anonymous access.

- POST to `/issues/{id}/watchers.json` or `.xml` with `{"user_id":3}` or `{"watcher":{"user_ids":[3,4]}}`. A nested single `user_id`, a URL-encoded form or a `<watcher>` XML document also works. Send one explicit Content-Length, UTF-8 and up to 100 positive IDs in 8 KiB. Keep query strings, chunked uploads and other parameter shapes on Rails.
- DELETE `/issues/{id}/watchers/{user_id}.json` or `.xml` with an empty body. An unknown principal returns 404. Removing an absent subscription for an existing principal succeeds.

The caller needs access to the issue in an active project and the corresponding `add_issue_watchers` or `delete_issue_watchers` permission. OAuth must also grant the relevant permissions including `view_issues`. The administrator override requires an administrator account and, for OAuth, the `admin` scope. Additions skip duplicates, invisible or inactive principals, special groups and users who cannot see the issue. Successful requests return 204.

Use one immediate transaction for authorization, watcher rows and API key usage. The Redmine schema relies on model-level uniqueness, so concurrent Python additions must serialize the existence check and insert. A failed batch or key update rolls back the entire change. Keep each route on one writer during evaluation.

### Relations, categories and versions

Each switch defaults to `off` independently of issue and project reads. Choose `oauth` or `oauth+api-key` for GET and HEAD in JSON and XML. Follow the [account transport requirements](#authenticated-account-reads) and [project key usage rules](#authenticated-project-reads).

| Switch | Paths | Access |
| --- | --- | --- |
| `REDMINE_PYTHON_CORE_RELATION_MODE` | `/issues/{id}/relations`, `/relations/{id}` | Check visibility of each existing endpoint. The list additionally requires `manage_issue_relations` on the requested issue's active project. |
| `REDMINE_PYTHON_CORE_CATEGORY_MODE` | `/projects/{id-or-identifier}/issue_categories`, `/issue_categories/{id}` | Require issue tracking and either `view_issues` or a member role with `manage_categories`. |
| `REDMINE_PYTHON_CORE_VERSION_MODE` | `/projects/{id-or-identifier}/versions`, `/versions/{id}` | Require issue tracking and `view_issues`. A shared list entry grants no direct access to its owner's project. Check restricted fields against the owner's roles. |

Apply OAuth scopes to the corresponding grants. Administrators need the `admin` scope for administrator access through OAuth. A version detail includes both totals only when time tracking is enabled and the caller can view time entries on the owning project. Apply issue privacy and tracker grants across contributing projects to estimates. Rails sums all logged hours on the version even when the role can list only its own entries.

### Issue relation writes

Set `REDMINE_PYTHON_CORE_RELATION_WRITE_MODE` to `oauth` or `oauth+api-key` on a disposable database. It defaults to `off` independently of relation reads. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes) or the [server setup](#direct-issue-dependencies-and-schedules). Keep production writes on Rails. Initialize the [issue update queues](#issue-updates) and run the mail and webhook workers before testing with notifications. Relation writes work independently of the issue update switch.

Adding or removing a relation records a detail on each endpoint. With `issue_updated` enabled, mail goes to eligible recipients who can see the journal content. A relation detail requires visibility of the other issue, including across projects. A batch reuses the source journal. Adding or removing a link alone leaves issue timestamps and locks unchanged and sends no issue webhook. A dependency that changes dates can also save successors, subtasks or parents. Compare the `issue.updated` deliveries for those saves with Rails.

Run `bundle exec rails test test/integration/api_test/python_core_test.rb -i /relation_callbacks/` on SQLite. Compare the stored dates, locks, timestamps, journals, watchers, message recipients and subjects, and exact webhook arguments after each request. Verify that a missing required queue rolls back the links, schedule and pending deliveries together.

- POST to `/issues/{id}/relations.json` or `.xml` with a body such as `{"relation":{"issue_to_id":42,"relation_type":"precedes","delay":2}}`. Use UTF-8 JSON, XML rooted at `relation` or URL-encoded form fields. Supply Content-Length up to 8 KiB and omit query strings. A 201 response includes the stored relation and an absolute Location.
- DELETE `/relations/{id}.json` or `.xml` with an empty body. Success returns 204. Deletion records the removal on both issues and leaves their dates intact.

Both issues must be visible. Creation requires `manage_issue_relations` on the source issue's active project. Cross-project creation also requires the project setting. Deletion accepts the grant on either active endpoint project. Check both `view_issues` and `manage_issue_relations` OAuth scopes, or `admin` for the administrator override. An absent or invisible target produces the same validation error. Keep orphan cleanup on Rails because Python refuses to delete a relation with a missing endpoint.

The default `relates` orders issues by ID. Reverse names `duplicated`, `blocked`, `follows` and `copied_from` swap the endpoints and become `duplicates`, `blocks`, `precedes` and `copied_to`. Only `precedes` stores a delay. Compare both issues' journals, watcher rows, locks, custom values and dates after scheduling. Check indirect cycles through ancestors and leaf tasks as well as direct edges. Dependency traversal is limited to 256 issues and scheduling to 256 visits with a maximum depth of 32.

**A 422 response can follow successful changes.** For up to 100 targets in an array or comma-separated string, the response describes the last target. Inspect the stored relations before retrying. Earlier valid targets remain linked after a later validation error. In a batch ending with a duplicate detected after reversing the endpoints, Rails can attempt to generate a URL for an unsaved row and return 500. Python returns 422 without a Location. Database and callback errors roll back the transaction.

### Issue category writes

Set `REDMINE_PYTHON_CORE_CATEGORY_WRITE_MODE` to `oauth` or `oauth+api-key`. It defaults to `off` independently of category reads. Apply the [watcher transport and SQLite requirements](#issue-watcher-writes). Keep production traffic on Rails during evaluation.

The project must be active with issue tracking enabled. Require `manage_categories` on a member role and the matching OAuth scope when using OAuth. The administrator override also requires the `admin` scope for OAuth. A category manager can write without `view_issues`.

- POST to `/projects/{id-or-identifier}/issue_categories.json` or `.xml`. A successful create returns 201 with the category and a relative `Location` such as `/issue_categories/7`. Append a format suffix for subsequent API calls.
- PUT or PATCH `/issue_categories/{id}.json` or `.xml` to change the name or default assignee. Omitted fields retain their values. A successful update returns 204.
- DELETE a category detail to remove it and clear associated issue links. Use `?reassign_to_id=7` to move links to another category in the same project. **A missing or cross-project target clears the links.** Verify the destination before deletion. Check both `category_id` and `lock_version` when comparing the result with Rails.

For create and update, send a UTF-8 JSON object such as `{"issue_category":{"name":"Testing","assigned_to_id":3}}`, an XML `issue_category` element or URL-encoded fields such as `issue_category[name]`. Use an explicit Content-Length up to 8 KiB. Only name and assignee are editable. The API accepts a positive principal ID independently of the UI choices. Send null or an empty value to clear it. Blank names, names over 60 characters and exact duplicates within the same project return 422. Check localized validation messages and built-in principal names with the caller's language.

### Wiki editor and preview

Use the [Wiki renderer](#wiki-navigation-and-exports) and enable both `REDMINE_PYTHON_CORE_WIKI_MODE` and `REDMINE_PYTHON_CORE_WIKI_WRITE_MODE` on a disposable SQLite copy. Follow [Wiki page writes](#wiki-page-writes) for notifications, webhooks and upload storage. Require HTTPS and the same accepted credential on every request, including browser navigation and fetches. The editor never stores credentials. Deploy `tools/python_core_wiki_editor.js` alongside the Python modules and enable JavaScript for preview and save. For local sessions, see [browser Wiki](#browser-wiki). Turning off the Wiki write mode disables editing and preview while retaining configured reads.

- Open `/projects/{project}/wiki/new` or post `title` and optional `parent` there to open a new draft. No page is created until save.
- Open `/projects/{project}/wiki/{title}/edit` or `/edit.json` for a draft. Use `?section=2` on a current CommonMark or Textile page, or `?version=2` to restore an earlier snapshot with the current version lock. Require page and edit access, plus history permission for restoration and protection permission for protected pages. Following an old title requires `view_project` for OAuth. Parent and attachment lists each support up to 256 entries.
- POST, PUT or PATCH `/projects/{project}/wiki/{title}/preview` with `content[text]`, `text` or a JSON `wiki_page` object. The preview returns an HTML fragment. Local image references can use existing page files or the caller's staged uploads when authenticated downloads are enabled. Preview never attaches a file or saves the draft.
- POST `/projects/{project}/wiki/{title}/edit` with `{"wiki_page":{"page_id":12,"version":3,"text":"Updated","comments":"Review"}}`. New drafts use zero for both IDs. A section save also needs top-level `section` and `section_hash`. The editor accepts up to 128 KiB per request and 48 KiB of decoded text. The ordinary API retains its 8 KiB limit. Expect 201 for creation, 204 for a change and 409 for conflicts. Copy unsaved work before reloading after a conflict.
- Enable attachment writes and bind storage for file selection and deletion. Staging creates a temporary upload before preview or save. Test both permission loss and stale uploads. Compare Rails using `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_editor/`.

### Wiki navigation and exports

Use a disposable plugin-free SQLite copy in UTC. Set `REDMINE_PYTHON_CORE_WIKI_MODE=oauth` or `oauth+api-key`. Supply the credential over HTTPS on every GET or HEAD, including navigation. Require `view_wiki_pages` and add `view_wiki_edits` for stored revisions and `export_wiki_pages` for downloads. To roll back, set the mode to `off` and restart. This also disables other authenticated Wiki reads.

| Path under `/projects/{project}/wiki` | Result |
| --- | --- |
| `/index`, `/date_index` | HTML hierarchy or latest day first, with titles sorted within each day |
| Empty path, `/{title}`, `/{title}/{version}` | Start page, named page or stored revision with navigation |
| Append `.txt`, `.html` or `.pdf` to a page | Original UTF-8 text or a formatted download. A query such as `?version=2` also selects a stored revision. |
| `/export`, `/export.html`, `/export.pdf`, `/export.zip` | Linked single HTML document, hierarchical PDF with attachment metadata, or a ZIP of current page sources |

Use the [renderer installer](#temporary-pillow-restriction) in the service environment for formatted page views, HTML and PDF. Use Linux with Pango and fonts covering the project languages. The date and title indexes, TXT and ZIP do not use these packages. The rendering process has a 30-second deadline, a 20-second CPU limit and a 1.5 GiB address space limit. Allow at most 256 pages, 48 KiB per page, 1 MiB of source per export and 8 MiB of output. Missing render dependencies, invalid hierarchies and exceeded limits return 503.

Test the same Wiki with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_date_index/`. Compare page order, historical TXT, archive names, entry bytes, local DOS timestamps and UTC extra fields. Check PDF text and installed fonts with a multilingual fixture. The offline renderer supports CommonMark, Textile and plain text. Keep Rails for browser sessions, plugins, other macros and exact Rails formatting.

#### Collapsible Wiki sections

Use a block to hide details until the reader opens them. Put the closing braces at the start of a line.

```text
{{collapse("Show steps, including setup", Hide steps)
## Setup

{{include(Guide)}}
}}
```

Omit both labels for Show and Hide. A single label applies to both states. Quote labels containing commas. Prefix the opening braces with `!` for a literal example.

Page views, previews and HTML downloads use native disclosure controls. PDF exports show expanded text. Host headings inside a block keep their section numbers. Included headings appear in the table of contents without host edit links. A document can expand 256 collapse calls, including those inside included pages. TXT and ZIP preserve source.

Check with `python -m unittest python_tests.test_python_core -k wiki_collapse` and `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_collapse/`.

#### Included Wiki pages

Use `{{include(Guide)}}` to insert the latest saved content, even from a historical view. Use `{{include(cookbook:Guide)}}` for a visible project or `{{include(cookbook:)}}` for its start page. Escape a literal example with `!{{include(Guide)}}`. The reader checks Wiki access and one-hop redirects before loading content. Missing and unavailable pages show the same error.

Nested links and unqualified includes use the host project. Each included page supplies its own inline images and default child list. The host table of contents includes inserted headings. Section edits apply to host source only. TXT and ZIP retain the macros.

The reader allows 256 distinct destinations across 32 named projects, 16 nested includes and 1 MiB of total source. The renderer allows 256 expansions and 1 MiB of expanded source per document. Circular references stop at the repeated page ID. Sibling calls may repeat. Check with `python -m unittest python_tests.test_python_core -k wiki_include` and `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_includes/`.

#### Recently updated Wiki pages

Use `{{recent_pages}}` for the last seven days. The list includes updates exactly on the cutoff. It sorts by current content update time, then by page ID, both descending. Stored revisions also use the current list. Add `days=3`, `limit=5` or `time=true` for a shorter window, a maximum count or English relative times.

Use `{{recent_pages(project=cookbook, include_subprojects=true)}}` to include the named project's descendants. Supply the project identifier. Each project must have an enabled Wiki and grant the caller permission to view it. The reader applies these checks before the limit. A hidden or missing project produces no list. Authorized projects with no matching pages produce an empty list.

Keep SQLite timestamps in Rails UTC format. Each document uses one clock and shares results across identical project selections. Allow 32 project selections, 256 projects per selection, 256 rows per list and 4,096 rows of list metadata per document. Escape an example with `!{{recent_pages}}`. Verify the result with `python -m unittest python_tests.test_python_core -k wiki_recent_pages` and `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_recent_pages/`.

#### Wiki child pages

Use `{{child_pages}}` for the current page, `{{child_pages(Guide, parent=1, depth=2)}}` for a named subtree or `{{child_pages(project:Guide)}}` for another visible Wiki. A new draft needs an explicit page name. Use `!{{child_pages}}` for a literal example. Siblings follow title order. A positive depth counts levels below the root. Omitted or zero depth visits the whole subtree. Any supplied parent value includes the root, as in Rails.

Revisions use the current hierarchy. The reader checks the destination Wiki and one-hop redirects in the same snapshot as the page. Missing and inaccessible roots return the same page error. Combined exports link to local pages by anchor. Single-page HTML links to sibling files. PDF and external project links use the server URL. Raw TXT and ZIP preserve the source.

Allow 256 rows per subtree including the root and 4,096 across a render request. Cycles, excessive traversal and oversized output return 503. Compare nesting and destinations with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_child_pages/` and run `python -m unittest python_tests.test_python_core -k wiki_child_pages`.

#### Wiki table of contents

Place `{{toc}}`, `{{<toc}}` or `{{>toc}}` in a separate paragraph in CommonMark or Textile. The left and right layouts stack on narrow screens and in print. The outline includes levels 1 through 4. All six levels have a permalink. Repeated headings receive numeric suffixes starting at 2. Combined exports prefix heading targets with the stored page title and keep each outline on its own page.

Compare the rendered hierarchy and destinations with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_toc/`. Check preview, revisions and exports with `python -m unittest python_tests.test_python_core -k wiki_toc`. Keep raw text and ZIP sources unchanged. Count repeated outlines toward the 8 MiB output limit.

#### Wiki issue links

Enable both the Wiki and issue readers for the same credential. Use `{{issue(123, project=true, tracker=false, subject=false)}}` to display the project and ticket number with the subject in a tooltip. The default shows the tracker, number and subject. Disabled issue reads, missing tickets and denied references display only the number. Links in HTML and PDF exports use the configured origin. Following a link requires authentication again.

Use `#123` for a compact link or `##123` to include the tracker and subject. Both `#123-4` and `#123#note-4` point to the fourth journal entry. An exclamation mark escapes a reference. Code, existing links and numbers with leading zeros stay literal. Unknown and inaccessible references preserve their original text. The expanded tooltip uses the reader's language for the status label.

Page views, history, included pages and previews resolve up to 256 distinct positive issue IDs per document using the reader's snapshot. The status and schedule classes reflect the current issue and the viewer's time zone. Text and ZIP exports preserve the source.

#### Wiki thumbnails

With [authenticated thumbnails](#authenticated-thumbnails) enabled, use `{{thumbnail(diagram.png)}}` or `{{thumbnail("Map, one.png", size=300, title="View, in detail")}}`. Filenames match without regard to case. The newest matching attachment on that page wins. A missing or zero size requests 200 pixels. Without a title, the link uses the stored filename and any description.

Previews respect staged names and pending removals. Stored revisions and included pages use their own current attachments. HTML and PDF downloads embed verified PNG previews and link back to the attachment on the configured host. TXT and ZIP preserve macro source. Escape an example with `!{{thumbnail(diagram.png)}}`.

Check with `python -m unittest python_tests.test_python_core -k wiki_thumbnail` and `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_thumbnail/`.

#### Wiki attachments

Enable [authenticated downloads](#authenticated-attachment-downloads) on the paired SQLite and attachment copies. Use the same credential on the page and file requests. To prepare a private copy with legacy digests, run the Rails task `bundle exec rake redmine:attachments:update_digests` against the copy, then verify the SHA-256 values and file sizes. The task skips unreadable files. Keep unsupported files on Rails.

Use `![Label](diagram.png)` in CommonMark or `!diagram.png!` in Textile. The reader and preview match local raster filenames without regard to case. The newest creation time wins, with the highest ID breaking ties. Stored revisions use the current page attachment list. Missing images and external URLs display alternative text. Browser views include download links for page files. Turning download mode off disables new image and file links.

Single and combined HTML and PDF exports embed verified local raster images without fetching external resources. Allow up to 256 attachments, 4 MiB of candidate image files per export and 16 million pixels per image. The 8 MiB output limit still applies. Keep larger exports on Rails. Compare file transfers and page markup with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_images/`.

#### Wiki links

Use `[[Page#Heading|Label]]`, `[[project:Page]]` or `[[project:]]` in pages and previews. A project identifier takes precedence over a unique project name. The reader checks access to each Wiki and follows at most one title redirect. OAuth callers need `view_project` for redirects. Unavailable destinations and ambiguous names retain their original markup. Use `![[Page]]` for literal text.

Missing pages have a dashed underline. Opening one with editing enabled and the required permissions starts a draft. Current pages suggest themselves as the parent for new pages in the same Wiki. Historical revisions omit this suggestion. Combined exports use stored local page names for internal anchors. Single-page HTML uses sibling HTML files for local pages. Single-page PDFs and links outside the exported Wiki point back to the server and still require authorization.

Each render accepts up to 256 distinct project and page pairs and 32 linked projects. The reader batches lookups before closing its snapshot. The offline renderer receives paths and local anchor names without credentials or linked page bodies. TXT and ZIP preserve the original markup. Compare destinations with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_links/`.

### Wiki history

For a plugin-free SQLite copy, enable `REDMINE_PYTHON_CORE_WIKI_MODE=oauth` or `oauth+api-key`. Use HTTPS and require both `view_wiki_pages` and `view_wiki_edits`. Send a credential header on every request, including navigation. For local sessions, see [browser Wiki](#browser-wiki). Set the mode back to `off` and restart to disable these routes and authenticated Wiki reads.

Use GET or HEAD under `/projects/{project}/wiki/{title}/`. The standalone service returns HTML by default. Append `.json` or `.xml` for the Python representations of these Rails browser actions.

- `history` lists stored revision metadata in descending order. Use `page` or `offset` and `limit` (default 25, maximum 100). The data root is `wiki_history`. Send `X-Redmine-Nometa` to omit pagination fields.
- `diff` compares the current numbered snapshot with its previous available version. Use `{version}/diff` or `diff?version=3` to choose the target and `version_from` to select the other revision. The `wiki_diff` result orders versions chronologically and contains escaped comparison markup in `html`. Missing versions return 404.
- `{version}/annotate` returns `wiki_annotate` with numbered lines, text, versions and available authors. If history starts after version one, inherited lines can have an unknown author. Old titles redirect to the HTML action without query parameters.

Compare the same SQLite data with Rails using `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_wiki_history/`. Test plain and compressed text, repeated lines, deleted revisions and both permissions before routing traffic. Keep larger comparisons on Rails. The service limits each revision to 48 KiB and comparisons to 250,000 candidate matches. Annotation examines at most 256 revisions, 4,096 lines per revision and 1 MiB of decoded text in total. Responses are limited to 1 MiB. Exceeding a limit returns 503.

### Wiki page writes

Set `REDMINE_PYTHON_CORE_WIKI_WRITE_MODE` to `oauth` or `oauth+api-key` on a disposable, plugin-free SQLite copy. The default is `off`. Follow the [watcher transport requirements](#issue-watcher-writes) and enable Wiki reads independently.

- PUT or PATCH `/projects/{project}/wiki/{title}.json` or `.xml` with `{"wiki_page":{"text":"First draft","parent_title":"Guide","comments":"Initial page"}}`. Use UTF-8 JSON, XML or form fields within 8 KiB. Expect 201 on creation and 204 on edit. Send the current `version` when changing text. A stale edit returns 409. Sending the same text keeps the stored version and comments unchanged. The update webhook still includes the submitted comments. Compare current content with numbered history, including zlib data stored under Redmine's `gzip` setting.
- For CommonMark or Textile, pass the exact current UTF-8 page text on stdin to `python3 tools/python_core_wiki_sections.py common_mark 2` (or use `textile`). Edit the returned `content.text`, including the heading, and PATCH the JSON object with its top-level `section` and `section_hash`. Section numbers start at one and count nested headings. Use the configured formatter. Preserve CRLF when extracting the text. An empty replacement removes the section and its descendants. The page must retain some text.
- Alternatively send `wiki_page.text` with the same top-level selectors in JSON, form data or the query string. For XML use query parameters. A supplied hash checks the selected section on the latest revision. A conflict returns 409. A page version alone does not protect section edits. Omitting the hash allows overwriting the current numbered section. Re-read after changes to heading order. The writer requires explicit text, a supported formatter and an existing section, even where Rails might fall back to a whole-page save or no change. As in Rails, saving can normalize Textile blocks such as `<pre class="code">` to `<pre>`, including blocks outside the selected section. Existing and merged pages must fit the 48 KiB Wiki read limit.
- Check `edit_wiki_pages`, `protect_wiki_pages`, `rename_wiki_pages` and `manage_wiki` for protected pages, hierarchy, renames and start pages. Use the attachment writer and bound storage for uploads and removals. Verify `delete_wiki_pages_attachments` for selected removals.
- DELETE the named page with `delete_wiki_pages`. Children lose their parent unless you supply `todo=reassign&reassign_to_id=42` or `todo=destroy`. Check the full subtree before recursive deletion. Protected descendants require protection rights. Limit the affected tree to 256 pages and its webhook batch to 256 events and 8 MiB. Reassignment emits an update for each child before the deletion.
- To move an existing page, send the destination Wiki ID in `wiki_page.wiki_id` with the current text and version. Check `edit_wiki_pages` on the source and `rename_wiki_pages` on both projects. Rails ignores unauthorized destinations and may still save other edits locally. Read the destination page to verify the move. When creating directly in another Wiki, Rails returns the destination project in the body and the request project in the `Location` header. An explicit parent must belong to the destination. Otherwise the old parent link is cleared.
- The same 256-page and webhook batch limits apply to moves. Check the original tree for cycles before detaching its root. A duplicate root title prevents the move. A conflicting child stays in the original Wiki with its descendants and loses the link to the moved parent. Existing aliases follow the moved page. Use the string `"0"` for `redirect_existing_links` to suppress new aliases. The Python writer checks both projects for edit access when updating through an old URL. Compare historical revisions, watchers, attachments and notification recipients after moving and returning a tree.

Wiki mail uses the content ID, revision time in UTC and recipient for the delivered `Message-ID`. The stored queue key stays independent because two revisions in the same second can produce the same Rails header. Check the version and timestamp before delivery. Wiki notifications have no issue thread reference.

Run `python3 tools/python_core_wiki_mail.py init "$DATABASE"` and repeat [webhook initialization](#news-webhooks) before enabling notifications. Deliver one queued notice with `python3 tools/python_core_wiki_mail.py deliver-next "$DATABASE" --smtp-port 2525`. Verify project recipients, Wiki and page watchers and new mentions for `wiki_content_added` and `wiki_content_updated`. Subscribe to `wiki_page.created`, `wiki_page.updated` and `wiki_page.deleted`. Check current permissions and compare the payloads with Rails using `bundle exec rails test test/integration/api_test/python_core_test.rb -i /wiki_writes/`.

### Wiki page actions

Set `REDMINE_PYTHON_CORE_WIKI_ACTION_MODE` to `oauth` or `oauth+api-key` on a disposable, plugin-free SQLite copy. This mode defaults to `off` independently of Wiki reads and writes. This mode controls actions with API credentials. [Browser Wiki](#browser-wiki) and [browser management](#browser-wiki-management) have independent session settings. Apply the [watcher transport requirements](#issue-watcher-writes). Check member permissions and corresponding OAuth scopes on an active project with Wiki enabled.

- POST `/projects/{project}/wiki/{title}/rename` with `{"wiki_page":{"title":"New guide","wiki_id":2,"parent_title":"Manual"}}`, XML rooted at `wiki_page` or indexed form fields such as `wiki_page[title]`. Send only page metadata. A successful save returns 302 to the resulting page. Invalid titles, conflicts and invalid parents return 422 in place of the Rails form. The action never edits the content or creates a revision.
- Require `rename_wiki_pages` for name, parent and redirect changes and on both projects for moves. A member with only `manage_wiki` can call the action to change `is_start_page` but cannot change the name or move the page. Unauthorized fields can be ignored. Check the actual destination and child pages using the [Wiki move checks](#wiki-page-writes). Removing files with `deleted_attachment_ids` requires both `view_wiki_pages` and `delete_wiki_pages_attachments` in the destination.
- POST `/projects/{project}/wiki/{title}/add_attachment` with `{"attachments":[{"token":"ID.DIGEST","filename":"guide.txt","description":"Notes"}]}` or indexed form fields such as `attachments[1][token]` and `attachments[p0][token]`. Use `edit_wiki_pages` and [stage the files](#binary-uploads-and-attachment-writes) as the same user with attachment writes enabled. Read back with `include=attachments`. A 302 can include partial success because stale or unavailable tokens are ignored. Adding attachments alone creates no Wiki revision, notice or page update webhook. For multipart uploads with a local session, use [Add files](#browser-wiki).
- Both actions require `protect_wiki_pages` on a protected source page. Removing attachments from a protected page during a move also requires this permission at the destination. An old title redirects to the corresponding action without applying changes.
- POST `/projects/{project}/wiki/{title}/protect` with `protected=1` or `protected=0` in the query or form. Alternatively send `{"protected":true}` or `<protected>0</protected>`. Require `protect_wiki_pages`. A successful save returns 302 to the page and can enqueue `wiki_page.updated` without a content revision.
- DELETE `/projects/{project}/wiki/{title}/{version}` with no body or query. The numbered path also accepts a `.json` or `.xml` suffix. Require `delete_wiki_pages` and, on a protected page, `protect_wiki_pages`. A successful deletion returns 302 to the history page on the configured host. The standalone service ignores the referrer. An old title redirects without applying the action.
- Deleting an older revision leaves a gap. Removing the current revision restores the highest remaining version, including author, comments and timestamp, without creating an update event or notification. A subsequent edit can reuse the removed number. Check the current history before retrying a delete. Missing revisions return 404. Invalid or duplicate versions on the selected content and unreadable restoration data abort the transaction. Before deleting the page the writer also checks for orphaned history pointing to it.
- **Deleting the last revision deletes the page.** Rails hides the last delete link but the controller still accepts the action. Check child detachment, watcher and alias removal, attachment cleanup and the `wiki_page.deleted` webhook. Enable [attachment writes](#binary-uploads-and-attachment-writes) and bound storage for pages with attachments. Use the same webhook setup as [Wiki page writes](#wiki-page-writes).

### Project version writes

Set `REDMINE_PYTHON_CORE_VERSION_WRITE_MODE` to `oauth` or `oauth+api-key` on a disposable database. The default is `off`, independent of version reads. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes). Require an active project with issue tracking, a member role with `manage_versions` and the matching scope for OAuth. Administrators using OAuth need the `admin` scope for the override.

- POST to `/projects/{id-or-identifier}/versions.json` or `.xml` with a body such as `{"version":{"name":"Release 2","due_date":"2028-02-29","default_project_version":true}}`. A 201 response includes the version and an absolute `Location`. Append a format suffix for API requests.
- PUT or PATCH `/versions/{id}.json` or `.xml` to update the name, description, wiki page title, date, status, sharing or visible custom values. Use `due_date` or `effective_date` in YYYY-MM-DD format. Set `default_project_version` to true or `"1"` to select the version. Success returns 204. Validation errors return 422.
- DELETE the detail with an empty body. A successful deletion clears project defaults and returns 204. Linked issues or custom fields referencing the version prevent deletion and return 422. Attached files block deletion even when attachment writes are enabled. Remove files explicitly before retrying the version deletion.

Use UTF-8 JSON, XML rooted at `version` or URL-encoded fields such as `version[name]`. Supply Content-Length and stay within 8 KiB. Omit query strings. Test both existing versions and new ones when adding a field. Saving an older version creates missing custom value rows without applying new-record defaults.

Unauthorized sharing choices are ignored. Tree and hierarchy sharing require management rights on the root project. System sharing requires administrator access. Narrowing sharing can clear issue links across projects. If the workflow requires a target version and another open version is available, the issue keeps its old link and sends no update notification. Compare issue lock versions, journals and watchers after each update. These changes and key tracking commit together.

Initialize the [webhook worker](#news-webhooks) and [issue update mail queue](#issue-updates) before enabling version writes. Subscribe to `version.created`, `version.updated` and `version.deleted` on the owner project. Subscribers need `use_webhooks` and `view_issues`. Verify custom field visibility for each subscriber. Version webhooks omit time totals. The worker skips stale create and update snapshots and checks deleted IDs and current field permissions before delivery.

A sharing reduction or project move can also trigger `issue.updated` on the affected issue's project. Check both `issue_updated` and `issue_fixed_version_updated` mail preferences. Compare the exact webhook jobs, journals, locks, recipients and stored project tree with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /version_callbacks/` on SQLite. A queue failure or more than 256 affected issues rolls back the transaction. Keep production writes, attachment field edits, Ruby regular expressions and localized decimal input on Rails.

### Time entry list and context menu

Enable `REDMINE_PYTHON_CORE_TIME_ENTRY_MODE` for authenticated HTML at `/time_entries` and `/projects/{key}/time_entries`. Filter by issue ID or date range, or open the spent time link on a visible issue. The list uses the same time visibility, sort and saved-query rules as the time entry API. Use a row link, right-click, Shift+F10 or select up to 100 entries and choose **Actions**. Row links and the selection form work without JavaScript.

The menu at `/time_entries/context_menu` accepts GET, HEAD and same-origin form POST with repeated `ids[]`. All entries must be visible. Editing also requires the [time entry write mode](#time-entry-writes) for the same credential and permission to edit every entry. Choose an activity or supported single-value custom field shared by the selection. Use `/time_entries/{id}/edit` or `/time_entries/bulk_edit` to edit more fields. Review a destination project before moving entries. Blank bulk fields preserve existing values.

Submit URL-encoded forms to `/time_entries/bulk_update`. Stale selections return 409. As in Rails, valid entries can be saved when others fail validation. The 422 page links to failed entries. GET `/time_entries/destroy` reviews the selection. Confirm with POST or DELETE and the deletion revision. Deletion is atomic, including custom values and queued callbacks. Plugin hooks and unsupported fields still require Rails.

### Time list exports and saved queries

Enable the time entry read mode to download `/time_entries.csv` or `/projects/{key}/time_entries.csv`. The export uses the same authorization, filters, sort order and columns as the HTML list. It includes matching entries across pages, up to 2,048 entries and 8 MiB. Narrow the filters for larger exports. Set `encoding=UTF-8` for a UTF-8 BOM, or omit it to use the caller's locale. Use `field_separator` to select a comma, semicolon or period. Use `query_name` to override the download name.

Use repeated `c[]` fields to select ordered columns or `c[]=all_inline` to show all supported columns. Standard choices include the date, author, user, week, activity, issue, issue attributes, comment and hours. Time entry, issue and project custom columns use `cf_12`, `issue.cf_13` and `project.cf_14` respectively. The list and CSV enforce issue and field visibility. A hidden issue contributes only its number. Hours on individual rows are rounded to minutes. The displayed total uses all filtered entries. Group by project, activity, date, user or issue to see counts and subtotals across pages.

Enable `REDMINE_PYTHON_CORE_QUERY_MODE` for the saved time query menu. Also enable `REDMINE_PYTHON_CORE_QUERY_WRITE_MODE` for the same credential to manage queries. Entry write mode is independent. Select **Save query** or open `/queries/new?type=TimeEntryQuery` with an optional project prefix. Submit URL-encoded forms with `type=TimeEntryQuery` to the corresponding queries collection. Edit at `/queries/{id}/edit`. Save or confirm deletion at `/queries/{id}` with the current revision. A stale revision returns 409.

On global queries and projects with children, use `project.status=1` for active projects and `project.status=5` for closed projects. A leading `!` excludes a status. This filter cannot include archived projects.

In the spent time list, report and query editor, choose a relative period or enter a date in the spent date field. Clear the separate From and To bounds before using this field. A saved relative period is recalculated each time you open the query. The week column in reports still uses ISO weeks.

The spent time list, report and query editor show filterable custom fields. The same conditions apply to JSON, XML, Atom and CSV. Use `cf_12` for time entries, `issue.cf_13` for linked issues, `project.cf_14` for projects and `user.cf_15` for workers. Replace the example IDs with field IDs from the current installation. For example, `/time_entries.json?cf_12=%3E%3D5&issue.cf_13=~review` selects entries with at least five units and a matching issue field.

Combine up to 16 custom filters. String, text, list, boolean, integer, float and date fields use the corresponding issue filter syntax. Use `*` for set and `!*` for empty. Excluding a list value excludes the entire record if any of its values match. The Python reader checks project grants, issue access, field assignments and active worker visibility before applying exclusions, counting or exporting. This can narrow results compared with Rails. A saved query whose field becomes unavailable cannot run. Its metadata can still be edited without replacing the original filters.

The editor supports time filters, date ranges, grouping, sorting and column choices. Use a comment such as `~review` for a substring search. Query ownership and role-based sharing follow the same checks as saved issue queries with the time visibility grant. Unsupported definitions retain their filters and columns during metadata edits. Advanced queries and plugin-backed databases still require Rails.

### Time feeds and CSV imports

With time reads enabled, request `/time_entries.atom` or `/projects/{key}/time_entries.atom` using the same HTTPS authorization header as the list. The feed applies saved queries, filters, issue visibility and email preferences, orders by creation time and uses the configured feed limit (default 15, maximum 256). Install the Wiki rendering dependencies for CommonMark or Textile comments. The header must be sent on every request. URL credentials and Rails feed keys are unsupported.

Enable both time entry modes and grant `import_time_entries` and `log_time` to use **Import CSV** or `/time_entries/imports/new`. Select a project and a file with a header. Check the encoding, delimiter, quoting and date format. Preview the first three data rows, map the columns, then review the import. Hours accept decimals, minutes or hours and minutes. Choose an activity column or a fixed activity. Worker assignment requires the project grant. An issue can select another project where the caller can see the issue and log time. Verify that the activity, worker and custom fields are available there.

Each confirmation processes up to five rows. Failed rows retain their position and message. Successful entries, field values, webhooks and progress commit together per batch. Reopen the import URL to resume. A stale submission returns 409 while unfinished. Finishing, cancelling or replacing the import clears the staged CSV from the current record. Existing successful entries remain. Treat database backups and journals as sensitive since an unfinished import stores the file in the owner's `imports.settings` record. Finish or cancel the wizard before returning the database to Rails.

Limits are 36 KiB per file, 2,048 data rows, 128 columns and 4,096 UTF-8 bytes per cell. Each user can have one unfinished import of each type. Rails upload files, plugin fields and other import types still require Rails.

### Issue CSV imports

Enable both issue read and creation modes for the same credential. Grant `import_issues` and `add_issues` for the destination. Choose **Import CSV** on the project issue list or open `/issues/imports/new`. The same file limits, preview, five-row batches, resume and data retention rules apply as for time entries. New issue email is opt-in. Parent rollups and relation updates follow their usual notification rules.

Map the subject and choose a fixed tracker or a column of tracker names. Match dates to the selected format. Other columns can supply status, priority, description, assignee, privacy, estimated hours, progress, category, version and editable custom values. Separate multiple choices with commas. Use `1`, `0`, `yes`, `no` or the corresponding localized yes or no for privacy. Unrecognized privacy values fail the row. Creating missing categories or versions requires the corresponding write mode and management permission. A failed row rolls back its new categories and versions. The normal workflow, visibility and Kanban limits apply.

With subtask permission, use `#123` for an existing parent or a one-based data row number for a parent in the file. Mapping a unique ID replaces row numbers with those IDs. Supply a distinct nonempty ID without a leading `#` for every row. Parents are saved first, so database IDs and callback order can differ from Rails. The results retain the original row numbers. Cycles and duplicate keys prevent confirmation. A missing or failed parent fails its child.

Enable relation writes and grant `manage_issue_relations` to map relation columns. Separate references with commas and optionally append a delay such as `3 -2d` for precedes or follows. The limit is 2,048 declarations. Links are checked when both endpoints are available. Invalid or invisible links are skipped. Cancelling between batches leaves successful rows in place without links to unprocessed rows. Verify the resulting issue tree and links before resuming normal work.

### Administrator user writes

Set `REDMINE_PYTHON_CORE_USER_WRITE_MODE` to `oauth` or `oauth+api-key` on the standalone SQLite copy. The default is `off`. Initialize the [user notification queue](#user-csv-imports) before accepting writes and run the delivery worker. The CSV encryption key is only needed for imports. Requests require HTTPS and an active administrator. OAuth tokens also need the `admin` scope.

Use `POST /users.json` to create a user and `PUT` or `PATCH /users/{id}.json` to update one. The XML equivalents and `current` are supported. A successful create returns a profile and Location without credentials. Updates return 204. Supported fields include identity, primary email, status, administrator access, language, mail notifications, selected project IDs, authentication source, local password or generation, required password change and supported user custom fields. For preferences supply `pref.hide_mail` and `pref.time_zone` alongside `user` in JSON or inside the XML user element. The HTML form supports additional preferences. Replacing group IDs on existing users also requires the same credential in `REDMINE_PYTHON_CORE_GROUP_WRITE_MODE`.

Password, authentication source and email changes and transitions to inactive status revoke recovery, autologin and session tokens. API keys, feeds and OAuth grants are preserved. Switching to external authentication clears local credentials. Switching back requires a new or generated password. Account mail never includes passwords. Use `send_information` for sign-in instructions and the configured recovery process for local password setup. An address change sends a generic warning to the previous mailbox, omitting the new address. The worker skips that warning if the old address has been reassigned. Plugin callbacks still require Rails.

The administrator user index also serves `GET /users.csv` with the same HTTPS and credential requirements. Open **Export CSV** to download every matching user across pages. Leave the column selection empty for the Redmine defaults, select individual fields, or choose all inline columns. Saved queries use their stored columns. Only the primary email address is exported. Administrator exports can include private user custom fields.

For example, `/users.csv?status=*&c[]=login&c[]=status&encoding=UTF-8` includes registered and locked accounts. The form defaults to UTF-8 with a BOM. Requests without an encoding use the administrator’s locale. The export accepts up to 256 columns, 2,048 users, 2,048 selected custom values and 8 MiB of encoded output. Narrow the filters or request fewer fields if the response is 422. Unsupported filters and column names are rejected.

### Administrator user forms

Enable both `REDMINE_PYTHON_CORE_USER_INDEX_MODE` and `REDMINE_PYTHON_CORE_USER_WRITE_MODE` for the same credential. Open **New user** at `/users/new` or **Edit** at `/users/{id}/edit`. Use a trusted HTTPS credential gateway. Forms submit to `/users` or `/users/{id}` with an origin check, a fresh administrator check and a revision bound to the form. A stale form returns 409. Reload it before applying the changes again. Validation errors return 422 with empty password fields.

Choose a local password, generate one or select an external authentication source. **Create and continue** opens a blank account with the same generation choice. Administrators cannot change their own status or administrator flag in these forms. Group selection on existing accounts also requires group write access. Changes to groups, project notifications, supported custom fields, account settings and queued mail commit together.

The editor preserves unrelated Rails preferences. It supports automatic watching, notification preferences, comment order, the history tab, editor font, recent project count and unsaved change warnings for standard Rails preference records. If the stored format is unsupported, the editor leaves those settings untouched. Use Rails for toolbar languages, default queries, two-factor administration, custom field uploads, Ruby regular expressions and plugin extensions.

### Administrator user selection and bulk actions

Enable `REDMINE_PYTHON_CORE_USER_INDEX_MODE` for the standalone HTML user list at `/users`. Use the same trusted HTTPS credential gateway as the other native forms. Administrators can search by name, login or email, filter by status, sort and page through users. The initial view shows active users. CSV import appears when the caller also has user import access.

Set `REDMINE_PYTHON_CORE_USER_BULK_MODE` to `oauth` or `oauth+api-key` to allow bulk selection. The default is `off`. The credential must also match the user write mode for locking and activation or the user deletion mode for permanent removal. Configure the same mail queue and attachment storage as for individual writes. Each form submission requires a same-origin request and fresh administrator authorization.

Submit up to 100 `ids[]` values per operation. The current administrator, groups, anonymous users and missing IDs are excluded. Locking revokes login tokens. Unlocking also activates registered users. To remove accounts, review the selection and enter the displayed confirmation word in the administrator's language. The form carries a revision that binds the review to the caller and the selected accounts. If the list changes, start a new review. Each batch uses one database transaction. A failed account update rolls back the entire batch.

### Administrator user deletion

On a disposable plugin-free SQLite copy, initialize the [user notification queue](#user-csv-imports) and set `REDMINE_PYTHON_CORE_USER_DELETE_MODE` to `oauth` or `oauth+api-key`. It defaults to `off` independently of user creation and updates. Use HTTPS and an active administrator. OAuth requires the `admin` scope. Test on a backup before switching traffic.

An empty `DELETE /users/{id}.json` or `.xml` permanently removes the user. To lock the account and retain its content and memberships, send `?lock=1` instead. A single affirmative lock flag is also accepted in JSON, XML or a form. Ambiguous, false and unrecognized options return 400. Successful requests return 204. A missing account or group ID returns 404. Using `current` or the caller's own ID requires enabled account deletion and another active administrator. Otherwise both operations return 422.

Removal transfers authored content and shared queries to the anonymous user, removes private queries and memberships, clears assignments, and revokes tokens, OAuth grants and webhooks. As in Rails, time entries retain the original author ID while the user ID becomes anonymous. Sprint events lose the actor reference. Historical Git audit records and Rails import files remain unchanged. Unfinished standalone uploads for this user are cancelled. Active administrator removal queues a notice to remaining active administrators.

Finish pending standalone project deletions owned by the user first. User custom field attachments require the same credential in `REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE` and initialized file storage. Shared files remain on disk. The worker can retry pending file cleanup after commit. Unsupported Active Storage records, inconsistent attachment field definitions, missing anonymous users and inconsistent cross-user role inheritance abort the transaction.

### User CSV imports

Only active administrators can use `/users/imports/new`. For OAuth, grant the `admin` scope. For header clients, enable both `REDMINE_PYTHON_CORE_USER_INDEX_MODE` and `REDMINE_PYTHON_CORE_USER_IMPORT_MODE` for the same credential (`oauth` or `oauth+api-key`). User imports default to off. Install the Python front controller requirements. For PostgreSQL or MySQL, follow the [direct CSV setup](#direct-csv-imports). Only on a private standalone SQLite copy, initialize the notification table as follows.

```sh
python3 tools/python_core_user_mail.py init "$REDMINE_PYTHON_CORE_SQLITE_DB"
```

Set `REDMINE_PYTHON_CORE_USER_IMPORT_KEY_FILE` to an absolute path outside the repository, database and served directories. Supply 32 random binary bytes in an owner-only regular file owned by the service account. Generate it once with exclusive creation, for example under a private service directory.

```sh
umask 077
python3 -c 'import os, secrets; open(os.environ["REDMINE_PYTHON_CORE_USER_IMPORT_KEY_FILE"], "xb").write(secrets.token_bytes(32))'
```

All workers must use the same key. Keep it separate from database backups. The staged user CSV is encrypted with AES-GCM and bound to the administrator and import. Finish or cancel active imports before changing the key or switching back to Rails. The wizard shows column numbers and hides data rows. Check the original file against the mapping before confirming each batch. As with time entry imports, each file needs a header and each confirmation processes at most five rows.

Map login, first name, last name and primary email. Optional fields include language, status (`active`, `registered` or `locked`), authentication source, password, required password change and supported user custom fields. A blank status means active. Administrator grants require an explicit column selection and confirmation. Invalid flags, unknown authentication sources, unsupported statuses, duplicate logins or addresses and policy violations fail the affected row. Use a separate password column and include all columns on every row, even when trailing values are empty. External accounts use their configured source. Local passwords retain the existing Redmine storage format for Rails compatibility. A blank local password leaves the account without a usable password until one is set.

Select email instructions to notify active or registered accounts. This implementation omits plaintext passwords from mail and provides the login and available recovery links. Distribute any initial credentials separately. Creating an active administrator always queues security notices for active administrators. Run the following command once per pending message against a trusted loopback SMTP relay. Verify delivery before retrying an uncertain send.

```sh
python3 tools/python_core_user_mail.py deliver-next "$REDMINE_PYTHON_CORE_SQLITE_DB" --smtp-port 2525
```

### Time entry forms and reports

With both time entry modes enabled for the credential, select **Log time** from a spent time list. Start at `/time_entries/new` to choose a project, or open `/projects/{key}/time_entries/new` or `/issues/{id}/time_entries/new` directly. Authorized issue detail pages also link to the issue form. Project selection determines the available activities, workers and supported custom fields. Submit a same-origin POST to the corresponding collection. Forms with file controls use multipart data. Other forms use URL-encoded data. **Create and continue** retains the project, issue, date and activity. A validation error returns 422 and the form with the submitted values. The entry, custom values and any webhook deliveries share one transaction.

**Report** opens `/time_entries/report` or `/projects/{key}/time_entries/report` with the current filters. Choose up to three groups using repeated `criteria[]` and set `columns` to `year`, `month`, `week` or `day`. The report groups matching entries before pagination, including supported single-value list and boolean fields. Append `.csv` for a download. The browser link requests UTF-8. The direct export uses the caller's locale by default. The standalone report is limited to 2,048 matching entries and the first 100 periods. Totals cover displayed periods. Use a narrower date range for larger reports. Plugin hooks and unsupported filters still require Rails.

### Time entry writes

Set `REDMINE_PYTHON_CORE_TIME_ENTRY_WRITE_MODE` to `oauth` or `oauth+api-key` on a disposable, plugin-free SQLite database. The default is `off`, independent of time entry reads. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes). Use UTF-8 JSON, XML rooted at `time_entry` or URL-encoded fields with an explicit Content-Length of at most 8 KiB. Omit query strings.

- POST to `/time_entries.json`, `/projects/{id-or-identifier}/time_entries.json` or `/issues/{id}/time_entries.json`. Each route also accepts `.xml`. A global request can use `{"time_entry":{"issue_id":42,"hours":"1:30","spent_on":"2026-12-14","activity_id":9}}`. Use a numeric `project_id` for project-only time. A 201 response includes the entry and an absolute `Location`. Append the format suffix for API requests.
- PUT or PATCH `/time_entries/{id}.json` or `.xml` to change the project, issue, worker, activity, duration, date, comments or visible custom values. The original author stays unchanged. Successful edits return 204 and validation failures return 422.
- DELETE the detail with an empty body to remove the entry and its custom values. Success returns 204.

Check the active project's time tracking module, `log_time` and visibility of a newly linked issue. Edits and deletions require entry visibility and either `edit_own_time_entries` for the worker or a member role with `edit_time_entries`. Logging for another worker requires `log_time_for_other_users` and an eligible active member. OAuth callers need the corresponding scopes, including `admin` for administrator overrides.

Compare stored hours separately from API values. Redmine keeps the raw float and rounds to the nearest minute before rendering decimal hours. Check calendar year, month and ISO week separately at year boundaries. Test simultaneous requests against the same daily limit. Python applies stricter checks on moves. It rechecks the daily limit when the date or worker changes even at unchanged hours, and verifies the worker and activity in the destination project.

#### Time entry attachment fields

Enable [attachment writes](#binary-uploads-and-attachment-writes) for the same credential as the time entry writer. Stage the file with `POST /uploads.json`. Pass the returned token in a visible attachment field, for example `{"time_entry":{"hours":"25m","custom_field_values":{"42":{"token":"<upload-token>"}}}}`. JSON, XML and indexed URL-encoded field values are supported. For edits, omit the field to keep it, provide a fresh token to replace it or send an empty string to clear an optional field. An existing file ID can only retain the current file.

When logging time alongside an issue update, enable both write modes and use a separate upload for each issue attachment, issue field and time field. The server checks all files together. The time entry, file ownership, issue changes and webhook queue share a transaction. Downloads still require access to the entry and field.

The **Log time** form and individual edit page accept files directly without JavaScript when attachment writes and upload permissions are available. Leave a file control empty to retain the current file. Choose a replacement or check **Remove** for an optional field. Multiple selected entries cannot change files. A move shows only fields visible in both projects.

Uploads and the entry are saved together. If validation fails, select the files again before retrying. A stale edit returns 409 and requires reloading the entry. **Create and continue** starts with empty file controls. The per-file settings still apply within the 32-file and 64 MiB aggregate limits.

Keep production writes, plugins, Ruby regular expressions and unsupported time zones on Rails.

#### Time entry webhooks

Initialize and run the [webhook worker](#news-webhooks) on a disposable database with `webhooks_enabled` set to `1`. Subscribe to `time_entry.created`, `time_entry.updated` and `time_entry.deleted`. Upgrade both writers and workers before testing. Include [combined edits](#log-time-with-an-issue-update) and [issue deletion](#issue-deletion) in the comparison.

Each successful save queues a snapshot for each eligible subscriber in the destination project. Check `use_webhooks`, `view_time_entries`, worker visibility and custom field grants independently for each owner. Compare the response, persisted values and exact Rails jobs with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /time_entry_webhooks/`. Test worker reassignment, moves and edits without attribute changes. An invalid write leaves no delivery. A required queue failure rolls back the write and API key usage together.

The worker skips superseded creation and update snapshots. Deleted time entries retain visible field definitions with empty values. Before delivering deleted data, the worker checks the subscription, project, time visibility for the original worker, disclosed field IDs and absence of the deleted ID. Protect queued content even after removing the source records.

### Roadmaps, versions and issue categories

On a disposable plugin-free SQLite or [server copy](#direct-roadmaps-and-release-management) behind a trusted HTTPS gateway, set `REDMINE_PYTHON_CORE_ROADMAP_MODE` to `oauth` or `oauth+api-key` for authenticated HTML reads. Set `REDMINE_PYTHON_CORE_ROADMAP_WRITE_MODE` separately for editing. Both default to `off`. JSON and XML retain their existing controls. Use the Rails runtime for plugin hooks and session-based access.

Compare `/projects/:key/roadmap` and `/projects/:key/versions` with and without subprojects, completed releases and tracker filters. Check `/versions/:id`, its six status groupings and the `.txt` download. Shared owners must be visible. Counts and estimates use visible issues. Progress weights include visible descendants and honor status-based completion ratios. Time totals also require time entry access. Filters narrow issue links without changing progress. The HTML report uses English labels, ISO dates and plain descriptions. Text downloads apply the supported site and caller date formats. Descriptions stay plain as in Rails. With Wiki reads enabled, an associated page is rendered separately in the owning project's context. Check CommonMark and Textile, local headings, included pages, transfers to other projects and the caller's rights on each destination. An unavailable or inaccessible target contributes no content. Issue references and local images require enabled issue reads and downloads respectively. Compare repeated headings and visible custom fields across shared versions.

Enable issue reads for the same credential or browser session to open the total, open and closed issue lists from a release. Each list uses the numeric target version across visible projects, including shared releases. The six breakdowns on the version page link to each contributing project separately and exclude subprojects to avoid double counting. The completion bar includes partial work on open issues. The closed bar uses the same estimate weights but counts only closed work. Group bars show unweighted closed counts.

When time reads are enabled, the spent total links to work on visible issues across the release. With issue reads and estimates enabled, the estimated and remaining hours link to the issue list with both estimate columns.

With issue creation enabled, **New issue** on an open version selects the first permitted tracker with an editable target version. The new issue form checks the version again against current choices. If the release is locked or a workflow changes, reload the version page. Selecting a release in the URL grants no additional permissions.

Use project settings to manage versions and categories. Test same-origin forms, stale edits, category replacement, default versions and supported custom fields. Closing completed versions checks every linked issue, including hidden issues, and uses the caller's local date. It only updates local open or locked versions with a past due date. Version deletion is blocked while files remain attached. Check that disabling issue tracking hides the tabs and retains unrelated modules.

### Project directory and creation

Set `REDMINE_PYTHON_CORE_PROJECT_ADMIN_MODE` to `oauth` or `oauth+api-key` for the authenticated SQLite or [server](#direct-administrative-projects-and-copies) list at `/admin/projects`. The default is `off`. An administrator using OAuth also needs the `admin` scope. The list starts with active projects. Use `?set_filter=1&f[]=` for all statuses, `?status=9` for archives or `?status=10` for scheduled deletions. It accepts global `ProjectAdminQuery` records and ignores personal and site directory defaults.

Enable `REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE` for the same credential to show administrative close, reopen, archive and unarchive forms. Review the affected hierarchy before submitting. Each form requires the same HTTPS origin and a revision tied to the actor, project, action and tree. Reload after a 409. The API and these forms share transition rules, including restrictions on shared versions. With the overview switch enabled, members with `view_project` and `close_project` can close or reopen a visible project from its overview. Review the impact on descendants, including those the member cannot see. Keep plugin callbacks on Rails.

With both administrative and project write modes enabled, open **Copy** on the administrator list or visit `/projects/:id/copy`. Enter a unique name and identifier and review visibility, inherited membership and modules. Select members, versions, categories, issues, queries, documents, forums and Wiki pages independently. Project files always follow the new project. Copied attachment rows share the original stored files and have separate download counters. Forums start without messages. Wiki pages start a new history. Existing issues retain their status and use the administrator as author.

A changed source or form returns 409. Related records and the destination are committed together. The source inventory checks at most 2,048 rows per collection and 32 MiB of combined values. Database row size and execution time limits may reject a smaller project. Use Rails for larger copies, plugin-defined data and unsupported custom fields. Notifications are off by default. Configure the standalone mail queues before selecting **Send notifications**. The project settings switch enables the redirect to the new settings page.

The directory switch also serves `/projects/autocomplete.js` and `/projects/autocomplete` for the project jump menu. Send a literal name or identifier fragment in `q` and an optional menu key in `jump`. An empty search uses memberships, bookmarks and recent projects. Responses use English labels and include only visible active and closed projects.

Set `REDMINE_PYTHON_CORE_DIRECTORY_MODE` to `oauth` or `oauth+api-key` to enable the standalone authenticated SQLite directory. The default is `off`. Require HTTPS and send credentials in headers. The caller needs `view_project`. Open `/projects` to see the hierarchy or use `/projects?display_type=list` for a paginated table. Use the overview switch to link each project to its HTML page.

The directory applies visible saved project queries and personal or site defaults. Use `without_default=1` to clear the default, `id=mine` or `id=bookmarks` to select a subset, `status=1|5` to include closed projects, and `name=~recipe` for a text search. List columns use repeated `c[]` parameters. The CSV export at `/projects.csv` ignores pagination and protects spreadsheet cells. The feed at `/projects.atom` orders matching projects by creation date. The board paginates above 256 projects. The list uses the configured page size or a requested size up to 256. Unpaged CSV supports up to 2,048 projects subject to the existing output and field limits.

Enable `REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE` as well to use `/projects/new` or `/projects/new?parent_id=1`. The form accepts same-origin submissions with a current revision. Redmine permissions control root and child creation, visibility, modules and inheritance. A changed selection returns 409. Validation errors return 422. **Create and continue** keeps the parent selected. Use Rails for browser sessions, anonymous access, editing saved project queries and plugin-defined forms.

### Project overview and activity

The standalone SQLite service accepts authenticated HTTPS requests with `REDMINE_PYTHON_CORE_OVERVIEW_MODE` for `/projects/:id` and `REDMINE_PYTHON_CORE_ACTIVITY_MODE` for `/activity` and `/projects/:id/activity`. Each switch defaults to `off`. Choose `oauth` or `oauth+api-key` for the intended credentials. OAuth requires `view_project` and the relevant module scopes. Module links also depend on their own page switches. Overview panels include role-visible fields, members, subprojects, news, issue counts and time totals. Time totals require permission to view everyone's entries.

Activity supports the eight built-in event types, including issue notes, status changes and file uploads. Use `from=YYYY-MM-DD` for the last day of a window, `with_subprojects=0` to exclude descendants, `user_id` for an active visible author and `show_news=1` or other type filters. The SQLite window uses stored dates and the page groups events in the user's time zone. HTML lists the latest 256 matching events. Append `.atom` for the latest events across dates up to the configured feed limit. Send credentials in headers only. Timeline links use Redmine paths, some of which still require Rails.

Enable `REDMINE_PYTHON_CORE_PREFERENCE_WRITE_MODE` separately to bookmark projects or save the current event types. Apply filters first. GET requests never change these preferences. The forms require the same HTTPS origin and a current revision of the caller's preferences. A conflicting update returns 409. Keep session login, anonymous views, URL feed keys and plugin event providers on Rails.

### Project forums in HTML

For local login, see [browser forums](#browser-news-documents-and-forums).

On a plugin-free SQLite or [server copy](#direct-news-documents-and-forums), set `REDMINE_PYTHON_CORE_FORUM_MODE` to the required HTTPS authentication mode. Use `/projects/{project}/boards` for the forum tree, `/projects/{project}/boards/{id}` for topics and `/boards/{board}/topics/{id}` for messages. A single forum opens directly. Topic pages accept `page` or a reply ID in `r`. Board sorting supports `created_on`, `updated_on` and `replies`, with pinned topics first.

Enable `REDMINE_PYTHON_CORE_FORUM_WRITE_MODE` for same-origin forms. Forum management at `/projects/{project}/settings/boards` requires `manage_boards`. Authors need the relevant own-message grant or moderator permission to edit or delete. Moving a message moves its thread within the same project. A locked topic cannot receive replies. The editor supports quotes, a separate preview, and optional multipart files through the configured attachment write mode and bound storage. Downloads require the download mode. Each submitted text field is limited to 32 KiB. Boards and bulk operations use the standalone row limits. A topic exceeding the revision budget of 2,048 rows or 8 MiB of text per input set remains readable in pages. Use Rails for changes to such topics.

Initialize the forum notification queue before enabling `message_posted`. Use the [server worker](#direct-news-documents-and-forums) for PostgreSQL and MySQL. For SQLite, run one delivery at a time through the local SMTP relay.

```sh
python3 tools/python_core_forum_mail.py init "$REDMINE_PYTHON_CORE_SQLITE_DB"
python3 tools/python_core_forum_mail.py deliver-next "$REDMINE_PYTHON_CORE_SQLITE_DB" --smtp-port 2525
```

Posting subscribes the author to the topic. Delivery rechecks membership, topic and forum watchers, email preferences, address and current post ownership. HTML email escapes the message source. Rails retains anonymous and Atom access, plugin callbacks, partial quote scripts and management of other users' subscriptions. Test both membership changes and stale forms before enabling a project.

### News and documents in HTML

For local login, see [browser news and documents](#browser-news-documents-and-forums).

On a standalone SQLite or [server copy](#direct-news-documents-and-forums), enable `REDMINE_PYTHON_CORE_NEWS_MODE` or `REDMINE_PYTHON_CORE_DOCUMENT_MODE` for the required HTTPS credential type. Open `/news`, `/projects/{project}/news`, `/projects/{project}/documents`, `/news/{id}` or `/documents/{id}`. The news list supports `page` and `limit`. Documents group by category, date, title or the author of the latest attachment. The global news creation link opens a project chooser.

Enable the corresponding `NEWS_WRITE_MODE` or `DOCUMENT_WRITE_MODE` under the same prefix for record forms. The separate `NEWS_COMMENT_MODE` controls comments. Each form requires the same HTTPS origin and a current revision. The comment and attachment forms use `?form=1` to preserve the existing API paths. The standalone editor covers supported document custom fields and uses the API validation limits, including 8 KiB per submitted text value.

Save a record before adding files. Enable `ATTACHMENT_WRITE_MODE` and configure the bound file store. News uploads require news write access, while document uploads use `DOCUMENT_ATTACHMENT_MODE`. Each submission accepts up to 32 files and 64 MiB total, subject to the site limits. Use `DOWNLOAD_MODE` for file links. The attachment API handles individual removals. Check [notifications](#news-and-document-notifications) and [webhooks](#news-webhooks) before enabling writes. Keep Rails for anonymous document pages, plugin callbacks and unsupported field formats.

Choose **Preview** on a news or comment form to view formatted text in a separate tab without saving. The original draft stays open. The standalone endpoint accepts same-origin HTTPS POSTs to `/news/preview?project_id={number}`. Include `id` for an existing article. Submit the current `revision` with `news[description]` or `comment[comments]`. Header clients may also use `text` for articles. Local forms add a separate preview token bound to the action and revision. The server checks permission to edit or comment again and returns 409 for a stale draft.

### Project and version files in HTML

Enable `REDMINE_PYTHON_CORE_FILE_MODE` for authenticated reads at `/projects/:key/files`. Compare project and version groups and the filename, creation date, size and download count sorts with the JSON list. Enable `REDMINE_PYTHON_CORE_DOWNLOAD_MODE` and configure storage for download links. Version pages show files only with the owner's file permissions and project visibility. Wiki page images are resolved separately.

Enable both file writes and attachment writes for the same credential type on an initialized disposable storage copy. File managers can follow **Add release files** from a version or open `/projects/:key/files/new`, select a local version or the project, and submit up to 32 files in one same-origin multipart form. The combined limit is 64 MiB and site limits still apply to each file. Check the stored bytes, binding, duplicate content, notification queue and rollback. Deletion requires a fresh file revision and confirmation on the project files page. Reload after a conflict. Keep the existing storage cleanup worker enabled.

### Custom fields, enumerations and project activities

On a disposable plugin-free SQLite or [server copy](#direct-custom-fields-and-enumerations) behind a trusted HTTPS gateway, enable `REDMINE_PYTHON_CORE_FIELD_ADMIN_MODE` for HTML reads and `REDMINE_PYTHON_CORE_FIELD_ADMIN_WRITE_MODE` separately for same-origin writes. Each defaults to `off` and accepts `oauth` or `oauth+api-key`. The JSON and XML switches remain independent.

- Administrators can define and copy built-in fields at `/custom_fields`, set roles, trackers and projects, manage list defaults, and edit enumeration choices. Saved formats are immutable. Confirming a switch to single values retains the highest custom value ID per record. Review replacements before deleting a choice or a field.
- Use `/enumerations` for shared priorities, document categories and time activities. Reassign linked records to a different item of the same type before deletion.
- At `/projects/{key}/settings/activities`, administrators and members with `manage_project_activities` can override shared activities or reset project activities. Changes require active time tracking. A reset moves time entries back to their parent activities.
- Reload after revision conflicts. The standalone editor supports bounded built-in settings and YAML string lists. Keep Ruby regular expressions, plugin-defined formats and attachment storage operations on Rails. Check stored rows and rendered forms before enabling a deployment.

### Workflow, tracker and issue status administration

On a disposable plugin-free SQLite copy or a [configured server copy](#direct-role-and-workflow-administration), set `REDMINE_PYTHON_CORE_WORKFLOW_MODE` to `oauth` or `oauth+api-key` behind a trusted HTTPS gateway. Administrators need the OAuth `admin` scope or an enabled administrator API key. Both modes default to `off`. Set `REDMINE_PYTHON_CORE_WORKFLOW_WRITE_MODE` separately to allow same-origin form submissions. Reload after a revision conflict.

- Start at `/workflows` or follow the link from the enabled roles directory. Select roles, trackers and used or all statuses in `/workflows/edit` and `/workflows/permissions`. Mixed cells default to no change. Confirming a copy replaces both rule types on the selected targets.
- Manage ordering, default status, project links and fields in `/trackers` and `/trackers/fields`. Use `/issue_statuses` for closure and status-based done ratios. Applying percentages changes existing issues and their lock versions. Reload and confirm again if any affected issue changed. Remove board limits before deleting an unused status.
- Forms accept up to 768 KiB and 18,000 parameters. Matrices are bounded to 8,192 cells and 65,536 expanded cells. The snapshot supports up to 256 roles, trackers, statuses and issue custom fields each, and 65,536 stored workflow rows. Keep larger installations and plugin hooks on Rails.

### Project settings and role administration

Use a trusted HTTPS gateway on a disposable, plugin-free SQLite copy. Configured server copies also support [project settings](#direct-project-settings) and [role pages](#direct-role-and-workflow-administration). Each mode below accepts `oauth` or `oauth+api-key` and defaults to `off`. Use matching credentials for reads and writes. The forms require the current revision and a same-origin submission. Reload on a 409 response.

- Enable `REDMINE_PYTHON_CORE_PROJECT_MODE` for project information at `/projects/{key}/settings/info`. Enable `REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE` to edit an active project with `edit_project`. Separate permissions control public visibility, module selection, parent changes and member inheritance. The Issues tab at `/projects/{key}/settings/issues` requires issue tracking. It covers trackers, optional issue custom fields, the default version, public issue queries and the default assignee. Keep unsupported custom field formats and other tabs on Rails.
- Enable `REDMINE_PYTHON_CORE_ROLE_MODE` for administrator HTML at `/roles` and the report at `/roles/permissions`. OAuth administrators need the `admin` scope. Use `/roles/permissions.csv` with optional repeated `ids[]` and `encoding` parameters. The interactive matrix compares up to 32 roles at once.
- Add `REDMINE_PYTHON_CORE_ROLE_WRITE_MODE` for creation, copy, order, visibility, delegated management, tracker restrictions, confirmed removal and matrix updates. Select the workflow source separately on creation. Existing member grants and built-in roles prevent deletion. The matrix updates only submitted roles. Check the effect on existing members before granting access.

Run `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_role_admin/` after changing access control definitions. Compare built-in eligibility, order, translations and CSV bytes against Rails. Keep permission changes on Rails in installations with plugin-defined grants.

### Member administration and CSV

Enable `REDMINE_PYTHON_CORE_MEMBERSHIP_MODE` behind a trusted HTTPS gateway with a configured credential. Project managers can open `/projects/{key}/settings/members` or `/projects/{key}/settings?tab=members` on active projects. For CSV, use `/projects/{key}/memberships.csv` with `view_members` and an optional `encoding`. The export includes one row per role with localized labels and the project's identifier in the filename. Membership lists and exports are bounded to 2,048 members and 2,048 grants. Larger projects should stay on Rails.

Enable the membership write mode below to add visible users and groups, edit manageable roles and confirm removals. Search and pagination work without JavaScript. The autocomplete URL returns standalone HTML. Inherited and restricted roles are protected. Submissions require a same-origin form and the current revision. Reload after a 409 response.

For individual accounts, also enable `REDMINE_PYTHON_CORE_USER_INDEX_MODE` and open `/users/{id}/edit?tab=memberships` as an administrator. Closed projects are read-only. Selected notification flags remain on the account and survive role updates. The user write mode and membership write mode are both required to change assignments. Compare grants and CSV bytes with `bundle exec rails test test/integration/api_test/python_core_test.rb -i /native_member_admin/`.

### Project membership writes

Set `REDMINE_PYTHON_CORE_MEMBERSHIP_WRITE_MODE` to `oauth` or `oauth+api-key` on a disposable, plugin-free SQLite database. The default is `off`, independent of membership reads. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes). Send UTF-8 JSON, XML rooted at `membership` or URL-encoded fields. Supply Content-Length, stay within 8 KiB and omit query strings.

- POST to `/projects/{id-or-identifier}/memberships.json` or `.xml` with a body such as `{"membership":{"user_id":7,"role_ids":[2,3]}}`. Use a group ID in the same field or `user_ids` for a batch. A 201 response contains the first membership and an absolute `Location`. Append a format suffix for API requests.
- PUT or PATCH `/memberships/{id}.json` or `.xml` with `role_ids` to replace the editable roles. The principal stays the same. Inherited roles and roles outside the caller's management rights are preserved. Success returns 204.
- DELETE the detail with an empty body. Success returns 204. Any inherited or unmanaged role prevents deletion and returns 422.

The caller needs an active project, a member role with `manage_members` and the corresponding OAuth scope when using OAuth. Only administrators with the appropriate credentials can override role restrictions. OAuth administrators need the `admin` scope.

Compare individual `member_roles.inherited_from` values after group and parent project changes. Users who join a group later can inherit a role from the group in a child project as well as through the parent. Removal follows each source separately. Removing the last role clears matching project and category defaults. Existing mail preferences stay intact.

Python validates the entire batch before creating memberships. It also preserves the original membership when an edit would leave no roles. In the Rails comparison, an invalid final role returned 422 after deleting the membership. Python returns 422 without that deletion. Limit each input list to 256 IDs. More than 2,048 grant changes or inconsistent inheritance links during removal cause rollback and a 503 response. Keep larger operations, plugins and production writes on Rails.

### Group administration in the browser

Enable `REDMINE_PYTHON_CORE_GROUP_MODE` for the standalone group pages. Use a trusted HTTPS gateway that supplies the configured credentials. The administrator directory at `/groups` supports name filtering, pagination, user counts and both built-in groups. Group profiles at `/groups/{id}` apply principal visibility to the group and each user. Only visible group custom fields appear there. Anonymous reads follow the site's public access policy.

Enable `REDMINE_PYTHON_CORE_GROUP_WRITE_MODE` for the same credential to create, change and delete ordinary groups. The **General** tab exposes supported group custom fields to administrators, including private values, and allows a two-factor requirement when the site policy permits it. Use **Users** to find active accounts by name, login or email. Review the selected logins before removing access. Group deletion and user removal require the localized confirmation word shown on the form. Removing a member preserves direct grants and grants from other groups.

Enable `REDMINE_PYTHON_CORE_MEMBERSHIP_MODE` to see the **Projects** tab and `REDMINE_PYTHON_CORE_MEMBERSHIP_WRITE_MODE` to assign roles on active projects. Choose **Add projects or roles** to extend existing assignments across several projects. Edit inherited roles at their source. Built-in groups support project assignments only. Forms require same-origin requests and the current revision. A 409 response means the group changed while the form was open. Reload it before retrying. These pages use the standalone credential and transaction checks on plugin-free SQLite, PostgreSQL and MySQL. Rails continues to serve the default browser session and plugin routes.

### Group writes

Set `REDMINE_PYTHON_CORE_GROUP_WRITE_MODE` to `oauth` or `oauth+api-key` on disposable, plugin-free SQLite. The default is `off`, independent of group reads. Require an active administrator and the `admin` scope for OAuth. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes). Send UTF-8 JSON, XML or URL-encoded fields with an explicit Content-Length up to 8 KiB. All routes below also support `.xml`.

- POST to `/groups.json` with `{"group":{"name":"Release team","user_ids":[2,3]}}`. A 201 response contains the group and an absolute `Location`. Append the format suffix for API requests.
- PUT or PATCH `/groups/{id}.json` to edit the name, `twofa_required`, custom values or users. Supplying `user_ids` replaces the entire list. Omitting it preserves existing users. A missing user during replacement returns 404. Invalid names return 422.
- POST to `/groups/{id}/users.json` with `{"user_id":7}` or `{"user_ids":[7,8]}`. DELETE on the same path accepts either body or a query such as `?user_ids[]=7&user_ids[]=8`. The legacy DELETE path `/groups/{id}/users/{user_id}.json` accepts an empty body. These operations change matching users only. No eligible additions return 422 and no matching removals return 404.
- DELETE `/groups/{id}.json` with an empty body. Check affected issue assignments, watchers, category and project defaults, custom values and inherited roles. Other groups and direct assignments can grant the same role independently.

Successful changes to existing groups return 204. Built-in groups remain unchanged on edit or deletion and their user routes return 403. Compare group custom fields with values stored under `Principal`. Hidden fields stay out of the API response. Check both direct and inherited group memberships when a user joins after a subproject is created.

Limit submitted arrays to 256 IDs. Use incremental changes for large groups. Replacing more than 2,048 existing links or changing more than 2,048 role grants in one transaction returns 503. Keep production writes, plugin callbacks, attachment field edits and Ruby regular expressions on Rails.

### Project writes

Set `REDMINE_PYTHON_CORE_PROJECT_WRITE_MODE` to `oauth` or `oauth+api-key` on a disposable, plugin-free SQLite copy. It defaults to `off` independently of project reads. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes). Use UTF-8 JSON, XML or URL-encoded fields with an explicit Content-Length up to 8 KiB. Omit query parameters. All routes accept either `.json` or `.xml`.

- POST to `/projects.json` with `{"project":{"name":"Release","identifier":"release"}}`. Expect 201, a project and an absolute `Location`. Root creation requires `add_project`. For a child, supply `parent_id` and grant `add_subprojects` on the active parent. Check the creator's membership, tracker defaults, custom values and Wiki start page.
- PUT or PATCH `/projects/{id-or-identifier}.json` with `edit_project` on an active project. The identifier remains fixed. Use `parent_id` to move the subtree. Compare nested positions, inherited roles and journals for issues that lose access to shared versions. Changes to publicity, module selection and member inheritance require their respective permissions and OAuth scopes. Invalid names, identifiers and parent choices return 422.
- POST or PUT an empty body to `/projects/{id-or-identifier}/close.json` or `reopen.json` with `close_project`. These actions include descendants. Administrators can use `archive.json` and `unarchive.json`. Archiving fails if outside issues reference versions in the subtree. Unarchiving restores archived ancestors and preserves a closed ancestor's restriction.

Successful updates and actions return 204. Keep production traffic, watched module removal, attachment field edits and Ruby validation expressions on Rails. The standalone writer accepts at most 2,048 projects in a consistent nested set and 256 entries per submitted association list. Use visible shared versions, assignable members and public issue queries for new defaults. Initialize the [version notification queues](#project-version-writes) before moving projects with shared versions. Verify the new memberships and issue visibility before delivering the queued events.

#### Optional deletion queue

On a disposable copy only, run `python3 tools/python_core_project_jobs.py init "$DATABASE"` with an absolute canonical SQLite path. Run it again when upgrading the original queue. It creates or upgrades `python_project_deletions` and adds `python_project_notifications`. Old pending jobs remain limited to empty project trees. Keep this copy separate from Rails workers and protect the database like the original Redmine data. The queues include project names, recipient addresses and the request peer IP when available.

For optional SQLite HTML deletion, enable `REDMINE_PYTHON_CORE_PROJECT_DELETE_MODE` and project writes for the same credentials. The HTML switch defaults to `off` and leaves SQLite API deletion unchanged. [Direct server REST deletion](#direct-issue-copies-and-deletions) requires both switches. Use a trusted HTTPS gateway that rate limits attempts and excludes request bodies and credentials from logs. Use disposable local accounts with a current password. Expired passwords and required changes block the form. External authentication and session-based sudo remain on Rails.

Open **Delete** from the administrator list or **Delete project** on a visible leaf with `delete_project`. Review `/projects/:key/destroy`, type the project identifier and enter the current password. Administrators can also select multiple projects on the current list page and review `/projects/bulk_destroy`. Enter `Yes` and the password to confirm. Each submission checks the origin, actor, project hierarchy and content again. A 409 requires a fresh review. A redirect only confirms scheduling.

Run the queue upgrade before using bulk deletion. Nested selections collapse into their selected ancestor. The worker processes the entire batch in one transaction, including shared references, and queues a notice for each independent root. The limits below apply to the combined selection.

1. Send an empty DELETE to `/projects/{id-or-identifier}.json`. Administrators can schedule a tree. Members need `delete_project` on a leaf. A 204 means the tree is marked for deletion (status 10) and the job has been recorded.
2. Run `python3 tools/python_core_project_jobs.py run-next "$DATABASE"` to process the oldest pending job. The worker rechecks the active account, permissions, tree identity and a digest of the affected records. It deletes the verified rows, clears references to removed versions in surviving projects and issues, closes the tree gap and queues success notices in the same transaction.
3. Check `completed_on` and `outcome` in `python_project_deletions` and inspect the remaining tree. A failed preflight check or a failure recording the outcome leaves the oldest job pending and blocks later jobs. Investigate the cause or restore the disposable copy. Do not edit the stored digest to force a retry.

A database constraint or incomplete row change during removal rolls back the entire batch, including file cleanup requests. The worker exits with an error after committing `mail_destroy_project_failed` and the associated notifications. Affected projects retain status 10. The failed attempt is complete and other jobs can proceed. Inspect the failure before scheduling another attempt.

To retry a failed removal, use `python3 tools/python_core_project_jobs.py retry-failed "$DATABASE" --job-id 42`. Replace 42 with the latest failed job ID for any root in that batch. Supply the same `--files` directory if applicable. The command checks the original actor, permissions, tree, status and affected records under a write lock. It preserves prior notices and queues one new attempt for all roots. Run `run-next` to process pending attempts in order. An older attempt, a changed selection or a legacy job without a content digest cannot be retried this way.

Rails resolves deletion webhook subscriptions after the project links are gone. The Python worker removes those links and skips pending deliveries for deleted projects in the same transaction. It preserves other projects' subscriptions, completed deliveries and in-flight claims. Reconcile uncertain sends separately.

The worker supports up to 256 projects and 32,768 related rows per job, subject to the SQLite limits above. It handles memberships, issues and journals, time entries, versions, custom values, queries, wiki history, news, documents, forums and local repository metadata. Check surviving shared-version references and unrelated projects when comparing with Rails. For Redmine attachments, follow the [physical cleanup instructions](#physical-cleanup). Keep Active Storage blobs, cross-project task trees, Git host records, sprint event history and plugin callbacks on Rails. Unsupported dependencies return 503 before scheduling or block the worker if added later.

#### Project deletion notifications

Use a local test SMTP receiver that cannot forward mail. Run `python3 tools/python_core_project_jobs.py deliver-next "$DATABASE" --smtp-port 1025` with its port. The command processes one eligible address through `127.0.0.1`. It checks the active actor and the default or notification-enabled address again before sending. It uses the bundled locale labels, site mail settings and the direct peer address. The date uses ISO 8601. Compare both success and failure notifications before enabling delivery. Keep production delivery and custom mail layouts on Rails.

Inspect `state`, `message_id` and `sent_on` in `python_project_notifications`. An ineligible address becomes `skipped`. A connection failure or explicit rejection returns the message to `pending`. A relay acknowledgement sets `sent` and records its time. This confirms relay acceptance only. A disconnect during submission or an interrupted worker can leave `sending`. Check that message ID at the relay before considering a manual retry. The worker never retries an uncertain submission automatically.

### News and document writes

On a disposable, plugin-free SQLite or [server copy](#direct-news-documents-and-forums), set `REDMINE_PYTHON_CORE_NEWS_WRITE_MODE` or `REDMINE_PYTHON_CORE_DOCUMENT_WRITE_MODE` to `oauth` or `oauth+api-key`. Both default to `off` independently of read access. Follow the [watcher transport and SQLite requirements](#issue-watcher-writes). Use UTF-8 JSON, XML or URL-encoded fields and an explicit Content-Length up to 8 KiB. All paths accept either `.json` or `.xml`. The project must be active with the corresponding module enabled.

| Operation | Path | Required permission | Success |
| --- | --- | --- | --- |
| POST | `/projects/{key}/news.json` or `/news.json?project_id={key}` | `manage_news` | 204 |
| PUT, PATCH, DELETE | `/news/{id}.json` | `manage_news` | 204 |
| POST | `/projects/{key}/documents.json` | `add_documents` | 201 with the document and an absolute Location |
| PUT, PATCH | `/documents/{id}.json` | `edit_documents` | 204 |
| DELETE | `/documents/{id}.json` | `delete_documents` | 204 |

Use a project ID or identifier for `{key}`. Send an empty body for DELETE. News requires a member with the permission or an administrator. Create news with `{"news":{"title":"Release","description":"Ready for review"}}` and check the author's watcher row. Editing preserves comments. Deletion removes the news, its watchers, direct reactions and comments. As in Rails, bulk comment deletion leaves reactions to the comments in place.

Create a document with `{"document":{"title":"Guide","category_id":1}}`. Omit the category only when a default exists. Compare custom values and the response timestamp, which uses the last attachment time when available. Add `?include=attachments` to document creation to include attachment metadata.

For staged files, pass an `uploads` array inside the record or a single top-level `attachments` collection. Use the token from a [binary upload](#binary-uploads-and-attachment-writes) on the same test copy. Only the uploader can claim an unbound attachment. A repeated, unavailable or disallowed file returns 422 without saving the record. Verify the record, watcher, custom values and attachment links together after a failed request. Run `bundle exec rails test test/integration/api_test/python_core_test.rb -i '/content_write|content_OAuth/'` with the test SQLite database to compare responses and stored rows.

For local sessions and multipart forms, see [browser news and documents](#browser-news-documents-and-forums). Initialize the [news webhook queue](#news-webhooks) before testing news writes with webhooks enabled. Deleting a record with linked files or creating one with uploads and notifications requires [initialized attachment writes](#binary-uploads-and-attachment-writes) for the same credential type.

#### News comments

On a disposable plugin-free SQLite or [server copy](#direct-news-documents-and-forums), set `REDMINE_PYTHON_CORE_NEWS_COMMENT_MODE` to `oauth` or `oauth+api-key` and restart. This independent mode defaults to `off`. It adapts the two Rails browser actions to API credentials. Browser sessions and the HTML destination of each redirect still use Rails. Follow the [watcher transport requirements](#issue-watcher-writes).

If `news_comment_added` is enabled, stop older workers and run the [mail initializer](#news-and-document-notifications) even on an existing queue. It adds nullable `comment_id` and `comment_stamp` columns in place and retains pending and in-flight rows. Use the updated worker to drain comment notifications before rolling back. An older worker cannot distinguish a reply from an article notification.

| Method | Path | Permission |
| --- | --- | --- |
| POST | `/news/{id}/comments` | `comment_news` |
| DELETE | `/news/{id}/comments/{comment_id}` | `manage_news` |

Use the exact paths without query parameters or format suffixes. The project must be active with News enabled. OAuth requires the corresponding scope. A public project's nonmember role can allow comments. Deletion requires a member with the grant or an administrator.

Post a UTF-8 form field `comment[comments]`, JSON such as `{"comment":{"comments":"Ready for review"}}` or equivalent XML within the 8 KiB request limit. The caller supplies the identity through authentication. A blank comment redirects without changing the article. Send an empty body for DELETE. A comment from a different article returns 404. Both successful operations return 302 to `/news/{id}` with `Cache-Control: no-store`.

Verify the author, text and order using `GET /news/{id}.json?include=comments` with read access. Compare the counter and reactions before and after deletion. Comment changes update the counter directly without emitting a news update webhook. The comment, counter and any queued mail commit together. Missing queue columns when mail is required cause a 503 and rollback.

#### News webhooks

Use a disposable plugin-free SQLite copy, a controlled receiver and test credentials. These are outbound Redmine events. Git host deliveries use the [Git synchronization workflow](#git-synchronization-contract). Keep Rails and the standalone service in the same system time zone for matching update and deletion timestamps.

1. Run `python3 tools/python_core_webhooks.py init "$DATABASE"` before enabling news writes on a copy with `webhooks_enabled` set to `1`. Repeat initialization safely. Initialize the [mail queue](#news-and-document-notifications) separately if needed.
2. Configure existing Redmine subscriptions for `news.created`, `news.updated` and `news.deleted`. The active owner must be able to view news and use webhooks in that project. The core stores each event body in `python_webhook_deliveries` in the same transaction as the write. Protect database copies because historical bodies include deleted content. A missing queue or an oversized batch returns 503 and rolls back the write. Limits are 256 active project hooks, 60 KiB per encoded payload and 8 MiB total per write.
3. Create an operator-controlled JSON file outside the checkout. List approved origins without paths, credentials or trailing slashes. Copy the installation's webhook blocklist and any approved internal networks into the corresponding arrays. Review them before running the worker. The worker does not load the Rails configuration.

```json
{
  "origins": ["https://receiver.example"],
  "blocklist": ["*.blocked.example", "192.0.2.0/24"],
  "allowed_internal_networks": []
}
```

Run one POSIX worker at a time to preserve delivery order. Substitute a test receiver you control and set `POLICY` to the file path.

```sh
python3 tools/python_core_webhooks.py deliver-next "$DATABASE" --policy "$POLICY"
```

Each invocation claims at most one pending row. Repeat after `sent` or `skipped` until `empty`. A disabled subscription, inactive project, changed owner or URL, or lost access causes a skip. The worker uses the current secret for `X-Redmine-Signature-256` when configured. It checks all resolved addresses, tries up to four distinct addresses before sending and verifies HTTPS against the original host. It uses a 30-second delivery alarm, ignores proxy settings and never follows redirects.

A rejected destination, connection failure or non-2xx response yields `failed`. A lost response can leave `uncertain` and an interrupted process can leave `sending`. No such row is automatically replayed. Check receiver records before deciding whether another delivery is needed. Stop the worker and route writes back to Rails to disable the trial. Preserve pending rows for reconciliation.

Run `bundle exec rails test test/integration/api_test/python_core_test.rb -i /content_webhooks/` with SQLite to compare the exact Rails job payloads and stored data. When testing a temporary event, use `WebhookPayload.register_model` and restore the original event list in `ensure`. Calling `acts_as_webhookable` again on a shared model duplicates commit callbacks in later tests. Other models and project-wide deletion callbacks remain separate migration work.

#### News and document notifications

For PostgreSQL and MySQL, use the [server queue commands](#direct-news-documents-and-forums) instead of the SQLite commands below.

Use a disposable, plugin-free SQLite database with test addresses and a local SMTP capture service. Before enabling writes with `news_added`, `news_comment_added` or `document_added` in Redmine's notification settings, run the following command. It is safe to repeat.

```sh
python3 tools/python_core_content_mail.py init "$DATABASE"
```

Creation queues messages in `python_content_notifications` in the same transaction as the record, watcher and upload changes. A missing queue when mail is required returns 503 and rolls back the write. Ordinary edits do not trigger creation mail. Protect the database and backups because the queue contains addresses.

To add files to an existing document, set `REDMINE_PYTHON_CORE_DOCUMENT_ATTACHMENT_MODE` to `oauth` or `oauth+api-key` and restart. The default is `off`. This independent credential-based adaptation of the Rails browser action accepts only `POST /documents/{id}/add_attachment` without a suffix or query. Use staged tokens from the same uploader and initialized file store. Send JSON such as `{"attachments":[{"token":"..."}]}` or indexed form fields such as `attachments[0][token]`. A non-admin needs `add_documents` or `edit_documents` on the active project with Documents enabled. The OAuth scope must match a granted permission. Success redirects to the document with 302 and queues an attachment summary when `document_added` is enabled.

New articles notify subscribed members and direct or group watchers of the News module. Replies use the article's own watchers and subscribed members. Each reply references the original news message and has its own comment message ID. A comment removed before the worker claims its message is skipped. Documents use project mail preferences. The queue checks up to 256 candidate addresses, applies self-notification preferences and requires view permission. Delivery rechecks the event, project, author, recipient, address, visibility and record identity. It skips stale entries and checks the saved file list for document attachment notices.

```sh
python3 tools/python_core_content_mail.py deliver-next "$DATABASE" --smtp-port 2525
```

Each invocation sends at most one message to the relay on `127.0.0.1`. Repeat until `Empty`. A connection failure or explicit SMTP rejection returns the row to `pending`. If the relay may have accepted a message, the row stays in `sending`. Check the relay's records before any manual retry to avoid duplicates.

Run `bundle exec rails test test/integration/api_test/python_core_test.rb -i /content_notices/` with SQLite. Compare stored rows, redirects, recipients, subjects, nonblank text lines and news threading headers. HTML uses simplified escaped markup. Labels fall back to English and file size units use English.

### Binary uploads and attachment writes

Use a disposable, plugin-free SQLite copy and a separate writable copy of its Redmine files. The application account must own both. Use a private POSIX directory (mode 0700) outside the web root. Use canonical absolute paths. Only one database may use the directory. Keep other processes, including Rails workers, from modifying the tree during these tests.

1. Set `DATABASE` to the database path and `REDMINE_PYTHON_CORE_FILES` to the attachment root. Run `python3 tools/python_core_storage.py init "$DATABASE" "$REDMINE_PYTHON_CORE_FILES"`. This pairs the paths and filesystem identities in `python_attachment_storage` with a private `.python-attachment-storage` marker and creates the removal queue. Repeating initialization for the same pair is safe. Start from fresh, matching copies if either identity changes.
2. Set `REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE` to `oauth` or `oauth+api-key` and restart the standalone service. It defaults to `off`. Enable authenticated metadata reads separately. Follow the [watcher transport requirements](#issue-watcher-writes).
3. POST raw bytes to `/uploads.json?filename=guide.txt` or `/uploads.xml` with `Content-Type: application/octet-stream` and an explicit Content-Length. The optional query parameters are `filename` and `content_type`. The service checks global upload permission before receiving the body and again at commit. The installation size and extension settings apply. A request may contain zero bytes. Two uploads per process can receive up to 64 MiB each in memory, with a 60-second timeout. Send larger files, chunked or multipart requests and unusual MIME mappings to Rails.
4. Expect 201 with `upload.id` and `upload.token`. Compare the SHA-256 digest and stored bytes, including for duplicate content. Use the token in a [news or document write](#news-and-document-writes) or [project file request](#project-file-creation). Keep tokens private. To rename a file or update metadata, PUT or PATCH `/attachments/{id}.json` or `.xml` with an `attachment` object containing `filename`, `content_type` or `description`. The 8 KiB metadata limit applies. Success returns 204.
5. DELETE the attachment detail with an empty body. An unbound file requires its author and upload permission. Bound records require the relevant project and container permissions. For issue attachments, initialize the [issue update mail and webhook queues](#issue-updates) and run their workers. The attachment switch works independently of the issue update switch. Keep plugin containers, attachment custom fields, Active Storage, anonymous downloads and thumbnails on Rails.

Renaming an issue attachment or changing its description leaves the issue history and queues unchanged. Direct deletion records the current filename as the old value in a public journal detail and applies automatic watch preferences. It preserves the issue timestamp and lock version. The `issue_updated` mail setting and visible `issue.updated` subscriptions apply. The `issue_attachment_added` setting alone sends no removal mail. A queue failure rolls back the deletion, journal, watchers and file cleanup job together. Store the same fractional precision for all issue journal timestamps so additions and removals in the same second stay in order.

Run `bundle exec rails test test/integration/api_test/python_core_test.rb -i /issue_attachment/` on SQLite. Compare each response, attachment metadata, issue state, watcher and journal rows, file digests, mail recipients and subjects, and webhook job arguments. Use a private directory for generated files.

#### Physical cleanup

When deleting owners, enable `REDMINE_PYTHON_CORE_ATTACHMENT_WRITE_MODE` for the same credential as the owner writer and initialize private storage if any files are present. This applies to attachment fields on projects, issues, time entries, documents, versions, users, groups and enumerations. Check both the field type and the attachment's `CustomValue` container. Missing or conflicting references block deletion. Time entries detached from an issue or moved to another issue retain their files. A transaction can remove at most 2,048 attachments across all selected owners. Keep [issue attachment edits](#issue-attachment-fields) within the single-issue workflow. Other attachment field edits and deletion of attachment field definitions require Rails.

Use Redmine disk names with SHA-256 file digests and regular single-link files at the root or in `YYYY/MM` directories. Keep legacy digests and files larger than 64 MiB on Rails. Shared disk names retain the file until the last reference is removed. When deleting news, documents, versions or projects, enable both the parent writer and the attachment writer for the credential. A project job can verify up to 2,048 attachments with 64 MiB of distinct file content, within the SQLite time budget. Run the [project worker](#optional-deletion-queue) with `--files "$REDMINE_PYTHON_CORE_FILES"` for those projects.

A 204 confirms the database change. The transaction records pending physical removal in `python_attachment_removals`. After commit the service checks for remaining references and verifies file identity and bytes again. If cleanup fails, inspect the queue and the paired storage. Run `python3 tools/python_core_storage.py clean-next "$DATABASE" "$REDMINE_PYTHON_CORE_FILES"` to retry the oldest item. Stop on unexpected changes and restore the matching test copy. Never force removal of a replaced file. A process crash between file creation and database commit can leave an unreferenced upload. Check both copies before discarding test storage. Disable the write mode and restart the service to stop new attachment mutations.

Compare the lifecycle using `bundle exec rails test test/integration/api_test/python_core_test.rb -i '/binary_upload/'` with SQLite. Check stored names, response bytes, metadata, duplicate reuse and the final on-disk file count.

### Project file creation

Initialize the [paired SQLite and file copies](#binary-uploads-and-attachment-writes) before enabling this route. Run the same storage initialization command again on an existing pair to create the file notification queue. Set `REDMINE_PYTHON_CORE_FILE_WRITE_MODE` to `oauth` or `oauth+api-key` and restart the standalone service. It defaults to `off`. File listing, binary uploads and downloads have independent switches. Require HTTPS, an active project with Files enabled and `manage_files` permission.

POST to `/projects/{id-or-identifier}/files.json` or `.xml` with a staged upload owned by the caller. The request accepts a JSON `file` object, an XML `<file>` root or URL-encoded `file[token]` fields. Supply the token from the upload response privately. The optional fields are `filename`, `content_type`, `description` and `version_id`. Omit the version to attach the file to the project. A version must belong to the project even when the caller can view shared versions.

For a batch, use a top-level JSON `attachments` array or indexed fields such as `attachments[0][token]`. Supply a common `version_id` once in the body or query. Keep the request within 8 KiB and distinct file data within 64 MiB. The service verifies all disk files and commits the attachment changes and any queued mail together. A successful request returns 204. A missing or already bound token in a well-formed single-file request returns 404, matching the observed Rails response. Malformed JSON, ambiguous versions and duplicate tokens return 400. Python rejects mixed valid and invalid batches as a unit. Rails can save only the valid entries. Keep multipart forms and plugin callbacks on Rails.

#### File notifications

When `file_added` is enabled, active members who receive project mail and can view files qualify. The queue stores one record per eligible address and batch, up to 256 addresses. It respects the author's self-notification preference. The worker rechecks recipients, permissions, event settings, project and version ownership, and attachment identity. Changed or removed targets are marked `skipped`. Keep the database private because it contains addresses and file metadata.

Use a local test SMTP sink on 127.0.0.1. Run `python3 tools/python_core_file_mail.py "$DATABASE" --smtp-port 2525` with the sink's port until it reports `Empty`. Each invocation delivers at most one message. A refused connection or explicit rejection restores `pending`. If delivery is uncertain the record remains `sending`. Check the sink and Message-ID before considering a retry. Stopping the worker and setting the file write switch to `off` before restarting the service prevents further processing and registrations.

Compare stored metadata, counters, recipients, subjects and plain text with `bundle exec rails test test/integration/api_test/python_core_test.rb -i '/file_writes/'`. Python tests also exercise Japanese labels and HTML escaping. The worker uses bundled single-line labels with English fallback and simplified HTML. Full locale, theme and mail plugin compatibility remains unverified.

### Authenticated attachment downloads

Use the [paired SQLite and file copies](#binary-uploads-and-attachment-writes) and the same HTTPS transport requirements. Set `REDMINE_PYTHON_CORE_DOWNLOAD_MODE` to `oauth` or `oauth+api-key` and restart. The default is `off`. This switch is independent of metadata reads and upload writes. The database must be writable because Redmine counts downloads and records API key use.

Send GET or HEAD to `/attachments/download/{id}` or use the exact filename URL returned in attachment metadata. Omit query parameters. An unbound upload requires its author. Bound files use the same visibility checks as attachment metadata. Permission and storage checks run even on conditional requests. Project and version counters advance on 200, 206 and 304, including HEAD. The transaction commits before transmission, so a subsequent disconnect does not undo the count.

The standalone service verifies the full SHA-256 digest and file identity before sending any bytes. It buffers only the requested interval, up to 64 MiB per transfer, and admits two transfers per process. Use the same disk layout as physical cleanup. Keep legacy digests, larger files, unusual MIME mappings and plugin traffic on Rails. PDF files with a matching media type can display inline. Responses use private, no-store caching.

A matching `If-None-Match` returns 304. The Rails test stack returns the entire body for a range request. The standalone service supports a single GET byte range, returning 206 for a valid interval and 416 for an unsatisfiable one. Multiple ranges and `If-Range` receive the full response because the service issues only a weak ETag. Compare body slices, disposition, MIME type, validators and counters with `bundle exec rails test test/integration/api_test/python_core_test.rb -i '/attachment_download/'`. Set the switch back to `off` and restart to disable the route.

### Authenticated thumbnails

Enable [authenticated downloads](#authenticated-attachment-downloads) and use the [renderer installer](#temporary-pillow-restriction) on Linux. Set `REDMINE_PYTHON_CORE_THUMBNAILS=images` for AVIF, BMP, GIF, JPEG, PNG and WebP. For PDF and PDF-compatible Illustrator files, install Poppler with `/usr/bin/pdftoppm` and use `images_and_pdf`. Restart after changing modes. The default `none` disables the preview routes.

Use GET or HEAD with the same HTTPS credential as the original download.

| Path | Response |
| --- | --- |
| `/attachments/thumbnail/{id}` | PNG using the stored thumbnail size or 100 pixels |
| `/attachments/thumbnail/{id}/{size}` | PNG with a positive size rounded up to a multiple of 50, capped at 800 pixels. Zero uses the stored default. |
| `/attachments/{id}` | HTML image or first-page view with an original download link |

The reader checks visibility and verifies the complete stored file before releasing the database snapshot. The isolated worker converts the first frame, applies orientation and avoids enlarging raster images. It accepts up to 16 million input pixels. PDF mode renders the first page. Output is PNG and can differ from Rails in encoding, color and animation. Direct preview requests share the two download slots and use private, no-store responses. Matching thumbnail validators return 304 after authorization and conversion. These preview routes do not increment download counters. Keep full attachment galleries, other document formats and plugin views on Rails.

### Authenticated project content

Enable each resource separately with `oauth` or `oauth+api-key`. All five switches default to `off` and cover GET and HEAD in JSON and XML. Follow the [account transport requirements](#authenticated-account-reads) and [project key usage rules](#authenticated-project-reads). Use the project role and OAuth scope for each operation. Administrators still need an enabled module and an active or closed project.

| Switch | Paths | Access |
| --- | --- | --- |
| `REDMINE_PYTHON_CORE_WIKI_MODE` | Project wiki index, start page, named pages, numbered revisions, [history actions](#wiki-history) and [exports](#wiki-navigation-and-exports) | Require `view_wiki_pages` and add `view_wiki_edits` for explicit revisions. An old title redirects only when the caller can view the destination project. |
| `REDMINE_PYTHON_CORE_NEWS_MODE` | `/news`, `/projects/{id-or-identifier}/news`, `/news/{id}` | Require `view_news`. Check the global grant for an unscoped list and apply project access before counting and paging. |
| `REDMINE_PYTHON_CORE_DOCUMENT_MODE` | `/projects/{id-or-identifier}/documents`, `/documents/{id}` | Require `view_documents`. Rails omits hidden document fields even for administrators. |
| `REDMINE_PYTHON_CORE_FILE_MODE` | `/projects/{id-or-identifier}/files` | Require `view_files`. Include files belonging to the project and its own versions. |
| `REDMINE_PYTHON_CORE_ATTACHMENT_MODE` | `/attachments/{id}` | Check the stored file and its container. Project and version attachments require both `view_project` and `view_files`. |

The attachment detail switch requires the matching read-only store at `REDMINE_PYTHON_CORE_FILES`. Embedded metadata uses the parent route's switch. Use separate switches for [downloads](#authenticated-attachment-downloads) and [edits](#binary-uploads-and-attachment-writes). Use [authenticated thumbnails](#authenticated-thumbnails) for supported files. Keep plugin containers on Rails.

### Authenticated time entries and saved queries

Set each switch independently to `oauth` or `oauth+api-key`. Both default to `off` and use the [account transport requirements](#authenticated-account-reads) and [project key usage rules](#authenticated-project-reads).

- `REDMINE_PYTHON_CORE_TIME_ENTRY_MODE` covers GET and HEAD on `/time_entries`, `/projects/{id-or-identifier}/time_entries` and `/time_entries/{id}` in JSON and XML.
- `REDMINE_PYTHON_CORE_QUERY_MODE` covers GET and HEAD on `/queries.json` and `/queries.xml` for all five [built-in query types](#saved-query-catalog). Administrator-only searches require an administrator account and, for OAuth, the `admin` scope. Executing a saved query uses the switch for its target resource.

Apply `view_time_entries` within active and closed projects. The same predicate limits time entry counts, pages, details and issue hour totals. Own-only access uses the worker's `user_id` because a different user can record the time. Use `user_id=me` for work performed and `author_id=me` for entries recorded by the caller. Filter the worker by group with `user.group` or by role in the entry's project with `user.role`. Both accept numeric IDs, alternatives, exclusions, `*` and `!*`. Visible entries retain the linked issue ID even without `view_issues`.

Follow Rails' separate checks for listing and applying queries. Lists include global and permitted project queries subject to ownership and sharing. Role sharing in the list requires a matching membership outside archived projects, scoped to the query's project when present. Administrators can execute other users' private queries by ID, but those queries stay out of their lists. A signed-in user receives 403 for a denied query and 404 for a missing or out-of-scope ID. Keep unsupported query types, time reports and writes on Rails.

### Members, roles and groups

Each switch defaults to `off`. Use `oauth` or `oauth+api-key` with the [account transport requirements](#authenticated-account-reads) and [project key usage rules](#authenticated-project-reads). All endpoints support GET and HEAD in JSON and XML.

| Switch | Paths | Access |
| --- | --- | --- |
| `REDMINE_PYTHON_CORE_MEMBERSHIP_MODE` | `/projects/{id-or-identifier}/memberships`, `/memberships/{id}` | Check `view_members` on the owning project before counting or listing members. A direct or inherited role grants access to a private project. Administrators can also read private projects. Archived projects return 403. |
| `REDMINE_PYTHON_CORE_ROLE_MODE` | `/roles`, `/roles/{id}` | Rails permits API reads without an administrator or project grant. Built-in role names and special group labels on memberships use the account language when supported, then the usual request and site language rules. |
| `REDMINE_PYTHON_CORE_GROUP_MODE` | `/groups`, `/groups/{id}` | Only administrators can list groups. OAuth administrators need the `admin` scope. Use `builtin=1` on the index to include both built-in groups. |

Anonymous group details follow the same visibility rules as public user profiles. For a signed-in viewer, check the viewer's roles outside archived projects, falling back to the non-member role when the viewer has no such memberships. A viewer with restricted user visibility needs a visible project containing the group. An invisible group returns 404.

Use `/groups/10.json?include=users,memberships` to request users and project associations. Project visibility for finding a group and `view_members` for listing its memberships are separate checks. A visible group can therefore have an empty membership list. Built-in groups retain their stored names and omit the users array. Ordinary groups expose visible custom fields from `Principal` values. Each list of groups, users or memberships is limited to 256 rows. Oversized results return 503 without a partial body.

### Global and project search

Use `/search.json?q=recipe` for global search or `/projects/ecookbook/search.xml?q=recipe&scope=subprojects` to include descendants. A project in the path takes precedence over the `id` parameter. Check access to that project before expanding the scope with `scope=all`. The anonymous user has no bookmarks. The reader checks up to 256 active or closed projects visible to the caller in the selected scope.

Select types with `issues=1`, `news=1`, `documents=1`, `changesets=1`, `wiki_pages=1`, `messages=1` or `projects=1`. The default includes all available types. A single-project search excludes project records. Use `open_issues=1` to exclude closed issues and `titles_only=1` to search the first column of each type. Use `attachments=1` to include attachment names and descriptions or `attachments=only` to search them exclusively.

Search keeps the first five distinct eligible terms and supports quoted phrases. A single Han character qualifies. Without an eligible term the JSON count is null and the XML count is empty. All terms must match by default. Send an empty `all_words=` for any term. Match notes, custom values and attachments separately so unrelated rows cannot satisfy one phrase or combine to satisfy all terms.

Apply visibility before counting or paging. Rank events by whole seconds, then descending ID, then search type registration order. Use `limit` with `offset` or `page` across the combined results. Use `nometa=1` or `X-Redmine-Nometa` to omit pagination metadata. The reader loads descriptions of up to 48 KiB for the selected page. Event links use the configured public origin. A supported account language takes precedence over `Accept-Language` for localized titles. The API returns plain event text. [Browser search](#browser-search) highlights matching terms.

### Authenticated search

Set `REDMINE_PYTHON_CORE_SEARCH_MODE` to `oauth` or `oauth+api-key` for GET and HEAD on `/search` and `/projects/{id-or-identifier}/search` in JSON and XML. The default is `off`, independent of the other readers. Follow the [account transport requirements](#authenticated-account-reads) and [project key usage rules](#authenticated-project-reads).

OAuth callers need `search_project` to search and the corresponding read scope for each result type. For example, `search_project view_issues` can return issues. Project records require `view_project`. Administrators need the `admin` scope to use administrator privileges. A single-project search removes unavailable types before applying type filters. When no requested type remains, Rails searches all available types in that project.

Use `scope=my_projects` for memberships or `scope=bookmarks` for saved projects. The reader accepts up to 2,048 comma-separated IDs in the Redmine bookmark preference. It checks current visibility even when a saved ID refers to a former membership. Unsupported bookmark values return 503.

Apply tracker and issue privacy grants together before matching text or attachment names. Search checks `view_private_notes` even for the author of a private note. Issue detail and issue query filters retain their own rules. Restricted searchable fields require an applicable membership role or administrator access. Counts cover all visible hits even when the requested page is empty.

### Verification

Run `python3 -m unittest python_tests.test_python_core` to exercise the ASGI interface and real Uvicorn socket. With a disposable SQLite Rails test database, run `bundle exec rails test test/integration/api_test/python_core_test.rb` to compare response bytes, content types and public cache validators against Redmine. Compare private responses by digest and test their cache policy separately. Use an isolated SQLite backup for both OAuth and API key writes. Compare watcher rows after every operation, including denials and repeated requests. Check rollback and concurrent additions separately. Use the frozen Rails date for relative week filters in the comparison subprocess. A suite that crosses midnight can otherwise compare two different weeks. Set same-day fixture timestamps explicitly when testing activity and grouping near midnight.

## Resuming the migration

Start from the latest green `main` and rerun the standalone tests above with a disposable SQLite fixture database. Give each concurrent test suite its own private temporary directory. The Git launcher tests compare metadata for the full path of each synthetic file, including its parent directories.

On a 32-core development host, use `PARALLEL_WORKERS=32 bundle exec rails test test/integration/api_test/python_core_test.rb test/integration/api_test/projects_test.rb test/unit/project_test.rb test/unit/project_nested_set_test.rb` with an isolated test database. Rails creates separate databases and attachment directories for each worker. Use `set_fixtures_attachments_directory` when a test needs sample attachments. It creates a private copy for each test and removes it during teardown. Attachment callbacks can delete files, so keep the tracked fixture directory read-only to the application and verify `git diff --exit-code HEAD -- test/fixtures/files` after parallel runs. For parallel Python runs, partition discovered test IDs across up to 32 processes, isolate temporary directories and collect every result. A private temporary directory on a memory-backed filesystem can reduce SQLite disk contention when space and execution permissions allow. Verify the executed test IDs and counts against discovery and account for skips. Serialize suites that share mutable inputs.

Compare project cleanup with Rails using `bundle exec rails test test/integration/api_test/python_core_test.rb -i /project_deletion/`. Check both shared files and the last reference after the worker runs. Use the [notification checks](#news-and-document-notifications) and [webhook comparisons](#news-webhooks) to verify that failed writes leave no queued messages or partial changes. Compare permissions, callback effects and stored data with Rails before enabling each operation. Keep default traffic on Rails.

### Temporary files and post-merge cleanup

1. Before starting, record free space with `df -h`, estimate temporary disk usage and list the outputs to remove or retain. Share dependency installations and give parallel tests separate output directories.
2. After each merge, verify the public main commit, its tree and CI results. Wait for all test processes to finish. Preserve the inputs and logs needed to reproduce any unresolved failure.
3. Measure this task's disposable outputs with `du -sk`. Check real paths, ownership, modification times, open files and all Git changes, including untracked and ignored files. Keep any directory containing unexpected files, symlinks, active or uncommitted work.
4. Run `git worktree remove` without forcing it on the verified disposable worktree. Remove only this task's generated test databases, including verified worker databases, WAL and SHM files, temporary logs and caches. Keep shared runtimes, reusable test inputs and review records. Avoid system-wide Docker cleanup.
5. Confirm the worktree and disposable files are gone. Record the size removed separately from the final `df -h` reading because other processes can change free space.

### Remaining work

Full data compatibility still requires representative database and attachment migration tests. Track unchanged Ruby extensions in [plugin compatibility](PLUGIN_COMPATIBILITY.md). The remaining work includes authenticated routes, writes, background operations, the remaining RedMica and UI features, Gantt and agile parity, Git host reconciliation after missed events, and compatible dependency updates.

## Current admission and XML replay semantics

The standard front currently serves every public owner route through one ordinary unmarked Rails request. Legacy owner flags and tokens do not enable production Python promotion; native Rails responses, including a 204, pass through once. The owner rules below are historical test-only protocol requirements and future admission criteria, not production enablement instructions.

In the test-only two-approval XML protocol, a marked candidate request that receives a native non-204 Rails response forwards that response once. An unmarked 204 on either marked approval leg is ambiguous and returns a bodyless 502. After a valid marked private 204, an invalid or changed approval, failed SQLite read, or stale snapshot returns a bodyless 502 with no unmarked Rails replay. A native non-204 response on the second leg is forwarded once. These rules supersede any older XML pilot text below that instructs an ordinary retry after a marked approval. Ineligible requests before any private marker use one ordinary Rails request.

| Gate | Required evidence |
| --- | --- |
| Reference | Pin the upstream archive, license, expanded routes, permission declarations, hooks, API representations, locales, and a versioned set of 30 independently selected Ruby plugins. |
| Data | On SQLite, PostgreSQL, and MySQL, compare every supported table, index, constraint, migration, attachment digest, authentication record, and plugin table using disposable copies and round trips. |
| Core | Compare HTTP status, response, permissions, writes, notifications, and jobs across projects, users, roles, issues, workflow, custom fields, queries, wiki, files, time, search, mail, SCM, and remaining upstream routes. No unclassified difference may remain. |
| Added features | Exercise the UI, Gantt, Scrum, Kanban, RedMica-derived behavior, and Git-host integrations through actual user flows and API requests. |
| Plugins | Install each pinned plugin unchanged; verify migrations, routes, views, hooks, writes, permission checks, and combined behavior. A smoke test alone is insufficient. |
| Release | Pass source and dependency scans, authorization tests, performance and rollback drills, differential tests, CI, PR review, and verification on `main`. |

Python dependency audit rule: keep `requirements-python-front-controller.txt` recursively including `requirements-git-host-ingress.txt`, and run a strict CI audit of the resolved direct and transitive dependencies. For an advisory, identify the affected package and fixed version, make a separately reviewed scoped pin update, and rerun the audit. Do not suppress a known advisory to make CI pass.

Gantt query control rule: keep each collapsible Filters and Options legend's native `type="button"` target, its `aria-controls` link to the direct panel, and `aria-expanded` synchronized with the visible panel and icon. When changing this UI or its shared toggle helper, check new and saved query states, Tab/Enter/Space, visible focus, and a narrow viewport in a real browser; preserve the behavior of other legacy fieldsets.

### Standalone Kanban and Scrum

With authenticated issue reads enabled, open `/projects/:project_id/issues/board` or
`/projects/:project_id/issues/backlog`. Both pages apply issue visibility before counting
or paging (up to 100 cards per page, fewer for large sprint menus). Filter the board by
sprint or unassigned work. WIP counts
span visible work across all sprints. Existing issue writes enforce limits against the
whole project. To move a card, enable both agile writes and issue updates for the same
credential or browser session. Choose **Move** on a card, select a workflow destination
and submit. Only the selected card loads its choices. The form posts to
`/projects/:project_id/issues/board/:issue_id/status` and reuses the issue editor's
validation, history and notifications. A successful move returns to the same sprint
filter and page. Reload after a conflict (409). Use **Edit issue** to supply any
additional fields required by the destination (422).

For header credentials, set `REDMINE_PYTHON_CORE_AGILE_WRITE_MODE` to the required mode for form writes
(default `off`). Project editors can configure WIP limits, create and edit sprints, start,
close or reopen them and inspect the latest 100 events. Issue editors can assign open
work to planned or active sprints. Reopen a closed sprint before moving its work.
Browser changes require same-origin forms and check revisions on existing records.
The standalone pages support up to 4,096 sprints within the 8 MiB page limit.
Default Rails routing and Ruby plugin hooks are unchanged.

### Standalone issue calendars

Enable authenticated issue reads for HTML GET and HEAD on `/issues/calendar` and
`/projects/:project_id/issues/calendar`. The reader checks `view_issues` and
`view_calendar` in the same plugin-free snapshot as the issue list.
Supply `year` and `month` together or use the caller's local month. The site
or locale determines the first weekday. The table includes complete weeks,
ISO week numbers, nonworking days and the adjacent months' events. Narrow
screens show an agenda containing today and days with events.

The reader selects matching starts and due dates before list pagination.
Each issue contributes at most one ID to the actions form, even if both
dates are visible. Due dates precede visible version milestones and remaining
starts. Issue filters leave milestones in scope. Version links require
roadmap reads. Query reads and writes require their respective modes.
Calendar forms use `calendar=1` to retain schedule ranges and return to the
calendar after saving. Month navigation does not change a saved definition.

The same response size limit applies to the entire calendar. Unsupported
filters, Rails session defaults and plugin hooks remain outside this reader. Default routing is unchanged.

### Standalone Gantt pages

With authenticated issue reads enabled, open `/issues/gantt` or `/projects/:project_id/issues/gantt` via GET or HEAD. Both require issue visibility and `view_gantt`. Scoped pages also require the Gantt module. Global pages follow the global permission and ordinary issue visibility. Use issue list filters or a visible saved query with query reads enabled. Previous, Today, Next and zoom links retain the selection.

The chart reads the user's local day and numeric month and zoom preferences. GET, HEAD and exports leave these preferences unchanged. Use `year`, `month`, `months` and `zoom` (1–4). Windows cover up to 24 months starting in years 1585–9997. The server applies smaller configured limits. Up to 500 rows include project and version headings. Only displayed issues participate in nesting and dependency links. A visible target version supplies a missing due date. Issues without a usable schedule retain their labels.

The PDF and PNG buttons submit the active filters and window to the same paths with `.pdf` or `.png`. Both require the same credentials and grants as HTML. The renderer receives only the selected labels, visible dates and progress geometry after the database snapshot closes. Exports show how many issues fit the row limit. They use the isolated renderer and dependencies from the [renderer installer](#temporary-pillow-restriction) with the same 8 MiB output cap. A rendering failure returns HTTP 503.

PDF produces searchable landscape pages with repeated timeline headings. PNG is an inline image. The time axis fits within 32 million pixels and long labels are shortened. Install Noto Sans CJK at `/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc` for Japanese PNG labels. Otherwise the worker tries DejaVu Sans and then the Pillow default font. PDF uses system font discovery.

HTML, PDF and PNG include visible ancestor headings in project tree order. The row limit includes these headings. A visible ancestor without issue access has no schedule. Project spans cover visible project issues, shared version dates from accessible owners and visible issues assigned to those versions. A version starts at the earliest visible assigned start date and ends on its effective date. Version progress weights visible issues by their total estimated hours. Closed issues count as complete. Issues without a positive estimate use the average positive estimate or one if all are missing. As in Rails, filtering the list or limiting the number of rows does not narrow these schedules. Hidden issues and inaccessible versions do not contribute private dates or estimates.

HTML draws red **Blocks** and blue **Precedes** arrows when both displayed issues have bars in the window. Use the dependency selector or `draw_relations=0` to hide the overlay. Text links remain available without JavaScript and for unscheduled issues. Chart scripts use a per-response nonce. Drawing the chart requires no additional requests. PDF and PNG provide schedules without interactive connectors. Use **Progress line** or `draw_progress_line=1` to trace progress from Today through the displayed versions and issues. Closed issues and non-open versions stay on Today. Version geometry uses the full weighted percentage. Only the displayed percentage is rounded. The line breaks where progress leaves the visible dates. It appears only when the local day is inside the HTML chart.

**Schedule filters** accept inclusive lower and upper bounds. Append `_min` or `_max` to `start_date`, `due_date`, `estimated_hours` or `done_ratio`. Use ISO calendar dates, nonnegative decimal hours and whole percentages from 0 through 100. For example, `?start_date_min=2026-01-01&done_ratio_max=75` selects issues scheduled to start on or after January 1 with at most 75% stored completion. These filters use stored issue values even when the bar uses the version date or status progress. They persist through navigation and exports. The issue list link drops schedule bounds. A saved query cannot be combined with these bounds. Rails still provides additional query options.

#### Gantt filters and saved queries

Open **Filters** or **Options** with a click, Enter or Space. Filters start expanded on a new chart. The two sections collapse independently. **Apply** submits both sections even when collapsed. The **Saved queries** list shows up to 100 visible issue queries when query reads are enabled.

Enable `REDMINE_PYTHON_CORE_QUERY_MODE`, `REDMINE_PYTHON_CORE_QUERY_WRITE_MODE` and issue reads for the same credential type. With permission to save queries, choose **Save query** on a new chart to review the current filters, inclusive schedule bounds, ordered columns, dependency arrows and progress line. Choose **Save** in the editor to create a Rails issue query. Explicit issue ID selections cannot be saved here. Zoom, starting month and window length stay separate from the query.

Open a saved chart to see its title and description. A temporary display override survives chart navigation. Choose **Edit query** to change the stored settings or confirm deletion. The editor checks access in the query's own scope and rejects stale submissions. Advanced definitions that the form cannot reproduce keep their filters and display settings unchanged during metadata edits.

#### Gantt columns and hierarchy

Open **Options**, choose **Show** under **Issue columns**, open **Columns**, select fields, adjust their order with the arrow buttons and select **Apply**. Use `draw_selected_columns=1` with repeated `c[]` values for a direct link. For example, `?draw_selected_columns=1&c[]=priority&c[]=status` shows priority before status. The chart uses the supported issue list fields, including authorized custom fields, file names and spent hours. The picker omits ID, tracker and subject as in Rails. A visible saved query can supply its column list and display flag. Changing the view leaves the saved query unchanged.

On desktop, drag a column edge or focus it and press Left or Right to resize. Double-click or press Enter to fit the visible contents. The browser remembers widths up to 2,000 pixels if local storage is available. Narrow screens use the responsive layout.

The chart keeps project, version and parent issue groups even if a saved issue list groups by another field. Expand or collapse a group using its toggle. Dependency links reveal collapsed targets. Arrows and the progress line follow visible rows. Without JavaScript all rows stay expanded. PDF and PNG use the full filtered schedule within the row limit and omit the interactive columns.

#### Issue previews and actions

Hover over an issue bar or focus its subject to preview the schedule, status, progress and project. The preview includes available assignee and priority fields enabled on the issue's tracker. Press Escape to dismiss it. Previewing an issue uses only the displayed page.

Right-click a row or its bar, press Shift+F10 on the subject, or choose **⋯** to open issue actions. Select up to 100 issues with the checkboxes and choose **Actions** for a group. Opening a menu on an unselected row replaces the selection. Collapsing a group clears selections in hidden rows. The dialog loads from the same origin and checks current issue visibility and operation permissions. Without JavaScript, the links and selection form open the full actions page.

#### Saving Gantt defaults

For browser sessions, enable [Gantt preference editing](#browser-gantt-and-calendar). For header authentication, enable `REDMINE_PYTHON_CORE_PREFERENCE_WRITE_MODE` and `REDMINE_PYTHON_CORE_ISSUE_MODE` for the same credential type. Choose the number of months and zoom, select **Apply**, then **Save as defaults**. Only the displayed month count and zoom become personal defaults, shared by global and project charts. The redirect keeps the current date window and filters.

The form submits a same-origin HTTPS POST to `/issues/gantt/preferences` or `/projects/:project_id/issues/gantt/preferences`. The server rechecks access, the configured month limit and the caller's preference revision. If another edit changed the preferences, reload the chart after HTTP 409. Duplicate preference rows and unsupported preference documents disable saving. The two values use Rails integer keys `:gantt_months` and `:gantt_zoom` in `user_preferences.others`.

### Optional Python Gantt calendar and issue bars

Set `REDMINE_GANTT_PYTHON=/usr/bin/python3` to an absolute Python 3 executable path in the Rails environment and restart Rails. Unset it and restart to restore the default Ruby calculation. In this Rails mode, Rails owns the Gantt route, permissions, issue selection, HTML, project and version bars, PDF and PNG. If any plugin directory or registered plugin is present, Rails computes all bars and preserves the original render options.

Each eligible HTML render starts at most one isolated standard-library Python process. Charts with more than 1,000 selected issues stay in Ruby. The worker receives only chart dates, month count, user-local date, pixel scale and distinct visible issue date and progress tuples. Reuse a result only for an exact tuple in the same render. Missing dates, unloaded associations and unsupported rows use Ruby. Worker failure, invalid batch output or a two-second communication timeout also falls back to Ruby. Measure process startup costs on the target host before enabling this option.

Keep `tools/python_gantt_geometry_shadow.py` aligned with `Gantt#coordinates` for canonical dates from 1582-10-15 onward, windows up to 744 days, zoom 1–16 and optional integer progress 0–100. Compare Ruby fractional-day rounding, clipped and late bars, and the complete rendered lines after any geometry change.

For full HTML charts starting in years 1585–9997 and spanning 1–24 whole months, the same worker calculates month, ISO week and day cells, the current date marker and adjacent month ranges. Empty charts also receive a grid. Display zoom levels 1–4 use 2, 4, 8 and 16 pixels per day respectively. Keep localized labels, non-working days, query parameters and links in Rails. Use native calendar calculations for other windows and scales.

After a calendar change, compare the Python grid against Ruby at all zoom levels across leap days and ISO year boundaries. Check rendered headers, navigation links, the current date marker and a second render with Python disabled. Keep the combined reply within 160 KiB for 24 months and 1,000 issue bars.

Scrum sprint action rule: compose each repeated History, Edit, or lifecycle action's accessible name from its own visible label and the uniquely identified visible sprint name. Keep ARIA IDs numeric, sprint names escaped, and existing permission, route, PATCH, and CSRF behavior intact. Check computed names, Tab focus, and a narrow viewport in a real browser when changing these controls.

Query index owner rule: keep Python ownership opt-in for an anonymous, query-free, empty-body `GET /queries.json` on SQLite/UTC with at most 25 eligible public global IssueQuery rows and no loaded plugin. The Rails builtin guard must run before `user_setup`; any missing or changed builtin, SQL write, unsupported request, plugin, or snapshot digest mismatch must use the ordinary Rails path. Preserve exact response bytes and stable headers for 0 and 25 rows, denial/error parity, and exactly one plugin callback on fallback. Disable the owner flag and restart the front to roll back this route.

Query XML owner rule: keep `REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER` off by default, with a unique private token and guarded absolute SQLite path. Only credential-free, query-free, empty-body anonymous `GET /queries.xml` on SQLite/UTC with at most 25 strictly ordered global public `IssueQuery` rows may be approved after normal Rails authentication, authorization, callbacks, and a read-only SQL check. Require two matching bodyless private 204 approvals around one bounded read-only snapshot, exact Builder XML and stable Rack headers, and ordinary Rails fallback on any source, method-owner, callback, plugin, request, data, or header drift. Pin the query subclass factory, inflector, anonymous group and ACL path, `api_offset_and_limit`, `api_meta`, Builder, and Rack before enabling the owner; retest empty, populated, 25/26-row, malformed approval, and non-SQLite fallback cases after changes. The first internal Rails request carries the private marker even when a plugin is loaded, so a marker-aware plugin can differ from a native request; this rule does not certify the selected 30 unchanged plugins. Disable the flag and restart the front to roll back.

Anonymous issue-status XML owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER=1` only with a distinct private token, an absolute SQLite database path, `TZ=UTC`, and matching Rails flag, token, and public host. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /issue_statuses.xml` with REST enabled, login optional, no loaded plugin, at most 256 ordered statuses, and no SQL write. Rails must complete its normal authentication, callbacks, and status selection before a bodyless private approval binds the entire rendered list to a typed digest. The front must reject client forwarding or identity headers, accept only the exact four synthesized HTTPS forwarding fields at Rails, obtain two identical approvals around one query-only live SQLite snapshot, strip all private headers, and build XML-specific Rails-equivalent Content-Type, private Cache-Control, weak ETag, and stable security headers. Pin the controller, callback chain, API view, model, Redmine XML builders, Builder 3.3.0 `xmlbase`, `xmlmarkup`, and `xchar` files and runtime method owners; run a declaration, attribute, nil, Unicode, and escaping byte canary on every approval. C1 U+0080–U+009F text stays on Rails because Builder can rewrite it through CP1252. Never copy a live WAL database in a parity test; use the same Rails-approved read-only file and preserve sidecars. A source or callback drift, plugin, credential, unsupported character, changed snapshot, malformed approval, or uncertain header policy uses ordinary Rails. Disable the XML owner flag and restart the front to roll back. The JSON owner has its own independently reviewed approval and header contract below.

Anonymous tracker XML owner rule: enable `REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER=1` only with a distinct private token, guarded absolute SQLite path, `TZ=UTC`, and matching Rails flag, token, and public host. Only canonical anonymous, credential-free, query-free, empty-body `GET /trackers.xml` with exactly one `Accept-Encoding: identity` value is eligible. Rails must finish authentication, authorization, callbacks, and complete tracker selection before a bodyless 204 approval binds the ordered tracker and linked-status fields to a typed digest. Require an unlogged anonymous principal and nil `@project` to exclude the inherited project-usage after-callback write. The front must obtain two identical approvals around one bounded query-only live SQLite/WAL snapshot, remove the private header prefix, and emit exact Builder XML bytes and native private cache, weak ETag, Content-Type, Content-Length, and stable security headers. Pin the controller, after-callback order, models, API template, Builder 3.3.0 and XChar sources and method owners, Rack 3.2.9 ETag, ContentLength, ConditionalGet, and Head source and `initialize`/`call` owners, and the full middleware class order and the selected Rack response-transformer arguments and blocks. Test attribute escaping separately from element text, nullable versus empty descriptions, empty and populated lists, and stale linked status. Before any marked backend request, an ineligible candidate uses one ordinary Rails request. A first marked native non-204 response is returned once. After a completed first marked 204, a second native non-204 response is returned once; an ambiguous 204, invalid approval, changed snapshot, read failure or deadline returns bodyless 502 without ordinary replay. A plugin, write, non-nil project, source or middleware drift, unsupported encoding, or uncertain header policy prevents approval. Re-run native Rails/Python byte and header parity over an isolated Puma/TLS front after any pinned-source change; use the exact locked gem bundle, including `json` 3.3.0, because an older isolated gem can make an adjacent owner fail closed and invalidate the comparison. The verified isolated profile passed empty and three-tracker ownership and representative fallback cases; production activation and unchanged plugin compatibility still need separate evidence. Disable the XML owner flag and restart the front to roll back without data changes.

Tracker XML middleware profile rule: pin the complete ordered Rails test and production stacks separately. Production omits Propshaft::Server, ActiveSupport::Cache::Strategy::LocalCache, and ActionDispatch::ActionableExceptions from the reviewed test stack; unknown environments or any other middleware change fail closed. This repairs the Rails approval guard only. Public Python owner admission stays disabled until the trusted worker, projection, plugin, and front ingress gates are independently verified.

Anonymous roles XML owner rule: enable `REDMINE_PYTHON_FRONT_ROLES_XML_OWNER=1` only with a distinct private token, a guarded absolute SQLite database path, `TZ=UTC`, and matching Rails flag, token, and public host. The only eligible route is canonical anonymous, credential-free, query-free, empty-body `GET /roles.xml` with exactly one `Accept-Encoding: identity` value, REST enabled, optional login, no loaded plugin, and at most 256 strictly positioned ordinary roles. Rails completes authentication, callbacks, and `Role.givable` selection before a bodyless private 204 binds the anonymous principal, settings, count, and each ordered id, position, builtin, and name to a typed digest. A request-scoped SQL observer permits only SELECT and the measured read-only `PRAGMA table_xinfo` for users, roles, or settings; all other SQL blocks approval. Python verifies one query-only live SQLite/WAL snapshot, and the front obtains an identical second Rails approval before emitting exact Builder XML bytes and native XML Content-Type, Content-Length, private cache, weak ETag, and stable security headers. Reject all client `X-Redmine-Python-*` fields and accept exactly the four route-specific approval fields. Any plugin, write, non-nil project, credential, invalid XML character, changed snapshot, source/callback/middleware drift, malformed or mixed approval, or non-SQLite adapter uses ordinary Rails. Keep `/roles.json` and `/roles/:id.json` behavior and tests intact. The isolated Rails baseline at Public main `2b02d55` passed 3 tests/32 assertions; the independent exact-head `ab195508` Puma/SQLite/TLS probe then verified four native XML byte/header parity profiles, two approvals per owned response, unchanged `data_version`, and ordinary Rails fallback with an actually loaded plugin. See [roles XML parity](ROLES_XML_PARITY_PLAN.md) for tests, denial cases, and limits. Disable the owner flag and restart the front to roll back without data changes.

Roles XML owner rebase rule: after any shared-front or pinned-source change, freeze a clean runtime commit and repeat exact-head Puma/TLS Rails-versus-Python body, stable-header, approval-count, data-version, and ordinary-fallback probes. Verify roles JSON pass-through and adjacent tracker XML and time-entry activity JSON ownership on that same runtime. The standard Rails activity fixture includes a `TimeEntryActivityCustomField`, which correctly excludes the activity owner; retain its Rails fallback check, then remove that definition only in a disposable probe database for the positive activity-owner check. Do not modify production data to force ownership. Keep loaded-plugin denial and a cold first request in the independent fallback set. Re-run the public path guard and changed-file secret scan before delivery.

Anonymous role-detail XML owner rule: enable `REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER=1` only with its distinct private token, guarded absolute SQLite database path, `TZ=UTC`, and matching Rails flag, token, and public host. Only canonical anonymous, credential-free, query-free, empty-body `GET /roles/:id.xml` for a persisted ordinary role is eligible. Rails must finish authentication, callbacks, authorization, and role selection before each of two bodyless 204 approvals. Bind the anonymous user, role ID, settings, raw and rendered role name, assignable flag, visibility fields, raw permission storage, and ordered permissions to the same typed digest across a bounded query-only SQLite snapshot. Accept exactly four route-specific private fields, one canonical Puma `Date`, and all six native security headers with their exact values on both approvals; strip private fields before emitting Builder-compatible XML, native cache headers, length, and weak ETag. The request-scoped SQL observer rejects writes, and pinned callback, method-owner, middleware, Builder, and response-source guards must reject any post-action write or Cookie path before approval. An unmarked ordinary Rails response passes through once; a malformed marked response may trigger one fresh ordinary request, while an unmarked 204 is a bounded protocol failure without replay. Keep plugin-loaded, builtin or missing roles, invalid XML/permission data, non-SQLite adapters, changed snapshots, and uncertain headers on Rails. After any rebase or pinned-source change, repeat exact-head Puma/TLS body and stable-header parity, two-approval, no-write, plugin, and between-approval callback/method/middleware-drift probes; do not infer production or third-party-plugin compatibility from synthetic fixtures. Disable the owner flag and restart the front to roll back without data changes.

Plugin fixture isolation rule: tests that replace `Redmine::Plugin.directory`, its registered-plugin hash, `Redmine::PluginLoader.directory`, or the loader's directory list must save and restore the exact previous objects in teardown. A fixture loader list left behind makes the tracker XML owner correctly fall back to Rails and can cause order-dependent positive-test failures even when its source guard is current. Do not stub the plugin accessor methods in a positive owner test; their method owners and source locations are pinned. When changing plugin test setup, run `PluginTest` followed by an XML approval test in one process. A disposable local full-suite container also needs the SCM and toolchain setup provided by hosted `ci:setup`; the hosted Ruby/SQLite matrix is the authoritative full-suite gate.

Synthetic plugin registration rule: `Redmine::Plugin.register` mutates the current registered-plugin hash in place. The three Admin/Settings tests corrected here save the original hash object, switch to a duplicate before registration, and restore the untouched original object in `ensure`; this preserves existing keys and values even when a synthetic ID already exists. Run `AdminControllerTest#test_plugins` and both `SettingsControllerTest` plugin POST cases immediately before a tracker XML positive in the same process when changing these tests. Label a focused test that stubs a synthetic registry as synthetic fallback evidence; the separately verified Puma/TLS case with an actually loaded plugin is the live compatibility fallback evidence.

Anonymous issue-status JSON owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER=1` only with a guarded absolute SQLite database path, a distinct private token shared by Rails and the front, the exact Rails public host, and `TZ=UTC`. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /issue_statuses.json` with REST enabled, optional login, no plugin, at most 256 strictly ordered statuses, and no SQL write. Rails completes authentication, callbacks, and ordered selection before returning a bodyless `private, no-store` approval with principal, count, and typed digest. Python verifies one query-only snapshot and obtains a second identical approval before emitting the exact JSON body and native private cache policy and weak ETag. Pin the controller and callback inventory, issue-status API view, model, Redmine JSON builders, ActiveSupport JSON and Rack ETag source and method owners, and a runtime byte canary. Reject any source, serializer, authorization, plugin, data, or header drift and use ordinary Rails. While JSON owner mode is on, disable both the old single-approval owner dispatch and the status shadow re-promotion path; disabling the owner flag restores the Rails-first byte-equality shadow. Recheck the XML source pin whenever the shared controller changes, and run both JSON and XML parity tests. Disable the JSON owner flag and restart the front to roll back.

Anonymous tracker JSON owner rule: enable `REDMINE_PYTHON_FRONT_TRACKERS_OWNER=1` only with a guarded absolute SQLite path, a distinct private token shared by Rails and the front, the exact public host, and `TZ=UTC`. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /trackers.json` with one `Accept-Encoding: identity`, REST enabled, optional login, no installed or registered plugin, at most 256 strictly ordered trackers, valid linked statuses, and no SQL write. Rails completes authentication, callbacks, and tracker selection before a bodyless private 204 binds every rendered tracker/status/core-field value to a typed digest. Python verifies one query-only SQLite snapshot, including WAL mode, and obtains an identical second approval before emitting the exact JSON body, native private cache policy, weak ETag, and stable security headers. Treat the entire `X-Redmine-Python-*` namespace as reserved: an approval 204 must contain exactly the four tracker JSON private fields and no legacy tracker, XML, other-owner, or unknown private field. Reject client-supplied reserved fields and strip the namespace on both forwarding and public responses. A malformed or mixed approval must trigger a fresh ordinary Rails GET and must never enter the old single-approval dispatch or Rails-first tracker shadow promotion while owner mode is on. Pin the tracker/XML shared controller and callback inventory, models, API view, Redmine JSON builders, ActiveSupport JSON encoder, JSON generator, Rack ETag and response-transforming middleware sources and behavior. Repeat native Puma/TLS body and header parity for empty and populated lists and injected mixed-private 204 fallbacks after a pinned-source change. Disable owner mode and restart the front to restore the Rails-first byte-equality shadow; unchanged Ruby-plugin compatibility and production activation need separate evidence.

Anonymous issue-priority JSON owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER=1` only with a distinct private token, guarded absolute SQLite path, matching Rails public host, and `TZ=UTC`. Only canonical anonymous, credential-free, query-free, empty-body `GET /enumerations/issue_priorities.json` with one `Accept-Encoding: identity`, enabled REST API, optional login, `Redmine::PluginLoader.directories == []`, `Redmine::Plugin.registered_plugins.empty?`, no priority custom-field definitions, at most 256 strictly ordered shared priorities, and no SQL or session write may be owned. Rails completes authentication, callbacks, and priority selection before a bodyless 204 binds the anonymous principal, settings, count, and ordered row values to a typed digest. Python verifies them in one bounded query-only SQLite snapshot, including WAL mode, then obtains an identical second Rails approval before emitting exact native JSON bytes, private cache, weak ETag, and stable security headers. Reserve all client `X-Redmine-Python-*` fields; accept only four route-specific private approval fields under strict empty-body, zero-or-absent length, single `private, no-store` cache, and no `Transfer-Encoding`, `Content-Encoding`, `Content-Range`, `Set-Cookie`, `ETag`, `Last-Modified`, or `Expires` header. A malformed or changed marked approval triggers a fresh ordinary Rails GET; an unmarked Rails response passes through without another fetch. Suppress the old priority owner and shadow paths while this owner is enabled. Pin the shared controller, after/around callbacks, models, custom-field helper, Redmine JSON builders, ActiveSupport/JSON generator, Rack response transforms, and middleware behavior. Guard drift tests must change one pin at a time, delegate unrelated hash reads to the original method, and restore inherited method ownership and source location exactly. Test cold conservative fallback separately from warmed ownership, empty and populated live Puma/TLS byte/header parity, both mixed-private approval positions, and actual loaded-plugin fallback. Disable owner mode and restart the front to restore Rails-first shadow comparison; production data, external plugins, and non-SQLite backends need separate evidence.

Anonymous issue-priority XML owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER=1` only with its distinct private token, guarded absolute SQLite path, matching Rails public host, and `TZ=UTC`. Only canonical anonymous, credential-free, query-free, empty-body `GET /enumerations/issue_priorities.xml` with exactly one `Accept-Encoding: identity` value is eligible. Rails must complete authorization, callbacks and priority selection; reject loaded plugins, priority custom fields, SQL or session writes, unsupported XML text, and more than 256 strictly positioned shared priorities. A bodyless 204 binds the anonymous identity, settings, count, inflected XML element names and ordered row values to a typed digest. The front requires two strict identical approvals around one bounded query-only SQLite snapshot, removes private headers, and emits the exact native Builder XML bytes, private cache, weak ETag and stable security headers. Any missing or changed approval, source/method/inflection drift, plugin, callback side effect, malformed header or snapshot mismatch must use an ordinary Rails response. Recheck the four enumeration guard pins and adjacent JSON routes after any shared controller change. Before enabling this owner in a deployment, repeat native Rails/Python body and stable-header parity and fallback tests through that deployment's Puma/TLS path. Disable the owner flag and restart the front to roll back without data changes.

Anonymous enumeration XML owner rule: keep `REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_OWNER` and `REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_OWNER` disabled by default. Enable either only with its own private token, guarded absolute SQLite path, matching Rails public host, and `TZ=UTC`. Only a canonical anonymous, credential-free, query-free, empty-body GET of the matching XML list with one `Accept-Encoding: identity` is eligible. Rails must complete authorization, callbacks, and shared enumeration selection without SQL or session writes. Reject loaded plugins, matching custom-field definitions, unsupported XML text, non-SQLite adapters, more than 256 rows, and ambiguous positions. Bind the anonymous principal, settings, inflected XML names, row count, stored flags, and ordered row values in a typed digest. The front needs two strict identical bodyless Rails approvals around one bounded query-only SQLite snapshot before rendering native Builder-compatible XML and stable headers; it must strip all private markers. A malformed or changed marked approval triggers one fresh ordinary Rails GET; an unmarked 204 is a bounded protocol error. Source or method drift, callback side effects, stale snapshots, and unsupported requests remain Rails-owned. Run full RuboCop before proposing a shared enumeration controller change; after any style correction, refresh the six dependent guard pins together and rerun adjacent JSON, priority XML, and live parity checks at the corrected runtime head. Before deployment activation, repeat exact-head Puma/TLS native body and stable-header parity, database-race, side-effect, and loaded-plugin fallback checks in that environment. Disable the corresponding owner flag and restart the front to roll back without data changes; a synthetic plugin does not establish popular-plugin compatibility.

Anonymous document-category JSON owner rule: keep `GET /enumerations/document_categories.json` ownership opt-in, anonymous, credential-free, query-free, empty-body, SQLite/UTC-only, and disabled when plugins or document-category custom fields are present. Rails must select `DocumentCategory.shared.sorted`, complete callbacks without a write, and issue two identical bodyless approvals binding the principal, settings, count, and typed digest of every ordered row; Python may render only from one matching query-only snapshot. Bind the stored `is_default` flag: `DocumentCategory.default` can fall back to the first row without changing the JSON flag, and inactive shared rows remain in the response. Reject every client `X-Redmine-Python-*` field, require exactly four route-specific private approval fields, and use fresh ordinary Rails fallback on a malformed or changed marked approval. Suppress the legacy single-approval owner and shadow promotion throughout owner mode. Pin the shared enumerations controller, callback inventory, priority guard dependency, category model, API view, serializer, and active response middleware; after any drift, review and refresh affected pins together and rerun both category and priority tests. Compare cold fallback, empty and populated native Rails bytes/cache/weak ETag/stable headers, mixed-private approvals at both positions, and an actually loaded plugin over disposable Puma/TLS before deployment. Disable the front owner flag and restart it to restore Rails-first shadow comparison. Production data, external plugins, and non-SQLite backends require separate evidence.

Anonymous time-entry activity JSON owner rule: keep `GET /enumerations/time_entry_activities.json` opt-in, canonical, credential-free, query-free, empty-body, SQLite/UTC-only, and disabled for loaded plugins or activity custom fields. Rails must complete authentication, callbacks, and `TimeEntryActivity.shared.sorted` selection without a write, then issue two identical bodyless approvals binding the anonymous principal, settings, count, and every ordered row's typed digest. Python may serve only from one matching query-only snapshot; preserve inactive shared rows and each row's stored `is_default` rather than inferring a project default. Require exactly four route-specific private fields, reject client `X-Redmine-Python-*` fields, and use a fresh ordinary Rails GET for malformed or changed marked approvals. Suppress the legacy activity owner and shadow promotion in owner mode. Pin the shared controller, callback inventory, priority/category guard dependencies, model, API view, JSON serializer, and response middleware; refresh dependent pins together after reviewed source changes and rerun all three enumeration owners. Verify real WAL and damaged/missing database fallbacks, read timeouts, both mixed-private approval positions, cold fallback, loaded-plugin denial, and empty/populated native Puma/TLS body, private cache, weak ETag, and stable-header parity. Disable owner mode and restart the front to restore Rails-first shadow comparison. Production data, external plugins, and non-SQLite backends need separate evidence.

Shared-front integration rule: after a merged PR is squashed, rebase only the unmerged migration slice onto the new main, then verify every reviewed source digest and the registration, token, header stripping, ordinary-response behavior, and counter of each adjacent owner. Run focused cross-owner tests and the full Python suite before proposing the next PR. A source pin must be refreshed only after reviewing the changed source and its dependent guards.

Enumeration-owner verification rule: keep a disposable WAL writer open while testing an approved query-only snapshot so both SQLite sidecars exist; replace or remove a sidecar to prove rejection, then restore it before closing the writer. Test a blocked Python read through the front's deadline and require a new unmarked ordinary Rails GET with owner and shadow counts zero; a startup missing-database check does not prove runtime fallback. Audit copied error text, source and callback pins, and lint before freezing the runtime SHA for live Puma/TLS parity. Repeat the live probe after any runtime change; test-only or documentation-only edits may reuse an exact-runtime probe after affected checks pass.

Global News index shadow rule: `tools/python_news_global_index_shadow.py` compares only a Rails-authorized canonical anonymous default `GET /news.json` body and never serves HTTP. Its caller must assert the actual SQLite adapter, canonical request, positive Rails `view_news` permission, and empty Rails plugin registry; these assertions are not authorization proof for direct Python serving. In one query-only SQLite/UTC snapshot, reselect the entire global News table and accept at most 25 rows from one active public root project with one news module, one ordinary author per row, stable unique descending creation times, unchanged anonymous role permissions, and no anonymous project membership, News attachment, or comment. An empty page requires an empty global News table. A 26th row, another project even if private, role or setting drift, malformed scalar, changed oracle, or unsupported request stays on Rails. Compare exact Rails JSON bytes and live stable headers for 0/1/25 and fallback cases before attempting a separate certification or owner slice. Never parallelize mutable Rails validation jobs against the same SQLite fixture; give each job its own database copy or run them sequentially. Tests that attest the caller's plugin and role state must isolate the plugin lookup per case and restore the anonymous role's persisted permission and settings bytes in `ensure`, because full-suite ordering can otherwise change even the empty-page result.

Global News index certification rule: keep the private opt-in `GET /news.json` marker inside Rails only, after ordinary anonymous authorization and the complete global selection. Approve at most 25 simple rows with the exact ordered IDs, raw anonymous role state, project/module binding, and a typed rendered-value digest; Python may only recheck this approval in one bounded read-only SQLite snapshot. Reject any extra global News row, project, comment, attachment, plugin, hook, credential, untrusted or additional forwarding header, SQL or session write, changed source/callback/serializer, late sudo use, malformed approval, or projected JSON above 256 KiB to the ordinary Rails response. Pin both the callback chain and runtime method owners before a bodyless 204; use `Cache-Control: private, no-store` and no ETag or Set-Cookie for approval metadata. Keep anonymous role test mutations byte-restored and plugin registries test-scoped; do not start fixture cleanup until every snapshot is complete. Test 0/1/25 approvals, 26 and large-page fallback, post-approval drift, non-SQLite fallback, and actual HTTP body/header parity. The public Python front did not own this route in the certification slice; the following owner rule defines the current serving boundary.

Global News index owner rule: enable `REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_OWNER=1` only with a distinct private owner token, an absolute SQLite database path, `TZ=UTC`, and matching Rails certification flag and token. The owner covers only canonical anonymous, credential-free, query-free, empty-body `GET /news.json` with 0–25 simple rows; the project News route keeps its separate marker and owner. Reject any client-supplied header with the `x-redmine-python-news-global-index-` prefix as an owner candidate, and remove that entire prefix from ordinary upstream requests and all public responses. Rails may accept only the four exact `X-Forwarded-*` fields inserted by the private front after the token check, with HTTPS, one IP address, and matching Host/port; any other forwarding shape stays on Rails. The front must validate a bodyless `private, no-store` 204 with singleton IDs, count, project, principal, role, and digest fields, run the bounded read-only Python verifier, and obtain a second identical bodyless 204 before sending Python bytes. Build the Python response from the second approval's current safe headers, including CSP and HSTS, rather than stale first-preflight values. Forward a second ordinary Rails response once so plugin and session effects are not duplicated; a changed or malformed second 204 requires one ordinary marker-free retry. Preserve exact Rails JSON bytes, Content-Type, private Cache-Control, weak ETag, and Set-Cookie behavior; never expose the token or approval metadata. A 26th row, plugin, unsupported adapter or request, stale snapshot, or uncertain header policy stays on Rails. Test 0/1/25 ownership and 26 fallback over live Puma/TLS, plus malformed approvals, second-response drift, and PostgreSQL/MySQL/Trilogy fallback. Disable the owner flag and restart the front to roll back.

News detail XML owner rule: keep `REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER` off by default. Use a distinct private token, trusted public host, guarded absolute SQLite path, and `TZ=UTC` on both Rails and the front. Only a canonical anonymous, credential-free, query-free, empty-body `GET /news/:positive_id.xml` for one News item in an active public root project with the news module and native `view_news` permission may be approved. Rails must finish normal lookup, project binding, authorization, callbacks and the marked read-only SQL observer before a bodyless private 204. Pin controller, view, model, mixin, hook, callback, Builder, middleware and reachable gem source and runtime owners; reject plugins, comments, attachments and unexpected side effects. The front requires two identical typed approvals around one bounded query-only SQLite snapshot, verifies database and WAL content and safe SHM identity, and emits native Builder bytes and stable headers. Match LF and CR in project and author name attributes as `&#10;` and `&#13;`, and retain one ordinary Rails fallback with no private approval header on uncertainty. When the shared Python front or its test changes, refresh the Project detail XML guard's exact source hashes from reviewed bytes and rerun both routes through Puma/TLS. Verify marker-independent plugin callback/view counts and non-SQLite native fallback; marker-aware and thirty-plugin parity remain unverified. Disable the flag and restart the front/Rails pair to roll back.

Project News index XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECT_NEWS_INDEX_XML_OWNER` off by default and enable it only for a plugin-free deployment with a distinct private token, matching trusted HTTPS public host, guarded absolute SQLite path, and `TZ=UTC` on Rails and the front. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /projects/:positive_id/news.xml` for an active public root project with one News module, REST enabled, login not required, and native anonymous `view_news` permission. Rails must complete its normal callbacks, authorization, `api_offset_and_limit`, count, and created-on descending selection before approving exactly 0–25 project-bound rows at offset zero and limit 25 with no timestamp tie. The prepended observer must see no SQL write or session change. Pin the complete News callback chain, invoked approval helper owners, API view, XML Builder, Rack response transformers, and source hashes. Require two identical bodyless private 204 approvals around one bounded query-only SQLite snapshot; compare the complete typed selection and DB/WAL/SHM identity, then emit native Builder bytes and stable Puma/TLS headers. A 26th row, unsafe field, changed approval, conditional request, plugin, unknown source, or unsupported adapter stays on ordinary Rails. A loaded Ruby plugin is supported only while this owner flag is off; flag-on plugin compatibility and the selected 30-plugin set remain unverified. Disable the flag and restart the front/Rails pair to roll back.


Global News index XML owner rule: keep `REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_XML_OWNER` off by default. The separate canonical anonymous `GET /news.xml` owner requires a unique private token, trusted HTTPS host, guarded absolute SQLite WAL path, `TZ=UTC`, persisted anonymous principal and group, builtin anonymous `view_news`, REST enabled, no login requirement, and an empty global News table or at most 25 fully visible rows from one active public root News project. Rails must complete normal callbacks, authorization, count and ordered selection, then approve only after a read-only SQL/session observer and exact source, callback, method, effective `api_meta`, Builder, hook, middleware and gem guards. The front requires two matching bodyless private 204 approvals around one bounded query-only snapshot and typed digest before native-equivalent XML bytes and stable headers. Reject ties, hidden rows, comments, attachments, unsupported XML text, changed source or state, plugins, credentials, alternate requests, other adapters and first-use principal writes to ordinary Rails. Disable the flag and restart Rails and the front to roll back; unchanged plugin parity and production operation remain unverified.

Project Versions index XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECT_VERSIONS_INDEX_XML_OWNER` off by default. An opt-in deployment needs a distinct private token, matching trusted HTTPS public host, guarded absolute SQLite path, UTC on both processes, and a plugin-free Rails process. Only canonical anonymous, credential-free, query-free, empty-body `GET /projects/:identifier/versions.xml` is eligible for an active public root project with exactly one issue-tracking module, REST enabled, login not required, the persisted unique anonymous Principal and Role, and native `view_issues` permission. Check both builtins before sending or accepting the private marker, before `User.current` and `Role.anonymous` can create missing records. Rails must finish native authorization and `shared_versions.to_a` selection; approve only 0–25 ordered direct versions with `sharing=none`, no shared versions or Version custom fields/values, no SQL write or session change, and a complete typed digest. Reject the presence of `Cookie` or `X-Redmine-Nometa` even when either header value is empty. The front accepts exactly the reviewed private 204 header profile, including one `Cache-Control: private, no-store`, no duplicate or unexpected headers, and only an absent or zero `Content-Length`. It requires two identical bodyless approvals around one bounded read-only SQLite/WAL snapshot, verifies DB/WAL content and safe SHM identity, and emits native Builder XML bytes and stable Puma/TLS headers. A changed source, method owner, callback, Builder canary, approval header, digest, database snapshot, plugin state, or unsupported profile uses ordinary Rails. Recompute the shared front/test source-pin chain in Project detail, News detail, Project News index, and this guard after any related edit. A loaded Ruby plugin is supported only while this owner flag is off; flag-on plugin and thirty-plugin compatibility remain unverified. Private isolated 0/1/25 and fallback parity passed, but production activation remains unverified. Disable this flag and restart the front/Rails pair to roll back without data changes.

Project Files index XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECT_FILES_INDEX_XML_OWNER` off by default. Enable it only for an attested plugin-free deployment with one distinct private token, a matching trusted HTTPS public host, `TZ=UTC`, and an absolute guarded SQLite path. Before enabling, start native Rails and verify the WAL-mode database and both process-owned WAL/SHM sidecars have stable identities across native warmup reads; if a sidecar is absent or changes, leave the flag off. A flag-on front can reject invalid sidecars at startup, whereas the flag-off front sends the cold request through ordinary Rails. The eligible route is only canonical, query-free, body-free, credential-free anonymous `GET /projects/:positive_id/files.xml` for one active public root project with Files enabled, REST enabled, login not required, and an unchanged persisted anonymous user and role granting `:view_files`. Rails completes normal routing, callbacks, authorization and the complete attachment selection before any private approval. Only up to 25 uniquely ordered top-level files with strictly bounded safe ASCII `.zip` filenames, nonnegative signed-63-bit sizes/download counts, no Version container and no unsupported metadata qualify. Two matching bodyless private 204 approvals bracket one bounded query-only SQLite snapshot; any changed certificate, source pin, method owner, callback, header, session, SQL, sidecar or selection state causes one unmarked ordinary Rails fallback. Files JSON retains its independent owner policy. Downloads, writes, other formats and unsupported requests stay on ordinary Rails. Keep the new XML flag off for non-SQLite databases or loaded Ruby plugins so their requests use Rails. The existing schema and attachment bytes stay canonical. A sidecar lost after front startup causes a request fallback without private approval. Disable the flag and restart the front/Rails pair to roll back. This route certifies XML bytes, status and selected stable headers in the bounded fixture.


Project Wiki index XML owner rule: keep `REDMINE_PYTHON_FRONT_WIKI_INDEX_XML_OWNER` disabled by default. Enable it only for a plugin-free deployment with one unique private token, a matching trusted HTTPS public host, `TZ=UTC`, and an absolute guarded SQLite path in WAL mode with stable process-owned WAL/SHM sidecars. Configure the matching owner flag, token, and host in Rails. Only a canonical, anonymous, credential-free, query-free, empty-body `GET /projects/:identifier/wiki/index.xml` for one active public root project with Wiki enabled, REST enabled, login not required, and at most 25 eligible pages may be Python-owned. Rails remains responsible for authentication, authorization, callbacks, page selection, and a typed digest of the ordered rendered state; reject loaded plugins, changed source or method owners, unsupported XML text, SQL or session writes, stale page state, and any uncertain sidecar or response condition. The front must strip private headers, obtain two identical bodyless private Rails 204 approvals around one bounded query-only SQLite snapshot, and render the native XML bytes with selected stable headers. Return a first marked non-204 native Rails response after private-header filtering; after a first 204, any later failed gate, including a second marked non-204 response, requires one ordinary unmarked Rails retry. Keep all unsupported requests, non-SQLite adapters, Ruby plugins, downloads, and writes on Rails. When the shared front source or its test changes, refresh all exact dependent guard pins in dependency order and rerun adjacent owner suites. Verify exact native/front XML bytes, status, selected stable headers, cold fallback, 0/1/parent-child/25 pages, 26-page denial, source-pin drift, database identity and WAL/SHM failures, and a second non-204 retry on real Puma/TLS before enabling. Disable the flag and restart the front/Rails pair to roll back without data changes.

Project Documents index XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECT_DOCUMENTS_INDEX_XML_OWNER` disabled by default. Opt in only with a distinct 32–128-character private token, matching trusted HTTPS public host on Rails and the front, `TZ=UTC`, and an absolute guarded SQLite database in WAL mode with stable process-owned WAL/SHM sidecars. Only canonical, anonymous, credential-free, query-free, empty-body `GET /projects/:positive_id/documents.xml` for an active public root project with Documents enabled, REST enabled, login not required, a unique persisted anonymous user/role/group, and native `view_documents` permission is eligible. Reject `X-Redmine-Nometa` by presence, including an empty value. Rails must complete normal routing, callbacks, authorization, count, and ordered selection before approving 0–25 documents at offset zero and limit 25; require each document to have a valid category, no Document custom field definition or value, at most eight attachments, second-precision times, bounded XML-safe text, no SQL or session write. Python must cap the rendered XML body at 64 KiB. Pin the native view, Builder, `Document#updated_on`, and the attachment association's `created_on ASC, id ASC` source and owner. The front must filter private headers and require two identical bodyless private Rails 204 approvals around one bounded query-only SQLite snapshot with a matching typed digest and stable DB/WAL/SHM identity. Return a first marked non-204 Rails response after private-header filtering; after a first 204, any later failed gate, including a second marked non-204, requires one ordinary unmarked Rails retry. Loaded Ruby plugins, unsupported categories or attachment state, changed source or approval, non-SQLite adapters, other formats, pagination, writes, and downloads remain on Rails; Documents JSON retains its independent path. Validate native/front XML bytes, status, selected stable headers, 0/1/2/25 documents, 26-document fallback, attachment timestamp ties, source and sidecar drift, and second-403 retry on disposable Puma/TLS before enabling. Disable the flag and restart the front/Rails pair to roll back without data changes.

Shared Python front response-header rule: for application-emitted HTTP responses, disable Uvicorn default Date and Server fields, preserve one upstream Puma Date or Server when present, reject duplicate upstream Date or Server fields, and add one UTC IMF-fixdate Date when absent. Check outgoing ASGI header count, individual value bytes, and total bytes after Date insertion; configured limits must fit the empty no-store 502 with three fields, 69 name-plus-value bytes, and a 29-byte Date value. Generated local responses need no Server field. WebSocket and lifespan messages do not use the HTTP Date wrapper. Uvicorn malformed-request 400 responses emitted before ASGI currently have zero Date and Server fields and are outside this application-response rule. The disposable Puma/TLS checks establish Date/Server counts, exact bodies, and selected stable headers for the reviewed routes; production, dynamic-header, and third-party-plugin parity require separate validation.

Custom fields index owner rule: keep Python ownership opt-in for a canonical, query-free, empty-body administrator API-key `GET /custom_fields.json` on SQLite/UTC with at most 25 simple string `UserCustomField` rows and no loaded plugin. Rails must authenticate and authorize, materialize the complete ordered collection, check the builtin controller, field format, and view, observe SQL writes across the request, then approve the administrator ID, ordered field IDs, count, and typed digest only after proving that the remaining action will not write. A first-use API token write, changed field format or role assignment, unsupported request, plugin, SQL write, or stale snapshot must return to the ordinary Rails path; existing custom values do not by themselves block this index. Python must check text and scalar types and byte limits before materializing rows in one read-only snapshot. Preserve exact JSON bytes, private cache policy, and weak ETag for 0, 1, and 25 rows against live Puma/TLS. Keep ownership tests on SQLite and Rails fallback tests on the other supported adapters. Disable `REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER` and restart the front to roll back.

Users index owner rule: keep Python ownership opt-in for one administrator API key requesting canonical, query-free, empty-body `GET /users.json` on SQLite/UTC, with the default active-status `UserQuery`, login ascending order, offset zero, limit 25, and at most 25 active builtin users. Rails must complete authentication, authorization, query execution, count, and page materialization; guard the view and rendering helpers, require each actual visible-custom-values result to be empty, and approve the complete ordered IDs and typed rendered-value digest. Observe SQL writes from before `user_setup` through after-actions, and prove `record_project_usage` cannot save. Require one default email per user, no `UserCustomField` definitions, disabled Gravatar, and no loaded plugin. Reject `X-Redmine-Nometa`, other identity or conditional headers, first-use token writes, changed helpers, malformed approval, and stale data to the ordinary Rails path. Python must verify text and scalar shapes before materializing one bounded read-only SQLite snapshot. Compare exact JSON, pagination metadata, private cache, weak ETag, and database bytes against live Puma/TLS for 1 and 25 rows. Disable `REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER` and restart the front to roll back.

Issue detail owner rule: keep `GET /issues/:id.json` ownership opt-in for a canonical, anonymous, credential-free, query-free, empty-body request on SQLite/UTC. The eligible issue is a public root leaf in an active public project, with no optional associations except one project-local category, estimate, issue custom fields, loaded plugins, or `GroupAnonymous` project role override. Rails must complete normal authorization and reject SQL writes, then approve the exact issue, project, unique anonymous principal and role, and typed rendered-value digest. When a category exists, require its ID, project binding, and bounded name in the approval digest. Pin the API view, relevant helper and builder methods, and reviewed JSON encoder behavior; a changed serializer, permission, setting, or preflight file read must fall back to the ordinary Rails response. Python must recheck policy, role and project overrides, issue and category row shape, project binding, other association values, and the digest in one bounded read-only SQLite snapshot. Compare exact JSON bytes, private cache, weak ETag, and unchanged database files against live Puma/TLS; unsupported requests and stale approvals use one Rails fallback. Disable `REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER` and restart the front to roll back.

Keep the `json` gem pinned to 3.3.0 in `Gemfile` while the Rails compatibility tests require that encoder. A clean bundle otherwise resolves newer versions outside the reviewed profiles. Before upgrading, compare Rails output and default Coder State options with the Python renderer, verify the encoder source hashes, add version-specific profiles and mutation tests, and rerun SQLite Rails tests plus live Puma/TLS body and header comparisons. Unknown versions continue on Rails.

Changes to `Gemfile` also affect the project and news XML source hashes. Review the complete diff, update only the corresponding hashes and their dependent references, run `python3 tools/check_owner_source_pins.py`, and run the Rails API integration tests on a clean bundle.

Issue detail regression rule: warm the anonymous principal and role before injecting a later approval-row drift. Otherwise first-use database writes can trigger the separate write guard and hide whether the intended drift guard worked.

Issue index owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_INDEX_OWNER=1` only with a distinct private `REDMINE_PYTHON_FRONT_ISSUE_INDEX_OWNER_TOKEN`, an absolute `REDMINE_PYTHON_FRONT_ISSUE_INDEX_SQLITE_DB`, `TZ=UTC`, and matching Rails `REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY=1` and `REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN`. This covers only a canonical anonymous, credential-free, query-free, empty-body first-page `GET /issues.json` on SQLite/UTC. Rails completes normal authentication, authorization, default open-status query, count, and selection before a bodyless 204. Require at most 25 descending public root leaf issues in active root projects, no assignee, category, version, estimate, children, attachments, relations, time entries, issue custom values or definitions, no external plugin or hook listeners, and the reviewed JSON encoder and query/view methods. Rails may accept only the four `X-Forwarded-*` names inserted by the private front; the front rejects client-supplied forwarding and identity headers for ownership. Bind exact ordered IDs, count, anonymous principal and role, and typed rendered values in a digest. Observe SQL writes, including first-use lazy writes, and restore only the default query session key immediately before an approved 204 under CookieStore. Python must reject malformed, duplicate, or inconsistent approval headers, changed cache policy, validators and Set-Cookie, then recompute the complete eligible ID set and verify role, policy, row shapes, digest, and database stability inside one bounded read-only SQLite snapshot. On success, preserve exact Rails JSON bytes, private cache policy, and weak ETag. On a stale or invalid 204, retry once without the marker; ordinary Rails responses pass through once, preserving session and plugin behavior. Test 0, 1, 2, 25, and a newly inserted 26th issue, denial and drift, both reviewed JSON versions, and live Puma/TLS body and stable-header parity. The PostgreSQL, MySQL, and Trilogy CI jobs must run the token-marked non-SQLite response parity test without modifying fixtures. Unsupported adapters and requests remain Rails-owned. Disable the front owner flag and restart it to roll back.

Issue index test isolation rule: certification tests must establish the reviewed built-in hook listener set in setup. Other test classes register synthetic listeners while the suite loads, so their global registry state cannot determine whether the certification fixture receives a 204. Keep a separate extra-listener test that proves Rails fallback.

Time-entry index shadow rule: `tools/python_time_entry_index_shadow.py` compares only a Rails-authorized default first page and remains disconnected from serving. Its caller must supply the canonical, anonymous, query-free, empty-body `GET /time_entries.json` Rails body; the standalone function cannot verify the original HTTP request or principal. On SQLite/UTC it accepts at most 25 simple entries in active public root projects with time tracking enabled, active ordinary users, shared active activities, no linked issue, custom field definition or value, ambiguous sort key, or unsupported scalar. It reads one bounded query-only snapshot and requires exact Rails JSON bytes. The 0/1/25-row synthetic tests and empty/one-row live Rails comparisons are evidence for this narrow projection only. Before any ownership work, add Rails authorization and query approval for the complete selected set, role visibility and project membership proof, plugin/serializer guards, drift binding, denial and side-effect tests, and exact HTTP body/header parity; keep all other time-entry routes on Rails.

Time-entry index owner rule: enable `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_OWNER=1` only with a distinct private `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_OWNER_TOKEN`, an absolute `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_SQLITE_DB`, `TZ=UTC`, and matching Rails `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY=1` and `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN`. Only a canonical anonymous, credential-free, query-free, empty-body default first-page `GET /time_entries.json` may be Python-owned on SQLite/UTC. Rails must complete normal authorization, query/count, and complete selection before a bodyless 204, with at most 25 simple entries, the anonymous `view_time_entries` permission and `time_entries_visibility=all`, no anonymous or `GroupAnonymous` project memberships, reviewed JSON and source pins, no loaded plugin or extra listener, and no SQL write or session mutation. Rails may accept only the four `X-Forwarded-*` names inserted by the private front after marker verification; the front excludes client forwarding, identity, and credential headers. Bind the ordered IDs, count, raw role permissions/settings/visibility, and all rendered values in a typed digest. IDs are not required to be numerically descending because the query sorts by spent-on and creation timestamps. Python must parse one canonical bounded approval, reject changed cache policy, validators, Set-Cookie and framing, then reselect every potentially visible active or closed public-project row in one query-only SQLite snapshot. A changed or 26th row, duplicate time-tracking module, role drift, or malformed value falls back to one ordinary Rails response without the private marker. Ordinary Rails responses pass through once, preserving plugin and session effects. On success preserve exact JSON bytes, private cache policy, weak ETag, and no Set-Cookie. Test 0/1/25 live Puma/TLS parity, 26-row fallback, both reviewed JSON profiles, Ruby versions, and a fixture-preserving token-marked parity test on real PostgreSQL, MySQL, and Trilogy CI adapters. When both index owner flags are enabled for the same anonymous role, at most one route can receive a 204: the issue index requires no `view_time_entries` permission, while the time-entry index requires it. The other route keeps its ordinary Rails response. Disable the front owner flag and restart it to roll back.

Certification test isolation rule: when a test disables transactional fixtures, restore raw persisted role fields in `ensure`, including after an assertion failure, and remove any system role created by the test helper. Stub the reviewed built-in hook listener instances in setup without mutating the global hook registry; a separate test must still prove that an extra listener falls back to Rails. Mix hook and certification suites under Ruby 4.0 before treating approval counts as stable.
Files index shadow rule: the standalone mode of `tools/python_files_index_shadow.py` compares a Rails-authorized `GET /projects/:project_id/files.json` body and caller-supplied trusted origin; its certified verifier is connected to serving only through the owner rule below. On SQLite/UTC it accepts an active public root project with files enabled and at most 25 direct project ZIP attachments with unique bounded ASCII filenames, simple metadata, active ordinary authors, no version attachments, and no thumbnail output. It reconstructs the complete selected set, canonical download URLs, and Rails JSON bytes from one bounded query-only snapshot without reading attachment disk paths or contents. Synthetic 0/1/25-row tests and live Puma empty/one-file byte comparisons support only this projection. The standalone tool cannot prove the original request, user, session sort, plugin state, or origin authority. The certification and owner rules below add Rails authorization and selected-set approval, plugin and serializer guards, session and SQL side-effect checks, URL authority binding, and live status/body/header parity. Other Files routes remain on Rails.

Files index certification rule: `REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY=1`, a distinct secret `REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_TOKEN`, and an independently configured canonical `REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN` enable only a private anonymous numeric `GET /projects/:project_id/files.json` preflight on SQLite/UTC. Rails must complete its normal authorization, default filename sort, and complete Project/Version container selection exactly once before approving. Reject credentials, cookies, query/body/conditional requests, untrusted or additional forwarded headers, prior sort state, project versions, thumbnail output, 26 or more files, loaded plugins or extra listeners, uncertain encoder/source pins, SQL writes, and unrelated session changes. Require an active public root project, one files module, the builtin anonymous role's `view_files` permission and no anonymous memberships. Bind the raw role and setting rows, project and principal policy, exact ordered IDs/count, every rendered value, and the configured request/download URL authority in a typed digest. Check raw SQLite types and byte lengths before approval; Rails type coercion is not sufficient. The 204 response must be `private, no-store` with no ETag, Set-Cookie, body, or token. The standalone Python verifier must accept only the exact approval header set and trusted origin, reselect all policy and file rows in one query-only snapshot, and reject any drift or output above 64 KiB. The standalone verifier does not authorize serving by itself; the owner rule below requires the private same-request approval and a second preflight. Unsupported requests and plugins keep the ordinary Rails response with stable body and headers. Recheck live status/body/header parity and the reviewed JSON profiles whenever the owner boundary changes.

Files index owner rule: enable `REDMINE_PYTHON_FRONT_FILES_INDEX_OWNER=1` with an absolute `REDMINE_PYTHON_FRONT_FILES_INDEX_SQLITE_DB`, `TZ=UTC`, and a private `REDMINE_PYTHON_FRONT_FILES_INDEX_OWNER_TOKEN` shared with Rails' Files certification token but distinct from every other owner token. The front's validated HTTPS public host must equal Rails' configured Files certification origin. Only canonical anonymous, credential-free, cookie-free, query-free, empty-body numeric `GET /projects/:project_id/files.json` can be owned; client conditional and forwarded headers stay on Rails. Strip the entire `X-Redmine-Python-Files-Index-*` prefix from client requests and public responses. Rails may accept only the four exact forwarded headers inserted by the private front, including a canonical peer IP and matching host, port, and HTTPS scheme. Require a bodyless private 204 with exactly the approved Files fields, no validators or cookie, and matching project and origin. Verify the ordered IDs, policy, typed digest, and complete selection in one read-only SQLite snapshot, then request a second identical private Rails approval. Serve the Python body with the reviewed weak ETag and private cache policy only when both approvals match. Forward a Rails 200 from either preflight directly, without generic JSON candidate transformation or an extra request, preserving plugin callbacks and session effects. A malformed or changed second 204 retries one ordinary unmarked Rails GET. The race guarantee ends at the second Rails authorization decision, as for ordinary Rails rendering; a later concurrent update can affect a later request. At 26 files or on any unsupported state, keep the ordinary Rails response. Start Puma and warm SQLite WAL sidecars before enabling the front, keep its Unix socket owner-only, and disable the front flag and restart to roll back.

Files index after-action rule: approval happens before `ApplicationController#record_project_usage` and Rails' same-origin after action. Pin `record_project_usage`, `AnonymousUser#logged?`, the exact two-action callback chain, and the reviewed same-origin method source before returning 204. An added or overridden after action must use ordinary Rails rendering. A SQL observer can record a write after 204, but cannot revoke that approval, so its final in-action write check is insufficient without this callback guard. Review and update the ActionPack source pin whenever the dependency changes.

Files index around-action rule: pin the exact reviewed around callback chain and the owner/source of each filter, including `Redmine::SudoMode#sudo_mode` and its session-writing helpers. An added around callback can write after the action yields, when a 204 can no longer be revoked. Reject any changed chain and check `Redmine::SudoMode.was_used?` before restoring the sort session and immediately before approval; sudo use beginning during preflight must keep the ordinary Rails response and sort session.

Files index test isolation rule: nontransactional Rails shadow tests must use dedicated project and attachment rows and delete only those rows in `ensure`; never delete or update shared attachment fixtures. Capture the anonymous role's raw stored permissions before changing them, restore those exact bytes after the test, and remove a role only if the test created it. A failed permission read must leave an existing role untouched.

Files index certification test isolation rule: restore raw anonymous role permissions/settings and all changed setting rows, including `updated_on`, in `ensure`; remove only dedicated Project, EnabledModule, Version, and Attachment rows. Remove temporary controller callbacks even after an assertion failure, and stub hook listeners and the empty plugin registries without changing process-wide state. Override the stubs in the loaded-plugin fallback tests. Mix certification tests with existing files and issue/time-entry suites before trusting positive 204 counts.

Attachment metadata owner rule: enable both Rails certification and the Python front only for a canonical anonymous `GET /attachments/:id.json` on a public root Project ZIP attachment with the Files module, no project versions, SQLite/UTC, default name format, no credentials or conditional headers, and no loaded plugin. Rails must complete normal lookup, readable and visible callbacks before a bodyless private 204. Keep the controller source digest in `lib/redmine/attachment_metadata_owner_guard.rb` synchronized after any reviewed controller edit; a mismatch, callback change, SQL write, session change, or unsupported request stays on Rails. Python may serve only after one query-only policy and attachment snapshot matches the Rails digest and a second identical preflight succeeds. Strip the whole private header prefix on both sides and preserve security headers. For the accepted profile, match Rails' weak body ETag and `Cache-Control: max-age=0, private, must-revalidate`; keep the native Rails cache assertion and repeat the real Puma/TLS header comparison after a Rack or Action Pack change. Pass an ordinary 204 with no private approval headers through immediately on the first or second response, without another request; malformed private approvals use ordinary Rails fallback. Disable the front flag and restart it to roll back; download, thumbnail, and mutation routes remain Rails-owned.

User detail owner rule: enable `REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER=1` and configure a unique `REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER_TOKEN` plus `REDMINE_PYTHON_FRONT_USERS_DETAIL_SQLITE_DB` in the front and matching owner flag/token in Rails. Only anonymous, credential-free, query-free, empty-body numeric `GET /users/:id.json` may be Python-owned on SQLite/UTC after Rails visibility approval. Require a canonical anonymous role with `users_visibility=all` and no anonymous memberships, an active user with a persisted hidden-mail preference, one default email row, no UserCustomField definitions or target custom values, disabled Gravatar, an enabled REST API, and no loaded plugin or SQL write. The Python read-only SQLite snapshot must match the Rails digest before rendering. For this route only, reproduce the default Rack 3.2.9 weak body SHA-256 ETag and `Cache-Control: max-age=0, private, must-revalidate` after a Rails 204 preflight with `Cache-Control: no-cache` and no validators. Any changed cache policy or validator falls back to Rails. Conditional and Range requests stay on Rails. Recheck header parity when upgrading Rack or changing middleware. Cold SQLite schema introspection can conservatively fall back to Rails; warm the schema cache before checking the owner counter. All unsupported or changed cases use the ordinary Rails path. Disable the owner flag and restart the front to roll back; keep Rails as the authoritative fallback.

OAuth account owner rule: enable `REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER=1` with a unique `REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER_TOKEN` and an owner-private absolute `REDMINE_PYTHON_FRONT_MY_ACCOUNT_SQLITE_DB` path in the front, and set the matching owner flag and token in Rails. Only a canonical, query-free, empty-body OAuth Bearer `GET /my/account.json` for an active non-admin ordinary user may be Python-owned on SQLite/UTC. Rails must authenticate the token and complete its normal callbacks before approving a bodyless private 204. Reject API keys, Basic auth, cookies, alternate identity and conditional headers, user custom fields or values, missing preferences or a unique default email, plugin registries, SQL writes, changed controller source or callback inventory, changed helper or JSON encoder sources, and stale data. The Python front forwards the Bearer token only to Rails; its renderer receives only the approved user ID and digest, verifies them in one bounded query-only snapshot, and emits no `api_key`. Require a second identical Rails approval and use its current security headers. Forward an ordinary first or second Rails 204 exactly once, and strip all private approval headers from public traffic. Match the native weak body ETag and `Cache-Control: max-age=0, private, must-revalidate`; recheck real HTTP header parity after middleware changes. Any unsupported request or uncertainty stays on Rails. Disable the front owner flag and restart it to roll back.

Projects index owner rule: enable the front and Rails owner flags with a unique token and an owned SQLite path only for anonymous, credential-free, query-free, empty-body `GET /projects.json` on SQLite/UTC. Rails must approve the materialized default query, at most 25 active public root projects, their exact ordered IDs and count, canonical anonymous permissions, and a digest of the rendered state. Reject raw `Forwarded` and other identity headers, loaded plugins, SQL writes, changed authorization, malformed approval fields, and any digest or snapshot mismatch to the ordinary Rails path. Within one SQLite read snapshot, check byte lengths before fetching role permissions or project scalars; keep the 16,384-byte role cap and Ruby/Python digest schema paired. Test oversized multibyte drift and malformed types whenever fields change. Preserve exact JSON, private cache policy, weak ETag, and Rails fallback parity; cold schema introspection may conservatively fall back. Restrict tests that assert Python ownership approval to SQLite; keep Rails fallback checks in the other database matrix jobs. Disable the owner flag and restart the front to roll back.

Projects XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER` off by default. Enable it on both Rails and the front only with a unique private token, a trusted public host, an absolute guarded SQLite database path, and `TZ=UTC`. Only canonical anonymous, credential-free, query-free, empty-body `GET /projects.xml` with at most 25 active public root projects and the reviewed default columns is eligible. Rails completes its normal identity, visibility, query, count, callbacks, and project selection before a bodyless private 204 approval; an exact source, method-owner, callback, Builder, and middleware guard must pass. The marked SQL observer permits SELECT and only the exact reviewed read-only `PRAGMA table_xinfo` forms. The front requires two matching approvals around one bounded query-only SQLite snapshot, verifies the complete selected set and digest, and returns byte-identical Builder XML with native stable headers. Plugins, custom project data, nondefault columns, uncertain values, non-SQLite adapters, changed data, and malformed approvals keep the ordinary Rails response. Isolated PostgreSQL, MySQL2, and Trilogy tests verified native fallback; local Puma/TLS tests verified empty/one/25-row parity, races, and a marker-independent synthetic plugin callback/view once per external fallback. A plugin that inspects the first internal private marker may behave differently; this pilot does not certify 30 unchanged plugins. Disable the flag and restart the front/Rails pair to roll back.

Project detail XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER` off by default. Enable it on Rails and the front only with a unique private token, the same trusted public host, an absolute guarded SQLite database path, and `TZ=UTC`. Only a canonical credential-free, query-free, empty-body `GET /projects/:positive_id.xml` for one anonymous active public root project is eligible. Rails completes its normal lookup, authorization, callbacks, and project selection before a bodyless private 204 approval. Pin the reachable source, runtime method owners, callback state, Builder behavior, and SQL observer; allow only reviewed `SELECT` and exact read-only schema introspection. Require two matching typed approvals around one bounded query-only SQLite snapshot and matching database/WAL identity before returning exact native XML bytes and stable headers. Parent/default associations, memberships, custom fields or values, loaded plugins, non-SQLite adapters, changed state, and malformed approvals remain on ordinary Rails. Check the existing project-list guard when editing `ProjectsController`, because both owners pin that controller and its callbacks. A marker-independent synthetic plugin passed one callback and view invocation per external fallback; marker-aware and thirty-plugin parity remain unverified. Disable the flag and restart the front/Rails pair to roll back.

Shared project XML guard maintenance rule: when changing `ProjectsController`, either project XML guard, the customizable mixin, or their integration tests, update every dependent source hash from reviewed committed bytes and test both list and detail ownership. The list guard must pin the customizable mixin source and lower method owners, compare each selected project's bound custom-field methods with the class methods, and require a plain empty array from the native visible-value method inside the marked SQL observer. Keep method drift and unexpected values on Rails. Recheck native/Python body and stable-header parity through Puma/TLS for both XML routes, non-SQLite fallback, and callback/view counts with a marker-independent plugin before enabling a revised pilot.

SQLite WAL maintenance rule: ordinary readers may change the `-shm` file's contents and timestamps. Keep its no-follow regular-file check, process ownership, private write permissions, bounded size, and stable device, inode, owner, group, mode, and size; do not require stable SHM contents or timestamps. Continue comparing the main database and `-wal` file's full contents and identity before and after the read, and retain both Rails approvals and the typed digest. When changing this boundary, test an ordinary WAL read without a keeper connection and verify fallback on WAL changes, SHM replacement, symlink, permission, size, and owner drift.

Project detail default-version owner rule: extend the opt-in Python-owned canonical `GET /projects/:id.json` only after normal Rails authorization for an active public root project on SQLite/UTC with no loaded plugin, project custom fields, parent, or default assignee. A default version must be a real version belonging to that same project, with a bounded UTF-8 name. Rails must pin the API view, the JSON builder and API helper source/owner, and the reviewed ActiveSupport/JSON encoder source, state, and canary for JSON 2.21.2 or 3.3.0, then approve the exact project/version IDs and version name through one length-delimited SHA-256 digest. The front must reject missing, malformed, or duplicate version approval headers. Python must recheck the project binding, row types, name byte limit, and digest in its bounded read-only SQLite snapshot before rendering `default_version` in the Rails field order. Unknown JSON versions, changed serializer settings, stale associations, and unsupported requests fall back to Rails. Keep the two JSON profiles and Ruby/Python digest schema paired; verify exact Rails bytes under both reviewed versions. Disable `REDMINE_PYTHON_FRONT_PROJECT_OWNER` and restart the front to roll back.

### Direct project JSON route gate (not implemented)

The current project detail owner still calls Rails for each request. Do not bypass that preflight on the strength of an empty `plugins/` directory or an operator flag: the authoritative plugin registry and prepared callbacks live in Rails processes, and the front currently inherits Rails response headers. A direct Python response needs all of the following gates before activation:

1. Restrict the first candidate to an anonymous, credential-free `GET /projects/:id.json` with a canonical positive numeric ID, exact raw and decoded paths, an empty query and body, and a reviewed host and request-header allowlist. Sessions, API keys, OAuth, forwarded identity, conditional requests, alternate formats, and unknown headers stay on Rails. Only SQLite/UTC and an immutable, pinned production source generation are eligible.
2. Establish an authoritative no-plugin lease for **every** Rails worker that can serve the private socket. A trusted supervisor must bind each worker's process identity, socket inode, source and middleware generation, loaded plugin registry, and prepared hook state to the lease. A separate trusted supervisor UID must own the lease file and directory; the web and plugin UID may open the regular file read-only and hold a shared lock, with no write access to the lease or directory. Reject symlinks and changed inodes, and hold that shared lock through each direct response. The trusted supervisor must take the exclusive lock and revoke the lease **before** allowing plugin registration or reload, worker replacement, source replacement, or shutdown; pin the loader and registration paths to require that acknowledgment. A missing worker attestation or uncertain transition sends the request to Rails. An unchanged Ruby plugin must keep its existing Rails route and hooks; any loaded plugin disables this direct path.
3. Reproduce positive anonymous authorization in one bounded, read-only SQLite snapshot: verify the persisted REST/login settings, the unique anonymous principal and builtin role with `view_project`, absence of a `GroupAnonymous` role override, and an active public root project with no unsupported associations or project custom fields. Pin the relevant Rails authorization and serializer implementations. Treat malformed values, races, database replacement, unsupported adapters, and all denied or missing projects as Rails fallbacks; Python must not invent a 403 or 404 for this first slice.
4. Certify the exact JSON body and stable headers against live Rails for the same pinned generation, including content type and length, private cache policy, weak ETag, security headers, and absence of session side effects. Define and test the policy for generated request ID, runtime, and Date headers. Finish all lease and snapshot checks before sending any response byte; an uncertain result uses one ordinary Rails request.
5. Pass differential tests for authorization grants and denials, plugin load/reload and callback changes, worker restart, source/JSON/middleware drift, concurrent setting and project edits, Unicode, hostile request headers, database corruption, and rollback. Verify no direct response occurs during a lease transition, and rehearse disabling the direct flag while retaining the Ruby plugin host.

No revocable multi-worker plugin lease, independently certified direct-route header profile, or complete Python authorization proof exists yet. This route remains Rails-preflight-owned until those gates pass; the design is not permission to enable direct serving in production.

Maintainer rule: a change to plugin loading or registration, worker lifecycle, authorization, source deployment, or response middleware invalidates any future direct-route certification. Keep direct routing disabled until the new generation, lease protocol, and full differential matrix are reviewed again.

Wiki index owner rule: keep `GET /projects/:identifier/wiki/index.json` Python ownership opt-in and limited to anonymous, credential-free, query-free, empty-body canonical paths on SQLite/UTC with at most 25 pages and no loaded plugin. Rails must run normal authorization and page loading, then approve an exact ordered ID list and digest; Python must recheck the complete page set, role, project, wiki, content, and bounded scalars in one read-only snapshot. Bind the actual `page.project` and `page.parent` values rendered by the RSB view, not only matching association IDs. Treat an empty SQLite datetime string as Rails' nil timestamp while rejecting other malformed dates. Reject raw `Forwarded` and unsupported requests, malformed approvals, changed cache policy, and stale snapshots into the ordinary Rails path. Recheck exact JSON and weak ETag/private cache parity after middleware changes. Run Python ownership parity tests only on SQLite, with the skip before data edits, while Rails fallback tests run on every supported adapter. Disable the owner flag and restart the front to roll back.

Wiki detail owner rule: keep the exact current-page JSON owner opt-in, anonymous, credential-free, query-free and SQLite/UTC-only. Rails must finish authorization, page lookup and `controller_wiki_show_before_render` before approval, then require an empty hook listener list and no loaded plugin so a stale Python snapshot can fall back without repeating a callback. Bind the actual project, parent and author values rendered by `show.api.rsb`, including the default author-name format and nil datetime semantics; a matching row ID alone does not prove association parity. Check byte lengths before reading role permissions, page text and other variable scalars in one read-only SQLite snapshot, and keep the full text cap and typed Ruby/Python digest schema paired. Reject raw `Forwarded`, changed authorization or cache policy, malformed approval, SQL writes and snapshot drift to one ordinary Rails response. Restrict ownership parity tests to SQLite before any data edits, but retain fallback tests on every supported adapter. Compare exact bytes, private cache policy and weak ETag against a live Puma/TLS route after middleware changes. Disable `REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER` and restart the front to roll back.

Wiki prior-revision owner rule: limit opt-in Python ownership to a canonical anonymous `GET /projects/:identifier/wiki/:title/:version.json` for an uncompressed revision strictly older than the current content. Rails must authorize both wiki view and edit history, run the show hook, and approve the exact revision row, current content, rendered associations, and typed digest before Python reads a bounded SQLite/UTC snapshot. Treat only a single `PRAGMA table_xinfo(...)` schema inspection as read-only in the SQL observer; reject every other non-`SELECT` statement so real writes force Rails fallback. Keep compressed data, plugins, credentials, aliases, conditional requests, changed digest or cache policy on the ordinary Rails path. Verify exact JSON bytes, private cache and weak ETag against live Puma/TLS, and test the owner counter plus read-only database integrity. Disable `REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER` and restart the front to roll back.

Private wiki index owner rule: enable `REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER` only for a single administrator API key reading a canonical private root project's `GET /projects/:identifier/wiki/index.json` on SQLite/UTC. Rails must authenticate, authorize, load the complete ordered page set, and approve a bounded digest before Python uses one read-only SQLite snapshot. A first-use API token update or any other SQL write must retain the ordinary Rails response. Before approval, prove that `record_project_usage` will not save: the administrator's persisted, unchanged preference must contain canonical bounded recent IDs with this project first, within the effective recent count (raw nil means the Rails default of three), and canonical bookmarks excluding this project. First visits, reordered recents, bookmarks, malformed preferences, plugins, unsupported credentials or requests, and stale snapshots fall back so Rails keeps its preference side effect. Preserve exact JSON, private cache, and weak ETag parity; verify first-visit fallback and the next owned response over live Puma/TLS. Disable the owner flag and restart the front to roll back.
Positive ownership and parity tests must skip before test-specific data edits on non-SQLite adapters, while Rails fallback tests still run there.

The private 2026-12-09 plugin smoke record does not satisfy the plugin gate: 22 of the original 30 passed limited smoke tests, seven were blocked, and one failed. Four of those 22 carried confirmed security findings in that historical record; later findings are tracked separately and are not included in its count. Replacement plugins must not be counted as the original popular 30.

Plugin evidence rule: verify the pinned manifest, all recorded stage log digests, and the exact Redmine baseline before reusing a smoke result. A confirmed security finding must remain excluded until its source or a separately validated core guard repairs the issue; a smoke pass and internally consistent metadata are not security approval. A historical or incomplete smoke run must remain explicitly uncertified. Keep the manifest, execution logs, and third-party plugin source in private local storage; do not commit them under `docs/` or count replacement plugins toward the original 30.

The pinned Redmine Logs host guard now blocks GET and HEAD deletion and requires an administrator HTML POST with Rails CSRF protection. The plugin remains excluded: deployment writer/rotation risk and complete feature, database, and combined-plugin compatibility are not cleared by these guards.

## Migration sequence

1. Freeze the reference release, select and pin the 30 plugins, export expanded Rails routes and permission behavior, and establish a Python-versus-Ruby differential harness on disposable databases. Record every route and job as Ruby-owned, Python-shadowed, or Python-owned; do not infer ownership from GitHub language percentages.
2. Put a Python ASGI front controller in front of the private Rails compatibility process. Preserve session, API key, CSRF, streaming, upload, and plugin route behavior. Move project and issue read APIs first, then their writes only after authorization, callback, and transaction parity. Keep the Ruby plugin host available at every stage.
3. Move users, roles, workflows, custom fields, queries, wiki, files, time, search, mail, repository and remaining upstream domains. For each domain, certify the supported database adapters, all relevant routes and jobs, negative permissions, and plugin hooks before routing production traffic to Python.
4. Move the UI and background features, including Gantt, Scrum, Kanban, and RedMica-derived behavior. Complete Git-host push, pull or merge request, issue-reference, missed-event reconciliation, and outbound mapping for all four named hosts.
5. Complete the data, plugin, security, performance, rollback, and release gates before retiring any Ruby core route. The Ruby compatibility process remains while unchanged Ruby plugins are supported.

Each domain is an independently reviewable PR with differential evidence. A passing shadow comparison is not a production route migration, and a receipt is not a completed Git sync.

## Git synchronization contract

GitHub, GitLab, Bitbucket Cloud, and Azure DevOps webhooks are hints that a repository changed. Their commit arrays can be truncated, so the source of truth for changesets is a locally provisioned Git mirror. A connection must bind a Redmine Git repository to a stable external repository identity, including its provider instance. A verified, matching push creates a durable, idempotent pending sync. An operator updates the trusted mirror under the shared lock; the worker waits for the exact head identified by the authenticated event and asks Redmine to import changesets through its normal callback path. Failed work stays pending and can be retried. Automated missed-event reconciliation remains disabled; the explicit manual recovery below has separate operator authorization and audit. Never execute a URL, branch, commit message, or command from a webhook.

Provider contracts: [GitHub events](https://docs.github.com/en/webhooks/webhook-events-and-payloads), [GitLab webhook authentication](https://docs.gitlab.com/user/project/integrations/webhooks/) and [push events](https://docs.gitlab.com/user/project/integrations/webhook_events/), [Bitbucket Cloud signature validation](https://support.atlassian.com/bitbucket-cloud/docs/manage-webhooks/) and [events](https://support.atlassian.com/bitbucket-cloud/docs/event-payloads/), and [Azure DevOps webhook authentication](https://learn.microsoft.com/en-us/azure/devops/service-hooks/services/webhooks?view=azure-devops) and [service hook events](https://learn.microsoft.com/en-us/azure/devops/service-hooks/events?view=azure-devops). GitLab signed webhook headers require GitLab 19.0 or later with signing tokens enabled; older versions cannot authenticate to this gateway. Azure DevOps service hook examples use GUID-shaped dummy ref object IDs, whereas its [Git Push REST API examples](https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pushes/list?view=azure-devops-rest-6.0) show the 40-character Git object IDs required by this importer.

Pull or merge requests require their own normalized, versioned model and periodic reconciliation. Issue status changes and outbound host writes require explicit mapping, loop prevention, and permission tests. A webhook receipt alone is not synchronization.

## Immediate delivery slice

The current safe subset accepts a verified GitHub, GitLab, Bitbucket Cloud, or Azure DevOps push. First sync activation binds a fresh repository with no existing Changesets. A deleted connection can be replaced before its first import while the repository remains empty; after imported history exists, replacement requires a valid checkpoint and matching Changeset. Only one enabled connection may bind that repository, and receipt-only connections cannot be promoted through validation-skipping saves. The repository row stores a durable ref/SHA checkpoint that survives connection replacement; the private bridge advances it atomically with verified delivery completion. A previously imported delivery may be satisfied from an existing Changeset without advancing the checkpoint. Worker and Rails mirror validation reject grafts, shallow repositories, alternate object stores, and replacement refs; Git replacement objects and lazy object fetches are disabled for worker checks and the isolated Rails bridge process. Provision a complete local mirror, not a partial clone. The mirror must have one local head matching the verified ref/SHA. GitLab, Bitbucket Cloud, and Azure DevOps additionally require a before SHA: a nonzero value must be an ancestor of that exact head, and an all-zero value denotes branch creation. The operator updater and worker take the same mirror-directory lock. Force pushes, branch deletion, automatic missed-event reconciliation, automatic fetching, and multi-host workers remain outside this subset.

### Standalone repository browser

For local sessions, see [browser Git repositories](#browser-git-repositories).

On Linux, set `REDMINE_PYTHON_CORE_REPOSITORY_MODE` to `oauth` or `oauth+api-key`
on the HTTPS application. It defaults to `off`. Supply the worker's
`REDMINE_GIT_SYNC_REGISTRY` and `REDMINE_GIT_SYNC_MIRROR_ROOT` to the application
under the same nonroot UID. Install Git and util-linux prlimit under `/usr/bin`.
The operator must maintain trusted, complete bare mirrors with trusted local
configuration, readable but not writable by the application. Do not expose these
directories through a file server. Keep other SCM adapters and unsynchronized
repositories on Rails.

Open `/projects/<project>/repository` for the default repository or append a
repository ID or identifier. Project overview links require an eligible default.
Only reference-only Git repositories with a signed import checkpoint are served.
The application uses the checkpoint even when the mirror is ahead. Older revisions
require a full lowercase SHA-1 recorded for that repository and reachable from
the checkpoint. Unimported branches, tags and arbitrary object IDs are unavailable.

Grant project visibility and enable the repository module. `browse_repository`
allows trees, UTF-8 paths, source preview, attachment downloads and first-parent
unified diffs. `view_changesets` allows revision lists and commit messages.
Path history requires both grants. OAuth scopes must also allow these operations.
Reads are bounded to five seconds of Git work, 2,000 entries per directory,
1 MiB of tree or patch output, and 2 MiB per blob. Source and annotation previews
respect the site display size and stop at 512 KiB or 12,000 lines. Diff
previews up to 512 KiB show a notice if truncated at the configured line
limit (1,500 by default, capped at 12,000). Over-budget Git reads fail
without returning partial data.
No network fetch, checkout, plugin callback or issue update runs on this path.

Select a base and target on the revision list or in a path's history. The diff
uses Redmine's parameter order. `rev_to` is the base and `rev` is the target.
Both must be imported and reachable from the checkpoint. Omit the base to see
the first-parent patch. Use `type=sbs` for side-by-side display or `type=inline`
for unified display. The selection stays in the URL. Use `format=diff` to save
the patch, including when a preview exceeds the display limit.

The file view links to `annotate`. Each line shows its source revision, with
author and previous version links at change boundaries. The site's
`file_max_size_displayed` setting also limits annotations. Binary files and
empty files have no annotation. The Git attribution stream is limited to 8 MiB.

Open `statistics` for the last twelve calendar months and cumulative counts by
author. The `graph` endpoint accepts `graph=commits_per_month` or
`graph=commits_per_author` and returns JSON arrays for labels, commits and
file changes. Statistics require complete imported history through the checkpoint
and support up to 100,000 commits and 2,048 distinct author mappings. Graphs,
annotations and patches require `browse_repository`. Commit detail links and
the revision picker additionally require `view_changesets`.

#### Related issues on Git revisions

Enable both the repository and issue readers to navigate between visible issues
and synchronized revisions. Revision details check chronological neighbors and
up to eight parents and eight children against the signed checkpoint. Callers
with source access see up to 256 changed files. Both directions preview up to
256 links across the first 256 eligible projects in project ID order.
Set `REDMINE_PYTHON_CORE_REPOSITORY_WRITE_MODE` to `oauth` or
`oauth+api-key` to enable manual links. The default is `off`. All three modes
must accept the credential. The repository project must be active and grant
`manage_related_issues`. The target must be visible under the caller's
`view_issues` permission, tracker rules and private issue policy.

Use `/projects/<project>/repository/<repo>/revisions/<full-sha>/issues`.
POST to `issues.json` or `issues.xml` with an `issue_id` field such as
`{"issue_id":"#123"}`, `<issue_id>123</issue_id>` or URL-encoded form data.
DELETE `issues/123.json` or `issues/123.xml` without a body to unlink.
Success returns 204. Duplicate, hidden and ineligible additions return the
same 422 response. Deletion of an absent or inaccessible link has no effect.
The default allows the same project, ancestors and descendants. Enable
`commit_cross_project_ref` to allow other visible projects. Existing links can
still be removed after this setting changes. The HTML forms require a same-origin
POST and reject changes to the visible link preview. Only the changeset association changes.
Issue fields, journals, time logs and remote hosts are unaffected.

### Standalone signed push import

For a migrated plugin-free SQLite, PostgreSQL or MySQL installation, the application worker can process
signed pushes without starting Rails. Keep the existing version 1 broker policy,
owner-only registry and separate mirror operator. Use the nonroot broker UID for
the worker and gateway. Keep the fetch UID and mirror operator separate from the
database owner. The worker reads a local bare mirror. Only the operator updates it.

Set `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR` to the same private repository lock
directory as the gateway. Choose exactly one backend on the worker.

- Set `REDMINE_GIT_SYNC_NATIVE_SQLITE_DB` for the gateway's SQLite database.
- For a server database, install `requirements-python-import.txt` in the trusted
  worker environment. Set `REDMINE_GIT_SYNC_NATIVE_DB_ENGINE` to `postgresql`
  or `mysql`. With the same `REDMINE_GIT_SYNC_NATIVE_DB_` prefix, set `SOCKET`
  to the private PostgreSQL socket directory or the MySQL socket file, `NAME`
  to the gateway database, and `USER` and `WRITER` to distinct local database
  principals. Use local socket authentication. The manual signed importer
  requires the version 1 policy. For scheduled signed deliveries on a version 2
  broker use the [separate signed schedule](#schedule-signed-deliveries-alongside-missed-push-checks).

Both server roles need SELECT on `schema_migrations`, `enabled_modules`,
`git_host_deliveries`, `git_host_recovery_runs`, `changesets`, `changesets_issues`
and the following columns. Isolate these worker accounts from the fetch process.
The importer reads commit rules from settings. Treat access to the value column
as sensitive.

| Table | Columns |
| --- | --- |
| `settings` | name, value |
| `projects` | id, status, lft, rgt |
| `repositories` | id, project_id, type, url, root_url, path_encoding, extra_info, git_host_reference_only, git_host_checkpoint_ref, git_host_checkpoint_sha |
| `git_host_connections` | id, project_id, repository_id, provider, provider_instance, external_repository_id, active, sync_enabled |
| `users` | id, type, login |
| `email_addresses` | user_id, address |
| `issues` | id, project_id |

The writer needs INSERT on `changesets`, `changes`, `changeset_parents` and
`changesets_issues`, plus `git_host_recovery_runs` for manual recovery. Grant
USAGE on the corresponding PostgreSQL sequences. Allow UPDATE of
`repositories` (extra_info, git_host_checkpoint_ref and git_host_checkpoint_sha)
and `git_host_deliveries` (sync_status, attempt_count, next_retry_at,
last_error_code and processed_at). The worker has no need for issue or time
entry writes, API tokens or the encrypted connection secret.

Keep `REDMINE_GIT_SYNC_REGISTRY` and `REDMINE_GIT_SYNC_MIRROR_ROOT` configured.
Use canonical absolute paths. Install the Python tools as trusted application code.
These settings select the Python backend for pending inspection, targeted import,
batch processing, automatic synchronization, missed-push inspection and manual
recovery. A native error never retries through Rails. Keep the Rails backend
for plugin installations or other database engines. Stop schedules before switching.
Remove all worker variables prefixed with `REDMINE_GIT_SYNC_NATIVE_` to restore Rails.

The importer checks the single branch, head, ancestry, registry and current binding.
It reads at most 10,000 commits, 100,000 changed paths and 32 MiB of Git log output.
A message over 60 KiB, unsupported serialized repository metadata or an inconsistent
parent chain refuses the import. Import batches have a 30-second SQL budget.
Server lock acquisition and individual SQL statements retain their shorter limits. Commit metadata, file changes, parent edges, issue references, repository
heads, checkpoint and delivery completion commit together. Reference and fix
keywords can link issues but cannot change status or log time. An already imported
older delivery may complete without moving the checkpoint.

After correcting a failed delivery, the application worker can return it to the
queue with `python3 tools/git_host_sync_worker.py --retry-delivery-id 91`. This resets
the retry count for that failed row only. Inspect and import it separately.
On a disposable copy, compare the resulting changesets, parents, issue links and
checkpoint with Rails before resuming schedules.

### Run supervised push-head audits in Python

For a plugin-free installation using broker policy version 2, stop schedules
and resolve outstanding runs before switching. Append one option to the root
launcher's existing systemd `ExecStart` command. Keep the isolated interpreter
options, working directory, socket, journal and cgroup settings. Use the same
migrated database and operating system account (`rails_uid`) as Rails. Leave
the options unset for plugins or pinned recovery configurations.

- For SQLite use `--python-audit-sqlite /absolute/path/to/redmine.sqlite3`.
  For WAL databases use a Python build with SQLite checkpoint control. Use
  `tmp/git_host_sync_locks` under the application root.
- For PostgreSQL or MySQL use `--python-audit-server /etc/redmine/audit-server.json`.
  Set the same private repository lock directory as the other workers. This
  option covers audits only. Keep approval and application workers on their
  existing backend.

Precreate the lock directory with mode 0700. Both it and its parent must belong
to the database owner. For a server database, create a root-owned UTF-8 JSON
file of at most 4,096 bytes with exactly the following keys. Substitute the
local names and canonical absolute paths. The launcher reads it at startup.

```json
{
  "version": 1,
  "engine": "postgresql",
  "socket": "/srv/redmine/socket",
  "name": "redmine",
  "user": "audit_reader",
  "writer": "audit_writer",
  "driver_dir": "/opt/redmine/audit-drivers",
  "lock_dir": "/srv/redmine/private/locks"
}
```

Use the private PostgreSQL socket directory or set `engine` to `mysql` and
`socket` to the private MySQL socket file. Use local socket authentication.
Keep credentials out of the file. Install the packages pinned in
`requirements-python-import.txt` under `driver_dir` for the launcher's Python
version. The configuration file, driver tree and their ancestors must be
root-owned, free of symbolic links and protected against group or other writes.
Only the isolated audit child receives these settings and loads the drivers.

Both SQL roles need SELECT on `schema_migrations`, `enabled_modules`,
`git_host_push_head_audit_fences`, `git_host_push_head_audit_runs` and the
following columns.

| Table | Columns |
| --- | --- |
| `settings` | name |
| `projects` | id, status |
| `changesets` | repository_id, scmid |
| `repositories` | id, project_id, type, git_host_reference_only, git_host_checkpoint_ref, git_host_checkpoint_sha |
| `git_host_connections` | id, project_id, repository_id, provider, provider_instance, external_repository_id, active, sync_enabled |
| `git_host_deliveries` | git_host_connection_id, sync_status |

Grant only the writer INSERT on the two audit tables and UPDATE on the
`status` column of the fence table. Include USAGE on both PostgreSQL sequences.
Verify reservation, abort, final receipt and replay on a disposable database
before resuming schedules. Check that the audit cannot move a checkpoint.

The launcher runs only sync binding reads and the audit reserve, receipt,
abort and final operations in the isolated Python child. Keep Git available
at `/usr/bin/git` for local ref checks. The child requires no provider token.
It rejects changed bindings and never updates a checkpoint or approves an
application. Provider observation times use whole UTC seconds. Configuration
and recording times retain six fractional digits. If the result is uncertain,
inspect the existing run through the resolver before retrying. There is no
automatic Rails retry. Remove the option and restart the launcher after
draining outstanding work to return these operations to Rails.

### Approve and reopen push-head applications in Python

To include approval and reconciliation, use the following launcher arguments
in place of the audit-only option. All three paths are absolute and selected
by the administrator. The same audit prerequisites and rollback procedure apply.

```text
--python-supervised-sqlite /srv/redmine/data/redmine.sqlite3 /srv/redmine/private/registry.json /srv/redmine/mirrors
```

For PostgreSQL or MySQL, supply two administrator-owned files using the
[audit configuration](#run-supervised-push-head-audits-in-python) format.
Only `user` and `writer` differ. Use four distinct database accounts.

```text
--python-supervised-server /etc/redmine/audit.json /etc/redmine/approval.json /srv/redmine/private/registry.json /srv/redmine/mirrors
```

Both approval accounts need the audit read grants plus `repositories.url` and
SELECT on `git_host_push_head_apply_policies`, `git_host_push_head_applications`
and `git_host_push_head_application_reconciliations`. Grant the approval writer
INSERT on the latter two and UPDATE on the application columns `status`,
`attempt_count`, `last_error_code` and `updated_at`. Include USAGE on the
corresponding PostgreSQL insert sequences. Keep checkpoint writes separate.

On MySQL, run [the metadata function](../tools/mysql_git_application_guards.sql)
once as the schema administrator in the migrated database. Grant EXECUTE on
`python_git_application_guards` to both approval accounts and both importer
accounts. The definer must retain visibility of the four triggers. Keep TRIGGER
and routine management privileges away from workers. PostgreSQL workers read
the catalog directly. Both engines require the original trigger definitions.
Stop workers before migrations or a database restart. Verify a new approval,
a blocked retry, a replay and a completed import on a disposable database
before enabling schedules. The isolated Rails test
`test/integration/api_test/python_git_application_server_test.rb` requires a
fresh database ending in `_application_test`, `REDMINE_SERVER_TEST_PYTHON`
and the four `REDMINE_SERVER_TEST_{APPROVAL,IMPORT}_{READER,WRITER}` variables.
Run it alone. Its immutable ledger remains until the test database is discarded.

Use the importer's registry and mirror root. Keep the registry in an owner-only
directory with file mode 0600. A separate account owns the mirrors. Keep the
version 2 broker, supervisor and provider accounts separate and use matching
database and root approval policies. The provider child alone reads its token.
The database worker checks the policy, binding, audit, checkpoint and outstanding
work before accepting a fresh observation. Approval queues one application.
Only the importer advances the checkpoint. Use the original run ID to recover
a lost response without making another provider request.

For a blocked retry, issue a root-owned reconciliation ticket against a distinct
fresh audit of the same target. The worker checks the archived observation,
ticket, retry cause, database time and local Git ancestry before reopening the
application. It records the proof and resets the retry counter in one transaction.
The window ends at the earliest of ticket expiry, 120 seconds after the fresh
audit observation and 120 seconds after the new provider observation. Retain
the ticket and proof for receipt checks. Do not change the database by hand.
If the supervised option is absent, the original Rails approval path stays active.

### Import an approved push-head application

With the version 2 broker policy, the standalone worker processes an
existing application by ID. Run it as the database owner (`rails_uid`).
Set `REDMINE_GIT_SYNC_REGISTRY`, `REDMINE_GIT_SYNC_MIRROR_ROOT` and
`REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR`. Use `REDMINE_GIT_SYNC_NATIVE_SQLITE_DB`
for SQLite. On PostgreSQL or MySQL set `REDMINE_GIT_SYNC_NATIVE_DB_ENGINE`,
`_SOCKET`, `_NAME`, `_USER` and `_WRITER` with the same full prefix. Select
the same database as the launcher and dedicated importer roles. Both need
the approval read grants plus SELECT on `changesets`, `changesets_issues`,
`settings.value`, `projects.lft,rgt`, `repositories.root_url,path_encoding,extra_info`,
`users.id,type,login`, `email_addresses.user_id,address` and `issues.id,project_id`.
The importer writer needs the application UPDATE columns above plus `processed_at`,
INSERT on `changesets`, `changes`, `changeset_parents` and `changesets_issues`,
and UPDATE on `repositories.extra_info,git_host_checkpoint_ref,git_host_checkpoint_sha`.
Include USAGE on PostgreSQL insert sequences. The importer must not create
approvals or reconciliation records. Keep the provider UID, fetch UID, broker UID and
resolver UID separate. The importer reads the public apply policy and the
local mirror. It does not need a provider token or network access.

```sh
python3 tools/git_host_sync_worker.py --application-id 37
```

Use a migrated database with the original application and reconciliation
triggers. The importer verifies the approval against the stored audit and both
policies. For reopened applications it also checks the root-owned proof archive
and the database clock. Leave the archive readable by the importer's primary
group. Keep the mirror at the approved head until import finishes.

The changesets, issue references, checkpoint and application completion commit
together. A pending or failed webhook prevents import. Policy changes, binding
drift and expired reconciliation windows block the application. A retry uses the
same ID and stops after three attempts. Inspect the application receipt before
retrying an uncertain result. Never edit the queue or the audit by hand.
Version 2 does not accept version 1 delivery or manual recovery commands.
Drain pending work, remove all `REDMINE_GIT_SYNC_NATIVE_*` variables and remove
the supervised launcher option to return to Rails. Restart both services.
Retain the original ledger and proof archive.

### Schedule missed push checks

Use this optional Linux timer with the [supervised approval broker](#approve-and-reopen-push-head-applications-in-python)
and [private mirror importer](#schedule-approved-private-mirror-imports).
It checks one branch of one connection on GitHub, GitLab.com, Bitbucket
Cloud or Azure DevOps Services. Both timers are off by default.

1. Verify the version 2 broker, launcher and audit state sockets. Use the
   same deployment ID and generation in the audit and apply policies.
   Enable the connection in both policies and in the database approval
   policy. The apply policy selects the repository, remote, branch,
   mirror and supervised provider files.
2. Prepare a separate version 1 readback binding, read-only API token
   and mirror configuration for the fetch UID. Use mode 0600 files in a
   private 0700 directory. The examples use `/etc/redmine/head-sync/41`.
   Match the approved project, provider, repository and branch. Grant
   traversal to the mirror path. Keep the provider UID's files separate
   and inaccessible to the fetch account. Keep database and mirror write
   access out of the fetch account.
3. Install the [service](../config/systemd/redmine-git-host-head-sync@.service)
   and [timer](../config/systemd/redmine-git-host-head-sync@.timer) under
   systemd. Adjust the fetch account and paths. Use a root-owned source
   tree and an isolated interpreter. Run `systemctl daemon-reload`.
4. With a disposable connection, start
   `systemctl start redmine-git-host-head-sync@41.service` once and review
   the journal. After checking the result, wait at least six hours before
   starting `systemctl enable --now redmine-git-host-head-sync@41.timer`.
   Stagger connections. The ledger allows at most four reservations per
   connection in 24 hours and enforces a six-hour minimum interval.
   A reboot can pause reservations for a day. Do not clear the ledger.

A queued webhook or missing checkpoint skips provider reads. The first
observation uses three API reads to check repository identity around
the branch read. Matching heads only record the audit. A committed
divergence requests a fresh, independent observation through the broker.
The observations must agree within the approval window. A successful
handoff returns an application ID. Only the separate import timer can
advance the mirror and database automatically. It verifies the exact
approved head and fast-forward ancestry. No webhook is generated.

The journal records the run ID and request fingerprint before reservation.
After a timeout or error, inspect that run and its application receipt
before retrying. Resolve outstanding fences through the audit resolver.
For an uncertain approval, use the existing apply command with the
original audit run ID and provider configuration paths. An existing
receipt is returned without repeating the provider observation. A
blocked application still needs operator review and a reconciliation
ticket. Keep the ledger and proof archive during rollback. Disable
`redmine-git-host-head-sync@41.timer` with `--now`, wait for any active
service to finish and inspect pending applications before stopping
the independent importer.

### Schedule approved private mirror imports

On a single Linux host, use the optional version 2 scheduler after the audit and
approval steps above. It supports GitHub, GitLab.com, Bitbucket Cloud and Azure
DevOps Services. Start with one bare branch and a matching imported checkpoint.
Use the same plugin-free SQLite, PostgreSQL or MySQL database, version 2 policies, registry, lock
directory and proof permissions as the manual importer. Keep the mirror operator
separate from the database, broker, fetch, resolver and provider accounts.

The examples in [config/systemd](../config/systemd) use connection 41 as
`redmine-git-host-sync@41.timer`. Adapt the paths and accounts to the installation.
Install the root-owned source-only tree and private credentials described below.
Give the mirror operator ownership of `/var/lib/redmine-mirrors` and the bare
repository at `/var/lib/redmine-mirrors/41/repo.git`. Grant the database worker
read and traversal access through the dedicated `redmine-mirror-read` group.
Only those two accounts should belong to this group. Keep the operator's token
outside the mirror and unreadable to the worker.

The service template defaults to SQLite. For PostgreSQL or MySQL, install
[the database override](../config/systemd/redmine-git-host-sync-server.conf.example)
as `/etc/systemd/system/redmine-git-host-sync@41.service.d/database.conf`.
Match the approved importer's database, reader, writer, registry and lock
directory. Use the private socket directory for PostgreSQL or change the engine
to `mysql` and specify the socket file. Use the MySQL metadata function and
grants described above. Keep passwords and provider credentials out of the unit.
The override clears the SQLite setting and removes write access to its directory.

Install the packages in `requirements-python-import.txt` into the dedicated
`REDMINE_GIT_SYNC_NATIVE_DRIVER_DIR` for the service interpreter. Use a canonical
absolute path with root ownership and no group or other writes or symbolic
links throughout the tree and its parents. Keep `-I -S -B` on the command line.
The v2 worker checks the driver directory and package origin before loading
the driver. It requires only Unix sockets. Keep the database socket and
driver directory outside private temporary directories and home directories.

Before deployment run the isolated application test above on a second fresh
database with `REDMINE_SERVER_TEST_SCHEDULE=1`. It exercises the timer command
with real local Git references and Unix socket frames. It simulates account
separation, operator policy files, the driver installation ownership and remote
transport. Check the installed units and real operator separately.

Create two mode 0600 JSON files in separate mode 0700 directories owned by their
respective service accounts. Both files must contain these exact shared fields.

| Field | Value |
| --- | --- |
| `version` | Integer 2. Version 1 remains reserved for signed deliveries. |
| `connection_id`, `repository_id` | Positive database IDs |
| `provider`, `ref` | Approved provider and full branch ref |
| `identity` | The application's 64-character binding digest |
| `socket_path` | `/run/redmine-mirror-41/operator.sock` |
| `socket_gid` | Numeric GID of the dedicated group |

Add only `operator_uid` to the worker file `/var/lib/redmine/sync/41.json`.
In the operator file `/etc/redmine/mirrors/41/service.json`, add `peer_uid`
(the database UID), `mirror_path`, `remote_url`, `fetch_config` and
`credential_config`. Use absolute paths and the approved canonical HTTPS URL.
The separate fetch and credential files retain their version 1 formats.
Restart the operator whenever its service configuration changes.

Create the private database, registry and lock directories before starting the
units. Use the same lock parent ownership as the gateway. New mirror files must
inherit the read group. Install all three templates, reload systemd, start
`redmine-git-host-mirror@41.service` and wait for its socket. Run
`systemctl start redmine-git-host-sync@41.service` once and check the receipt.
Enable `redmine-git-host-sync@41.timer` with `--now` for periodic checks.
Stagger passes that share a registry. Monitor refusals and failed units.

Each pass selects at most one pending approval. Competing work, expired proof
or a changed binding prevents automatic import. The authenticated socket carries
an application ID, two commit IDs and a digest of the local and remote binding.
The operator trusts the worker UID to check approvals. It independently restricts
updates to its fixed remote and a fast-forward from the checkpoint to the exact
approved tip. If already at that commit it skips network access. A lost reply
can therefore be retried without another fetch. A fetch refusal leaves the
import attempt count unchanged. Stale approvals need operator review.
The scheduled worker rereads its version 2 configuration before requesting
a fetch and after the reply. A changed configuration stops the handoff without
charging an import attempt. An interrupted or refused import can leave the
mirror ahead of the database. Inspect the receipt, mirror and checkpoint before
manual recovery. For a moved remote tip, stop the timer and investigate the
approval before proceeding. The scheduler cannot approve a new head.

To roll back, disable the timer with `--now`, wait for any active worker to finish
and stop the mirror service. Preserve the database, approval evidence and mirror.
Use the manual importer above for an approved head already present locally.

### Schedule signed deliveries alongside missed push checks

On a version 2 broker, use a separate signed delivery schedule for the same
initialized branch. Without a signed importer, pending deliveries prevent
missed push checks from reading the provider. The signed scheduler accepts
one due delivery per pass. The application scheduler still accepts only
independently approved observations. Both remain opt-in.

1. Use the [approved private mirror setup](#schedule-approved-private-mirror-imports)
   with the same database, broker roles, private registry, repository locks,
   mirror and root-owned apply policy. The policy must list the connection
   and match the signed branch and repository. The signed worker uses its
   remote and mirror binding only. It cannot approve a missing push.
2. Create a second pair of worker and operator configurations with the
   same fields, IDs, digest, remote, branch, mirror and account ownership.
   Set both schedule files to version **3**. Keep the broker at version 2
   and the fetch and credential files at version 1. Use a separate socket,
   for example `/run/redmine-mirror-signed41/operator.sock`. Install the
   worker file at `/var/lib/redmine/sync/signed41.json` and operator file
   at `/etc/redmine/mirrors/signed41/service.json`. Override the operator's
   `ReadWritePaths` to allow only the existing mirror directory
   `/var/lib/redmine-mirrors/41` by resetting the list before setting it.
3. For a server database adapt the database override for
   `redmine-git-host-sync@signed41.service`. Use the [signed push roles](#standalone-signed-push-import)
   with additional SELECT on `git_host_push_head_applications` columns
   `git_host_connection_id`, `repository_id` and `status` for both accounts.
   Omit recovery writes for this schedule. Do not grant application writes.
4. Reload systemd and start `redmine-git-host-mirror@signed41.service`.
   Test `redmine-git-host-sync@signed41.service` once with a disposable
   signed push. Check the delivery, changesets and checkpoint. Enable
   `redmine-git-host-sync@signed41.timer` and stagger it with the application
   timer. Both must use the same single-worker lock.

The operator checks the delivery ID, branch binding and mirror identity.
It advances from the checkpoint to the signed commit only if that commit
is on the fetched branch. A newer tip can therefore cover multiple queued
pushes. An already imported commit satisfies the delivery without fetching
or moving the checkpoint. The approval protocol still requires an exact tip.
A lost response can be retried with the mirror at the signed target.
The worker rechecks the schedule around the fetch and inside the database
transaction. A changed binding rolls back the database write. The mirror
can already be at the signed target when this happens.

A pending or failed application blocks a competing delivery. Stop both
timers and inspect the delivery, application and current mirror before
manual reconciliation. Preserve both records. For rollback disable the
signed timer with `--now`, wait for the worker to exit and stop its mirror
service. Queued deliveries still require a signed importer.

### Process one signed pending push

As the non-root application worker UID, inspect one retry-ready delivery with canonical database IDs:

```sh
python3 tools/git_host_sync_pending_inspect.py --connection-id 41 --repository-id 72 --delivery-id 91
```

The bounded result contains the provider, ref, before/after SHAs, repository checkpoint, binding identity digest, and `observed_at`; `authoritative` is always `false`. It is a point-in-time database observation, not a claim, lease, one-time grant, fetch permission, or proof of the current provider head. It never returns a remote URL, token, or mirror path. Match the provider and ref against the separate operator-owned fetch configuration yourself. A missing, delayed, completed, failed, mismatched, or unbound delivery is refused without changing the database or mirror.

As the separate non-root mirror operator UID, use the existing fixed-host manual fetch or trusted private fetch bootstrap with its owner-only configuration and an independently confirmed expected SHA. The application worker cannot read that operator credential or run the fetch on its behalf. After the fetch succeeds, run only the selected delivery as the application worker UID:

```sh
python3 tools/git_host_sync_worker.py --connection-id 41 --repository-id 72 --delivery-id 91
```

Targeted mode shares the normal single-worker and mirror locks, rechecks the exact ready binding, provider/ref/SHAs and checkpoint, and then uses the existing Git verification and the selected import transaction. It does not enumerate or retry another pending delivery. Its import and retry result is subject to the same 12-attempt limit as the ordinary worker. The no-argument worker still processes every ready delivery. An inspection can become stale before fetch or import; rerun it and investigate any refusal. Neither command adds automatic fetching or cross-UID coordination.

Maintainer rule: keep the target bridge read-only and data-free on refusal; validate exact IDs and the fixed response schema in the Python caller. Add paired Ruby producer and Python consumer schema tests, including malformed field types, whenever target payload or provider fields change. The inspector output must remain non-authoritative, and targeted mode must never call the list or reconcile commands. Preserve the existing worker, mirror, and repository lock order and test concurrent replacement, retries and unrelated pending deliveries.

The owner-operated `python3 tools/git_host_sync_reconcile_inspect.py CONNECTION_ID REPOSITORY_ID` command can inspect one existing sync binding against its trusted local mirror after a suspected missed webhook. It uses the same owner-only registry, worker and mirror locks, and bounded Rails repository lock. `possible_missed_event` means that one validated local head strictly descends from the checkpoint and no pending or failed delivery was observed in two matching database reads. `up_to_date_at_mirror`, `queued_work`, and `uninitialized` are also historical local observations. The command performs no provider request or import and cannot prove current host state; ingress immediately after the second read remains possible. Investigate the provider and signed delivery history before taking any action. Keep all schedulers for the same binding under one application root; multi-root and multi-host locking are unsupported.

Maintainer rule: keep missed-push inspection read-only. Accept only canonical positive decimal IDs, validate the exact active binding and checkpoint Changeset in both Rails samples, pass the observed sole-head SHA as `LocalGit.verify_push`'s expected value, and classify a candidate only after checkpoint ancestry and a different head SHA are proved. Preserve the worker-to-mirror-to-repository lock order, no-network Git environment, 300-second propagated deadline, sanitized bounded output, and four-provider/three-database race and identity tests. An unsigned mirror observation must never create a delivery, advance a checkpoint, or authorize changeset or issue writes.

Credentialed Git host readback requires a local broker before any provider request. The default backend uses Rails. For the optional Python backend see [Standalone change request workers](#standalone-change-request-workers). The fetch UID owns the binding and token files in 0700 directories with 0600 files. A distinct Rails UID runs the broker and all Rails/plugin initialization; the Rails UID must be unable to traverse the credential directories. Install the application source as root-owned, without group or other write permission. Install `/etc/redmine/git-host-rails-broker/policy.json` as root-owned mode 0644 with exactly `version`, `fetch_uid`, `broker_uid`, and `ipc_gid` (positive integer IDs, version 1, distinct UIDs). The policy directory must be root-owned and not group or other writable. The fixed socket path is `/run/redmine-git-host-rails-broker/bridge.sock`; create its parent as root:`ipc_gid` mode 0750 and the socket as root:`ipc_gid` mode 0660. Only the fetch and Rails UIDs belong to this IPC group. A root-owned systemd socket unit should create the socket and pass it as fd 3 to a service running `/usr/bin/python3 -I -S /opt/redmine/tools/git_host_rails_broker.py` as the Rails UID. Set `LISTEN_PID`/`LISTEN_FDS` through systemd socket activation; do not manually start the service with an arbitrary socket. Give the service no DAC-bypass capability, hide the credential directories with `InaccessiblePaths`, and keep token values out of its environment. The broker checks client peer credentials; the client checks credentials on each reply. The Rails environment must obtain its database settings without exposing the provider token.

Stop the readback, discovery, snapshot, refresh and reconcile schedules before moving credentials to the fetch-only directories. Verify that the Rails UID cannot open a known token path, and that the fetch UID cannot run any direct `rails runner` bridge through the Git tools. Then start the socket and broker, run the synthetic broker privilege test and one bounded local readback with fake provider responses, and only then resume credentialed schedules. Missing policy, socket, correct UID, fixed source ownership or broker response refuses the command before a token or provider request. Signed-push and recovery Rails callers must run under a UID distinct from the fetch UID; their direct Rails subprocess guard also requires the root-pinned broker policy. If the host cannot enforce this separation, keep credentialed schedules stopped. On rollback, stop those schedules and broker, preserve the token-inaccessible directories, and assess whether token rotation is needed; do not restore same-UID Rails execution.

The separate provider-head readback command can check the configured sole branch after a possible missed push. Run it as the non-root fetch owner of both private 0600 operator configurations and the separate read-only API token. The binding configuration is the one described below for change-request readback; the mirror configuration is the existing manual fetch binding. The command requires the same fixed cloud provider in both configurations, a canonical remote derived from the bound repository path, and an active, unique, reference-only Rails sync binding with the expected stable repository identity. It accepts GitHub, GitLab Cloud, Bitbucket Cloud, and Azure DevOps. The branch comes from the mirror configuration, never from a response or command-line ref argument.

```sh
python3 tools/git_host_sync_provider_head.py --binding-config /private/redmine-git-readback/binding.json --mirror-config /private/redmine-git-fetch/binding.json --connection-id 41 --repository-id 72 --fetch
```

An explicit `--fetch` allows exactly three fixed-path provider GETs: repository metadata, one branch/ref, and repository metadata again. The command verifies the stable repository ID and canonical path before and after the branch read, requires an exact branch name and 40-character commit SHA, and rechecks the Rails binding and both private configurations. It follows no provider response URLs and returns only a point-in-time `provider_head_sha` with `authoritative: false` and `persisted: false`. Run `git_host_sync_reconcile_inspect.py` separately under its configured worker UID. Confirm that the worker registry selects the provider result's `ref` before comparing its local `mirror_head_sha` with `provider_head_sha`; the two commands have different file-ownership boundaries. A matching SHA does not authenticate an unsigned mirror observation or authorize an import. A mismatch requires investigation of signed deliveries and provider history before the existing manual fetch or any later recovery action. No Changeset, checkpoint, Issue, mirror, or delivery is written by provider-head readback. The three GETs are not an atomic provider snapshot, so a subsequent branch move or path reassignment remains possible. Live tenant token scopes and provider response variants require separate validation before deployment.

### Manual recovery after a missed push

The recovery commands authorize one fast-forward import from an existing checkpoint to one provider-observed branch tip. They never create a webhook delivery or run unattended. Recovery is disabled without the fixed `/etc/redmine/git-host-recovery/verification.json` public verifier, the separate confidential `rails-launch.json`, an operator signing key, and a plugin-free importer. An administrator must provision a unique deployment ID and Ed25519 key per environment. `/etc` and `/etc/redmine` must be root-owned and not group/other-writable; their recovery child directory and both fixed files must share one root or delegated administrator UID distinct from the importer. The launch file must be mode 0640, owned by that administrator and grouped to the importer EGID. The operator must not be in that group or have launch-file read access. The operator-owned 0600 manifest must bind the verifier digest, key fingerprint, deployment ID, importer UID/GID, lock directory, and administrator/launch file stat identity. The operator reads the public verifier and manifest, never Rails boot secrets.

For standalone recovery, use the same version 1 worker policy and environment
as signed push import. Both snapshot and apply require the administrator files
even when no Rails process runs. Pin the selected database in the launch file's
`env.DATABASE_URL` using the exact format for that backend.

- `sqlite3:/srv/redmine/production.sqlite3`
- `postgresql:///redmine?host=/srv/redmine/socket&port=5432`
- `mysql2:///redmine?socket=/srv/redmine/socket/mysql.sock`

Use the actual database name and canonical socket or file path. Use only ASCII
letters, digits, slashes, underscores, dots and hyphens in the path. Omit
credentials and additional parameters. Native server recovery rechecks the
socket identity before committing. The verifier must name the
configured lock directory. Provision it under a parent owned by a different
user without group or other write permission. Switch all writers together while
schedules are stopped.

Native recovery allows up to 1,000 commits in the signed range and 1,000 new
issue links. The mirror must meet the signed import limits. The changesets,
links, checkpoint and recovery audit commit together. Recovery never creates or
updates a webhook delivery. It requires the original unexpired grant on replay.
The native commands never contact a provider or start a Rails process.

All web and importer processes must use the same effective UID and GID, with one administrator-pinned 0700 repository lock directory owned by that UID. The separate mirror-fetch UID and importer must be able to open and exclusively flock the **same mirror directory inode** in both directions; an unreadable mirror or unsafe directory mode disables recovery. This is a single Linux host procedure for complete public SHA-1 Git mirrors on the four fixed cloud hosts. Stop if any role, lock, file ownership, plugin, provider token scope, or trusted one-way artifact transfer precondition cannot be verified. The operator token needs only provider read access. Keep signing keys, tokens, grants, Rails launch values, private registries, and probe output out of Git and logs.

1. Investigate the signed delivery journal and run the read-only mirror and provider-head checks above. Require one active sync binding, an existing checkpoint Changeset, and no pending or failed signed delivery. Obtain the exact target SHA from a fresh provider-head observation and use a new 32-hex challenge.
2. As the importer UID, capture a before-binding artifact with `python3 tools/git_host_recovery_binding_snapshot.py --connection-id 41 --repository-id 72 --challenge "$CHALLENGE" --output /private/importer/before.json`. Transfer only its canonical nonsecret bytes into a new operator-owned 0600 file under an owner-only directory; the deployment must provide and rehearse this one-way transfer.
3. As the separate operator UID, start the signer with `python3 tools/git_host_recovery_grant.py --binding-config /private/operator/binding.json --mirror-config /private/operator/mirror.json --key-file /private/operator/key.pem --manifest /private/operator/manifest.json --before-snapshot /private/operator/before.json --after-snapshot /private/operator/after.json --output /private/operator/grant.json --challenge "$CHALLENGE" --connection-id 41 --repository-id 72 --expected-head "$TARGET_SHA"`. It performs three bounded provider GETs and emits one `awaiting_after_snapshot` JSON line to stderr. Only after that line, use a second importer session to capture the after artifact with the same snapshot command and a new importer output path. Atomically transfer its nonsecret bytes to the new operator-owned after path within the signer's at-most-60-second monotonic wait. If the transfer, binding, provider readback, or deadline fails, discard the attempt and start again with a new challenge; do not reuse an expired grant.
4. Use the existing operator mirror-fetch command with the same fixed mirror configuration and `--expected-sha "$TARGET_SHA"` to fetch the signed target under the shared mirror flock. Transfer the signed grant envelope into a new importer-owned 0600 file under an owner-only directory; do not transfer the private key or provider token. As the importer UID, set the trusted `REDMINE_GIT_SYNC_REGISTRY` and `REDMINE_GIT_SYNC_MIRROR_ROOT` paths and run `python3 tools/git_host_recovery_apply.py 41 72 /private/importer/grant.json` before its 300-second expiry.
5. Confirm one `completed` audit with a read-only importer-side database query, the exact target checkpoint and complete Changeset range; a byte-identical replay before grant expiry may return `completed` without new writes only while the mirror still points at the signed target. If a later signed webhook advanced the checkpoint, a replay before grant expiry may return `superseded` only when the audit, delivery, Changeset and mirror agree. A refusal leaves the checkpoint, new Changesets, Issue links and audit unchanged. Investigate and issue a fresh grant instead of editing or deleting an audit. To disable recovery before an apply, remove the fixed verifier through administrator change control; after a completed apply, preserve the audit and imported history during code rollback.

Maintainers must retain raw-byte Ed25519 verification against the fixed administrator key, strict grant and deployment binding, bounded provider readback, mirror-directory flock before repository flock and database row locks, exact old-to-target revision-set import, and post-audit verifier/expiry/launch checks before commit. Ingress must revalidate the current secret, binding and normalized event under its connection row lock before recording a signed delivery; a concurrent secret rotation returns 401, and binding or lock drift returns 503 without a receipt. Preserve rollback and race tests on SQLite, PostgreSQL and MySQL with both supported MySQL adapters and four-provider identity tests. The operator snapshot and provider observation hashes are audit evidence, not import authority; Rails independently validates the grant, current database and mirror. No live deployment or plugin compatibility has been certified by the synthetic tests.

Operational rule: invoke sync imports only through the owner-operated Python worker and its isolated Rails CLI. In-process calls to `SyncBridge.import` bypass the worker's verification of the authenticated event and local head and sanitized Git environment. Every mirror writer must hold the shared directory lock and advance the sole local head only by fast-forward. Revalidate the authenticated event, object graph, transaction rollback, and repository bindings before changing this boundary.

Engineering rule for any future networked mirror writer: keep the provider and canonical public HTTPS remote in an owner-only local binding, pin the validated public IP for that host, reject inherited home-directory credentials and hooks, attest the freshly fetched branch tip, and preserve the shared mirror lock and the worker's independent signed-delivery and checkpoint checks before import.

Automatic signed-push rule: activate one-delivery passes only after a sole-head mirror and its matching Changeset checkpoint are established. Run `git_host_mirror_private_fetch.py --serve-config` through the root-owned source-only `/usr/bin/python3 -I -S` bootstrap as a separate mirror-operator UID. Keep the operator's fetch, credential and service JSON files in a 0700 private directory; place its 0660 Unix socket in a separate operator-owned 0710 or 0750 directory with a dedicated application-connect group. The application UID must have only its own 0600 coordinator config, registry and mirror read access. Schedule `git_host_sync_auto.py --config` with the fixed registry and mirror-root environment, and retain the single-worker lock for each pass. The read-only `next` bridge must select the oldest ready signed delivery only on the established repository `checkpoint_ref`, assembling its target under one repository lock and database transaction. An unset checkpoint or no matching delivery returns empty; pending deliveries on other refs remain untouched and must not starve the configured ref. Pin the canonical mirror path and device/inode, full provider/URL/ref fetch binding and connection digest; recheck the fetch binding under the mirror lock before network and before ref update. Require one EOF-terminated frame and peer credentials before fetch. An already imported pending delivery skips fetch and uses the exact-target worker's `satisfy` path; target drift or a pre-handoff fetch refusal leaves its retry count untouched. Rehearse first import, repeat-empty, later-head satisfaction, and in-flight shutdown with a disposable database and controlled transport. Stop the timer and operator service to roll back; preserve the mirror and signed delivery journal. This path does not bootstrap branches or recover missed webhooks.

README status rule: keep the root Git-host summary aligned with implemented opt-in behavior. Name cloud hosts precisely, state the prebootstrapped single-branch mirror and checkpoint plus separate operator-service and scheduler requirements, and leave missed-webhook reconciliation marked unfinished until it is implemented and verified.

The repository's persistent reference-only flag also reserves its import path after an enabled connection is deleted. Legacy UI and scheduled fetches must remain disabled during connection replacement, including when a caller holds a stale repository object. A registry import without a current enabled binding is rejected. On Windows, a repository that was previously activated for sync remains fail closed after connection deletion.

The optional operator fetch command adds a bounded, read-only network step for public repositories on the fixed GitHub, GitLab, Bitbucket Cloud, and Azure DevOps cloud hosts. An owner-only local file fixes the mirror, provider, canonical HTTPS URL, and sole branch. The operator supplies the after SHA of a verified pending delivery; this command cannot authenticate a delivery and must never be used as an import authority. It holds the existing mirror-directory lock from validation through fetch and either first-head creation or fast-forward ref update. A fixed-host public IPv4 answer is pinned for libcurl, with redirects, proxies, credentials, alternate protocols, local URL rewrites, Git includes, hooks, and external filters disabled or rejected. The fetch subprocess fixes `HOME`, `XDG_CONFIG_HOME`, and `CURL_HOME` to `/dev/null` so user-home credential files cannot supply authentication; its explicit Git configuration also disables credential helpers and reference-update hooks. The fetch downloads Git objects, reads the single fetched branch tip from a temporary `FETCH_HEAD`, and removes that file. To initialize a mirror, create an owner-owned bare repository with no refs and a symbolic HEAD matching the configured branch (for example, `git init --bare --initial-branch=main`). The fetch creates the first and only branch only when the freshly fetched tip exactly equals the operator-supplied expected SHA; a zero-SHA compare-and-swap prevents a concurrent ref from being overwritten. For an existing sole head, the expected commit must remain both a descendant of the current head and an ancestor of the fetched remote tip. A stale owner-controlled `FETCH_HEAD` from an interrupted attempt is removed before fetching; unsafe residue is rejected. A successful command leaves no remote-tracking ref or `FETCH_HEAD`. The Python worker still verifies the authenticated delivery and repository checkpoint under the same lock before the Rails import. A missing or rewritten remote branch, non-fast-forward change, or mismatch in the signed pending delivery requires operator investigation. Multi-branch mirrors, automated polling, private self-managed fetch, multi-host locking, and missed-event reconciliation remain open. Bound fetch time, memory, and individual output-file size are not an aggregate disk quota; provision one on the mirror filesystem.

For one public GitLab Self-Managed repository, the mirror operator may use the ordinary fetch command with `--public-gitlab`, a verified pending delivery SHA, and a version-2 owner-only binding file. This manual option requires an HTTPS instance at the URL root on port 443, a lower-case public DNS name, a canonical repository path ending in `.git`, and exactly one branch. The file has exactly `version`, `mirror`, `provider`, `provider_instance`, `remote_url`, and `ref`; set version to integer 2 and provider to `gitlab`, and make the instance name match the URL host. Keep the file in an operator-owned mode 0700 directory with file mode 0600. The operator must compare the instance, repository path, branch, and expected SHA with the existing signed GitLab connection and pending delivery. This command cannot verify that connection by itself. It checks both returned A and AAAA addresses, refuses any nonpublic address, and pins one vetted IPv4 for Git while retaining TLS hostname verification and disabled redirects and proxies. Use no credential file, private bootstrap, or auto service with this option. A provider rename, DNS failure, mismatched SHA, or fetch refusal requires operator review; stop invoking the command to roll back and retain the mirror and delivery journal. No external Self-Managed instance was available for a live compatibility test, so validate the exact host, TLS chain, public DNS, and egress policy before deployment. This option does not add private Self-Managed fetch, automatic polling, multi-branch import, or missed-webhook reconciliation.

For one explicitly selected private repository on a fixed cloud host, install the fetch scripts and all imported `tools` sources in a root-owned, group/other-nonwritable source-only tree. Remove `__pycache__` and `.pyc` files before activation; an operator-writable development checkout cannot be the private fetch entry point. Run the trusted bootstrap as the non-root mirror operator with `/usr/bin/python3 -I -S`:

```sh
/usr/bin/python3 -I -S /opt/redmine/tools/git_host_mirror_private_fetch.py --config /private/redmine-git-fetch/binding.json --credential-config /private/redmine-git-fetch/credential.json --expected-sha "$TARGET_SHA"
```

The binding file is the existing owner-only mirror, provider, canonical HTTPS URL, and sole-branch configuration. Place the separate credential JSON outside every Git worktree, bare mirror, and source tree, under an operator-owned mode 0700 directory; the file must be operator-owned mode 0600 with exactly `version` (integer 1), `provider`, `remote_url`, `username`, and `token`. Its provider and URL must exactly match the binding. Never put the token in argv, environment variables, a Git configuration, logs, or the repository. The bootstrap verifies its fixed code origins and interpreter before importing the fetch module. The fetch resets inherited credential helpers and gives Git only the fixed helper for the exact HTTPS host and path, then rechecks the credential file after fetching and before the local ref compare-and-swap. The legacy public-fetch command rejects `--credential-config` without the trusted bootstrap. Revocation or rotation requires a new operator-only credential file and a fresh fetch attempt; a changed file during a fetch refuses the ref update. An operator with the token and mirror already controls fetch initiation, so protect that UID and its token store. Stop invoking the private bootstrap to disable this optional path; retain the mirror and signed sync records for investigation. A fetched object never creates a delivery or authorizes an import. Validate live token scope, TLS trust, installed ownership, and provider behavior before production activation.

This slice establishes real, opt-in **GitHub, GitLab, Bitbucket Cloud, and Azure DevOps push to changeset** paths using administrator-provisioned local mirrors. Existing receipt-only connections remain receipt-only. The manual public or private repository fetch command can initialize an empty sole-head mirror or advance an existing one; automatic polling, current-state pull request synchronization, and deleted or rewritten history follow in later slices. This slice does not claim complete Python migration or full Git-host synchronization.

The next change-request slice stores selected signed, repository-bound pull or merge request state events in an immutable child event table and exposes a bounded management JSON listing. GitHub opened, reopened, edited, synchronized, closed, and draft-transition actions; GitLab merge request hooks; Bitbucket Cloud created, updated, fulfilled, and rejected events; and Azure DevOps created and updated events are eligible. It never imports issue or review data, fetches a repository, or treats the latest arrival as authoritative state. Reconciliation, comments, reviews, branch associations, and issue linkage remain future work. Preserve the existing signed ingress, repository binding, replay, and API-key authorization rules when extending this journal.

Engineering rule for later PR/MR work: add a provider event only with a repository-bound fixture and a negative identity test, store no raw webhook body or provider credential, and keep the event journal append-only until a separate ordered reconciliation contract is reviewed. The management API must retain the direct-TLS signed envelope, header API key, project permission, and bounded result limit.

The observation endpoint is a read-only, timestamp-ordered view of this append-only journal. It never updates a materialized state row. Equal-time disagreements and comparison overflows return no selected state, and every response is marked non-authoritative. Provider API reads with separately managed credentials and freshness checks are required before claiming the actual current PR/MR state; no webhook-only ordering heuristic can establish that no event was missed.

An operator-only readback command can now compare one known pull or merge request with the provider's current API response. It requires a sync-enabled, active, unique, reference-only repository binding, a private operator binding file, a separate private read-only API token file, and an explicit `--fetch` flag. It makes exactly one GET to the configured provider API, verifies the returned stable repository identity and request number, and returns the point-in-time provider state and its difference from the signed event journal. It does not write Redmine state, discover requests absent from the journal, schedule polling, or repair missed deliveries. A `same` comparison only means the selected fields agree at that read; the journal observation remains non-authoritative. Azure DevOps omits PR URL comparison when the API does not supply `_links.web.href`.

Provision both files as regular 0600 files under an owner-only directory with no symlinked path components, and run the command as that non-root owner. Use a provider token limited to repository or pull-request read access; webhook signing secrets are not API credentials. Example for a GitHub connection (replace the example IDs and paths with the exact existing connection binding):

```json
{"version":1,"connection_id":41,"project_id":5,"provider":"github","provider_instance":"github.com","external_repository_id":"12345","repository_path":"example/sync","token_file":"/private/redmine-git-readback/token"}
```

For Azure DevOps, additionally set `external_project_id` to the lower-case project GUID; `repository_path` is `organization/project/repository`. GitLab `provider_instance` is a lower-case DNS hostname, with HTTPS on port 443 only. If a repository path changes, update the operator binding before readback. The command rejects private or mixed DNS answers, non-canonical host paths, redirects, proxy routing, non-JSON or oversized responses, and mismatched response identities. It does not follow provider-supplied links.

Maintainer rule for later provider API work: keep API tokens separate from webhook signing secrets, match operator configuration against the immutable Redmine binding before DNS, construct fixed provider endpoints rather than requesting webhook or response URLs, and verify stable repository and project identities again in every response. Pin a public DNS answer while preserving the original hostname for TLS verification. Load only compiled system CA locations so inherited `SSL_CERT_FILE`, `SSL_CERT_DIR`, and `SSLKEYLOGFILE` cannot change trust or create key logs. Treat each result as a point-in-time read; a persistent or scheduled synchronization design needs its own freshness, authorization, idempotence, and missed-request discovery review before it can claim ongoing current state.

```sh
python3 tools/git_host_change_request_readback.py --config /private/redmine-git-readback/binding.json --connection-id 41 --number 7 --fetch
```

The separate operator discovery command defaults to the first ten currently
open pull or merge requests for one bound connection. It uses the same private
binding and token files. It first checks the active Redmine binding, then makes
one fixed provider list GET and at most ten serial detail GETs. Every detail
must confirm the bound repository identity and open state. A final Redmine
read rechecks the binding and reports whether the signed event journal contains
any event for each number. Its `possible_missing_event_numbers` are audit
candidates only; `coverage: first_page_only` does not certify that later pages,
closed requests, or inaccessible requests have no missed events. Journal
presence does not establish current state. The command does not write an issue,
repository, receipt, or synchronized state and does not follow response URLs
or pagination links.

```sh
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --fetch
```

An explicit `--pages 2` invocation inspects at most two pages, 20 distinct
numbers, and 22 fixed-host provider GETs. It checks journal presence through
the existing ten-number Rails bridge once per page and rechecks the active
binding after all reads. `coverage: bounded_pages_only`, `pages_fetched`, and
`max_pages: 2` describe this bounded audit, never a complete or synchronized
inventory. Offset pages can drift while requests are opened or closed. For
Bitbucket Cloud, a `next` link is validated only as an exact HTTPS API origin,
bound raw path, fixed filters, and next numeric page; the command constructs
its own URL and refuses opaque or unexpected cursors. No response URL is used
as a fetch target. A failed page, detail, or binding check emits no partial
result.

```sh
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --pages 2 --fetch
```

To audit terminal requests, select one state explicitly. Each invocation reads
only the first provider-filtered page, with at most ten listed requests and ten
fixed-host detail GETs. GitHub's closed list also contains merged requests; the
detail read selects only the requested state. Terminal modes do not support
`--pages 2`.

```sh
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state closed --fetch
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state merged --fetch
```

The `first_provider_filter_page_only` coverage label describes this limited
read. `requested_state` records the selected state; `listed_terminal` counts
entries on that provider page, while `verified_closed` or `verified_merged`
counts entries confirmed by detail reads. `possible_missing_event_numbers`
contains bounded journal-presence audit candidates. The result is read-only
and non-authoritative: it neither inventories later pages nor establishes
complete Git-host synchronization.

Maintainer rule for discovery: preserve the default first-page output and
coverage label. Keep all page and offset URL parameters fixed and the two-page
budget explicit. Treat list entries only as candidate numbers; reject
cross-page duplicates, verify stable repository and project identities with
individual detail reads, check journal presence per ten-number page, then
revalidate the Redmine binding before reporting. Never turn a pagination
link, PR web URL, or webhook field into a fetch target. Preserve the strict
Bitbucket origin, port, raw path, and query validation; unsupported cursors
must fail closed until separately designed and tested.

The manual known-request audit checks at most ten distinct PR/MR numbers that
already have signed journal events. Start with `--after-number 0`; when the
result has `has_more: true`, use its `next_after_number` for another explicit
invocation. The command reads each number from the configured provider's fixed
detail API and compares only the normalized state with the final journal
observation. `same` means those two states agreed at the read; `different`
is a possible missed state-transition candidate, and conflicting or
indeterminate journal observations remain indeterminate. The command does
not compare titles or URLs, discover unknown closed requests, persist current
state, write issues, or repair deliveries. Its `journal_known_page` coverage
is not a full repository or synchronized-state claim.

```sh
python3 tools/git_host_change_request_known_audit.py --config /private/redmine-git-readback/binding.json --connection-id 41 --after-number 0 --fetch
```

Maintainer rule for known-request audits: verify the exact journal number
page, its `has_more` flag, and the active binding again after all provider
reads; any change or failure must produce no partial stdout or cursor. Keep
batch bridge responses limited to number, state, observation status, and
event time. Require an explicit operator invocation, read-only API token,
fixed-host GET, and bounded serial calls. A later persistent sync design
requires an independent freshness, authorization, and idempotence contract.

An operator can persist one bounded page of journal-known provider states with
`git_host_change_request_snapshot.py`. It uses the same owner-only binding and
read-only token files, verifies the active repository binding, reads at most ten
fixed provider detail URLs, and rechecks the exact journal page before one
transaction writes a run header and zero to ten child snapshots. This is a
point-in-time observation, not an authoritative current state or a signed
delivery. It does not change issues, changesets, or journal events. It does not
find unknown requests, follow provider pagination links, run on a schedule, or
repair missing webhooks.

```sh
python3 tools/git_host_change_request_snapshot.py --config /private/redmine-git-readback/binding.json --connection-id 41 --after-number 0 --run-id 12345678-1234-4234-8234-123456789abc --fetch --persist
```

Use a new lower-case UUIDv4 run ID for every fresh poll, including a later
page. Start at cursor zero and use `next_after_number` only when `has_more` is
true. Reuse the same run ID and cursor only after an interrupted invocation:
if that run committed, the command returns its original stored receipt with
`replayed: true` without reading the token or contacting the provider. A replay
does not detect a later provider change. If the current locked database binding,
saved operator binding fingerprint, or cursor differs, the command refuses the
retry. An empty page commits a header
too, so its run ID cannot be silently reused for another cursor.

The header stores connection and repository IDs, the cursor, run ID, binding
fingerprint, page digest, count, and recording time. Child rows store only the
request number, normalized provider state, fetch time, journal observation
status/state/time, and state comparison. No API token, raw response, title, URL,
or webhook body is stored. A `different` result is a possible missed state
transition that still needs operator investigation; `indeterminate` does not
imply agreement. The command is local operator-only and takes one owner-only
per-connection lock. It has a 300-second pass deadline, at most ten serial
20-second GETs, and no automatic retry. Its lock is a single-host control;
multi-host operation requires a separate lease design. Each connection is
limited to 100,000 run headers and 100,000 child rows, then new writes refuse
until an independently approved retention policy exists.

The operator binding is loaded under the local connection lock and read again
immediately before persistence or replay output. A changed binding, including
its repository path, Azure project ID, or token-file path, refuses the pass.
Configuration updates must coordinate on the same lock or wait for the pass
to finish: an uncoordinated edit after the final check cannot be excluded by
this single-process control.

For a bounded refresh of two consecutive signed-journal-known pages, use the
operator-only sweep with two distinct lower-case UUIDv4 run IDs. It composes
the existing one-page snapshot command and returns one or two historical
receipts plus a numeric continuation. Each page writes independently; the
sweep does not create an atomic two-page transaction.

```sh
python3 tools/git_host_change_request_snapshot_sweep.py --config /private/redmine-git-readback/binding.json --connection-id 41 --after-number 0 --first-run-id 12345678-1234-4234-8234-123456789abc --second-run-id 87654321-1234-4234-8234-123456789abc --fetch --persist
```

If `has_more` is true, pass the returned `next_after_number` to a later fresh
invocation with two new run IDs. If the sweep is interrupted, repeat the
original starting cursor and both original IDs: committed pages replay their
saved receipts, while an uncommitted page can complete. A failed second page
does not erase the first page. A timeout can occur after a page committed; a
Rails bridge already started by the child may finish its bounded operation
after the wrapper returns. An immediate retry may briefly refuse while that
bridge finishes. Keep the same IDs and cursor for a later retry rather than
assuming that timeout rolled back a page. The wrapper makes at most 20
fixed-host detail GETs and has a 610-second outer caller deadline with a
300-second hard timeout for each Python child process group. Rate limits and
provider errors do not trigger automatic retries.

The sweep reads only requests already present in the signed event journal.
It does not discover missing requests, schedule polling, change an Issue or
Changeset, or write to a Git host. Every receipt and the combined result are
`authoritative:false`; a replay remains historical and cannot prove current
provider state. Stop invoking this wrapper to roll it back. Keep any saved
snapshot rows for historical continuity.

The optional `git_host_change_request_reconcile_once.py` coordinator can
schedule one persistent historical audit pass for one connection and one
`open`, `closed`, `merged`, or journal-known mode. It uses the first provider
page for each discovery state (at most 11 GETs) or two known pages (at most
20 GETs). A fixed administrator policy, owner-only state, immutable child run
IDs, and a per-connection lock enforce a conservative rolling 24-hour gate.
Unexpected child exit or malformed output keeps the pass `inflight` until
manual recovery checks nested processes and committed receipts. Its candidates
are nonauthoritative audit leads; it cannot establish complete Git-host sync
or repair a missed webhook. GitHub terminal results explicitly identify the
shared first-ten closed-list limit with `coverage_limit`. See
[the coordinator contract](GIT_HOST_CHANGE_REQUEST_RECONCILE_ONCE_PLAN.md)
for provisioning, invocation, coverage, and recovery.

Maintainer rule for bounded reconciliation: stop the timer, hold the old
per-connection lock, and verify direct and separately grouped descendants have
ended before changing policy, state, child code, or dependencies. Keep the
initial known cursor at zero, enforce exact integer cursors and phase-specific
budget/gate invariants, and retain run IDs after uncertain failures. When the
child process graph changes, repeat the disposable SQLite partial-commit and
same-ID replay test; HTTP failures must pass through the bounded four-host
transport fixture. Report only historical `authoritative:false` candidates,
never a complete inventory or permission to repair a delivery.

### Event-driven refresh of signed-journal-known requests

An accepted, repository-bound change-request event now creates one durable
refresh request in the same transaction as its delivery and journal row.
GitHub, GitLab, and Bitbucket use the existing signed webhook checks; Azure
DevOps uses its existing Basic credential over trusted direct TLS. Duplicate
deliveries and body replays do not enqueue another request. The webhook
handler does not contact the provider.

An operator can schedule a conservative, one-pass invocation per connection:

```sh
python3 tools/git_host_change_request_refresh_worker.py --config /private/redmine-git-readback/binding.json --connection-id 41 --once --fetch --persist
```

Keep the owner-only binding and provider token separate from the webhook
secret. The worker account must own the application's `tmp/` directory, which
must not be group or world writable. Its fixed owner-only refresh lock under
`tmp/` serializes passes for a connection even when config paths differ; do
not relocate that lock per config file. Run schedulers for a DB and connection
through one application root; multiple roots, including on the same host,
cannot share this lock and are unsupported. A pass consumes at most one due
event and calls the existing snapshot child for a page beginning at that
event's number. It makes at most ten fixed-host detail GETs; up to nine higher
numbered journal-known requests may
share the page. The worker has a 430-second outer deadline and a 300-second
Python child-group timeout. A separately started Rails bridge can still
commit after that child times out. The saved queue UUID is reused on retry,
so an already committed page replays. Failures wait 5, 15, then 60 minutes;
the fourth failed attempt marks the request failed for operator investigation.
Do not schedule invocations in a tight loop or infer provider rate-limit
headroom from a successful pass.

The event is a trigger, not an ordering or current-state authority. A later
signed event for the same number may be the journal state compared by the
snapshot. Every result remains historical and `authoritative:false`. This
worker does not discover missing requests, update Issue or Changeset rows,
write to a Git host, or perform multi-host distributed locking. Stop the
scheduled invocations to roll it back, and retain the queue and snapshot
history. A failed request is not automatically reset by this slice.

The existing management `change_requests` JSON listing now includes a
`refresh` object for each event with a queue row. It reports only the stored
`pending`, `completed`, or `failed` processing status, attempt count, retry
time, processing time, and sanitized error code. A delayed retry remains
`pending` with a future `next_retry_at`; `refresh: null` means the event has
no queue row, as with older history. `completed` means a saved historical
provider snapshot satisfied that queue item, not that the provider is still
in that state. Investigate terminal failures separately. The listing retains
its 100-event bound and existing direct-TLS, header-API-key, project
permission, JSON, and no-store gates. Keep queue metadata reads bounded to
the authorized connection and listed event IDs; never use this projection
as provider-state or issue-link authority.

An application operator may give one terminal `failed` refresh request one
additional four-attempt cycle. Use the owner-only binding from the same
single-host application root, the request ID and old run ID from private
operations records, and a newly generated lower-case UUIDv4. This is a local
command; it makes no provider request and does not add an HTTP retry route.

```sh
python3 tools/git_host_change_request_refresh_retry.py --config /private/redmine-git-readback/binding.json --connection-id 41 --request-id 72 --expected-run-id 12345678-1234-4234-8234-123456789abc --new-run-id 87654321-1234-4234-8234-123456789abc --retry-failed
```

The command keeps the signed event and database binding, records the previous
run and sanitized error, and queues a new snapshot identity. An exact command
retry returns a replay receipt even if the reset committed before its output
was lost. A different new ID, a second operator reset, a changed binding, or
a used snapshot ID is refused. The scheduled one-pass worker still performs
the bounded provider read. `completed` means a historical snapshot was saved;
neither the operator receipt nor the management listing establishes current
provider state. Stop invoking this command to disable new resets. On code
rollback, retain the additive audit columns and historical snapshot rows;
investigate a request already reset before changing its worker deployment.

Maintainers must preserve the original event and repository binding, the
one-reset database limit, and a fresh snapshot run ID when changing this
operator path. Recheck old-run completion and failure races on SQLite,
PostgreSQL, and MySQL before widening the retry workflow.

### Native Git host journal and issue links

The direct TLS gateway supports native Git host reads on plugin-free SQLite,
PostgreSQL and MySQL. For [server databases](#postgresql-and-mysql-gateway-configuration), use the dedicated variables below.
For SQLite, use the same local database as Puma. Set `REDMINE_GIT_HOST_NATIVE_SQLITE_DB` to its absolute
path in the gateway and leave the legacy connections index owner off. This enables the
connection list, the latest 100 signed change-request events with refresh results,
the observation for a request number, and issue link listings. Set
`REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE=1` in the gateway for historical evidence.
Evidence and link reads recheck the authenticated actor and saved data in another transaction.
A conflict requires a fresh request. No route polls a provider.

To run issue link commands in Python, also set `REDMINE_GIT_HOST_NATIVE_LINK_WRITES=1`
and set `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR` to the same existing private directory used
by Rails and all sync workers. This mode requires local POSIX locks, a process-owned
directory with mode 0700 and a parent without group or other write access.
The process must own the parent unless the recovery verifier pins the directory.
For pinned recovery the parent must have a different owner. The native implementation
checks the current version and command UUID under the repository lock, then commits
the link and receipt together. Reuse the same command UUID and payload when retrying.

Without the native database setting, the gateway retains existing behavior. With native
reads alone, link commands still use the signed Rails path. Webhook deliveries and
connection changes stay on Rails unless standalone mode is selected. Native failures never
replay a request to Rails. Stop the gateway before switching databases or adding plugins.

#### Local Git host pages

With local browser sessions and browser project reads enabled, set
`REDMINE_PYTHON_CORE_BROWSER_GIT_HOST_MODE` to `read`, `read+links`,
`read+manage` or `read+links+manage`. The default is `off`. Project managers
with repository management rights can open **Git hosts** on the overview.
Issue readers with changeset access can open **Change requests** from the issue
when browser issue pages are enabled. Both views require the repository module
and an active project. The connection index supports up to 256 entries.
Set `REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE=1` separately in the browser
service for historical comparisons. Provider URLs are displayed as text.

#### Review discovery history

With historical comparisons enabled, open **Git hosts**, select **Change requests**
and follow **Discovery history**. This link also appears when no event has arrived.
The browser uses the existing repository management permission and requires an
active, synchronized connection with a unique reference-only Git repository.
On a server database, the browser reader also needs SELECT on
`git_host_change_request_discovery_runs`, `git_host_change_request_discovery_items`
and `git_host_change_request_discovered_state_observations`.

The list shows 20 runs per page for the current repository binding, ordered by
descending database ID. Choose **Open**, **Closed** or **Merged** under
**Requested state** to see runs that used that provider filter, including runs
with no results. The filter describes the original discovery query. A request
may have changed state since then. **Older runs** keeps the filter and **All**
clears it. Select a run to review its provider filter, bounded page count and
requests in provider order.
The display number identifies a local run. The page shows whether an event
existed at discovery and separately compares states saved by the
[discovery sync command](#schedule-pr-and-mr-discovery-and-state-comparison).
**Review** counts missing events, different states and inconclusive comparisons.
**Not compared** means the run has no matching sync observation for that number.
This can occur for a discovery-only run or after an interrupted pass. Separate
manual observations never fill those gaps.

The browser checks database identity and the stored comparison digest. It has
no access to operator configuration or tokens and cannot independently verify
provider input or confirm current host state. Reopen the list after a new sync
to review newer evidence. A changed binding or inconsistent record can make
history unavailable. Disable the historical comparison flag and restart the
browser service to hide these pages without deleting records.

#### Git host changes

Both write options require the shared `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR`
described above. The `links` option permits users who can manage issue relations
to link a connection ID and request number with a current provider snapshot.
The `manage` option needs the absolute path to the same private 32-byte derived
key as the standalone gateway in `REDMINE_GIT_HOST_SECRET_KEY_FILE`. Enable it
only on trusted instances. Each mutation requires the manager's current password.
Only administrators can create or delete synchronized bindings. Deleting a
connection removes dependent history and leaves the repository reference-only.
Keep form bodies out of logs. Browser pages use local sessions even with REST
disabled. Route signed deliveries and API clients to their existing gateway.
The browser service does not receive webhooks or poll remote hosts.

#### PostgreSQL and MySQL gateway configuration

Use a disposable, fully migrated server copy without plugins. Install the
[server drivers](#direct-postgresql-and-mysql-reads). Choose one native
database per gateway. Leave `REDMINE_GIT_HOST_NATIVE_SQLITE_DB` unset on
server installations. The gateway uses its own environment variables.

| Variable | Value |
| --- | --- |
| `REDMINE_GIT_HOST_NATIVE_DB_ENGINE` | `postgresql` or `mysql` |
| `REDMINE_GIT_HOST_NATIVE_DB_SOCKET` | Absolute local socket directory for PostgreSQL or socket file for MySQL |
| `REDMINE_GIT_HOST_NATIVE_DB_NAME` | Migrated database name |
| `REDMINE_GIT_HOST_NATIVE_DB_USER` | Reader with SELECT access and API token timestamp updates |
| `REDMINE_GIT_HOST_NATIVE_DB_WRITER` | Separate account for native link writes or standalone mode |

Give the writer read access, API token timestamp updates and the operations
required by the enabled routes. Link commands use `LINK_GIT_REQUEST`.
Standalone mode also needs `CREATE_GIT_CONNECTION`, `DELETE_GIT_CONNECTION`
and `RECEIVE_GIT_DELIVERY`. See `tools/python_catalog.py` for the tables
and columns. Grant sequence usage for inserts on PostgreSQL. Keep all
foreign keys enabled. Revocation checks the connection and discovery
constraints before deletion. Retained policies, applications, audits or
recovery records block revocation.

Use the TLS, lock and key settings below. For mixed operation, configure
Puma for the same database and shared repository locks. Stop writers
before switching modes. Test the gateway with the server integration
suite using `-i /direct_Git_gateway/`. Check signed deliveries, replay,
journal and issue links, then verify revocation against a disposable
repository. A busy writer can return 503. Retry the original delivery
or command with the same identifier. To revert, stop the gateway, remove
the native settings, restore the signed Puma configuration and restart.

The server gateway accepts pushes and queues refreshes. It does not run
provider polling or mirror imports. Keep compatible Rails workers for
those jobs until the standalone workers support server databases.

#### Standalone Git host gateway

Set `REDMINE_GIT_HOST_NATIVE_ONLY=1` to serve all nine operations in
`tools/git_host_ingress_gateway.py` without Puma. Use the fully migrated plugin-free
schema, native database, repository lock directory and direct TLS settings above.
Keep the legacy index owner off and native link writes enabled. Historical evidence
still requires its own switch. The Puma socket and shared transport key are unused.

Set `REDMINE_GIT_HOST_SECRET_KEY_FILE` to a private process-owned file containing exactly
32 raw bytes. Existing installations must provision the same dedicated key returned by
`Rails.application.key_generator.generate_key('redmine-git-host-secret-v1', 32)`.
Transfer it directly to protected storage without logging or printing it. Keep the
Rails master key and transport key separate. A new Python-only installation can provision
a new random key before creating any connections. Preserve it with the database and
verify an existing delivery on an isolated copy before switching. Changing the key alone
makes previously stored connection secrets unreadable.

Connection management uses a header API key. Only administrators can bind a repository
for synchronization or revoke a synchronized connection. Revocation retains the
repository's reference-only policy. Protected audit or recovery records block removal.
Provider deliveries use their own authentication even when the REST API is disabled.
The gateway verifies the original bytes again inside the write transaction, queues
eligible pushes and records pull or merge request events with their refresh requests.
It accepts one receipt per replay key and stores no raw request body. Existing workers
still perform mirror updates and provider polling. Keep the signed Rails path for
plugins and unsupported databases.

#### Standalone change request workers

After enabling standalone ingress, the version 1 socket broker can also process the
change request journal, known-page audits, snapshots, refresh queue, provider discovery
and individual discovered states in Python. Existing fetch commands and the socket
protocol stay unchanged. The version 2 push supervisor and mirror importer remain separate.

Stop the schedules before switching. Retain the root-owned installation, socket,
policy and separate fetch and broker accounts described above. Use the same application
UID for the gateway and broker. Only the fetch UID may read provider tokens. The
broker must own the shared repository lock directory. Set
`REDMINE_GIT_BROKER_LOCK_DIR` on the broker service to the same canonical absolute
path as `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR`. Choose one plugin-free backend.
The isolated worker uses `/usr/bin/python3 -I -S -B` for both.

- For SQLite, use a system Python with the SQLite features required by the gateway.
  Set `REDMINE_GIT_BROKER_SQLITE_DB` to the same broker-owned database file as
  `REDMINE_GIT_HOST_NATIVE_SQLITE_DB`. No driver directory is required.
- For PostgreSQL or MySQL, leave the SQLite variable unset. Set the following
  broker service variables with the prefix `REDMINE_GIT_BROKER_`. Use the gateway's
  migrated database and private local socket, distinct accounts for the two roles,
  and local socket authentication. The broker never inherits application credentials
  in the worker environment.

| Suffix | Value |
| --- | --- |
| `DB_ENGINE` | `postgresql` or `mysql` |
| `DB_SOCKET` | Absolute PostgreSQL socket directory or MySQL socket file |
| `DB_NAME` | Database name |
| `DB_USER` | Broker reader |
| `DB_WRITER` | Broker writer |
| `DRIVER_DIR` | Absolute path to an isolated driver installation |

Install the pinned packages in `requirements-python-import.txt` with a Python
version matching the system interpreter into a dedicated driver directory.
Its ancestors, directories and files must be root-owned with no group or other
write permissions and no symlinks. The worker appends that directory without
executing site initialization. Keep tokens, secrets and gateway keys outside it.

Both roles need SELECT on `schema_migrations`, `projects`, `enabled_modules`,
`settings.name`, `changesets` (repository_id and scmid), `repositories` (id, project_id,
type, git_host_reference_only, git_host_checkpoint_ref and git_host_checkpoint_sha),
`git_host_connections` (id, project_id, repository_id, provider, provider_instance,
external_repository_id, active and sync_enabled), `git_host_deliveries` (id,
git_host_connection_id, received_at and sync_status) and the following
`git_host_change_request_` tables. Grant writes only to the broker writer.

| Table suffix | Additional writer grants |
| --- | --- |
| `events` | None |
| `provider_snapshot_runs`, `provider_snapshots`, `discovery_runs`, `discovery_items`, `discovered_state_observations` | INSERT and PostgreSQL sequence USAGE where applicable |
| `refresh_requests` | UPDATE of status, attempt_count, next_retry_at, last_error_code, processed_at, operator_retry_count, operator_retried_at, previous_run_id, previous_error_code and run_id |

The broker can process queued deliveries while REST is disabled. It cannot use
this transaction scope to change connections, accept deliveries or update issues.
The fetch process still handles provider requests. Keep the broker isolated from
provider credentials and use a single repository lock directory across services.

Restart the broker. On an isolated copy, compare a signed event, its queue entry,
snapshot, discovery page and discovered state with Rails. Repeat each run UUID and
verify the original receipt is returned. Check an empty page and a failed refresh
before restarting schedules. A partial configuration, plugin data or invalid binding
refuses processing. A failed Python command never retries through Rails. To switch
back, stop schedules, remove all native broker variables, restart the broker and
verify the same receipts through Rails before resuming. Keep plugins on Rails.
If recovery is enabled, match the verifier's lock directory on all workers.

### Explicit issue links for observed change requests

The `GET` and `POST`
`/projects/:project_identifier/issues/:issue_id/git_host_change_requests`
API passes through the direct TLS Git host gateway. The project
segment is a lower-case, nonnumeric Redmine identifier and the Issue ID is a
canonical positive decimal. Both actions require an API key, a visible Issue
in the same active project, issue tracking and repository modules, and
`view_changesets`. POST also requires `manage_issue_relations`. It accepts at
most 1 KiB of exact JSON with `connection_id`, `number`, Boolean `active`,
`expected_version`, and a new lower-case UUIDv4 `command_id`. For example:

```json
{"connection_id":41,"number":7,"active":true,"expected_version":0,"command_id":"12345678-1234-4234-8234-123456789abc"}
```

An initial link or reactivation requires a signed journal event and a
persisted provider snapshot no older than ten minutes, with no later signed
event. The snapshot run must carry the current database binding digest.
Historical runs without that digest require a fresh operator poll. The digest
covers the connection, project, repository, provider, instance, and external
repository ID; it cannot prove that the owner-only repository path or Azure
project GUID is unchanged. Those settings require coordinated operator
configuration and a fresh poll after a move.

Each command records its versioned result. Reusing the same command ID with
the same actor and exact payload returns the original receipt without a new
provider request or link mutation; reusing it with different input is a
conflict. A later unlink does not make an old activation replay active again.
An ordinary Issue move atomically invalidates links in both the source and
destination projects, including links from a prior visit. Historical links
and command receipts remain stored. A link from another project is never
listed or counted toward the current project's 20-link limit. After a move,
replaying an old active receipt returns `refresh_required`; a same-project
unlink still permits immutable replay of its earlier active receipt without
reactivation. A new activation needs fresh signed-event and provider-snapshot
evidence. A relation manager can correct a current-project tombstone.

If a plugin or old writer bypassed Issue callbacks while changing `project_id`,
stop that writer and run the operator-only, idempotent maintenance task:

```sh
RAILS_ENV=production REDMINE_GIT_HOST_MOVE_REPAIR=1 bundle exec rails redmine:git_host:repair_moved_issue_links
```

It invalidates only rows whose stored project differs from the Issue's
current project, preserves their command ledger, and reports an aggregate
count. Run it during a maintenance window. A move away and back performed
entirely without callbacks cannot be proven from the current link rows;
inspect such Issue history and reconcile it before enabling links. Keep all
callback-bypassing writers stopped during and after repair.

Inactive or rebound links are visible only to relation managers for
correction, without a provider-state badge. Ordinary readers see only active
links on the current database binding. GET reports `last_provider_state`, its
fetch timestamp, comparison, and `observation_status`; these are historical,
always `authoritative:false`, and never update Issue status, journals,
notifications, changesets, or provider data. Missing webhooks and unknown
PR/MR numbers remain unlinked until independently reconciled.

The Issue-link history migration copies existing snapshot connection IDs
from their saved run headers and derives each signed event's
`latest_signal_at` from its event and delivery receipt timestamps. It does
not invent a DB binding digest for older runs. New indexed lookups use the
connection and request number. A snapshot row written by an older process
after migration can lack its connection ID; any such row temporarily blocks
provider-state projection and activation for that PR/MR number across all
connections. A missing event signal timestamp also blocks activation and
marks the observation as needing refresh. These gates avoid selecting an
older observation while a newer record is unidentified.

After stopping every older writer, the operator can repair these nullable
history fields with the idempotent maintenance task:

```sh
RAILS_ENV=production REDMINE_GIT_HOST_HISTORY_REPAIR=1 bundle exec rails redmine:git_host:backfill_issue_link_history
```

The task reports only aggregate row counts. Run it during a maintenance
window for a large history table; it does not call a provider or change an
Issue. Keep older writers stopped until the new version is active on every
application process. Existing Issue links remain historical projections,
including immediately after repair.

Engineering rule for subsequent reconciliation work: preserve `authoritative: false` until each provider has an authenticated readback and a defined stale-result policy. Test delayed signed deliveries, equal-time disagreements, and semantically identical snapshots with distinct signed bodies and delivery IDs; some providers deduplicate byte-identical bodies despite different event headers. Keep the observation endpoint read-only and within the existing direct-TLS gateway and project permission boundary.

### Historical Git-host reconciliation evidence

Set `REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE=1` in the private Rails process and restart it to enable the management route. A user with `manage_repository` in an active project can send an authenticated GET through the direct-TLS Git-host gateway to `/projects/<identifier>/git_host_connections/<connection_id>/change_requests/<number>/reconciliation_evidence`. Use a header API key and `Accept: application/json`; the route accepts no query string or body. It reads one journal-known number from the existing signed event journal and saved operator snapshot. It does not call a provider, persist a poll, discover missing requests, replay a webhook, or change an Issue, Changeset, or remote request.

The response has `authoritative:false`, `binding_scope:"historical_db_identity_only"`, and `operator_config_verified:false` for every status. `checked_at` is the saved snapshot run's recording time; `provider_fetched_at` is the provider observation time and can be earlier. `observed_match` and `possible_missed_transition` describe only the saved comparison when its stored journal tuple still matches the current signed journal tuple. `not_polled`, `needs_refresh`, `stale`, `indeterminate`, and `unavailable` do not expose a provider state. A changed observation or binding returns a data-free error. No result proves that the provider is unchanged, that no webhook was missed, or that the owner-only repository path or Azure project GUID still matches the saved run. After moving an owner-only binding, perform a fresh operator poll with a new run ID before using historical evidence; the HTTP route cannot verify that this happened. Keep the separately managed provider token and operator binding file private.

Unset `REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE` and restart the private Rails process to disable the route. A code rollback removes the read-only route without migrating or deleting the existing journal and snapshot records.

### Historical discovery audit runs

An operator can explicitly save one first-page discovery audit for an active,
unique Git-host binding. The command requires an owner-only binding and a
separate read-only provider token, a lower-case UUIDv4 run ID, and both `--fetch`
and `--persist`. It makes one fixed-host list GET and at most ten fixed-host
detail GETs for GitHub, GitLab, Bitbucket Cloud, or Azure DevOps. The existing
discovery command remains read-only and keeps its original output.

```sh
python3 tools/git_host_change_request_discovery_snapshot.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state open --run-id 12345678-1234-4234-8234-123456789abc --fetch --persist
```

Use a new run ID for each fresh read; an exact retry returns the saved receipt
without reading a token or contacting the provider. The receipt records the
requested state, first-page coverage, original provider order, selected
request numbers, historical journal-presence flags, provider listed count,
and whether that provider page was full. GitHub's `closed` and `merged` modes
share a provider `closed` list before detail-state filtering: zero selected
rows may still mean that all ten listed rows had the other terminal state.
The persisted run includes a digest of the owner binding and a separate digest
of the database binding. It stores no token, title, URL, raw response, or
webhook body. The output is always `authoritative:false` and cannot prove
that no webhook was missed or that pages beyond the first are empty.

The DB bridge rechecks journal presence before writing the run. Signed-event
ingress does not share the bridge's repository and connection locks, so an
event arriving after that read can make the stored absence flag stale. Treat
every flag as a historical observation at the DB recheck, never as current
provider or journal state. The command has a 300-second pass deadline, bounded
file and database lock waits, and a per-connection cap of 100,000 run headers
and 100,000 child rows. It is local and single-host only; it does not replay a
webhook, change an Issue or Changeset, schedule polling, or write to a host.

Stop invoking this command to disable it. A code rollback can remove the
command and bridge while leaving saved audit rows and their tables intact for
forensic continuity. No issue-link or reconciliation route consumes these
records as authoritative state.

Maintainer rule for this command: pass the same remaining monotonic deadline
to every new provider GET or Rails bridge call, including calls added inside
discovery helpers. Keep the standalone discovery defaults intact. Retest
cumulative delays, timeout exceptions, and absence of partial audit rows.
Do not add an outer `SIGALRM`; the provider transport owns that timer.

For a fresh two-page `open` audit, explicitly select `--pages 2`. The command
reads at most two provider list pages and 20 detail responses, then rechecks
page one before saving one historical run. GitHub, GitLab, and Azure DevOps use
fixed page-two endpoints after a full first page. Bitbucket Cloud follows only
a validated same-origin, same-endpoint, same-filter `page` continuation through
the pinned API transport; unsupported cursor forms fail closed. No second page
means no two-page run is saved. Use the default first-page command when that
bounded coverage is sufficient.

```sh
python3 tools/git_host_change_request_discovery_snapshot.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state open --pages 2 --run-id 12345678-1234-4234-8234-123456789abc --fetch --persist
```

The two-page receipt adds the second-page listed count and a digest of the
validated continuation path. Global child ordinals preserve both provider
pages, including a zero-item second page. A page-two number may be selected by
the separate one-request observation command while the source run remains
fresh. The receipt remains `authoritative:false`: an offset shift can omit a
request even when the first page recheck matches. It cannot establish a full
inventory or prove that no signed delivery was missed. One pass permits at
most 23 provider GETs, has a cumulative 300-second deadline, and does not
retry rate limits or provider failures. Stop invoking `--pages 2` to disable
new two-page runs; a reviewed code rollback should retain the nullable columns
and existing historical rows.

Maintainer rule for two-page discovery persistence: preserve the legacy
first-page receipt and digest bytes. Pass the remaining 300-second budget to
every added provider or Rails bridge I/O, validate Bitbucket continuation
before the pinned-host GET, and recheck ordered page-one numbers before the
transaction. Keep the two-page digest bound to both counts, global ordinals,
and continuation digest. Retest source-run membership and age, 20-child
atomicity on all three databases, duplicate/replay refusal, and the 23-GET
ceiling. Never present these rows as a complete provider inventory or a signed
event replacement.

### Schedule PR and MR discovery and state comparison

Use the existing [change request broker](#standalone-change-request-workers)
and read-only fetch account to check GitHub, GitLab, Bitbucket Cloud or Azure
DevOps for missed events and changed states. Each pass saves a discovery
run and compares every selected request with the signed journal, including
requests with no recorded event. The command runs once and exits.

```sh
run_id=$(python3 -c 'import uuid; print(uuid.uuid4())')
printf '%s\n' "$run_id"
python3 -I -S -B tools/git_host_change_request_discovery_sync.py \
  --config /private/redmine-git-readback/binding.json --connection-id 41 \
  --state open --run-id "$run_id" --fetch --persist
```

This operator command is separate from the [policy-controlled coordinator](GIT_HOST_CHANGE_REQUEST_RECONCILE_ONCE_PLAN.md).
Its requests fall outside that coordinator's rolling 24-hour budget. Keep the
coordinator in place where its policy is required. Before enabling a local
timer for this command, allocate a separate provider quota and enforce the
interval in the scheduler. Use a single application root and fetch account.
The command shares the connection lock with manual snapshots. Keep the run ID
and JSON output in a private job log. Use a new ID for each scheduled pass.
Stagger connections and the separate `open`, `merged` and `closed` checks.
Monitor the existing 100,000-row limits on runs, items and observations.

The default checks the first provider page and makes at most 21 GETs.
GitHub shares a list for both terminal filters, so check `listed` and `count`
separately. The optional `--pages 2` mode requires an open list with a valid
second page. It makes at most 43 GETs including the first-page recheck.
Each selected request gets a fresh detail read when its observation is saved.
Its state may have changed since discovery. The overall time budget is 540
seconds, with existing discovery and individual observation limits still in
effect. A failed request stops the pass without automatic retries.

A successful result includes per-request states and comparison counts.
Investigate `different`, `indeterminate` and `missing_from_journal` using the
saved run IDs. The results are historical. They cannot establish complete
coverage, replace signed events, change issue status or write to a host.

On exit code 2, earlier writes may already have committed. Repeat the same
command with the original ID, binding, state and page count. Each observation
has a stable ID derived from its binding, discovery ID and request number.
Committed observations replay without a token or provider request. A new
observation requires a discovery no more than ten minutes old. If the run
has expired, start a fresh pass and retain any partial evidence. Stop the
timer to disable synchronization. Existing discovery and observation records
remain readable through the individual commands.

### Provider state for one discovered request

The local operator can select one number from a persisted discovery run no
more than ten minutes old and save a fresh provider state observation. This
works even when the signed-event journal has no event for the number. It
requires the same owner-only binding and separate read-only provider token,
the saved discovery run ID, a distinct new UUIDv4 run ID, and both explicit
flags. The command makes exactly one fixed-host detail GET and rechecks the
active repository binding and discovery-run membership before persistence.

```sh
python3 tools/git_host_change_request_discovered_state.py --config /private/redmine-git-readback/binding.json --connection-id 41 --discovery-run-id 12345678-1234-4234-8234-123456789abc --number 7 --run-id 87654321-1234-4234-8234-123456789abc --fetch --persist
```

The separate observation records the normalized provider state, provider
fetch time, signed-journal status at the database recheck, and `same`,
`different`, `indeterminate`, or `missing_from_journal` comparison. It does
not copy a provider title, URL, token, raw response, or webhook body. An exact
retry of a committed run returns its original receipt without a token read
or provider GET; use a new run ID for a fresh read. The result is always
`authoritative:false` and covers only that one request. A signed event may
arrive after the journal recheck, leaving a historical `missing` result.

This local command has a cumulative 180-second deadline, a maximum of one
20-second provider GET, bounded Rails and database lock waits, no automatic
retry, and a per-connection cap of 100,000 observation rows. A provider rate
limit or failure refuses the pass; operators must respect provider quotas.
It does not synthesize or replay a signed webhook, link an Issue, change an
Issue or Changeset, fetch a mirror, write to a Git host, follow pagination,
or reconcile offset drift. No web route or materialized current-state view
consumes these rows. Stop invoking the command to disable it; a code rollback
leaves historical rows and their table intact for forensic continuity.

Maintainer rule for discovered-provider observations: keep these rows separate
from signed journal events and never use them as current authoritative state.
Pass the remaining monotonic deadline to every new provider or Rails bridge
I/O call, including failure paths. Retest timeout normalization and a signed
event arriving after the journal recheck; the saved comparison must remain
historical.

Engineering rule for concurrent schema work: reserve unique migration versions across queued branches before integration. Validate a renamed pre-merge migration with a clean test database and without an ignored generated `db/schema.rb`, which may preload an index and old version. Never renumber a published migration; use a new corrective migration for an installed release.

1. Add `repository_id`, `external_repository_id`, `provider_instance`, and `sync_enabled` to Git-host connections. Only a server administrator may enable sync. Require a Git repository in the same project. Accept `github.com` with a positive decimal GitHub `repository.id`, a canonical lower-case DNS GitLab instance with a positive decimal GitLab `project.id`, `bitbucket.org` with a canonical Bitbucket repository UUID, or `dev.azure.com/<organization>` with a canonical Azure repository GUID. Other provider instances remain receipt-only.
2. After existing signature verification, accept `X-GitHub-Event: push` with a matching `repository.id` and `github.com` origin. For a non-deleted `refs/heads/*` push, store the branch and expected commit SHA as `pending` on the same delivery row and in the same database transaction as the receipt. A retry with the same delivery ID and body must not add work; a changed body with the same ID must return a conflict. For GitLab, require an HMAC-verified `Push Hook` with matching top-level and nested project IDs, canonical HTTPS project URL, safe branch ref, before and after SHAs, and matching checkout SHA. Bitbucket Cloud requires HMAC-verified `repo:push`, a matching repository UUID and canonical HTTPS link, and exactly one branch change without a force or close flag. Azure DevOps requires Basic authentication over trusted direct TLS, `git.push`, a matching repository GUID and canonical organization URL, and exactly one branch ref update. GitLab deletions and tag events remain receipt-only; GitHub unsupported event types, deletions, and forced pushes remain receipt-only. Bitbucket force, deletion, tag, and multi-ref events and Azure deletion and multi-ref events remain receipt-only. The worker rejects non-fast-forward pushes before import. Existing Redmine changeset history is not deleted or rewritten by this slice.
3. This slice runs on a single Linux host. Run Puma and one Python worker under the same application UID. Hold an owner-only worker lock for the pass. A private Rails CLI with fixed subcommands lists pending numeric delivery IDs, returns the bound connection and repository IDs, provider, expected ref/SHA, before SHA where required, and repository checkpoint, imports that repository, and marks success or a sanitized failure code. It never accepts a path, URL, or command from the event. The worker and Rails CLI read the same 0600 application-owned operator mapping from repository ID to mirror path. Both reject symlinks, wrong ownership, and paths outside the configured root; Rails additionally checks that `Repository::Git.url` resolves to the same real path and device/inode before import. Python uses fixed-argument local Git commands to require exactly one local branch head whose ref and SHA match the authenticated delivery. It verifies that the repository-scoped checkpoint is an ancestor in the unmodified Git object graph. It does not fetch from the network. The operator owns the separately updated mirror under a different UID; the application UID has read access but no write access. The provided operator updater advances only an existing local branch head by fast-forward and holds the same mirror-directory `flock` as the worker. Any other writer must obey that lock protocol; multi-host operation is unsupported.
4. A Git-host-enabled repository is always reference-only for the core `Changeset` callback: it may link issues but may not change issue status or record time, even when existing settings are enabled or when an unrelated UI or scheduled path imports changesets. On Linux, every `Repository::Git#fetch_changesets` entry point, including repositories not yet bound to a Git host, takes a per-repository local file lock before reading branch heads and writing changesets. Explicit Git rescan entry points take that lock before their database transaction. Enabling sync takes the same file lock before starting a database transaction that locks the Repository row, sets the reference-only flag, and creates the connection; an import or rescan already in flight finishes first. A creation callback already inside a database write transaction never acquires the file lock: it takes a current locking read of the Repository row and then checks the flag. PostgreSQL/MySQL row locks and SQLite's single-writer ordering prevent post-activation core issue or time mutations without a DB-lock/file-lock inversion. Test activation racing direct creation, fetch, and rescan on SQLite, PostgreSQL, and MySQL. The app-owned 0700 lock directory and 0600 files are safely created under Redmine's writable `tmp` directory, without following symlinks and with inode checks. Lock setup failure fails closed with an actionable error; existing UI, direct rescan, and scheduled imports must be tested on Linux. On Windows, preserve the prior Git fetch/rescan behavior and reject creation of sync-enabled connections in both model validation and the creation callback, including `save(validate: false)`, until a Windows ACL and worker design is certified. If an imported database already has an enabled connection, both fetch and rescan refuse to run. This serializes import entry points. The verified sync import now holds a bounded database transaction through checkpoint completion, so SQLite writers can wait for that import; use the configured revision and process limits and monitor lock contention. The import command uses that method. Before importing, the worker enforces limits on total reachable mirror commits and local heads; larger mirrors require a later streaming importer. The Rails process runs with CPU, memory, output, and wall-time limits; timeout kills its process group. The Rails bridge wraps the entire changeset import, repository checkpoint, and delivery completion in one transaction; nested per-revision transactions join it, and any partial import rolls back before retry. A delivery is `completed` only when the bound repository contains a `Changeset` whose `scmid` equals its expected SHA after import; a normal return with no such row remains retryable. A failed attempt remains pending with bounded attempts, next retry time, and sanitized error code. The local locks support one deployment host; multi-host workers require a distributed lease before deployment. The bridge lists no repositories for unsigned full scans, and its direct reconcile command is a no-op. A missing webhook therefore requires operator investigation until a checkpoint-based reconciliation design is certified.
5. Test invalid signatures, wrong repository IDs, duplicate IDs and bodies, ignored deletion/force pushes, mirror path/ownership/head checks, lock contention, timeout, crash retry, import idempotency, and issue-reference-only behavior with settings enabled and concurrent UI import. Run Python tests, targeted Rails tests on supported databases, and existing CI. Extend the existing Windows SCM CI job with a SQLite-backed Rails integration run on a real Windows runner. Prepare its own `config/database.yml` in PowerShell, install the bundle using `ruby/setup-ruby`, and run `ci:setup` with `SCMS=git`; the Linux-only composite setup action cannot be reused. The Windows tests must fail on unavailable Git or a missing fixture instead of silently skipping. Run a real legacy Git fetch and issue-reference rescan without the Linux lock, assert that sync-enabled creation is rejected with and without validations, and assert that an imported database containing an enabled connection refuses both fetch and rescan. Do not persist webhook bodies or secrets.

The immediate changes touch `db/migrate`, `app/models/git_host_connection.rb`, `app/models/git_host_delivery.rb`, `app/models/changeset.rb`, `app/models/repository/git.rb`, `app/controllers/git_host_connections_controller.rb`, `lib/redmine/git_host/ingress.rb`, a new private Rails worker command, a new Python worker module/CLI, the Windows SCM CI workflow, `test/unit/lib/redmine/git_host/ingress_test.rb`, `test/unit/git_host_connection_test.rb`, `test/unit/changeset_test.rb`, `test/unit/repository_git_test.rb`, `test/functional/git_host_connections_controller_test.rb`, the existing repository controller and scheduled-import tests, a new Python worker test, and this file. The operator mapping is a local private file and is never committed.

The Python runtime will later take over certified core routes and background domains in bounded increments. Each increment must update the gate evidence above. The complete migration remains open until all gates pass.

Compatibility rule for Python JSON owners: approve ownership only while the reviewed Rails builder, view helper, ActiveSupport encoder, JSON coder state, and escaping settings remain unchanged. Pin the JSON gem's version-specific coder source and state options; 2.21.2 and 3.3.0 require separate parity checks, and any other version stays on Rails until recertified. Any difference must use the ordinary Rails response; a generic JSON canary alone cannot certify route-specific rendering.

The opt-in empty search owner uses `REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER=1`, a distinct shared `REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER_TOKEN`, and `REDMINE_PYTHON_FRONT_EMPTY_SEARCH_SQLITE_DB`. It covers only anonymous, credential-free `GET /search.json` with no query string or body, after Rails authorization and search processing. Rails approves only an empty result with null count and default pagination, no plugin, no SQL write, and the reviewed JSON implementation. All other searches remain Rails-owned. When updating search rendering or the JSON stack, recertify both the exact body and fallback behavior before updating the pinned guard.

Maintainer rule for this owner: test parity under both reviewed JSON gem versions (2.21.2 and 3.3.0). A missing or unreadable renderer file must fall back to Rails, and client-supplied preflight headers must be replaced by the front controller's private token. These conditions are part of the ownership boundary, even for a static empty result.

For real HTTP parity, compare the Python-owned response with the ordinary Rails response through the same Puma and TLS front controller. Keep the response body and stable headers, including `Cache-Control` and the weak ETag, equal; request time, date, and generated request ID naturally vary. Recheck these headers whenever an owner is promoted or its response helper changes.

Issue-status JSON cache rule: retain the native private cache policy and weak body ETag only while the reviewed ActiveSupport JSON encoder, JSON gem coder and generator, Rack ETag implementation, and active single `Rack::ETag` middleware with `['no-cache']` arguments remain certified. Pin their source and method owners, test empty and populated bodies with nil, empty, control, and supplementary Unicode text, and compare native Rails and Python over disposable Puma/TLS. A source, callback, middleware, serializer, or data mismatch must use ordinary Rails; do not allow the old single-approval owner or the issue-status shadow candidate to promote that fallback while JSON owner mode is enabled.

Keep static Python API renderers importable with `/usr/bin/python3 -I -S` in Ruby-only CI jobs. Rails parity tests should import the renderer module directly instead of loading the TLS front controller and its optional Python dependencies.

Project issue index owner rule: enable `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_OWNER=1` only with a unique private `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_OWNER_TOKEN`, an absolute `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_SQLITE_DB`, `TZ=UTC`, and matching Rails `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY=1` and `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN`. The only owned path is a canonical anonymous, credential-free, query-free, empty-body `GET /projects/:identifier/issues.json` for one active public root project with issue tracking, no child project, and at most 25 simple open issues. Rails must complete ordinary project authorization and the exact default query, reject loaded plugins and SQL or session side effects, and bind the project ID and identifier, ordered issue IDs, count, anonymous role, and rendered fields in a typed digest. The front must strip the private header prefix and require two matching bodyless Rails 204 approvals, with no cookie or validators, before serving the read-only Python SQLite snapshot with Rails-equivalent JSON bytes, private cache policy, and weak ETag. A changed approval, unsupported query or state, unavailable renderer, or non-SQLite adapter keeps the ordinary Rails response. Recheck exact bytes at 0, 2, and 25 issues, the 26-issue fallback, source guard hashes after controller or route edits, and live Puma/TLS stable-header parity before enabling this owner in a deployment. Disable the front flag and restart it to roll back.

Project issue index 204 callback rule: an initial ordinary Rails 204 without any private project issue approval header is final after one request. If the second preflight returns such a normal 204, forward that second response after exactly two requests. Do not make the generic unmarked retry in either case, because it repeats callbacks already run by Rails. A malformed private approval remains an untrusted certification response and uses the ordinary retry path.

Adjacent owner integration rule: when a new Python owner lands beside another owner in the shared front controller, retain both route registrations, token checks, approval parsers, header filters, counters, tests, and second-response controls. Compare the older owner's route, parser, and tests against the pre-merge revision, then run both owners' focused tests, including normal initial and second Rails 204 callback cases, before trusting the integrated branch.

Cross-owner source pin rule: changing `IssuesController` invalidates the full-file `NewsController::PYTHON_GLOBAL_NEWS_INDEX_FILES` pin. Before merging an issue owner, compare the new controller SHA-256 with every dependent source pin, update only a reviewed match, and rerun the affected certification suites on the final integrated tree. Keep a mismatched pin fail-closed; never bypass certification to satisfy CI.

Account controller source pin rule: a change to `MyController` affects both the Python account owner guard and the Theme Changer compatibility guard. Search every tracked consumer of the controller source, review the complete diff, update each exact SHA only when its protected behavior remains valid, and run a positive current-source guard test alongside the changed-source denial test. Boot the unchanged pinned Theme Changer checkout and verify its runtime guard and account API before merging. A stale or unreviewed pin must remain fail-closed.

Nontransactional parity-test isolation rule: record and remove only the OAuth applications, access tokens, and API tokens created by the test, including assertion and partial-creation failure paths. Delete access tokens before their applications and preserve unrelated or preexisting credentials. Do not run a separate Python `sqlite3.backup` source connection against the shared live Rails test database: closing its last WAL connection can remove sidecars while the database header remains in WAL mode, breaking later fail-closed snapshot checks. Use the direct read-only renderer after Rails approval or build an independent SQLite fixture before the test starts. Test the account suite, a user-deletion test, and neighboring Python shadow suites against one database before running the full CI matrix.

Document detail XML owner rule: keep `REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_XML_OWNER` disabled by default. The only eligible route is a canonical, query-free, empty-body `GET /documents/:positive_id.xml` on SQLite WAL/UTC, with exactly one raw `Accept-Encoding: identity` and one raw 40-character lowercase hexadecimal `X-Redmine-API-Key`; reject duplicate fields, all alternate credential carriers, cookies, validators, client private headers and loaded plugins. Rails must finish normal API-key authentication, document/project lookup, authorization and callbacks without a SQL or session write, then issue two matching bodyless private 204 approvals around one bounded query-only snapshot. The approved document must belong to an active public root project with Documents enabled, have a valid category, no Document custom fields or values, at most eight attachments and XML-safe bounded fields; the digest binds the XML-visible data and the attachment order used by `Document#updated_on`. Python may emit at most 64 KiB of native-equivalent XML with the same private cache policy and weak ETag. An ineligible request before any private marker uses one ordinary Rails request. In the test-only marked protocol, changed source, unsupported snapshot data, stale DB/WAL/SHM identity, failed approval or read returns a bodyless 502 with no unmarked retry; a native non-204 Rails denial passes through once. Keep the Ruby plugin runtime and other Document routes on Rails. Before enabling the flag in a deployment, verify native/front bytes and stable headers over Puma/TLS, adjacent owners, plugin fallback and all supported database adapter fallbacks on the final combined main tree. Disable the flag and restart the front and Rails pair to roll back without data changes.

Issue relation detail XML owner rule: keep `REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_XML_OWNER` disabled by default. Only a canonical, query-free, empty-body `GET /relations/:positive_id.xml` with one raw lowercase 40-hex API key and `Accept-Encoding: identity` may qualify on a trusted HTTPS host with SQLite WAL, stable DB/WAL/SHM identity and UTC on both processes. Rails must finish API-key authentication, relation lookup, visibility and callbacks without a SQL or session write, with no loaded plugin. Restrict ownership to an active administrator and one relation joining two non-private issues in the same active public root project with issue tracking. Pin the invoked controller, model, API view, Builder, middleware, callbacks and transitive source/gem owners; bind the relation, administrator status, project and module state, both issues' project and privacy state, and nullable delay in the same typed digest. The front requires two identical private, bodyless 204 approvals around one bounded query-only snapshot. A normal 204 on the production front's ordinary unmarked request is forwarded once. In the test-only marked protocol, an unmarked 204, malformed private approval or changed data returns a bodyless 502 without unmarked replay; a native non-204 Rails denial passes through once. Preserve exact native XML bytes, selected stable headers, private cache policy and weak ETag. Other formats, writes, plugins and non-SQLite adapters remain on Rails. Validate the final rebased tree with focused and full tests, adjacent XML owners, four database fallbacks and direct TLS parity before enabling in a deployment. Disable the flag and restart the front/Rails pair to roll back without data changes.

Anonymous Issue category detail XML owner rule: keep `REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_XML_OWNER` disabled by default. Only canonical, credential-free, query-free, empty-body `GET /issue_categories/:positive_id.xml` with one trusted raw Host and `Accept-Encoding: identity` on SQLite WAL/UTC may qualify. Rails must finish anonymous identity, category/project association, `view_issues` authorization and callbacks without SQL or session writes, with no loaded plugin. Restrict ownership to one unassigned category in an active public root project with issue tracking and a persisted anonymous user and role. Bind the rendered names, association IDs, anonymous and role state, raw permissions, settings, project/module state and nil assignee in one typed digest. Require two matching bodyless private 204 approvals around one bounded query-only snapshot with stable DB/WAL/SHM identity, exact native XML bytes and selected headers, private cache policy and weak ETag. The front must reject duplicate framing, client private fields, credentials and `X-Redmine-Nometa` by presence; first-use principal, plugin, write or non-SQLite state discovered before a private marker uses one ordinary Rails request. In the test-only marked protocol, changed state or malformed approval returns a bodyless 502 without an unmarked replay; a native non-204 Rails denial passes through once. Refresh the full transitive XML guard pin closure and test adjacent owners after shared-front changes. Verify final-main four-database CI and disposable Puma/TLS parity before deployment. Disable the flag and restart the front/Rails pair to roll back without data changes.

Anonymous issue categories index XML owner rule: keep `REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_INDEX_XML_OWNER` disabled by default. Only canonical, credential-free, query-free, empty-body `GET /projects/:positive_id/issue_categories.xml` with one trusted raw Host and `Accept-Encoding: identity` on SQLite WAL/UTC may qualify. Rails must finish anonymous identity, project lookup, `view_issues` authorization and callbacks without SQL or session writes, with no loaded plugin. Restrict ownership to an active public root project with issue tracking, a persisted anonymous user and role, and at most 256 unassigned categories with bounded XML-safe names. Bind the project, module, anonymous and role state, settings, category count and ordered category fields in one typed digest. Require two matching bodyless private 204 approvals around one bounded query-only snapshot with stable DB/WAL/SHM identity, exact native XML bytes and selected headers, private cache policy and weak ETag. Credentials, duplicate framing, client private fields, `X-Redmine-Nometa`, a first-use principal, plugins, writes and non-SQLite state rejected before a private marker use one ordinary Rails request. In the test-only marked protocol, changed state, unsupported snapshot data or malformed approval returns a bodyless 502 without unmarked replay; a native non-204 Rails denial passes through once. Refresh the full transitive XML guard pin closure and test adjacent owners after shared-front changes. Verify final-main four-database CI and disposable Puma/TLS parity before deployment. Disable the flag and restart the front/Rails pair to roll back without data changes.

# Private owner admission rule

The standard Python front currently disables private Python owner promotion for every public route, even when a legacy owner flag and token are configured. An eligible legacy owner request uses one ordinary unmarked Ruby request and returns native Ruby bytes. The first-party plugin bridge probe exercises private approval through a test-only subclass; that positive control does not authorize a public Python route. A future owner admission design requires an independently trusted worker identity, immutable code and dependencies, a controlled launch environment, plugin and hook provenance, and route-specific authorization before production promotion can be reviewed.

## Repository web services

Run the optional Linux service separately from public routes. Use a
private TLS proxy with request and query logging disabled. Route only
`/sys/` to this listener. Keep the Rails service for other SCM vendors,
remote URLs and plugin installations. Local Git and Subversion imports
link issues by default. To also apply status, progress and time rules,
follow [Trusted local commit effects](#trusted-local-commit-effects).
Stop competing repository writers during cutover.

Use a dedicated account with a private directory for the registry and
a 0700 repository lock directory shared with the existing import worker.
Set `REDMINE_GIT_SYNC_REPOSITORY_LOCK_DIR` to the canonical lock directory.
The service account must own the lock directory. Its parent must have
no group or other write permissions. In an ordinary installation the
service account also owns the parent. When the recovery verifier pins
the lock directory, use that exact path with a separately owned parent.
Configure these variables under the `REDMINE_PYTHON_SYS_` prefix.

| Suffix | Value |
| --- | --- |
| `HOST` | Exact incoming Host value including any port |
| `SQLITE_DB` | Absolute path to a local plugin-free database |
| `DB_ENGINE`, `DB_SOCKET`, `DB_NAME`, `DB_USER`, `DB_WRITER` | Alternative PostgreSQL or MySQL connection with separate read and write identities |
| `ROOT` | Absolute local repository root owned by a separate trusted operator |
| `PROJECTS` | Absolute path to the project registry |
| `REPOSITORIES` | Optional separate registry keyed by repository ID for existing additional sources |
| `TRUSTED_PROJECTS` | Optional approval registry keyed by project ID for default sources |
| `TRUSTED_REPOSITORIES` | Optional approval registry keyed by repository ID for individual sources |

Use the existing version 1 registry format. For example,
`{"version":1,"repositories":{"5":"/srv/scm/project.git"}}` in
`PROJECTS` selects a default source for project 5. Use separate 0600
files in a directory accessible only to the service account. Keep
project IDs, repository IDs and effect approvals in distinct files. Validate every path
against your Rails path policy before adding it. Provision only trusted
operator-controlled bare single-branch Git mirrors or complete local
Subversion repositories directly under the root. Keep the root and
contents read-only to the service, with no symlinks, untrusted hooks or
external object stores. Coordinate updates with the mirror directory
lock. Install Git, Subversion including svnlook, and util-linux.

Grant both identities the schema checks and reads needed for settings,
projects, enabled modules, repositories, Git host connection repository
IDs, changesets, issue links, users, email addresses and issues. Give
only the service writer inserts on repositories, changesets, changes,
changeset_parents and changesets_issues, plus updates of extra_info,
git_host_checkpoint_ref and git_host_checkpoint_sha on repositories.
Grant usage on the corresponding PostgreSQL ID sequences. The default
writer needs no issue mutations. Neither mode needs permission to
change credentials, tokens or Git host deliveries.

Start from the repository root with the Python server dependencies.

```sh
PYTHONPATH="$PWD:$PWD/tools" python -m uvicorn python_core_sys:create_app \
  --factory --host 127.0.0.1 --port 8091 --no-access-log --no-proxy-headers
```

Enable the repository management service and set its key in the
Repositories tab. Prefer the `X-Redmine-Sys-API-Key` header. Legacy
clients can supply a single `key` parameter instead. Keep keys out of
shell arguments, browser history and proxy logs. Cookies, user API
credentials and browser-originated requests are rejected.

- `GET /sys/projects.json` lists active repository-enabled projects and
  default repository IDs and URLs. URLs with user information, a query
  or a fragment are withheld. Responses are limited to 4,096 projects
  and 1 MiB.
- `POST /sys/projects/5/repository.json` accepts `vendor` and
  `repository[url]` or a nested JSON repository object. Supply the
  exact approved Git path or Subversion file URI. The source must already
  exist, have a unique URL and belong to a project without a default
  or unnamed repository.
- `POST /sys/fetch_changesets` imports the selected project by numeric
  `id` or identifier. Omit it to select all active projects. Legacy
  GET requests also trigger the import. Requests are atomic and bounded
  to 32 repositories, 1,000 new Subversion revisions per source and the
  existing Git worker limits. A connected repository or another row with the same URL as a connected
  repository blocks the batch.
  Use the verified host sync and approval flow for those repositories.
  Imports record references only unless the operator has explicitly
  authorized local commit effects as described below.

All paths accept the optional `.json` suffix. Disable routing to this
listener to roll back. Existing imported history remains in Redmine.

### Trusted local commit effects

Enable only for repositories where the operator verifies author identity
and authorizes **every** commit to change in-scope issues. Git author
fields alone do not establish identity. As in the Rails Changeset model,
configured rules run outside interactive issue workflow permissions.
This includes anonymous status updates for unmatched authors. Review
parent and child project access and the cross-project setting first.

Set `REDMINE_PYTHON_SYS_TRUSTED_PROJECTS` for default sources or
`REDMINE_PYTHON_SYS_TRUSTED_REPOSITORIES` for individual repository IDs.
Each optional registry uses the same version 1 owner-only format as the
source registries. The ID and exact local path must match. Use separate
approval files. For a new Git default, approve its project and path
**before** registration. Otherwise it is registered as permanently
reference-only. Trust never clears an existing reference-only flag,
including one on another row with the same URL. Do not repurpose a
former host mirror. Use the same lock directory as Rails.

For example, to authorize the default source for project 5, put the
project 5 mapping shown above in both files below. Keep other projects
out of the approval file unless they are independently trusted.

```sh
export REDMINE_PYTHON_SYS_PROJECTS=/srv/redmine/registry/projects.json
export REDMINE_PYTHON_SYS_TRUSTED_PROJECTS=/srv/redmine/registry/approved-projects.json
```

Initialize the notification and webhook queues. For PostgreSQL or
MySQL use a dedicated service writer with the ordinary grants plus
the following additional mutations from `SYS_APPLY`. Grant the reads
needed for issue, role, workflow, time, custom field and notification
policies, and usage on the corresponding PostgreSQL ID sequences.
Keep these grants off the Git host workers.

| Operation | Additional access |
| --- | --- |
| Insert | `journals`, `journal_details`, `watchers`, `custom_values`, `time_entries`, `python_issue_updates`, `python_webhook_deliveries` |
| Update on `issues` | `priority_id`, `start_date`, `due_date`, `status_id`, `done_ratio`, `closed_on`, `updated_on`, `lock_version` |

Rehearse on a disposable project before cutover. Configure a matching
`Fixes` rule, enable commit time logging, and map the author to an
active member with permission to log time. After registration, create
a commit such as `Fixes #42 @1h15min` for an open test issue. Fetch the
project twice. Verify one issue link, one status journal and one
75-minute entry. Repeat on a fresh unapproved source and verify only
the link. Discard the rehearsal database and mirror.

The first matching keyword and tracker rule controls status and progress
for open issues. WIP limits apply. Time tokens such as `@1h15min` use
the commit date, project activity and mapped active member with log-time
permission. The anonymous service account is the time entry author.
Old history predating registration creates links only. Re-fetching a
recorded revision does not replay callbacks. Repeated time annotations
in a single message are separate entries. Unsupported rule structures
or transaction failures abort the import. Ordinary validation failures
such as full boards and daily hour limits skip the affected change.
Remove trust to stop subsequent effects. Previously recorded changes
remain. Keep plugin callbacks on Rails.
