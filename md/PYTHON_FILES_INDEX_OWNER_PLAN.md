# Python Files Index Owner Plan

## Step 1: Plan

Goal: promote the certified anonymous Files index projection to an opt-in Python front owner for canonical `GET /projects/:project_id/files.json`. Rails remains the authority for request authentication, authorization, sorting, plugin behavior, complete selection, and the private approval. Python may serve only a verified 0–25-file result from one read-only SQLite snapshot. The existing Ruby plugin runtime and all unsupported Files requests remain Rails-owned.

Scope: add a separate front owner flag, token, and absolute SQLite path; require UTC, a distinct owner token equal to the Rails Files certification token, and a trusted HTTPS public origin derived from the configured front host. The front must discard every client-supplied `X-Redmine-Python-Files-Index-*` header, refuse client credentials, cookies, conditional and forwarded headers, and require the exact canonical numeric route and empty body. Rails must accept only the front's four canonical forwarded headers with exact values, while keeping its direct local certification path. The front sends one private token-marked request over its owner-only Puma socket, accepts only a bodyless 204 with the exact Files approval fields, private cache policy, no validators or cookies, and matching project ID and trusted origin, and passes only those Rails response fields to the existing Python read-only snapshot verifier. The front strips the private header prefix from every client response, including a second-preflight Rails 200.

After the Python snapshot, the front sends a second identical private preflight before serving. It may serve only if the second approval has the same exact bound fields, policy digest, and URL origin. If the second response is ordinary Rails 200 (including a plugin response), forward it directly with no third request. If a 204 changes or is malformed, retry once without the marker for an ordinary Rails response. The second approval closes drift between the Python snapshot and the final Rails authorization check. Like ordinary Rails rendering, concurrent changes after that check may affect later requests; the owner does not claim a serializable response at the final network byte.

Changes: `app/controllers/files_controller.rb`, `tools/python_front_controller.py`, `python_tests/test_python_front_controller.py`, focused Rails certification tests, this plan, and `md/MIGRATION.md`. Do not read attachment paths or content, alter the plugin runtime, change routes outside Files index, or publish `docs/` or `CLAUDE.md`.

Validation: Python front tests for 0/1/25 ownership, 26 fallback, malformed/forged approvals, spoofed marker/IDs/Digest/Origin, origin mismatch, snapshot drift, second-preflight 200 pass-through and 204 mismatch retry, unsupported request and rollback, distinct token configuration, and unchanged plugin callback count. Rails tests for direct and four-forwarded-header preflight and non-SQLite ordinary-response parity. Run Python full tests and Rails target/mixed/full suites, lint and syntax checks, scoped secret and prohibited-path scans, and live Puma/TLS body and stable-header parity where feasible. Record JSON/Ruby versions and test isolation. Independent code review must reach zero findings before push or PR.

## Step 2: Plan review

Iteration 2-1 found that the existing Rails Files candidate rejects every forwarded header, whereas the TLS front supplies four canonical headers to Puma. The plan now permits only those four front-inserted names and tests their exact values and all additional forwarded names fail closed.

Iteration 2-2 found that a changed second approval returning Rails 200 must be forwarded directly; making a third request would repeat plugin callbacks or session side effects. The plan now distinguishes a second 200 pass-through from an invalid or changed second 204, which requires one ordinary Rails retry.

Iteration 2-3 found that a second preflight cannot prevent a later concurrent write after its authorization decision. The plan describes the guarantee at the second approval boundary and requires a fail-closed retry for changes observed up to that point.

Iteration 2-4 found that the front's existing named-header scrub would not remove an unknown Files private header suffix or a spoofed IDs, Digest, or Origin field during a fallback. The plan now strips the entire Files private prefix on both request and response paths and tests each forged field.

Iteration 2-5 found no remaining plan findings. Implementation may begin.

## Step 3: Implementation

Added the Files route to the opt-in Python front with a separate database, token, flag, ownership counter, and trusted origin derived from the validated HTTPS host. The front strips the entire private Files header prefix in both directions, replaces the client marker with its private token, and rejects unsupported requests before ownership. Its approval parser requires the exact eight Rails fields, one private cache policy, no cookies or validators, and matching route project and origin. The existing Python Files snapshot verifier checks the ordered set, typed values, raw policy, digest, and SQLite stability. After rendering, the front sends an identical second private preflight. A matching 204 permits Python 200 with Rails-compatible JSON, cache policy, and weak ETag; a second Rails 200 passes through once, and an invalid or changed 204 retries one ordinary Rails GET. Rails now accepts only the four exact forwarded headers inserted by the front, including a canonical peer IP and origin authority. Focused tests cover spoofed private headers, second-preflight transitions, fallback and rollback, adapter isolation, and one Ruby callback per plugin-loaded fallback request.

