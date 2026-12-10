# Portable Python shadow comparison plan

## Step 1: Plan

Goal: run the existing read-only project and issue shadow comparisons in the
PostgreSQL and MySQL Rails test jobs as well as SQLite. Keep Rails responsible
for every HTTP route, authorization decision, plugin hook, and database write.

Scope:

1. Preserve the existing SQLite serialized-snapshot path. For other adapters,
   confirm a successful Rails API response for the requested record, then read
   only the selected project or issue columns with Active Record `pick`.
   Normalize only the known boolean, date, and numeric columns. Write a
   single-row, versioned JSON
   snapshot in an owner-only temporary directory and file. Do not pass database
   credentials, complete database copies, or unrelated columns to Python.
2. Add a bounded Python reader for this portable snapshot. Require a regular,
   private, single-link file in a private directory; reject symlinks, extra
   fields, wrong table or record ID, and invalid JSON. Add a mutually exclusive
   portable-snapshot argument to the existing comparison CLIs. Report only
   mismatching field names or generic errors, never field values. Ensure the
   temporary snapshot is removed even when comparison or assertions fail.
3. Run the Rails project and issue API parity tests on every configured test
   database. Exercise the portable path on SQLite locally, including private
   project/issue authorization checks, and retain the SQLite source-integrity
   assertions. Explain in the root README that this is a narrow parity test
   across database adapters, not a native Python PostgreSQL/MySQL driver or
   Python route migration. Keep root documentation and source comments in
   English.

Files: `redmine_shadow/portable_snapshot.py`, the two comparison CLIs, the
shared Rails snapshot helper, the two Rails API parity tests, focused Python
tests, `README.md`, and this root plan. No migrations, route changes, production database
connection code, or `docs/` files are in scope.

Risks: adapter type differences for booleans, dates, and estimated hours;
leaking a scoped private row through test logs; confusing a row snapshot with
an independent native PostgreSQL/MySQL driver. Normalize only the known typed
fields, cap the snapshot, keep errors value-free, and document the boundary.

Verification: Python unit tests; targeted Rails API tests on available local
SQLite; Ruby syntax and lint checks; diff and tracked-path checks. The existing
CI matrix runs `bin/rails test` on PostgreSQL, MySQL, and SQLite. Report local
database limitations explicitly.

## Step 2: Plan review

- 2-1: The first draft relied on callers to check API success. Require the
  helper itself to verify a successful response and the requested record ID
  before reading a row, and limit type normalization to explicit columns.
- 2-2: Zero remaining findings. The existing CI matrix covers all three
  database adapters, and the portable snapshot contains only one scoped row.
- 2-3: Parent review required explicit README limitations and cleanup/log
  checks. Added both to the scoped plan; zero remaining findings before code.

## Step 3: Implementation

Added a private, bounded portable row reader and alternate CLI input. The
Rails parity helper now verifies the authorized API record, exports only the
selected row on PostgreSQL/MySQL, and retains SQLite serialization. Its
temporary directory removes snapshots on every exit path, and test failures
report an exit status without captured row values. The existing CI database
matrix now exercises both project and issue parity tests on all adapters.

## Step 4: Verification

- Python suite: 43 tests passed, including private-path, size, link, identity,
  schema, and value-free mismatch checks. Python source compiled.
- Focused SQLite Rails API parity tests: 7 runs, 50 assertions, zero failures,
  zero errors, zero skips. Both the portable row and independent SQLite
  snapshot paths were exercised.
- RuboCop: three changed Ruby files inspected, zero offenses. Ruby syntax and
  diff whitespace checks passed.
- PostgreSQL and MySQL were not available locally. The existing Rails CI
  database matrix must run the same tests before merge; the portable mode is
  not yet a claim of verified cross-adapter parity.

## Step 5: Code review

- 5-1: The Python subprocess inherited the Rails environment, which could
  include database credentials. Pass only PATH and fixed Python encoding and
  bytecode settings with `unsetenv_others: true`; rerun focused Rails and Python
  tests. The first verification also found a multiline Ruby ternary lint
  offense; replaced it with an explicit branch before retesting.
- 5-2: Zero further findings after reviewing the authorized-response gate,
  fixed field allowlists, private file checks, subprocess environment,
  value-free diagnostics, and temporary-directory cleanup.

## Step 6: Rule update

The root README now states the narrow cross-adapter comparison boundary and
the subprocess environment rule. Future Python parity adapters must compare
only a record whose Rails API response was authorized, transfer only explicit
fields through a private bounded snapshot, remove it on every exit path, and
launch Python without inherited Rails database credentials. A portable row
snapshot does not establish independent native database compatibility or
ownership of a production HTTP route.
