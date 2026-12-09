# Opt-in Python issue scalar candidate

## Step 1 — Plan

Goal: extend the Python front controller with a narrow, opt-in, read-only issue JSON candidate while Rails remains the authorization, plugin, and response oracle. This does not transfer route ownership to Python.

Scope and files:

- Add `tools/python_issue_route.py` to read the fourteen existing issue-shadow scalar and foreign-key fields from a live SQLite database. Reuse the project candidate's canonical, process-owned SQLite file and sidecar guard; use a bounded read-only/query-only query, validate scalar types and sizes, and reject changed file identity or unsupported data.
- Parse only a bounded Rails issue JSON body with duplicate-key and nonstandard-constant rejection. Confirm every selected scalar and association ID agrees with the SQLite row. Preserve all Rails-owned names, custom fields, plugin extensions, permissions-dependent fields, and optional structures. Emit a candidate only when its complete bytes equal the Rails body.
- Extend `tools/python_front_controller.py` with an independent `REDMINE_PYTHON_FRONT_ISSUE_SQLITE_DB` opt-in, strict empty-body `GET /issues/<positive-numeric-id>.json` eligibility, a 64 KiB response bound, a short read deadline, and a process-local completion counter. Keep all failed, denied, absent, encoded, queried, oversized, and ambiguous requests on the Rails response path.
- Add `tests/test_python_issue_route.py` and focused front-controller tests for matching responses, Rails denial, plugin fields, mismatches, malformed JSON, unsafe SQLite files, oversized payloads, and ineligible requests. Update root `PYTHON_FRONT_CONTROLLER.md`, `ROUTE_INVENTORY.md`, and `README.md` with the exact opt-in and limitations. Keep the rule and Step 1–6 record in this root plan file.

Compatibility and security invariants: Rails always receives the request and owns authorization, session/API-key behavior, plugin hooks, and the original response. The Python reader never writes to SQLite, accepts only a canonical process-owned path, and has bounded data and time use. The original Rails response remains available before any Python candidate is considered. A candidate must be byte-for-byte identical to that response before any byte is sent. The public source must not include `docs/` or `CLAUDE.md` paths.

Out of scope: issue writes, query/include variants, plugin certification, PostgreSQL/MySQL live readers, independent Python authorization, and a Python-owned route count. All 459 baseline routes remain Ruby-owned.

Risks and controls: issue fields and associations can differ from raw database values, optional/plugin fields can change serialization, SQLite can be replaced or busy, and malformed JSON can be ambiguous. Strict comparisons, guarded reads, a deadline, and fallback to the untouched Rails bytes address these risks. A timing cost remains only for eligible successful responses when explicitly enabled.

Validation: run the existing Python suite as baseline, focused tests and the complete Python suite after editing, Python compilation, the public source guard, `git diff --check`, and a changed-file secret scan. Review the final diff for data-flow bypasses, ordinary request regressions, and truthful route status. Hosted CI and a deployment-specific Rails/plugin differential run remain release gates after a public PR is authorized.

## Step 2 — Plan review

Iteration 2-1: reviewed the request and response eligibility, Rails-first authorization, SQLite file ownership and sidecar constraints, candidate size and deadline, optional plugin fields, byte equality, and route ownership statement. No plan findings remain. The candidate is opt-in and every failed or ambiguous comparison falls back to the original Rails body.

## Step 3 — Implementation

Added the guarded live-SQLite issue projection, strict Rails JSON comparison, independent front-controller opt-in, process-local completion counter, focused unit and Unix-socket backend tests, and truthful root documentation. The existing project path now uses the shared candidate selection and buffering code, preserving its eligibility and Rails fallback.

## Step 4 — Verification

The pre-change Python suite passed (97 tests). After initial implementation, the focused issue route tests passed (7 tests), the real Unix-socket front-controller tests passed (24 tests), and the complete Python suite passed (108 tests). After the Step 5 test additions, focused tests passed again (8 issue route and 25 front-controller tests), and the complete Python suite passed again (110 tests). Python compilation, the public tracked-path guard, `git diff --cached --check`, and two independently generated source inventory comparisons passed. A Gitleaks scan of isolated copies of the eight changed files reported zero leaks. No workflow file changed, so Actionlint is not applicable to this slice.

