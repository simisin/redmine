# OAuth Account JSON Owner: Workflow Record

## Step 1 — Plan

Move one existing core response, `GET /my/account.json`, to an opt-in Python owner. Admit only an empty-body, query-free OAuth Bearer request for an active non-admin ordinary user on SQLite/UTC. Rails remains responsible for OAuth authentication, callbacks, all writes, plugins, unsupported profiles, and fallback responses. Python reads one bounded query-only snapshot and renders the approved JSON. The affected files are the My controller, Python renderer and front, targeted tests, and this migration rule. The main risks are credential disclosure, stale authorization, serializer drift, callback duplication, and response-header mismatch.

## Step 2 — Plan Review

Iteration 2-1 added explicit exclusions for API keys, Basic auth, cookies, conditional and range requests, alternate identity headers, plugins, SQL writes, and changed source. Iteration 2-2 found zero remaining plan issues.

## Step 3 — Implementation

Rails returns a private bodyless approval only after its OAuth checks and the reviewed controller, callback, helper, JSON encoder, user, preference, email, and setting guards pass. The approval binds a user ID to a typed digest. Python verifies those values in a private SQLite snapshot and omits the permanent API key. The front obtains two matching approvals, uses headers from the second response, and forwards ordinary Rails 204 responses once. A changed or unsupported state falls back to Rails.

## Step 4 — Verification

The isolated Ruby 3.3.14/SQLite run passed the new account owner API tests and existing account API tests together: 16 tests, 78 assertions. Exact Rails/Python JSON parity covered the ordinary account, Unicode and HTML escaping, and a missing last-login timestamp. After rebasing onto main, the complete Python test discovery passed 713 tests; focused attachment metadata, project issue index, and account front tests also passed. RuboCop reported zero offenses for the touched Ruby files; Python compilation, Ruby syntax checks, and `git diff --check` passed. The test database and gem volume were isolated from other Redmine worktrees. A live Puma/TLS parity probe remains a delivery gate before enabling the owner in production.

## Step 5 — Code Review

Iteration 5-1 found that method source locations alone did not pin the My controller or callback chain. The fix added a reviewed controller SHA and callback inventory. Iteration 5-2 found an unpinned custom-values helper and a controller drift test that bypassed the actual hash check. The fix pinned the helper source and made both drift tests alter only the observed source digest. The independent re-review returned zero findings.

## Step 6 — Maintainer Rule

The OAuth account owner rule in `md/MIGRATION.md` now records its eligibility, approvals, private header handling, fallback, cache policy, source pins, tests, and rollback. Recalculate the controller SHA in `lib/redmine/my_account_owner_guard.rb` only after reviewing any controller change and rerunning exact Ruby/Python parity. A changed callback inventory or JSON dependency must leave this route on Rails until recertified.

## Dependent Theme Changer Guard Repair

### Step 1 — Plan

The account owner changes `MyController`, so its full-file SHA must also match the existing Theme Changer compatibility guard. Update only that reviewed pin, add a positive current-source guard test, and verify the unchanged plugin can boot and serve the account API. Preserve the plugin source pin and fail-closed behavior.

### Step 2 — Plan Review

Iteration 2-1 identified the stale `MyController` SHA in `ThemeChangerAccountGuard` and the lack of a positive current-source test. A search of tracked source pins found no other stale dependent `MyController` digest. The bounded repair plan had zero remaining findings.

### Step 3 — Implementation

Set `CORE_CONTROLLER_SHA256` to the SHA-256 of the reviewed `app/controllers/my_controller.rb` and add a test that invokes `verify_core!` against the actual current source. The existing changed-digest test continues to require `SourceMismatch`.

### Step 4 — Verification

Ruby 3.3.14/SQLite passed the Theme Changer guard and account API suites together: 24 tests, 86 assertions. The unchanged pinned Theme Changer checkout booted read-only with `verify_runtime!` and the expected account guard prepend; with the plugin loaded, the account API suite passed 11 tests and 43 assertions. RuboCop inspected the two changed Ruby files with zero offenses, and `git diff --check` passed.

### Step 5 — Code Review

Iteration 5-1 found that the controller change invalidated the Theme Changer full-file source pin. After the reviewed SHA update and positive regression test, independent re-review returned zero findings. The plugin source pin, runtime owner check, and changed-source denial remain active.

### Step 6 — Maintainer Rule

The cross-owner source-pin rule in `md/MIGRATION.md` now requires checking every account controller consumer, including plugin compatibility guards, before a controller edit is merged. Reverify the actual plugin boot and both positive and negative guard cases after a reviewed pin change.

## CI Isolation Follow-up

### Step 1 — Plan

The nontransactional account API tests created OAuth applications, access tokens, and an API token that could survive into later tests. Their separate Python SQLite backup opened the shared Rails test database and could disturb WAL sidecars. Restore only test-created credentials and compare Python directly against the Rails-approved live database. Keep production guards and every response assertion unchanged.

### Step 2 — Plan Review

Iteration 2-1 required ID-scoped cleanup of the exact test-created rows in reverse foreign-key order, including when an assertion fails or token creation stops partway through. Iteration 2-2 rejected deleting every user 2 API token created after setup because an unrelated token might be removed. The plan now records only the token created by this test's `User#api_key` association. No unresolved plan findings.

### Step 3 — Implementation

The test records each created OAuth application and access token ID, then deletes those rows in dependency order during teardown. A helper records the exact API token created by its `User#api_key` call, including the partial-failure path, and teardown deletes only that ID. The parity helper invokes the read-only Python renderer against the approved SQLite database directly; it no longer runs a separate `sqlite3.backup` process against the live Rails database.

### Step 4 — Verification

On isolated Ruby 3.3.14/SQLite, the account suite passed 5 tests and 33 assertions. On the same database, created OAuth applications, access tokens, and API tokens numbered zero after the suite; the `User.delete_all` QueryTest passed 1 test and 1 assertion, followed by News and issue shadow suites with 11 tests, 132 assertions, and one expected adapter skip. A fixed-seed combined run passed 17 tests and 166 assertions with one expected skip. Temporary failure probes confirmed that an assertion failure removed only newly created OAuth and API credentials, preserved a preexisting API token, and removed a newly created OAuth application after an access-token creation error. The complete GitHub matrix remains the final merge gate.

### Step 5 — Code Review

Iteration 5-1 found that deleting all post-setup user 2 API tokens could remove an unrelated token. The helper now records only its own created association ID, and the failure probes verify exact-row cleanup. No other code finding remained after this correction.

### Step 6 — Maintainer Rule

Added the nontransactional parity-test isolation rule to `md/MIGRATION.md`. Future tests must delete only the rows they create and must not use a separate Python SQLite backup connection against the shared live Rails test database, because a WAL-mode file can temporarily lose its `-wal` and `-shm` sidecars when the last connection closes. Use a direct read-only parity check or construct an independent database fixture before the test begins.
