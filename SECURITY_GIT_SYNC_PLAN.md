# Git Sync Security Fix Plan

## Goal and scope

Close two confirmed security boundaries in the opt-in Git host synchronization slice:

1. A synchronized Git repository may import changesets only through the mirror-validated, bounded worker path. Legacy web, Sys API, and scheduled import callers must remain safe, while ordinary repositories retain their current import behavior.
2. Repository revision resolution and changeset lookup must occur after project authorization. Project and repository selection must still happen before authorization so permission checks receive the correct project.

The fix does not change webhook authentication, Git mirror management, issue reference semantics, or the standard repository UI for authorized users.

## Implementation

- In `app/models/repository/git.rb`, hold the existing repository lock while checking whether synchronization is enabled. Return without importing for legacy callers that have no mirror registry. Permit synchronized imports only when a registry is supplied with an integer revision cap from 1 through `MAX_SYNC_REVISIONS`, and validate the mirror before reading revisions. Keep Windows synchronization disabled.
- In `app/controllers/repositories_controller.rb`, split database-only project/repository selection from path and revision resolution. Run the latter after `authorize` and before `find_changeset` for every relevant action. Preserve existing 404 handling for authorized invalid revisions.
- Extend `test/unit/repository_git_test.rb` for synchronized legacy import suppression, bounded worker import, and ordinary Git compatibility. Extend `test/functional/repositories_controller_test.rb` to prove unauthorized requests never invoke Git revision resolution and authorized requests still resolve revisions.

## Risks and validation

- A lookup moved past authorization may change unauthorized error responses; that is intended where Git state was previously touched. Authorized invalid revisions must continue returning 404.
- A sync activation race must be protected by the repository lock, including callers that began before activation. Existing race tests must still pass.
- Before changing code, reproduce the two behaviors and a legitimate control. Afterward run focused tests, lint, the applicable Rails test suite, and inspect the complete diff. Record any environment-dependent skips.
- Review the plan and code until there are zero findings. Update the repository migration or operational guidance with the resulting import ownership rule.

## Maintenance rule

An opt-in synchronized Git repository is imported only by `Redmine::GitHost::SyncBridge`, with a validated mirror registry and a positive revision cap no greater than `Repository::Git::MAX_SYNC_REVISIONS`. Legacy UI, Sys API, and scheduled fetch calls must leave those repositories unchanged. Keep the synchronization check under the repository lock so activation cannot race an import.

Treat the persisted repository reference-only flag as a sticky import reservation. Deleting the enabled connection must not reopen ordinary Git fetches, and a registry import must still require a current binding. Read that flag from the database under the repository lock because an in-memory repository object may predate activation. Keep previously activated repositories fail closed on Windows.

Repository controller callbacks may select the project and repository before `authorize`, but must defer branch resolution, revision validation, and changeset lookup until authorization succeeds. Preserve ordinary Git and other SCM behavior when changing these callbacks.
