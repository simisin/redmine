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
