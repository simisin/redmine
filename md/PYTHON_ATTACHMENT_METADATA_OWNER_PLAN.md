# Python attachment metadata owner plan

## Step 1: Plan

Goal: move one bounded `GET /attachments/:id.json` response to the Python front controller while retaining Rails authorization and unchanged Ruby plugin behavior. This work builds on the read-only attachment metadata shadow and must be merged after that shadow.

Scope: anonymous requests for one ZIP attachment directly on an active public root project with the Files module and no project versions, SQLite, UTC, default first-name/last-name format, no loaded plugin, no query/body, and no credential or conditional request headers. Rails must finish its ordinary attachment lookup and readability/visibility callbacks before granting a private 204 preflight. It must reject SQL writes and session mutations during the request. The Python front must validate the approval, read only a bounded SQLite snapshot, compare a digest of policy and attachment fields, repeat the Rails preflight, and return Python JSON only when both approvals agree. Every unsupported or changed state must fall back to Rails. Download, thumbnail, mutation, and other attachment routes stay on Rails.

Files: `app/controllers/attachments_controller.rb`, a separate `lib/redmine/attachment_metadata_owner_guard.rb` source digest, `tools/python_attachment_metadata_shadow.py`, `tools/python_front_controller.py`, focused Rails/Python tests, and this record. Existing public path guards and the default-off owner configuration must remain intact. The already submitted shadow is a prerequisite rather than a second implementation in this branch.

Risks: a stale or forged approval could reveal private attachment metadata; plugin, callback, or controller source changes could invalidate Rails authorization; database changes between the two preflights could make Python use a different snapshot; the controller may write session or SQL state; an unsupported response header may break browser security or caching. Fail closed on each case and retain one ordinary Rails response on fallback where feasible.

Verification: compare Rails and owned JSON bytes and stable security headers on a supported fixture; check unsupported/private/missing/plugin cases and one plugin callback; test digest mismatch and two-preflight disagreement; run Python tests, Rails SQLite tests, syntax/lint, public path guard, and a scoped secret scan. Review until zero findings.

## Step 2: Plan review

Iteration 2-1: The initial scope omitted the no-version constraint needed for the existing certified public Files policy reader, and did not state the read-only SQL/session gate directly. Added both constraints. Rechecked authorization, plugin fallback, replay/change detection, response headers, and dependency ordering; no unresolved findings. Proceed to Step 3.

Iteration 2-2 after Step 5-1: The separate digest file makes changes to `AttachmentsController` fail closed without a self-referential constant. Added it to Step 1, along with explicit checks for the built-in user and project authorization methods. No unresolved plan findings; return to implementation.

## Step 3: Implementation

Added a default-off front owner configuration, a canonical anonymous route selector, private approval parser, and two identical Rails preflights. The front drops the entire private approval prefix from client requests and responses, forwards a second ordinary Rails response directly, and retries without the marker after a changed 204. Rails runs its normal attachment lookup, readable and visible callbacks before a guarded 204. Its approval binds the anonymous Files policy, project, attachment, author, origin, and serialized fields to one SHA-256 digest. The Python verifier checks the same values in a query-only SQLite snapshot and renders the bounded JSON body. A separate source digest makes later changes to `AttachmentsController` disable approval until reviewed.

## Step 4: Verification

The full Python suite passed 691 tests before the final approval-shape hardening. After that small change, eight focused Python certification/front tests passed, including exact output, malformed approval, plugin pass-through, second-preflight disagreement, and unsupported requests. Rails SQLite tests for the owner, prior shadow, and standard attachment API passed 27 tests and 135 assertions after the controller source guard; the owner test alone passed six tests and 24 assertions, including canonical forwarded headers, private and versioned fallback, plugin presence, an injected callback write, and a changed controller digest. Python compilation, Ruby syntax, targeted RuboCop on three files, and `git diff --check` passed. The public path guard passed on tracked files; final staged-path validation remains for the commit step.

The first Rails callback-write test returned 500 because its test callback referenced the controller's unset instance variable. Capturing the project ID in the callback closure fixed the test, then the suite passed. The first RuboCop run found three layout offenses; targeted autocorrection and a full targeted rerun left zero offenses. Scoped Gitleaks found one `generic-api-key` match on a pinned source SHA in `app/controllers/attachments_controller.rb:28`; it is a code integrity digest, not a credential. The six other scanned changed files had no findings. The new source-digest file and final migration rule will be rescanned before commit.
The post-Step 6 rescan found no secrets in the source-digest file, migration rule, plan, or owner integration test. The controller match remains the same pinned source SHA.

## Step 5: Code review

Iteration 5-1: The first code pass checked callback names and source paths, but a later edit to `AttachmentsController` could keep those source paths while changing the behavior approved by Rails. It also omitted direct ownership checks for `User#allowed_to?` and `Project#allows_to?`. Return to Step 1 for a separate controller source digest and add the missing ownership checks, then repeat validation and review.

Iteration 5-2: The Python verifier silently ignored unrelated approval keys and raised an uncaught `AttributeError` for a non-dictionary caller. It now requires exactly the seven named fields and returns its unavailable error for other shapes. Focused negative tests passed. Rechecked the controller source digest, authorization and callback chain, private-header stripping, two-preflight state comparison, database read-only boundary, and fallback response counts. No unresolved findings.

Iteration 5-3: Independent integration review found that an ordinary plugin 204 response without any private approval header caused a second Rails request. The front now passes through that first response; the same rule applies if the second approval request returns an ordinary 204. Focused regression tests check one callback for the first response and two total callbacks when the ordinary 204 occurs on the second request. Malformed private approvals still use the ordinary Rails fallback. Repeat full-suite and exact-head security validation before merge.

Iteration 5-4: A disposable Puma and TLS front probe exercised one Python-owned attachment response and found exact JSON and ETag parity, but its final `Cache-Control` was `no-store` while native Rails returned `max-age=0, private, must-revalidate`. The owner now emits the native value for the accepted public profile. Added a native Rails cache assertion and updated the Python header assertion; repeat the disposable live comparison and full CI before merge. The private 204 preflight retains `private, no-store` and is never exposed as the final response.

## Step 6: Maintainer rule

Added the attachment metadata owner rule to `md/MIGRATION.md`. It records the narrow eligibility profile, the controller source digest update requirement, two identical Rails approvals, snapshot binding, private-header scrubbing, plugin pass-through, and rollback. The rule prevents future controller or plugin changes from silently widening this owner path. For an isolated pilot, set `REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_OWNER=1`, the absolute `REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_SQLITE_DB`, and a distinct private `REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_OWNER_TOKEN` in Python. Set `REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY=1`, the same token as `REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_TOKEN`, and the exact trusted `REDMINE_PYTHON_FRONT_ATTACHMENT_METADATA_CERTIFY_ORIGIN` in Rails; run both in UTC. Unset the front owner flag and restart Python to roll back. This completes Step 6 for the local branch; merge integration remains with the coordinating PR.
