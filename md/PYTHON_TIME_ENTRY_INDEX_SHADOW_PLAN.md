# Python Time Entry Index Shadow Plan

## Step 1: Plan

Goal: add an independent, read-only Python comparison for the default anonymous `GET /time_entries.json` first page. Rails remains the authentication, authorization, query, serialization, and serving authority. This slice does not add a front route or an ownership preflight.

Scope: a Rails JSON oracle supplied by a caller that has already requested a query-free, empty-body anonymous `GET /time_entries.json`. This standalone function cannot verify the original HTTP request or user. It verifies default metadata (`offset=0`, `limit=25`, `total_count` equal to 0 through 25 rows). Compare at most 25 simple time entries in active public root projects with time tracking enabled, active ordinary users, shared active activities, no issue association, no time entry custom fields or values, bounded UTF-8 scalars, UTC timestamps, and minute-exact hours. Reject unsupported rows, ambiguous ordering, database changes observed during its snapshot, malformed or oversized oracle JSON, and any byte difference. The oracle is required because this shadow does not independently authorize or select rows.

Files: add `tools/python_time_entry_index_shadow.py`, `python_tests/test_python_time_entry_index_shadow.py`, and a SQLite Rails integration test under `test/integration/api_test/`. Record the observed boundary in `md/MIGRATION.md` after validation. Keep root README unchanged.

Risks: TimeEntryQuery visibility depends on project roles and `time_entries_visibility`; its default filter and sort can change. Rails may render custom fields, plugin data, or values not representable in this bounded renderer. A database can change after Rails responds. The tool therefore cannot serve traffic, and it must reject every mismatch without side effects.

Validation: synthetic Python cases for 0, 1, and 25 rows plus malformed metadata, stale values, unsupported associations/custom fields, excessive size, and unchanged database bytes. Rails SQLite integration must compare an actual anonymous response to Python bytes and verify a changed row fails. Run relevant existing Rails API tests, full Python unit tests, Python syntax check, diff review, and a scoped secret scan. The Rails test skips cleanly on other database adapters.

## Step 2: Plan review

Iteration 2-1 found that a standalone response comparator cannot prove the original request or principal. The plan now states this caller contract and keeps the comparator disconnected from serving. Iteration 2-2 found no remaining plan findings; implementation may begin.

## Step 3: Implementation

The bounded comparator and synthetic/Rails integration tests are implemented in the planned files. It uses one query-only SQLite read transaction, byte-size checks before fetching text, a unique default sort key, Rails-compatible field order and escaping, and a full response-byte comparison. No controller or front route changed.

## Step 4: Validation

The isolated Ruby 3.3.14 / JSON 3.3.0 SQLite Rails integration passed 2 runs and 15 assertions. The existing time-entry API test passed 18 runs and 95 assertions. Full Python discovery on the final code passed 639 tests; the revised target module passed 4 tests. Python compilation, Ruby test syntax, and `git diff --check` passed. Direct Puma HTTP requests on the disposable test database returned exact Python byte matches for empty (57-byte) and one-entry (333-byte) pages; Puma was stopped. A final scoped Gitleaks scan of all five staged files found zero leaks.

## Step 5: Code review

Iteration 5-1 found that the synthetic test loop had an unnecessary no-op case and did not assert rejection of custom values or a 26-row page. The test was simplified and both boundaries were added. The target module then passed all 4 tests. Iteration 5-2 found an evidence gap: the full Python suite had run before the final test additions. It was rerun on the final code with 639 passes. Iteration 5-3 found no remaining correctness, safety, readability, scope, or validation findings.

## Step 6: Rule update

`md/MIGRATION.md` now records the exact shadow boundary, the requirement for a Rails oracle, and the authorization, plugin, selection, drift, and HTTP parity gates needed before serving ownership. This prevents the comparison test from being mistaken for a completed migration.
