# Public source path guard

## Step 1 — Plan

Goal: prevent tracked `docs` paths and `CLAUDE.md` paths from entering the public repository through a pull request to `main`, and check the same rule after a push to `main`.

Scope and files:

- Add `tools/check_public_source_paths.py` to inspect the Git index with NUL-delimited paths. Reject any path component named `docs` or `CLAUDE.md`, ignoring case. This covers nested paths and avoids reading file contents.
- Add `.github/workflows/public-source-guard.yml` for pull requests targeting `main` and pushes to `main`. Set `permissions: contents: read`, disable checkout credential persistence, and run the checker.
- Add `tests/test_public_source_paths.py` with a temporary Git repository to verify clean, untracked, mixed-case, nested, and content-redaction behavior.
- Record plan review, implementation, verification, code review, and the maintainer rule in this root document. No files under `docs/` or named `CLAUDE.md` may be added.

Risk and controls: the check runs untrusted pull request code with a read-only token, so it must use `pull_request`, not `pull_request_target`. The script must inspect tracked Git paths instead of filesystem presence because local ignored private files should not fail the check. It must print only a generic failure count, never file contents or path names. Repository rules must require this check after publication. The maintainer must manually inspect changes to the workflow and checker, because a pull request can modify the check itself. With one repository owner, GitHub cannot require that owner to approve their own pull request. Ruleset changes are handled separately.

Validation: parse the workflow and inspect event and permission maps; run the focused test suite, the checker on this clean worktree, Actionlint, `git diff --check`, and a scoped secret scan. Review the final diff for correctness, least privilege, and accidental publication of forbidden files. Hosted CI must be verified after a PR is opened by the maintainer.

## Step 2 — Plan review

Iteration 2-1: found that a pull request could modify the workflow or checker and make its own check pass. Added manual maintainer review of guard-file changes to the handoff. Re-reviewed the event scope, tracked-path behavior, log output, test coverage, and maintainer boundary in iteration 2-2; no findings remain.

## Step 3 — Implementation

Added the workflow, index-based checker, and temporary-repository tests described in Step 1. The checker uses NUL-delimited Git paths and prints no forbidden path names or file contents.

## Step 4 — Verification

The complete Python test suite passed (97 tests), including four new temporary-Git-repository tests. The checker passed against this candidate's tracked index. Python compilation, the workflow event/permission structure check, and `git diff --cached --check` passed. Actionlint v1.7.12 passed for the new workflow after it was installed in a temporary tool directory.

The first secret-scan command accepted only its first positional path and scanned the full repository, reporting 15 existing upstream fixture matches. A corrected scan of an isolated copy of the four changed files found zero matches. The first Actionlint invocation found no local binary; the installed binary completed the planned check. No hosted check has run for this isolated branch.

## Step 5 — Code review

Iteration 5-1: found that tests did not cover a contributor force-adding root `docs/` and `CLAUDE.md` paths despite `.gitignore`. Added a real Git-index test for both paths and confirmed the log remains content-free. Re-ran verification because the test suite changed.

Iteration 5-2: re-reviewed all four changed files for event scope, token privilege, Git-index semantics, case handling, log output, test coverage, and unrelated changes. No findings remain.

Iteration 5-3: the review rule could be mistaken for an enforceable owner-approval gate despite the repository having one owner. Clarified that guard-file review is a manual maintainer duty until another trusted reviewer can approve owner-authored pull requests. The workflow and checker are unchanged; no findings remain.

## Step 6 — Rule update

Maintainer rule: keep any tracked `docs` component or `CLAUDE.md` component, regardless of case or nesting, out of the public repository. `.gitignore` alone is insufficient because `git add -f` can still track these paths. Require the `prohibited-paths` check for `main` pull requests and manually review changes to its workflow or checker before merging. With one owner, do not represent that manual review as an enforced GitHub approval rule. Keep the check on the unprivileged `pull_request` event with read-only token permissions and never print prohibited file contents in logs. This root document holds the rule because the private `docs/` and `CLAUDE.md` paths must not be published.
