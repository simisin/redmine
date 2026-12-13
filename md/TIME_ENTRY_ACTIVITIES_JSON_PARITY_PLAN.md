# Time-entry activity JSON owner parity

## Step 1: Scope and measured contract

This slice starts from public main `429693f3db885a3945f937c642457cd7d08a6e1d` after document-category JSON PR #130 merged. It upgrades only the opt-in anonymous, credential-free, query-free, empty-body `GET /enumerations/time_entry_activities.json` owner on a guarded local SQLite database. Rails remains authoritative for authentication, authorization, callbacks, plugin state, subclass resolution, and the selected `TimeEntryActivity.shared.sorted` list. Credentialed requests, writes, other formats, custom fields, loaded plugins, conditional/range/compressed requests, non-SQLite databases, and uncertain data stay on ordinary Rails. The Rails-first exact-byte shadow remains available when owner mode is off; unchanged Ruby plugins still execute in Rails.

The exact-main native Rails integration profile produced `{"time_entry_activities":[]}` (28 bytes). Two shared rows, one inactive and neither marked default, produced 200 bytes; the inactive second row marked as stored default produced 199 bytes. A project-specific override was excluded. `TimeEntryActivity.default` was nil without a stored default and selected the second row when its stored flag was true. The JSON view always emitted each row's stored `is_default`. Rails returned `application/json; charset=utf-8`, exact `Content-Length`, `Cache-Control: max-age=0, private, must-revalidate`, a weak ETag made from the first 32 SHA-256 hexadecimal characters of the exact body, and stable security headers. Sample names exercised HTML-sensitive text, U+2028, a control character, newline, and emoji.

The owner requires an exact path and method, one `Accept-Encoding: identity`, empty body and query, configured HTTPS host and forwarding identity, enabled REST API, optional login, a persisted unlogged anonymous principal, no project, no plugin registry or loader directories, no `TimeEntryActivityCustomField` definition, and no SQL or session write. Rails materializes the list before a bodyless private approval binds the principal, settings, count, and every ordered activity's ID, raw position, STI type, null project and parent IDs, UTF-8 name, stored default, and active state in a versioned typed digest. Python verifies the same values from one bounded query-only SQLite snapshot, including WAL, and obtains a second identical Rails approval before serving the body. Malformed or changed marked approvals use a fresh ordinary Rails GET; unmarked ordinary responses pass through. The old single-approval owner and owner-mode shadow promotion are disabled throughout owner mode.

## Step 2: Plan review

The independent Step 2-1 review found one stale postmerge CI status in the private plan. It was corrected after GitHub verified main Tests run `49135227793` passed all 13 jobs on the exact base. Step 2-2 independent re-review found zero issues with the corrected plan and source/native profile.

## Step 3: Implementation

`EnumerationsController` now selects the activity list before approval and observes SQL writes across the full callback chain. `TimeEntryActivitiesJsonOwnerGuard` pins the shared controller, callback inventory, model/custom-field path, JSON serializer and active gems, method owners, middleware, and response canaries. The priority and category sibling guards' shared-controller pins and callback inventories were refreshed. The Python route binds one query-only snapshot to the Rails digest and renders native JSON. The front strictly parses the complete private header namespace, checks two identical approvals, emits native cache and weak ETag headers, and keeps every uncertain request on Rails. The owner stays disabled by default; disabling its flag and restarting the front restores Rails-first comparison without data migration.

## Step 4: Verification

Local tests, independent Puma/TLS parity and fallback probing, changed-file secret scanning, and final integrated checks are pending. Production data, external plugins, and non-SQLite backends require separate evidence. Formal Step 5 review, Step 6 maintainer rule, exact-head security scan, hosted checks, and PR/merge remain delivery gates.
