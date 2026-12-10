# Git host change request observation

## Step 1: Plan

### Goal and scope

Provide a bounded, read-only projection of the latest signed PR/MR event observed for one change request on each of the four supported hosts. The preceding journal stores verified, repository-bound events but lists them in receipt order. A delayed delivery can arrive after a newer state. The new endpoint must select the event with the greatest provider event timestamp, independent of receipt order. If two events for that request have the same greatest timestamp but disagree on title, state, or URL, return `conflict` without selecting either state. Compare up to 100 equal-timestamp snapshots in Ruby to preserve byte-sensitive behavior across SQLite, PostgreSQL, and MySQL collations. If a 101st exists, return `indeterminate` without a selected state. Identical snapshots within that bound are harmless duplicates. Return `authoritative: false` for every result: provider timestamps and signed deliveries cannot prove that no event was missed or that the host's current state still matches the last event.

Add `GET /projects/<project_id>/git_host_connections/<numeric_connection_id>/change_requests/<positive_number>/observation` to the existing direct-TLS, signed-envelope management gateway. It requires the same header API key, project `manage_repository` permission, active project, JSON response, and sync-enabled connection binding as the event journal. A valid request with no event returns 404. A conflict response includes number and event time, but omits title, state, action, and URL. An observed response includes number, title, state, URL, event time, and `source: signed_event_journal`. The endpoint is read-only and performs no remote fetch, issue update, or background job.

Add a portable composite index on connection, number, event time, and event ID. Resolve one request with a top-row lookup and an indexed, capped same-timestamp comparison. Do not add a materialized current-state table: a separately written row would need transactional compare-and-swap rules, and even a perfectly ordered row could not establish the provider's current state without authenticated provider API reconciliation. Keep all paths in the public source allowlist; do not track `docs/` or `CLAUDE.md`.

### Verification and risks

Use signed GitHub, GitLab, Bitbucket Cloud, and Azure DevOps fixtures to prove a later-arriving stale event does not replace a newer timestamped observation. Use provider fixtures with equal timestamps but conflicting snapshots to prove `conflict`, and with identical snapshots to prove stable observation. Test the 100-event comparison cap, request-number bounds, missing data, cross-project scope, invalid API keys, disabled REST API, and no-gateway behavior. Verify that the new path is dispatched through both `PythonFrontController` and the strict direct-TLS Git-host gateway. Run SQLite migration, focused Rails tests, full Python tests, RuboCop, syntax, public-path guard, staged diff, and changed-file secret scan. Hosted CI and independent code review remain required before PR/merge.

