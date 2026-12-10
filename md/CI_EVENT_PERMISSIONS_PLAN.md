# CI event and token hardening

## Step 1 — Plan

Goal: run the test, lint, and Python inventory checks against the proposed pull request merge commit and once after a change reaches `main`, while giving their `GITHUB_TOKEN` only repository read access.

Current state: Tests and Lint run on every push, so an open pull request gets checks for its branch tip rather than the proposed merge commit. Python inventory runs on both branch pushes and pull requests, producing duplicate runs. Windows SCM argv already uses pull requests and `main` pushes with `contents: read`. The latest hosted Tests failures stopped before runner assignment with an account billing or spending-limit annotation; these workflow edits do not resolve an account-level lock.

Scope and files:

- In `.github/workflows/tests.yml` and `.github/workflows/linters.yml`, trigger on pull requests and pushes to `main`, and declare `permissions: contents: read`.
- In `.github/workflows/python-inventory.yml`, restrict pushes to `main`, keep pull request triggering, and declare the same token permission.
- Record verification and review outcomes in this root plan. Keep all source comments and documentation in English.

Out of scope: changing repository visibility, GitHub account billing, runner images, action or application dependencies, test matrices, service containers, and `.github/workflows/windows-scm-argv.yml`. The repository's historical `docs/` and `CLAUDE.md` exposure must be resolved before public visibility is changed.

Risks and controls: a public fork can submit code that a `pull_request` workflow executes, so use the pull request event rather than `pull_request_target`, specify a read-only token, do not introduce secrets, and rely on GitHub's fork approval policy where applicable. Filtering branch pushes avoids duplicate runs but means a branch without a pull request has no hosted checks until a pull request is opened. Keep `main` push runs as the post-merge check.

Validation: parse every workflow as YAML; run Actionlint against the changed files and account for its existing stale `ubuntu-26.04` runner-label table if necessary; inspect the event and permission maps; run the Python inventory test and deterministic inventory check locally; run `git diff --check`; perform a scoped secret scan; review the final diff for behavior, least privilege, and unintended files. Hosted CI and billing recovery must be verified by the delivery owner after this branch is pushed.

## Step 2 — Plan review

Iteration 2-1: checked all workflow and composite action references for secrets, token writes, and `pull_request_target`; none are used. Confirmed that `pull_request` checks the proposed merge commit, `main` push remains the post-merge event, Windows already has the intended event and permission settings, and the branch-push tradeoff is documented. The change stays within three workflow files plus this plan. No findings remain.

## Step 3 — Implementation

Updated Tests and Lint to run on pull requests and `main` pushes. Restricted Python inventory's push event to `main` while retaining pull requests. Declared `contents: read` at workflow level in all three. The Windows workflow, job matrices, runners, actions, and test commands are unchanged.

## Step 4 — Verification

All four workflow files parsed as YAML. A structural check using a YAML base loader confirmed that each changed workflow has exactly the `push` and `pull_request` events, that pushes target only `main`, and that its permissions map is exactly `contents: read`. Actionlint reported only its existing five unknown-label diagnostics for `ubuntu-26.04`, a standard runner supported by GitHub; rerunning with an ignore expression limited to that exact diagnostic passed with no other findings.

The Python unit suite passed (93 tests). Two source inventory outputs compared byte-for-byte equal. `git diff --check` passed. Gitleaks found no secrets in any of the four changed files. A broader worktree scan found 15 matches in unchanged locale, migration, and test fixture files; their content was not included in this change or exposed in the report. Hosted execution was blocked at the time of this change by a billing or spending-limit annotation; a fresh run is needed to determine whether the restriction persists after publication.

## Step 5 — Code review

Iteration 5-1: reviewed the complete four-file diff for YAML syntax, event coverage, duplicate execution, token privilege, fork pull request behavior, and unrequested changes. Tests and Lint now check the proposed merge commit; all three checks still run after merges to `main`; Python inventory no longer runs twice for a feature branch push with an open pull request. No job command, matrix entry, service, or runner changed. No findings remain.

Iteration 5-2: found that the verification record overstated the condition for hosted CI recovery. Reworded it to state only the observed pre-run billing annotation and the need for a fresh run after any visibility change. Re-reviewed the record; no findings remain.

## Step 6 — Rule update

Maintainer rule: checks used to gate a pull request should run on `pull_request` and on pushes to `main`, with `permissions: contents: read` unless a reviewed job needs a narrower or different scope. Do not also run the same check on every feature-branch push when its pull request event already covers that branch. Run untrusted pull request code with `pull_request`, never with a privileged `pull_request_target` checkout. This root plan records the rule because `docs/` and `CLAUDE.md` must not be published.
