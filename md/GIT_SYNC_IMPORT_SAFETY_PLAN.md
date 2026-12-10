# GitHub Sync Import Safety Revision

## Goal and scope

Prevent an accepted GitHub push from causing the repository importer to ingest an unrelated local branch, an unverified newer head, or a rewrite of previously completed sync history. The current importer walks every local branch and the periodic scan has no signed event or durable branch checkpoint. This revision narrows the opt-in GitHub slice until branch-scoped import and safe reconciliation exist. Existing receipt-only connections and ordinary Redmine Git repositories keep their current behavior.

## Changes

1. Require the operator-owned mirror to have exactly one local branch head, and require that head's ref and SHA to equal the signed pending delivery's ref and after SHA. Keep the existing capacity, path, owner, and fixed-argument Git checks. Reject extra local heads and a mirror that has advanced beyond the delivery.
2. Add a repository-scoped durable checkpoint ref and SHA. The private bridge page includes that checkpoint and the connection ID; the worker checks that the checkpoint is an ancestor of the exact verified head. The bridge accepts the expected prior checkpoint as a fixed SHA argument and advances the repository checkpoint only in the same transaction that completes a verified import. A stale delivery can be marked completed from an existing Changeset without advancing the checkpoint. The checkpoint survives connection deletion/recreation.
3. Under the existing repository row/file lock, allow only one enabled sync binding per repository. Initial activation without a checkpoint requires a repository with no Changesets, establishing an explicit trusted initial import boundary. An existing repository must first receive a later, separately reviewed baseline procedure; it must not be silently treated as new.
4. Hold an exclusive Linux `flock` on the validated bare mirror directory from before head verification through the Rails import. The operator mirror updater must take that same directory lock around every local-ref update; an updater without this protocol is unsupported. Add an argv-only operator helper and lock-contention test. The deployment requirement is explicit because the application cannot lock an uncooperative external process.
5. Stop the private bridge from listing repositories for automatic reconciliation, and make its direct reconcile command a no-op. No unsigned mirror state may enter through that path. Restore missed-event reconciliation in a later slice only with a durable per-branch checkpoint and a proven non-rewrite policy.
6. Update the root English operational docs and migration plan to state the single-branch, first-activation, updater-lock, and missed-event limitations. Keep Rails plugin compatibility and reference-only issue callbacks unchanged.

## Verification and risks

Reproduce the old all-head import path, then test extra heads, advanced heads, divergent prior checkpoints, stale-delivery completion without checkpoint regression, duplicate binding, initial activation, connection replacement, shared-lock contention, direct reconcile rejection, and the normal signed single-head flow. Run focused Python and Rails tests, full suites, lint, Windows SCM CI, and the branch secret scan. Older pending deliveries can require a later pass after a newer delivery imports their commit; an exhausted delivery requires an administrator retry. The mirror updater must perform only fast-forward local-ref updates while holding the shared directory lock. No generated mirror, key, or webhook body is committed.

## Step 2 plan review

- 2-1: Four findings identified a regressing last-delivery checkpoint, an updater race, an untrusted initial baseline, and duplicate enabled bindings. Replaced the connection-derived checkpoint with a repository-scoped durable checkpoint, added the shared mirror lock and fresh-repository activation rule, and required one enabled binding per repository.
- 2-2: Zero remaining findings after independent re-review.

## Step 4 verification

- Focused Rails bridge and mirror tests passed: 9 runs, 89 assertions, zero failures or errors.
- Full SQLite Rails suite after the transaction fix passed: 6,194 runs, 32,602 assertions, zero failures or errors, 34 environment-dependent skips.
- Python suite passed: 38 tests. Autoload passed: one run, one assertion. RuboCop passed on 1,121 files with zero offenses. Focused Ruff checks, Python compilation, dependency consistency, and diff whitespace checks passed.

## Step 5 code review