The timestamp is an ordering hint, not a provider revision counter. [GitHub documents out-of-order webhook deliveries](https://docs.github.com/en/webhooks/testing-and-troubleshooting-webhooks/troubleshooting-webhooks). Some legitimate events may share a timestamp, and missing deliveries cannot be detected from this journal alone. The `conflict` result is intentional fail-closed behavior. Current-state certification requires authenticated provider API reads, credential management, pagination/rate limits, and separate reconciliation rules for each host; none are authorized or available in this local slice.

## Step 2: Plan review

- 2-1: Reviewed the four timestamp sources already stored by the journal, the authenticated management boundary, the two-query read race, index portability, equal-timestamp disagreement, and the missing-event proof gap. The endpoint explicitly returns `authoritative: false`, never writes a selected snapshot, and exposes no state when snapshots conflict. A concurrent later insert can make any read stale, so the response is deliberately an observation rather than a current-state guarantee.
- 2-2: Found that comparing text with SQL inequality could miss case-only differences under a case-insensitive MySQL collation, while scanning every equal-timestamp event would be unbounded. Changed the plan to a capped Ruby comparison and an `indeterminate` result after 100 peers. Re-reviewed authorization, response meaning, data bounds, and cross-database behavior; no remaining findings. Approved for implementation.

## Step 3: Implementation

Added a read-only `ChangeRequestObservation` resolver, a composite lookup index, a project-scoped Rails endpoint, and route allowlisting in both the Ruby body gate and Python signed gateway/front controller. The resolver chooses the greatest stored provider timestamp, compares up to 100 equal-time snapshots byte-sensitively, and withholds state on conflict or overflow. Added signed four-host event tests, controller permission and number-bound tests, and both Python gateway routing tests. Updated the English root operator documentation. No provider fetch, issue write, or materialized state table was added.

## Step 4: Verification

The SQLite test migration through the originally assigned `20261210050000` completed before the integration revision below. Focused Rails ingress/controller tests passed: 49 tests, 328 assertions, 0 failures. Full Python tests passed: 120 tests. RuboCop passed: 1,139 files, 0 offenses. Ruby syntax checks passed for seven changed source/test files; Python compilation passed for four. The Rails route resolves to `git_host_connections#change_request_observation`. The public source path guard, `git diff --check`, and changed-file Gitleaks scan passed. Initial verification found a controller test expecting 404 before authorization returned 403, a one-character route line-length offense, and Bitbucket body-hash replay dedup in the identical-snapshot test. Returned to Step 3 to fix each, then reran the affected Step 4 checks successfully. Existing Python listing-gateway dispatch remains independently tested.

## Step 5: Code review

5-1 independent review found that the four-host signed fixtures checked conflicting snapshots but did not prove that equal-time identical snapshots stay observed. Added a distinct signed delivery per host and asserted three journal rows and `observed` before the conflict event.

5-2 independent review found that the existing Python listing-gateway dispatch assertion had been moved into the new observation test. Restored the original test block and kept a separate observation dispatch test.

5-3 independent review found no remaining concrete issues after those changes. Subsequent Step 4 execution exposed Bitbucket replay dedup because two different event headers had the same body. Changed a valid ignored payload field in the created fixture, reran Step 4 successfully, and performed a final source, auth, scope, bounds, and test-diff review (5-4): 0 findings. Independent re-review of that final test-only fixture change was unavailable due the agent thread limit; the parent integration review remains a separate gate.

## Step 6: Rule update

Added the reconciliation rule to the root `MIGRATION.md` because `docs/` and `CLAUDE.md` are forbidden public paths in this repository. It records the non-authoritative boundary, the need for provider readback and stale-result rules before current-state claims, and the signed-body replay nuance discovered by the Bitbucket test. This keeps future implementation and verification aligned with the actual data contract.

## Integration revision: Step 1 plan

The queued WIP board migration and this observation index both used version `20261210050000`. Rename only the observation migration to `20261210060000` before integration; its class, index definition, and runtime behavior stay the same. Update this plan's migration reference. Validate against a fresh local SQLite database because the old version was already applied to the previous test database. Remove the generated ignored `db/schema.rb` before initializing the fresh test database so Rails cannot preload the old index and migration version. Run the new migration, route check, focused Rails and Python tests, syntax and lint checks, public-path guard, changed-file secret scan, and staged diff check. Do not touch the WIP worktree, use provider credentials, or push this branch.

## Integration revision: Step 2 plan review

2-1: Compared the queued WIP version reported by the integration owner with the migration versions present in this isolated checkout. `20261210060000` is unused here and follows the journal's `20261210040000`; the queued board migration keeps `20261210050000`. The change is limited to the migration filename and this English plan, so existing observation semantics and API permissions need no redesign.

2-2: The first new-database attempt exposed an ignored generated schema file containing the old index, which Rails automatically loaded before the new migration. Revised the verification plan to remove generated schema and database artifacts before the fresh migration. Re-reviewed the scope and migration ordering; no remaining plan findings.

## Integration revision: Step 3 implementation

Renamed the observation index migration file from `20261210050000` to `20261210060000`. The migration class and index definition remain identical. Removed only the ignored generated local schema and new test database artifacts for a clean validation run; no tracked data or other worktree was changed.

## Integration revision: Step 4 verification

The first run on a newly named database failed because Rails loaded the ignored generated `db/schema.rb`, which still contained the old index and version `20261210050000`. Removed only that generated schema and the newly created test database, then ran a full clean SQLite migration. The migration log and `schema_migrations` show `20261210040000` followed by `20261210060000`, with no `20261210050000` in this isolated checkout; the observation index exists once. Focused Rails tests passed: 49 tests, 328 assertions. Full Python tests passed: 120 tests. RuboCop passed: 1,139 files, zero offenses. The observation Rails route and migration Ruby syntax passed. `git diff --check`, public source path guard, and changed-file Gitleaks scan passed. The ignored SQLite database and generated schema are local validation artifacts, not tracked changes.

## Integration revision: Step 5 code review

5-1 independent, read-only review checked the staged migration rename, the queued WIP migration's distinct target table, local version uniqueness, validation record, forbidden paths, and `git diff --check`. No concrete findings remained: 0 findings. The migration file content is unchanged and Git reports a 100% rename.

## Integration revision: Step 6 rule update

Added the concurrent-migration rule to the root `MIGRATION.md`. The rule records version reservation across queued branches, the generated-schema preload trap found during verification, and the distinction between renumbering a pre-merge migration and correcting an already published migration. This preserves the integration lesson without tracking forbidden `CLAUDE.md` or `docs/` paths.
