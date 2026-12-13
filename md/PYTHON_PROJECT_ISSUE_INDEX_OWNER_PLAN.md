# Project issue index Python owner plan

## Step 1: Plan

Goal: make a narrow `GET /projects/:project_id/issues.json` request genuinely Python-owned while preserving Redmine data, response, authorization, and unchanged Ruby plugin behavior. The profile is an anonymous, query-free, bodyless request for one active public root project with issue tracking enabled, no loaded plugin, SQLite/UTC, and at most 25 simple open issues. Every unsupported request and every failed approval uses the ordinary Rails route.

Scope: extend `IssuesController#index` with a separate project issue index preflight and bound digest; extend the read-only Python issue-index projection to check the selected project and its page; add an opt-in route to the Python front with two matching Rails approvals, private-header removal, and a counter. Add Rails, Python projection, and front-controller tests. Keep the existing global `/issues.json` owner unchanged. Do not transfer PDF/CSV/Atom/HTML handling or Ruby plugin execution.

Risk: project query defaults, subproject inclusion, authorization, session changes, source drift, and a database race could make a Python response differ from Rails. Require exact Rails query shape, no child project, no writes or lasting session changes, a source-bound builtin gate, a read-only SQLite snapshot matching the Rails-selected IDs and digest, and a second fresh Rails approval. Fall back on any mismatch. Keep the owner flag off by default.

Verification: inspect the real project query shape in a Rails test, compare 0 and 25 row bytes and stable headers with Rails, test 26-row and denied/plugin paths, changed data and mismatched second approval, run the Python suite and focused Rails tests, RuboCop, syntax, diff and public-path guards, and a scoped secret scan. Review until no findings remain.

## Step 2: Plan review

Iteration 2-1: The path and marker are separate from the global issue index, the project identifier and ID are part of both approvals and the Python snapshot, and a child project or an unfamiliar query shape must fall back to Rails. The plan preserves the existing authorization and plugin callbacks and tests the Rails query rather than assuming its filters. No unresolved findings; proceed to implementation.

## Step 3: Implementation

Added an opt-in project issue index certification path after normal Rails query selection and authorization. The certification checks the exact default query, project scope, anonymous permissions, plugin registry, source hashes, bounded issue state, SQL writes, and session restoration. Added a read-only SQLite renderer and a front route that requires two fresh matching Rails approvals before serving Python JSON. Private approval headers are removed from requests and responses. Unapproved requests continue through Rails. Tests exercise the renderer against the real Rails database and the front against scripted Rails decisions.

## Step 4: Verification

The Rails project issue index test passed with 6 tests, 37 assertions, and one expected non-SQLite skip. It compared exact Rails/Python bytes at 0, 2, and 25 issues, checked a 26-issue fallback, and rejected changed data. The existing global issue index test passed with 9 tests and 99 assertions; both suites together passed with 15 tests, 136 assertions, and two expected adapter skips. The full Python suite passed all 691 tests, including second-approval denial, malformed approvals, renderer failure, and unsupported requests. Ruby syntax, Python compilation, RuboCop, and `git diff --check` passed. A scoped Gitleaks scan of the changed files found no leaks. No running Puma/TLS deployment was available, so a live front-to-Puma parity check remains for deployment verification.

## Step 5: Code review

Iteration 5-1: Reviewed request parsing, authorization order, source drift, SQLite snapshot types, digest parity, private-header removal, response cache fields, fallback paths, and tests. The earlier RuboCop report identified two multiline ternary expressions in test teardown; they were replaced with explicit branches and lint was rerun. No remaining findings.

## Step 6: Rule update

Added the project issue index owner rule to `md/MIGRATION.md`. It records the opt-in configuration, exact route profile, two-approval boundary, unchanged-plugin fallback, source hash refresh requirement, live parity gate, and rollback action so later route work cannot silently widen ownership.

## Integration Step 1: Plan

Integrate the project issue index owner after the attachment metadata owner without losing either route, token guard, approval parser, private-header filter, response policy, callback-safe 204 handling, or tests. Resolve the two adjacent Python file conflicts, apply the follow-up callback fix, refresh the Rails controller source hash if needed, and run focused owner tests, syntax, lint, and diff checks. Keep this work on the isolated integration branch.

## Integration Step 2: Plan review

Iteration 2-1: The overlapping functions and tests can be retained as separate blocks. Shared token lists, routing filters, and response paths must contain both owners. A conflict-marker search, source checksum check, and tests for both 204 paths will detect omissions. No unresolved findings; proceed to integration.