The backend tests use a real private Unix socket but a synthetic Rails-shaped response. A committed disposable Rails/plugin differential run on each supported deployment database remains a release gate; the Python candidate is SQLite-only and does not establish that gate.

## Step 5 — Code review

Iteration 5-1: found two coverage gaps: the new issue field lists could drift from the existing shadow comparator, and no test proved that a semantically identical but differently formatted Rails JSON body stays byte-for-byte unchanged. Added field-alignment and noncanonical-wire-response tests, then reran focused and complete Python tests and compilation. No production behavior changed.

Iteration 5-2: reviewed the complete code and documentation diff for Rails-first authorization, exact path and body selection, request and response limits, SQLite ownership, timing, plugin extension preservation, complete-byte equality, fallback, and honest route ownership. No findings remain.

## Step 6 — Rule update

Maintainer rule: a future Python scalar candidate must run only after the authorized Rails response, use guarded read-only data, preserve Rails-owned and plugin fields, compare the complete candidate bytes with Rails before sending, and retain the Rails fallback on every mismatch or error. Keep issue candidate field lists aligned with the existing shadow projection and do not mark a route Python-owned while Rails still performs authorization or response generation. This rule is recorded here and in `PYTHON_FRONT_CONTROLLER.md` and `ROUTE_INVENTORY.md` because the private `docs/` and `CLAUDE.md` paths cannot be published.

## Follow-up Step 1 — Real Rails differential test plan

An independent review found that synthetic SQLite and Unix-socket tests alone do not prove the candidate can reproduce actual Rails issue API bytes. Add `test/integration/api_test/python_issue_route_test.rb` using the committed disposable SQLite test database and real `GET /issues/:id.json` responses, following the existing project route integration test. Verify a public issue, an admin-authorized private issue, and an anonymous private-issue denial. Run Python in a separate process only after a successful Rails response, with a bounded source reader and a minimal environment. Do not print response bodies or private issue values on failure. Keep the existing shadow test and Rails authorization unchanged.

The Rails test must disable transactional tests so the separate Python SQLite connection sees committed fixtures. It must skip the SQLite-specific candidate on PostgreSQL and MySQL while leaving those adapters' existing shadow tests intact. Run the new Rails test where compatible Ruby and native dependencies are available; if local dependencies are unavailable, require hosted CI before merge. Re-run focused and complete Python tests, source guard, diff validation, and changed-file secret scan. The release still requires plugin-specific and deployment-specific differential evidence.

## Follow-up Step 2 — Plan review

Iteration 2-1: independent review identified missing real Rails API evidence. The plan now adds a separate committed SQLite integration test modeled on the existing project route test, with explicit public, authorized-private, and denied-private cases. Re-reviewed transaction visibility, adapter skips, log privacy, and scope; no plan findings remain.

## Follow-up Step 3 — Implementation

Added a Rails API integration test that compares the new Python issue candidate with the complete real Rails JSON bytes for fixture issue 1 and an admin-authorized private fixture issue 14. A third case confirms Rails denies issue 14 to an anonymous client. The Python subprocess receives only the authorized response on success and uses a minimal environment. The two byte-comparison cases skip on non-SQLite databases; the Rails denial case runs on every adapter.

## Follow-up Step 4 — Verification

Created an ignored SQLite-only test configuration and disposable database in the isolated worktree. Ruby 3.3.14 with the existing cached bundle completed migrations. The new real Rails test passed (3 runs, 9 assertions, no failures or skips); the new test together with the existing project route and issue shadow tests passed (9 runs, 39 assertions, no failures or skips). Ruby syntax passed. The complete Python suite passed again (110 tests). The public path guard, tracked and working-tree diff checks, and an isolated Gitleaks scan of all nine changed files passed with zero leaks. Hosted SQLite jobs remain required before merging a public PR, and the existing PostgreSQL/MySQL shadow tests remain separate evidence rather than a live Python issue-reader certification.

## Follow-up Step 5 — Code review

Iteration 5-1: independently reviewed the Rails test's fixture visibility, permission cases, separate Python process, environment, response-byte assertion, adapter-specific skips, and failure logging. No findings remain. The earlier synthetic-only evidence gap is closed for the core SQLite fixtures; installed-plugin behavior still requires a separate gate.

## Follow-up Step 6 — Rule update

