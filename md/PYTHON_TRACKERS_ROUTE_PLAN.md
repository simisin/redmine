# Python tracker API shadow plan

## Step 1: Plan

Add an independent, opt-in, read-only Python candidate for exact empty-body `GET /trackers.json` with no query string. Rails handles authentication, global login policy, plugin callbacks, rendering, status, headers, and response body first. Python may contribute bytes only for a successful, unencoded JSON response when its complete result is byte-for-byte identical to Rails. The route remains Ruby-owned. PostgreSQL/MySQL native reads, independent Python authorization, installed-plugin certification, and ownership transfer are outside this slice.

The candidate reads only the process-owned canonical SQLite database through the established private-directory, file, and WAL-sidecar guard. Use one read-only query with a 257-row SQL limit, bounded `substr` projections, a progress deadline, and a left join to the default status. Cap tracker count at 256 and both Rails and candidate bodies at 64 KiB. Project `id`, `name`, `description`, optional default status `id` and `name`, and `enabled_standard_fields` derived from Redmine's current ordered `CORE_FIELDS` and `fields_bits`. Treat a SQL NULL `fields_bits` as zero, as Ruby does, but reject an invalid non-null bitmask. Require exact list order and value/type equality with the Rails JSON; retain any Rails/plugin extension fields but reject duplicate JSON keys or nonstandard constants. Reject malformed, changed, or unsupported SQLite values. A missing default-status relation must cause the same field omission as Rails or fall back. Never use tracker visibility as a Python authorization decision.

Implement `tools/python_trackers_route.py`; add a distinct `REDMINE_PYTHON_FRONT_TRACKERS_SQLITE_DB` opt-in, exact route selector, and diagnostic counter to `tools/python_front_controller.py`. Use the one-body callable candidate interface introduced by the issue-status branch so collection readers need no fake record ID. Preserve the direct-TLS Git-host gateway dispatch and existing project/issue candidates. Add bounded module tests for missing relations, NULL and invalid bitmasks, row/text limits, malformed JSON, and changed or reformatted responses; front-controller success/fallback/denial and ineligible-path tests; and real Rails SQLite API differential tests for default fixtures, changed core fields, description/default status, ordering, anonymous/API-key behavior, and login-required denial. Document scope and limits in the English root README, route inventory, front-controller guide, and this root plan. Do not track `docs/` or `CLAUDE.md`.

Run the Python suite, real Rails differential/API tests using an isolated SQLite database, Ruby syntax and focused RuboCop, public-path and diff guards, and a changed-file redacted Gitleaks scan. Review to zero findings. Keep the branch local until the issue-status PR merges, then rebase onto its public main and rerun affected gates before any PR.

## Step 2: Plan review

- 2-1: The initial plan did not state how a legacy NULL `fields_bits` or a broken default-status relation would compare with Rails. Updated the plan to follow Ruby's NULL-as-zero behavior, match Rails omission of a missing relation, and test both. The 257-row SQL sentinel and per-text bounds constrain materialization, and the front-controller byte gate preserves Rails headers and plugin fields. No remaining plan findings; approved for implementation.

## Step 3: Implementation

Added the guarded SQLite tracker projection, strict Rails JSON comparison, and independent front-controller opt-in. Refactored existing project and issue candidate calls to the one-body bound-reader interface used by the issue-status branch; their selectors and Rails-first gate remain unchanged. Added module, synthetic Unix-backend, and real Rails API differential tests, plus English root documentation. No Ruby business route or authorization decision moved to Python.

## Step 4: Verification

- The focused tracker module tests passed 8/8, and the front-controller tests passed 29/29, including the existing project/issue and Git-host gateway cases. Full Python discovery passed 129/129. The four changed Python files passed `py_compile`.
- A fresh disposable SQLite database migrated successfully. The real Rails tracker API differential and core tracker API tests passed eight runs, 45 assertions, with zero failures, errors, or skips. These include modified ordering, Unicode description, a different default status, changed standard fields, missing default status, anonymous/API-key success, and required-login denial.
- The new Ruby test passed Ruby 3.3.14 syntax and focused RuboCop with zero offenses. Diff whitespace, tracked public-path guard, and redacted Gitleaks scans of the nine changed files passed with zero findings.
- A completed Codex Security diff scan of the exact nine-file working-tree snapshot, scan `5419383a-935d-4ffa-9046-b2d81aa0e1b8`, reviewed all nine files and produced zero reportable findings. Its report is stored outside the repository under the plugin-managed scan directory. This result does not certify installed plugins or production deployment.

## Step 5: Code review

- 5-1: Reviewed the exact request selector, unchanged Git-host gateway dispatch order, Rails-first status/content/byte gate, SQLite file and sidecar checks, 257-row sentinel, 4 KiB text bounds, bitmask derivation, optional default-status omission, plugin field preservation, JSON failure paths, and test privacy. The real Rails differential checks agree with the Python projection on the supported fixtures. The security diff scan covered all nine changed files with zero reportable findings; the manual correctness and design review found zero additional issues.

## Step 6: Rule update

Maintainer rule: a tracker collection candidate must follow Rails' ordered `CORE_FIELDS` and treat a NULL `fields_bits` as zero; a missing default-status relation omits the field. An invalid API key can still receive an anonymous API success when global login is optional, so authorization must be learned from Rails' actual response rather than the presence of an authentication header. Cap rows and text before materialization, preserve every Rails/plugin extension, and require exact whole-body bytes before promotion. Recheck the candidate and existing Git-host dispatch after rebasing onto the issue-status public main. This rule is recorded here and in the root front-controller guide because public `docs/` and `CLAUDE.md` paths are prohibited.
