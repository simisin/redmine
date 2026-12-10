# GitLab Push-to-Changeset Synchronization

## Requirement and completion boundary

Extend the verified Git-host ingress and the opt-in, operator-managed local mirror worker to GitLab.com and HTTPS GitLab Self-Managed instances on the standard port and at the URL root. A GitLab push for an administrator-bound project must create one durable, retryable delivery and import its changeset through the existing reference-only Redmine callback path when its mirror has exactly one local branch head matching the event ref. Preserve the GitHub path and existing receipt-only behavior for unrelated events. The application never fetches a URL from a webhook. This is one provider slice of the larger Python migration; it does not establish full Git-host or Python feature parity.

This slice builds on the Git sync safety baseline: repository-scoped durable checkpoints, exact signed sole-head verification, a shared mirror-directory lock, bounded atomic import, and disabled unsigned reconciliation.

## Change plan

1. Accept an administrator-created, sync-enabled GitLab connection only when it binds a Git repository in the same active project, a positive decimal GitLab project ID, and a canonical lower-case DNS instance host. Keep Linux-only activation, the repository lock, and reference-only issue behavior. Enforce at most one sync-enabled connection per repository under the repository row lock, so a second provider cannot bypass provider-specific import policy.
2. After HMAC verification, accept only `X-Gitlab-Event: Push Hook` with `object_kind` and `event_name` equal to `push`. Match the signed `project.id`, top-level `project_id`, and HTTPS `project.web_url` to the bound ID, instance, and `path_with_namespace`. Reject malformed or mismatched identities before storing a delivery.
3. Store the GitLab `before` commit SHA alongside `ref` and `after_sha`. Treat branch deletion and tag or other events as receipt-only. For non-deleted branch pushes, require a safe ref, lower-case 40-character before/after SHA, and a matching `checkout_sha`; then create a pending delivery. Preserve the existing GitLab webhook ID replay policy and reject a changed body under the same ID.
4. Have the private Rails bridge return the before SHA together with the connection ID and repository checkpoint. The Python worker requires exactly one local branch head whose ref and SHA match the signed after event. The stored checkpoint must be an ancestor of that exact head on the same ref, and a nonzero GitLab before SHA must also be an ancestor. A different or additional head fails closed; a force push never reaches import. The mirror-directory lock spans verification through the atomic Rails import. Automatic repository reconciliation remains disabled for every provider. Missed events and multi-branch mirrors require a later branch-scoped importer and checkpointed reconciliation design.
5. Add focused Rails and Python tests for activation, identity mismatch, malformed payloads, deletion, duplicate deliveries, fast-forward and non-fast-forward mirror checks, the single-head restriction, unchanged GitHub behavior, and the reconciliation exclusion. Run the relevant Ruby and Python suites, lint, and secret scan.

## Target files

`app/models/git_host_connection.rb`, `app/models/git_host_delivery.rb`, `lib/redmine/git_host/ingress.rb`, `lib/redmine/git_host/sync_bridge.rb`, `tools/git_host_sync_worker.py`, a new database migration, their focused tests, and this root plan. Update the root README with the provider and operational limits at Step 6.

## Risks and boundaries

An administrator must provision and update the local mirror independently. The GitLab instance must expose its project URL through HTTPS on port 443 from the URL root; an arbitrary port, IP literal, relative URL, or URL with userinfo is rejected. The mirror must expose exactly one local branch head matching each processed event; multi-branch mirrors cannot be synchronized by this slice. A force push and branch deletion do not delete Redmine changesets. The service can miss GitLab pushes until a future checkpointed reconciliation path is added; this limitation is explicit. The worker does not assume the webhook's truncated commit array is complete. Only signed project identity and local Git objects influence import, never event-provided commands or paths.

## Workflow review record

- Step 2-1 found that the initial Self-Managed wording implied support for subpath installations, although strict project URL binding only supports root-path installations. The scope and risk text now state this limit.
- Step 2-2 found no remaining plan issues: the signed identity, local ancestry check, reconciliation exclusion, single-binding lock, and validation-bypass guard cover the known import paths.
- Step 5-1 found that an existing sync-enabled connection could change its provider while retaining the bound repository. The immutability guard now includes provider changes, with a regression test; Step 4 must be repeated.
- Step 5-2 found that the Redmine Git importer scans every branch head, so a verified push could incidentally import an unrelated force-pushed branch. The plan returned to Step 1 and now requires a single local head matching the GitLab event before import.
- Step 2-3 review of the revised single-head plan found zero issues. The restriction is explicit and can be enforced by the existing local-only worker without changing Repository::Git.
- Step 4 after the revised plan: 45 focused Rails tests with 276 assertions, 6,175 full Rails tests with 32,503 assertions, 31 Python tests, one autoload test, and RuboCop across 1,118 files all passed. The full Rails suite reported 34 skips for unavailable optional local SCM integrations.
- Step 5-3 reviewed the original GitLab branch's identity, ancestry, single-head, replay, and reconciliation paths and found zero additional issues. Integration with the later safety baseline is recorded in `GITLAB_SAFE_INTEGRATION_PLAN.md`.
- Step 6 updated the root README to state the GitLab mirror and reconciliation limits so operators can provision a supported local mirror without assuming multi-branch or missed-event coverage.
- A post-commit Step 4 secret scan found two high-entropy synthetic fixture literals in added tests. Step 3 replaced the literals with generated synthetic tokens; Step 4 and Step 5 were repeated before finalizing the commit.

Official payload and delivery contracts: [GitLab webhook events](https://docs.gitlab.com/user/project/integrations/webhook_events/) and [GitLab webhook headers](https://docs.gitlab.com/user/project/integrations/webhooks/).