Maintainer rule: every opt-in Python API candidate needs a real Rails API differential test against committed disposable data, including authorized and denied access cases. Synthetic backend tests alone do not certify response compatibility. Keep adapter-specific candidates skipped where their data source is unsupported, and require hosted CI before merging. This rule is recorded here and in `PYTHON_FRONT_CONTROLLER.md` without publishing private `docs/` files.

## Public delivery Step 1 — Rebase plan

Rebase this clean-history issue branch onto the new public `main` after the database adapter PR. The expected base is `2d921e1a7964c7a7b43a3bafb35059e1fa568c90`. Keep the change scoped to the issue candidate, its tests, and the English root plan and documentation. Review any conflict against the updated PostgreSQL and Trilogy matrix; do not import commits from the archived private repository. Run the public-path guard, complete Python suite, Ruby syntax, and real SQLite Rails differential tests on the rebased tree. Scan only changed files for secrets and inspect ancestry and final diff before push. Open an English pull request; all 19 required checks and a fresh independent review must pass before merge.

Risk: strict required checks demand an up-to-date branch, and a rebase can change code context or accidentally include unrelated history. Explicit ancestry, diff, path, local test, and hosted CI checks control those risks. The candidate remains SQLite-only and Ruby-owned.

## Public delivery Step 2 — Rebase plan review

Iteration 2-1: reviewed the expected base SHA, clean branch ancestry, touched-file boundary, three-database CI matrix, forbidden paths, independent review, and merge gate. No plan findings remain.

## Public delivery Step 3 — Rebase implementation

Fetched the canonical public repository and rebased the three issue-candidate commits onto `2d921e1a7964c7a7b43a3bafb35059e1fa568c90` without conflicts. The resulting branch has only the planned nine changed files, no archived private commit ancestry, and no tracked prohibited paths.

## Public delivery Step 4 — Verification

On the rebased tree, the complete Python suite passed (110 tests), Python compilation and Ruby syntax passed, and the real Rails/SQLite issue candidate, issue shadow, and project route tests passed together (9 runs, 39 assertions, no failures or skips). The disposable SQLite migration passed with Ruby 3.3.14 and the cached bundle. The source inventory was deterministic across two runs. The public source guard, three-commit clean ancestry check, final diff check, and isolated Gitleaks scan of the nine changed files passed with zero leaks. Hosted 19-check CI remains required before merge.

## Public delivery Step 5 — Code review

Iteration 5-1: compared the rebased diff with the approved scope and checked the updated database-adapter base for conflicts, source-path leakage, authorization changes, missing fallback, and dependency assumptions. No findings remain. A fresh independent PR review remains required before merge.

## Public delivery Step 6 — Rule update

Maintainer rule: after a protected-main rebase, verify that the merge base equals the current public `main`, inspect every changed path, and rerun the source guard, Python suite, real Rails differential tests, diff check, and changed-file secret scan before opening the PR. Re-run hosted checks if `main` advances. This rule is recorded in this public root plan without adding private `docs/` or `CLAUDE.md` files.

## Public PR lint correction — Step 3 return

The first hosted Lint run found one `Rails/ResponseParsedBody` offense in the new Rails integration test. Replaced its manual `JSON.parse(response.body)` call with `response.parsed_body` and removed the unused `json` require. No application route or Python behavior changed.

## Public PR lint correction — Step 4 verification

Under Ruby 3.3.14, the focused RuboCop check passed with zero offenses, and the hosted-equivalent full `rubocop --parallel` passed across 1,133 files with zero offenses. The real Rails issue candidate, issue shadow, and project route tests passed again (9 runs, 39 assertions, no failures or skips). Ruby syntax, the public source guard, and the diff checks passed. The corrected commit must start a fresh hosted 19-check run before merge.

## Public PR lint correction — Step 5 review

Iteration 5-1: reviewed the changed test for Rails response parsing, unused imports, authorization assertions, byte comparison, and unrelated edits. The single hosted lint finding is closed; no further local review findings remain.

## Public PR lint correction — Step 6 rule update

Maintainer rule: in Rails integration tests, use `response.parsed_body` instead of manually parsing `response.body`, and run the repository's complete RuboCop gate before pushing a Ruby test change. This rule is recorded here so future public candidate tests follow the same convention.
