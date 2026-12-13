# Python Time Entry Index Certification Plan

## Step 1: Plan

Goal: certify a narrow, anonymous default `GET /time_entries.json` page after Rails has performed its normal authentication, authorization, query, count, and selection. Python will verify the approved page in a read-only SQLite snapshot. Rails will continue to serialize and serve the response; this slice will not add a front route.

Scope: a canonical query-free, credential-free, empty-body request on SQLite/UTC, with REST API enabled and login not required. The page must contain at most 25 entries, all in active public root projects with time tracking enabled, no linked issues, active ordinary users, shared active activities, no time-entry custom fields or values, default first-name-first user names, minute-exact hours, bounded UTF-8 values, and unique `(spent_on, created_on)` sort keys. The anonymous builtin role must permit `view_time_entries` with `time_entries_visibility=all`, and neither the anonymous principal nor `GroupAnonymous` may have a project membership. Plugin directories, registered plugins, extra hook listeners, unknown JSON encoders, SQL writes, and session mutations prevent approval. An approved 204 carries the exact IDs, count, principal/role IDs, raw role permissions/settings/visibility, and a typed digest of rendered fields. Pin the relevant Rails query, model, helper, API view, JSON builder, and name-format behavior before approval.

Files: change `app/controllers/timelog_controller.rb`, `tools/python_time_entry_index_shadow.py`, their focused Rails and Python tests, this plan, and `md/MIGRATION.md`. Keep `README.md` compact and do not introduce `docs/` or `CLAUDE.md`.

Risks: `TimeEntryQuery` uses `TimeEntry.visible` and project role policy; a read permission also permits closed projects, while the Python projection only supports active projects. The Python reselect must include potentially visible closed and non-root entries so that a new row cannot evade drift detection. The query has a final `id ASC` tie breaker; this subset rejects duplicate date/time keys. A first-use lazy SQL write must retain the normal Rails response. An approved 204 alone does not authorize Python serving.

Validation: Python synthetic 0/1/25 and inserted 26th rows, policy and field drift, malformed approval, read-only database bytes, and full unit suite. Rails SQLite tests under JSON 2.21.2 and 3.3.0 must cover approval, denial/fallback parity including ETag/cache/Cookie, plugin/listener fallback with one query pass, and normal API behavior. Check relevant Rails tests on other adapters. On a disposable SQLite test DB, compare actual Puma HTTP Rails body and stable headers with the approved Python projection. Run syntax/lint, `git diff --check`, and a scoped Gitleaks scan.

## Step 2: Plan review

Iteration 2-1 found that role ID and a rendered-value digest alone would not bind changes to the anonymous role's raw permissions or `time_entries_visibility`. The scope now requires the stored role fields in the digest and the Python snapshot. It also explicitly pins the query, view, serializer, and user-name behavior. Iteration 2-2 found no remaining plan findings; Step 3 may begin.

## Step 3: Implementation

Added an opt-in Rails preflight after the ordinary time-entry count and page selection. It checks the canonical anonymous request, role policy, query defaults, actual selected rows, plugin and serializer state, SQL writes, and session changes before returning a typed approval. Added a read-only Python verifier that reselects the complete potentially visible page and checks row shape, role policy, the exact selected IDs, and the typed digest. The default Rails response path and the existing shadow comparator remain in place. Focused tests cover 0, 1, and 25 rows, inserted-row drift, policy changes, unsupported requests, plugin/listener fallback, non-SQLite adapter detection, and single-pass selection on fallback.

## Step 4: Validation

Ruby 3.3.14 with JSON 3.3.0 and 2.21.2: the focused certification suite passed 7 tests and 58 assertions under each version. Ruby 4.0.10 with JSON 3.3.0: the same suite passed 7 tests and 58 assertions. Existing time-entry API, index shadow, and controller tests passed 140 tests and 633 assertions with one existing skip. The full Python suite passed 642 tests after the final Python change. Targeted RuboCop and Ruby syntax checks passed. Live Puma HTTP on a disposable SQLite database matched exact Rails and Python JSON bytes for 0, 1, and 25 entries; ordinary 200 responses retained JSON content type, private cache policy, weak ETag, and no Set-Cookie, while approved 204 responses carried no body, validator, or cookie. A cold preflight after an external database update safely fell back to the ordinary 200 response, then a warm retry approved. The non-SQLite guard was exercised with PostgreSQL and Mysql2 adapter names; the real adapter matrix is left to CI. Scoped Gitleaks reported only a SHA-256 source pin, which was verified against the pinned local file.

## Step 5: Code review

Iteration 5-1 found two gaps: Rails could approve a project with duplicate `time_tracking` module rows even though Python would reject it, and the Python row helper transferred oversized SQLite text before checking its byte limit. Rails now checks the module row is unique; Python applies byte-length filters before selecting text. Added fallback and oversized-value regression cases, then reran the affected suites. Iteration 5-2 found no remaining local review findings. Independent branch review and the real adapter matrix remain delivery gates before merge.

## Step 6: Rule update

Added the time-entry index certification rule to `md/MIGRATION.md`. It records the opt-in boundary, Rails authorization and typed approval, Python reselect and prefetch bounds, duplicate-module rejection, ordinary fallback behavior, and the checks required before a future ownership promotion. This keeps the source of the migration rule in the repository's existing private-safe `md/` convention.