## Step 4: Validation

After rebasing onto public main `9674cca`, Ruby 4.0.10 / JSON 3.3.0 on a fresh SQLite database passed the full Rails suite at seed 45553: 6,887 runs, 37,088 assertions, zero failures or errors, 32 skips. The mixed News, Files, issue-index, and time-entry-index suite passed 47 runs and 367 assertions with three expected skips. Python full discovery passed 670 tests, including four focused Files front owner tests. RuboCop found no offenses; Ruby syntax, Python compilation, and `git diff --check` passed. The first full-suite attempt had two existing Git SyncBridge fixture failures because the new worktree lacked the Git test repository. After `test:scm:setup:git` and a fresh SQLite reset, the same seed passed without code changes.

A disposable Puma Unix socket and TLS front on `9674cca` returned exact ordinary Rails body and stable Content-Type, ETag, Cache-Control, and Set-Cookie parity for 0, 1, 25, and 26 files (12, 389, 8,645, and 8,989 bytes). Against the real Puma socket, the front ownership counter advanced for 0, 1, and 25 files and stayed unchanged at 26. A loaded-plugin Ruby callback ran once on each ordinary and marker fallback request. The Puma socket needed owner-only mode to satisfy the existing front guard, and SQLite WAL sidecars needed a warm Puma read before front startup. The temporary servers, token, TLS key, and socket were removed. Non-SQLite fallback is covered by a targeted Rails test for the database CI matrix; local runtime validation used SQLite.

After the News certification PR merged, the owner commit rebased without conflict onto public main `c7ea903`. The five source and test blobs remained byte-identical; only `md/MIGRATION.md` incorporated the newer main rule. On a fresh SQLite database, the mixed News certification/shadow, Files certification/shadow, issue-index, and time-entry-index Rails suite passed 57 runs and 491 assertions with four expected skips. Python full discovery passed 671 tests. The prior full Rails and live HTTP evidence remains applicable to the unchanged owner source; the expanded database CI matrix is required before merge.

After the first-preflight Rails 200 direct-pass-through correction, the four focused Files owner front tests and all 671 Python tests passed. Python compilation and `git diff --check` passed. The correction changes only the Python fallback selection and its regression tests; the Ruby source and the prior Rails/full HTTP evidence are unchanged.

## Step 5: Code review

Iteration 5-1 found that a private Files header with an unknown suffix would bypass a named-header scrub. The front now drops the entire Files private prefix from both client requests and Rails responses. Tests inject forged marker, IDs, Digest, Origin, and an unknown field, then assert only the private front marker reaches Puma and no private field reaches the client.

Iteration 5-2 found that a second preflight Rails 200 must be sent directly, including its plugin output, rather than followed by a third GET. The front now reuses that response and tests the exact two-request count and private-header removal. A changed second 204 still triggers one unmarked Rails retry, verified by the third request headers.

Iteration 5-3 reviewed the rebased production diff, private prefix handling, exact approval parser, second-preflight response reuse, Rails forwarded guard, and focused tests independently. It found zero additional findings. The post-rebase full suite and live Puma/TLS comparison passed. No remaining review findings were identified.

Iteration 5-4 found that the earlier standalone Files shadow rule still described all Files routes as Rails-owned after promotion. The migration rule now distinguishes the standalone comparator from its certified verifier and states that other Files routes remain Rails-owned. The rebase preserved all reviewed production and test blobs. A final review found zero remaining findings.

Iteration 5-5 found that a first private preflight returning an ordinary Rails 200 could still reach the front's generic JSON candidate path. The front now excludes every Files owner-route Rails 200 from that path, including first-preflight and second-preflight fallbacks. Regression tests make generic candidate evaluation fail if called in either case and assert the Rails response is forwarded with the expected request count. This closes the remaining review finding.

## Step 6: Rule update

`md/MIGRATION.md` now records the opt-in Files owner configuration, token and trusted origin relationship, full private-prefix stripping, exact Rails forwarded-header exception, bodyless 204 contract, read-only SQLite verification, second-preflight race boundary, direct Rails 200 pass-through on either preflight, changed-204 Rails retry, weak ETag and private cache parity, 26-file fallback, warm WAL and private socket startup requirements, and flag-based rollback. It clarifies that the standalone shadow is a comparator while its certified verifier is reached only through the owner. These rules prevent a standalone digest from being mistaken for authorization and preserve Ruby plugin callbacks when the request stays on Rails.
