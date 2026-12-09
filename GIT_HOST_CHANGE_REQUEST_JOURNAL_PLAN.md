# Git host change request journal

## Step 1: Plan

### Goal and scope

Capture a bounded, provider-neutral change request event record from verified GitHub pull request, GitLab merge request, Bitbucket Cloud pull request, and Azure DevOps pull request webhooks. Store the event in a child table of the existing deduplicated Git host delivery, without importing repository contents, changing Redmine issues, or treating the event as authoritative current state. Expose the latest 100 records for one connection through an API-key-only, TLS-gated, project-manager JSON endpoint. Keep existing push processing and receipt-only connections unchanged. Index the child table by connection and event ID so a large push history cannot make the bounded listing scan all push receipts.

The normalizer accepts only configured event types and a sync-enabled, administrator-bound connection. It checks the event's repository identity against the existing connection, validates a positive request number, bounded title, recognized state, canonical HTTPS URL derived from the bound repository, and a bounded timestamp. It stores only number, title, state, action, URL, and event time. Unknown event types continue as ignored receipts. Recognized malformed events fail with 400; events for a different repository fail with 403. The existing delivery ID and body digest constraints provide replay deduplication. The journal intentionally has no materialized current-state row, so out-of-order event arrivals cannot overwrite a newer snapshot.

Change `lib/redmine/git_host/ingress.rb`, a new normalizer and event model, a migration, the management controller and route, the direct-TLS gateway and body gate, unit/functional/Python tests, and the English root operator guidance. Never commit `docs/` or `CLAUDE.md`.

### Provider contracts

- GitHub `pull_request`: use the number and current `pull_request` title/state after validating repository ID and canonical `html_url`. [GitHub webhook events](https://docs.github.com/en/webhooks/webhook-events-and-payloads).
- GitLab `Merge Request Hook`: use `object_attributes.iid`, title/state and project identity. [GitLab webhook events](https://docs.gitlab.com/user/project/integrations/webhook_events/).
- Bitbucket Cloud `pullrequest:created`, `pullrequest:updated`, `pullrequest:fulfilled`, and `pullrequest:rejected`: use the pull request object and bound repository UUID. [Bitbucket event payloads](https://support.atlassian.com/bitbucket-cloud/docs/event-payloads/).
- Azure DevOps `git.pullrequest.created` and `git.pullrequest.updated`: use `resource.pullRequestId`, status/title and bound repository GUID. [Azure DevOps service hook events](https://learn.microsoft.com/en-us/azure/devops/service-hooks/events?view=azure-devops).

### Risks and verification

Never trust a PR/MR URL or title as HTML; return them only in JSON. Do not store descriptions, user identities, review content, or secrets. Require existing signed ingress before normalization and the existing management API key/permission gate before reads. Add positive and negative webhook tests for all four providers, wrong repositories, invalid fields, replay, unsupported events, and preservation of push behavior. Add management authorization tests and direct gateway path tests. Run migrations, focused Rails and Python tests, lint, public-path guard, changed-file secret scan, and an independent diff review. The hosted matrix is the merge gate.

## Step 2: Plan review

- 2-1: A set of nullable PR/MR columns on every push delivery would complicate the existing sync model and make a bounded journal query expensive after many push receipts. The plan now uses a child event table with a connection/event index and an atomic parent-delivery transaction. The URL requirement now says canonical HTTPS instead of public because a configured GitLab instance can be self-hosted.
- 2-2: Reviewed event authentication, repository binding, replay, bounded storage, out-of-order delivery, API authorization, migration portability, and tests. No remaining findings. Approved for implementation.

## Step 3: Implementation

Added a provider normalizer, a child event model and migration with connection and delivery foreign keys, and an atomic delivery/event insert. Added the management list action and route, the same API-key and direct-TLS gateway restrictions as existing connection management, and bounded JSON output. Added four signed provider integration fixtures, malformed and wrong-repository cases, replay and out-of-order checks, management authorization and cascade tests, Python gateway tests, and root operator guidance. The push path remains unchanged when a push event is recognized.

## Step 4: Verification

The SQLite migration passed on a fresh test database. Initial focused Rails tests passed, and the full Python test discovery passed 111 tests. The first RuboCop pass reported three style offenses in the new normalizer. Returned to Step 3, corrected them, and reran the focused tests and lint. The final focused Rails suite passed 45 tests and 246 assertions, including existing push tests, with zero failures, errors, or skips. RuboCop inspected 1,137 files with zero offenses. The new route appeared in the Rails route table. Python compilation, Ruby syntax, public source path guard, `git diff --check`, and the changed-file Gitleaks scan passed; Gitleaks found zero leaks across 16 changed files. The hosted CI matrix remains the merge gate.

## Step 5: Code review

- 5-1: The first review found that operator guidance could imply all PR/MR events are captured, and the tests did not explicitly cover an out-of-order arrival, every provider's wrong repository, or cascade cleanup. Narrowed the guidance to selected state events and added those tests. The Rails tests and RuboCop passed again.
- 5-2: Reviewed data minimization, canonical URLs, authorization, replay, atomic insertion, foreign keys, API bounds, and compatibility with existing push receipts. No remaining local review findings. An independent integration review is required before PR/merge.

## Step 6: Rule update

Added a durable rule to `MIGRATION.md`: future PR/MR work needs a bound provider fixture and wrong-repository test, must not store bodies or credentials, must keep event history append-only until ordered reconciliation is proven, and must preserve the gateway, API key, permission, and output bounds. This prevents a future event addition from silently weakening the authentication or state-ordering boundary.

## Follow-up cycle after independent review

### Step 1: Plan

The direct-TLS gateway recognizes the new change-request list path, but `PythonFrontController` does not dispatch that path to the gateway. A deployed front controller would proxy the request as ordinary Rails traffic without its trusted TLS envelope, and the management action would return 503. Add the route to the front controller's gateway dispatch set and test both the configured-gateway path and the missing-gateway 503 response against the private Unix test backend. The change affects only `tools/python_front_controller.py`, `tests/test_python_front_controller.py`, and this plan. Repeat Python tests, syntax, route and public-path checks, diff review, and hosted CI.

### Step 2: Plan review

Iteration 2-1: Reusing the gateway's strict `CHANGE_REQUESTS` regex keeps the path policy identical and sends the route through the same private-socket and direct-TLS checks as existing management paths. A fake gateway in the front-controller test can prove dispatch without relying on a live key or network. No remaining plan findings; approved for implementation.

### Step 3: Implementation

Imported the gateway's `CHANGE_REQUESTS` matcher in `PythonFrontController` and added it to the direct gateway dispatch condition. Added a front-controller test that proves the path returns 503 when the gateway is absent and reaches the configured gateway without contacting the generic Rails backend.

### Step 4: Verification

The focused front-controller suite passed 26 tests. The full Python suite passed 112 tests. Both changed Python files compiled, the diff whitespace check passed, and the source path remains within the public repository allowlist. The original Rails and migration checks remain valid because this follow-up changes only Python gateway dispatch and its test. Hosted CI remains the merge gate.

### Step 5: Code review

Iteration 5-3: Reviewed the exact shared route matcher, the missing-gateway 503 behavior, the private-socket check, and the absence of ordinary Rails proxy fallback. No remaining local findings; the independent reviewer will recheck the final commit.

### Step 6: Rule update

When a new route is added to the signed Git-host gateway, also route it through `PythonFrontController` and test both configured and absent gateway cases. A gateway-only test does not establish the deployed front-controller path.