- 5-1: Ruby review found that validation-skipping updates could promote a receipt-only connection and validation-skipping creation could bypass provider, binding, and secret checks. Revalidate sync activation under the repository lock on both paths and add focused regression tests.
- 5-2: Python review reproduced a forged ancestry result through Git replacement refs and identified stale deliveries that could not be satisfied after a ref or object disappeared. Disable replacement objects in Git commands, reject replacement refs and grafts in both worker and Rails mirror validation, reject shallow history, and test those inputs. Attempt the read-only `satisfy` command for head, ref, object, or checkpoint verification failures before recording a failed attempt.
- 5-3: Integrated review found that the Rails child inherited unsafe Git environment variables and could lazily fetch objects from a promisor remote, and a bridge page with missing checkpoint keys passed validation but crashed the worker. Strip incoming Git environment variables, disable lazy fetch and replacement objects in both the worker and Rails CLI, disallow Git protocols, and require both checkpoint keys in each pending item. Add environment and malformed-page regression assertions.
- 5-4: Re-review found that Changesets were written before the checkpoint and delivery transaction, so an interrupted import could leave history beyond the durable checkpoint. Wrap the whole import and checkpoint/delivery completion in one repository transaction and roll back when the expected delivery head is absent. Test a missing head and an injected failure after a revision save against the real Git fixture.
- 5-5: Zero remaining findings after the final full-suite verification and independent review. The SQLite transaction duration and operator mirror-writer requirements are documented as deployment constraints.

## Step 6 rule update

- `MIGRATION.md` and `README.md` now state the fresh-repository activation rule, one enabled binding, exact signed sole-head import, durable checkpoint, shared updater lock, Git graph override rejection, no lazy fetch, atomic rollback, and disabled missed-event reconciliation. `MIGRATION.md` also requires imports through the isolated worker/CLI boundary because direct in-process bridge calls would skip its verification and sanitized Git environment.

## Post-review correction: connection deletion

### Step 1 plan

The diff security review found that deleting an enabled connection leaves the repository's reference-only state and checkpoint in place, but `Repository::Git#fetch_changesets` resumes ordinary imports because it checks only for an enabled connection. Keep the sticky repository state as the import boundary even when no connection exists. Change only the Git repository gate, focused regression tests, and root operational guidance. On Linux, legacy fetch must return without importing after connection deletion; an explicit registry import must still require a current enabled binding. On Windows, a repository previously activated for sync must remain fail closed. Verify ordinary repositories, connection replacement, focused and full Rails tests, Python tests, lint, and CI. A stale in-memory repository object must not bypass the persisted state.

### Step 2 plan review

- 2-1: The initial plan checked the in-memory reference-only attribute, which can be stale after another process activates sync. Read the persisted repository state under the existing repository file lock instead.
- 2-2: Zero remaining findings. The persistent flag is already set atomically at activation and retained on deletion; no schema change or new binding state is needed.

### Step 4 verification

- Focused Rails repository, connection, and bridge tests passed: 54 runs, 341 assertions, zero failures or errors, four environment-dependent skips.
- Full SQLite Rails suite passed: 6,196 runs, 32,612 assertions, zero failures or errors, 35 environment-dependent skips. Python suite passed: 52 tests. The two changed Ruby files passed RuboCop and syntax checks.

### Step 5 code review

- 5-6: The independent diff security review found one medium-severity workflow-state gap: deleting the connection reopened the legacy importer while the repository remained protected. The persisted repository flag now blocks legacy imports, rejects registry imports without a current binding, and blocks previously activated repositories on Windows. Added deletion, stale-object, replacement, and Windows regression coverage.
- 5-7: An independent re-review of the correction found zero remaining issues. The immutable security scan reported the original gap in head `50fcb0d`; the patched tests and follow-up CI apply to the corrected head.

### Step 6 rule update

- `MIGRATION.md`, `README.md`, and `SECURITY_GIT_SYNC_PLAN.md` now state that repository protection survives connection deletion and must be checked from persisted state under the lock. This prevents a later connection rotation from silently re-enabling unsigned legacy imports.
