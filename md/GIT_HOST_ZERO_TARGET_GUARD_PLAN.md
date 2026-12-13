# Reject zero targets in Git host push deliveries

## Step 1: Plan

Goal: prevent GitHub and Bitbucket Cloud push webhooks from creating pending sync deliveries whose target commit is the all-zero SHA. The sync target bridge already refuses that SHA, so accepting it at ingress leaves impossible work in the queue.

Scope: add the target guard to `lib/redmine/git_host/ingress.rb` and `lib/redmine/git_host/bitbucket_push.rb`. Add a signed GitHub ingress regression and a Bitbucket push normalization regression in their existing test files. Do not change deletion, forced-push, replay, repository binding, worker, or plugin behavior.

Risk: a provider could encode a valid update with a zero target; in Git it denotes no target, so the bridge must not import it. Preserve the existing treatment of explicit deletions and unsupported events. Verify both direct normalization and end-to-end signed ingress, then run focused tests, Ruby syntax, and the public path guard.

## Step 2: Plan review

Iteration 2-1: Checked both parsing paths and the downstream target bridge. The guards will run after explicit deletion and forced-push handling, keeping those receipts ignored. The tests will assert that no pending delivery is persisted for a contradictory GitHub update and that Bitbucket normalization rejects the same target. No unresolved findings; proceed to implementation.

## Step 3: Implementation

The GitHub signed ingress path and Bitbucket Cloud push normalizer now reject a zero target SHA after their existing deletion and forced-push checks. Added regressions to the existing provider tests; no worker or plugin code changed.

## Step 4: Verification

Ruby 3.3.14 and an isolated SQLite test database were used. After review, `bitbucket_push_test.rb` passed 5 tests and 13 assertions; `ingress_test.rb` passed 19 tests and 112 assertions; `cloud_push_ingress_test.rb` passed 4 tests and 25 assertions. All three had zero failures, errors, and skips. The four changed Ruby files passed syntax checks and targeted RuboCop with no offenses. `git diff --check` and `tools/check_public_source_paths.py` passed. No live Git host or production instance was available for an external webhook test.

## Step 5: Code review

Iteration 5-1: The verification record initially claimed syntax checks for four Ruby files when only two had been checked. The deletion regression also covered a nonzero payload but did not prove that an explicit deletion with a zero target stays ignored. Added that signed ingress case, checked syntax on all four Ruby files, and reran the three focused tests, RuboCop, whitespace check, and public path guard.

Iteration 5-2: Reviewed the complete diff for parser order, valid SHA handling, wrong-repository behavior, provider-specific deletion semantics, queue status, test independence, and public paths. No unresolved findings.

## Step 6: Maintainer rule

When accepting a provider push as pending sync work, reject a zero target commit before recording the delivery. Keep explicit branch deletion and unsupported-event handling ahead of that guard, and cover both outcomes with signed ingress or direct provider-normalizer tests. The downstream target bridge must remain a second validation gate.
