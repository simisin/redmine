# GitLab Push Sync Safety Integration

## Step 1: Plan

### Goal and scope

Integrate GitLab push changeset synchronization from `d5cb937` onto the verified Git sync safety baseline `0f411bb`. A GitLab connection must bind a stable numeric project ID to a canonical HTTPS instance host, accept only authenticated project push events, and import from an operator-managed local bare mirror. Existing GitHub synchronization and receipt-only providers must continue to behave as before.

### Changes

1. Bring the GitLab connection validation, signed push normalization, and persisted `before_sha` into the safe baseline. Keep one enabled connection per repository, fresh-only initial activation, immutable sync bindings, and validation-skipping create/update guards. Use the existing repository and file lock for activation.
2. Extend pending bridge items with a nullable `before` value. Retain connection ID and repository checkpoint ref/SHA. GitLab pending deliveries require a valid before SHA; GitHub delivers `null`. Preserve the repository-scoped checkpoint and atomic Changeset/import completion transaction.
3. Verify the GitLab before commit locally when nonzero and require it to be an ancestor of the signed after commit. Continue to require exactly one local branch head, its ref and SHA equal to the signed event, and the durable checkpoint to be an ancestor of that head on the same ref. Keep the shared mirror flock, sanitized Git environment, no lazy fetch, replacement/graft rejection, and bounded process execution. No webhook-provided URL is fetched.
4. Keep bridge repository listing empty and direct reconciliation disabled for all providers. A stale delivery may be satisfied only from an existing Changeset, without advancing the checkpoint. Force pushes and deletes cannot import rewritten or unsigned history.
5. Reconcile the GitLab source plan with the integrated safety rules and update the root README and migration guide in English. Never commit `docs/` or `CLAUDE.md`.

### Target files

`app/models/git_host_connection.rb`, `app/models/git_host_delivery.rb`, `db/migrate/*gitlab*`, `lib/redmine/git_host/ingress.rb`, `lib/redmine/git_host/sync_bridge.rb`, `tools/git_host_sync_worker.py`, their focused Rails/Python tests, `GITLAB_SYNC_PLAN.md`, `README.md`, `MIGRATION.md`, and this root plan.

### Risks and verification

- A GitLab push can arrive after its mirror has advanced, or after a force push or deletion. Verify exact sole-head matching, before ancestry, checkpoint ancestry, and stale satisfaction, including GitHub regression cases.
- GitLab Self-Managed projects under a URL subpath are outside this slice because the bound project URL must have the canonical root path. The mirror updater must use the shared directory lock and fast-forward-only ref updates.
- Run focused and full Rails tests, Python worker and ingress tests, full Python tests, RuboCop, Python lint/static checks, migration/autoload checks, and a commit-scoped Gitleaks scan. Review the final diff for safety, correctness, performance, and accidental `docs/` or secret content before committing.

## Step 2: Plan review

- 2-1: Zero remaining findings. The plan preserves exact signed sole-head verification, the repository checkpoint and atomic import, disabled reconciliation, and the shared mirror and Git environment gates. The older GitLab plan's statement that GitHub reconciliation remains enabled conflicts with the safety baseline and must be revised during implementation.

## Step 4: Verification

- Focused Rails tests: 57 runs and 345 assertions, zero failures or errors, one Windows-only skip.
- Full Rails SQLite suite on the rebased branch: 6,199 runs and 32,655 assertions, zero failures or errors, 34 optional-environment skips.
- Full Python suite after the review test addition: 54 tests passed. Python compilation, one autoload test, and RuboCop across 1,122 files passed. A commit-scoped Gitleaks scan found zero leaks.
- Ruff was unavailable in the local runtime; Python compilation and the full unittest suite supplied the available static and behavioral checks.

## Step 5: Code review

- 5-1: The tests covered GitLab force-push rejection and the local before-ancestry predicate, but did not directly exercise a successful GitLab worker import with a prior repository checkpoint. Added a real local-mirror success test that checks the bridge import argument and in-memory checkpoint progression. The worker implementation did not change.
- 5-2: Zero remaining findings after the 54-test Python suite passed. Rechecked signed project and instance matching, GitLab before ancestry, exact sole-head and checkpoint gates, shared lock, atomic Ruby import, no unsigned reconciliation, GitHub behavior, and the final diff for secret or forbidden-file inclusion.

## Step 6: Rule update

- Updated the root README and migration guide to state that GitLab requires a signed project identity and before SHA, an exact sole local head, a durable repository checkpoint, the shared updater lock, and atomic import. They also state the fresh-repository activation rule, no object or URL fetching, and disabled missed-event reconciliation. The original GitLab plan was revised to remove the obsolete reconciliation and non-exact-head assumptions. These rules prevent a future provider addition from reintroducing unsigned import paths.
