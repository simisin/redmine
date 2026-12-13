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
