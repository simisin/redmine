# Python Files Index Shadow Plan

## Step 1: Plan

Goal: compare one bounded Rails-authorized `GET /projects/:project_id/files.json` response with an independently rebuilt Python JSON body. Rails remains the authentication, authorization, query, session, serialization, and serving authority. No front route or ownership preflight is added.

Scope: accept the exact Rails JSON body, a canonical numeric project ID, and a trusted HTTP origin as inputs. The standalone comparator cannot prove the original HTTP request or principal. Restrict the candidate to an active public root project with the files module enabled and at most 25 direct project attachments sorted by unique ASCII-safe filename. Exclude version attachments, thumbnail-capable files, custom or optional output, malformed metadata, unsupported author and scalar types, and any ambiguous order. Rebuild file metadata and the canonical download URL using DB metadata only; never open an attachment path or content. Require a single bounded query-only SQLite/UTC snapshot, complete selected-set equality, exact JSON bytes, and unchanged database identity. The comparator must fail closed on every mismatch.

Files: add `tools/python_files_index_shadow.py`, `python_tests/test_python_files_index_shadow.py`, a Rails SQLite integration test under `test/integration/api_test/`, and this plan. Record the validated boundary in `md/MIGRATION.md` in Step 6. Do not change `app/controllers/files_controller.rb`, `tools/python_front_controller.py`, `README.md`, `docs/`, or `CLAUDE.md`.

Risks: Rails `FilesController#index` selects through authorization and `sort_update`, which can write a session key; plugin callbacks or overridden helpers can change the response. The view can include version attachments and thumbnail URLs, and absolute download URLs depend on request authority. This comparator takes Rails body and trusted origin from its caller, so matching bytes cannot approve Python serving. A later owner requires a Rails authorization, selected-set, plugin, serializer, URL authority, session, and side-effect certification plus live HTTP parity.

Validation: synthetic Python 0/1/25-row comparisons, 26-row, duplicate filename, version attachment, changed metadata, malformed/oversized/duplicate-key JSON, unsafe origin and filename, author and project policy drift, and no database writes or attachment-content reads. Rails SQLite integration must compare actual empty and one-file anonymous responses to Python bytes, verify a stale body refusal, and observe status and stable response headers. Preserve the existing Rails files API tests. Run Python full tests, relevant Rails tests, syntax/lint checks, a scoped secret scan, and a line-by-line diff review. Skip the positive Rails comparison before edits on non-SQLite adapters.

## Step 2: Plan review

Iteration 2-1 found that the first draft could mistake a Rails-selected subset for a complete index while version attachments or a saved sort key existed. The plan now requires complete direct-attachment selection, rejects any version attachment, and treats Rails session state as an explicit serving blocker.

Iteration 2-2 found that a download URL cannot be reconstructed safely from DB rows alone. The comparator now accepts a caller-supplied trusted origin, validates its shape, and uses it only for byte comparison; a future owner must bind the authority separately.

Iteration 2-3 found no remaining plan findings. Implementation may begin.

## Step 3: Implementation

Added a bounded Python renderer that validates a Rails JSON oracle and trusted origin, checks a complete direct-project attachment set and simple author/project policy in one query-only SQLite snapshot, and compares the exact JSON bytes. It never queries attachment disk paths or contents. Added synthetic Python tests and Rails API integration tests. Rails and the Python front are unchanged.

## Step 4: Validation

Ruby 4.0.10 SQLite: the new Rails comparison and existing Files API tests passed together (9 runs, 38 assertions). The dedicated file-shadow test passed 4 runs and 25 assertions, including a failed raw-permission-read case. A freshly recreated SQLite database before the time-entry-certification rebase passed the full Rails suite with seed 61939: 6,857 runs, 36,588 assertions, zero failures or errors, and 48 skips. After rebasing onto public main `c580b29`, Files, issue-index, and time-entry-index API tests passed together: 27 runs, 210 assertions, zero failures or errors. A fresh SQLite database on `c580b29` passed the full Rails suite with seed 61939: 6,865 runs, 36,934 assertions, zero failures or errors, and 29 skips. Python target: 5 tests passed; full discovery on `c580b29`: 650 tests passed. RuboCop reported no offenses in the new Rails test; Ruby syntax, Python compilation, and `git diff --check` passed. A disposable Puma HTTP run matched exact Python bytes for one file (371 bytes) and an empty page (12 bytes), with Rails returning 200, private cache policy, weak ETag, and no Set-Cookie. Puma was stopped. A later attempt to reuse that disposable WAL-mode database without its removed sidecars was refused by the existing SQLite file guard, as designed. A scoped Gitleaks scan reported zero leaks.

The first post-rebase full-suite attempt used a network-isolated container without an `example.com` host mapping. Its 3 failures and 41 errors were all Webhook URL-validation DNS failures. Adding a fixed public `example.com` host entry while keeping the container network isolated made the three affected Webhook test files pass (72 runs, 403 assertions); the fresh-database full suite above then passed under the same host mapping. No application code was changed for this test-harness issue.

After rebasing onto public main `2e7b928`, the files comparator and both test files retained their reviewed blob IDs. This plan gained only the post-rebase validation record. The full Python suite passed 654 tests. The refreshed PR CI matrix will validate the combined Rails tree before merge.

## Step 5: Code review

Iteration 5-1 found that the trusted-origin validator accepted uppercase host spelling and leading-zero ports as canonical. It now requires canonical host labels and a normalized explicit port; negative tests cover both cases. The target and full Python suites, Rails tests, and syntax checks were rerun. Iteration 5-2 reviewed the selection, scalar bounds, URL construction, read-only database access, failure behavior, test isolation, and public-file scope; no remaining findings. Iteration 5-3 found that the validation plan described the no-write check ambiguously. It now says database writes. Independent review iteration 5-4 found that the nontransactional Rails test deleted and edited fixture attachments without restoring them. It now creates dedicated project, module, and attachment rows and deletes them in `ensure`. The anonymous role's exact stored permission bytes are restored, or a role created by this test is removed. Iteration 5-5 found that a failed permission read could run the wrong cleanup branch; a capture flag and regression test now leave the existing role untouched. Focused, mixed, and fresh-database full Rails tests pass. Iteration 5-6 reviewed the rebased five-file diff, including the time-entry certification rule adjacent to the files rule in `md/MIGRATION.md`; no further code findings remained. Iteration 5-7 traced the first post-rebase full-suite failure to the isolated container's missing DNS host entry, verified the affected tests with a fixed host entry, and reran the complete suite successfully; no code finding remained.

Iteration 5-8 compared the final source and test blobs with the independently reviewed commit after the issue-index owner rebase. They are unchanged; the migration-rule context contains the merged owner rule. The diff has no whitespace or public-path violations, and no additional review findings remain.

## Step 6: Rule update

`md/MIGRATION.md` now records the exact files-index shadow subset, its Rails oracle and trusted-origin caller contract, the no-attachment-content rule, and the authorization, session, plugin, serializer, and HTTP parity gates required before serving. It also requires isolated rows and exact raw-role restoration for nontransactional Rails shadow tests. These rules prevent a byte match from being mistaken for ownership or a test from damaging shared fixtures, while keeping future work out of the prohibited `docs/` directory.
