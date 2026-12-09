# Database adapter refresh for the public repository

## Step 1 — Plan

Goal: admit the latest stable [`pg` 1.7.1](https://rubygems.org/gems/pg/versions/1.7.1) and [`trilogy` 2.13.3](https://rubygems.org/gems/trilogy/versions/2.13.3) releases, expand the hosted test matrix to cover Trilogy, and retain the database compatibility evidence without importing any private repository history. The RubyGems latest-version API reported those releases as current on 2026-12-10.

Current state: `Gemfile` limits `pg` to the 1.6.2 line and `trilogy` to the 2.12.4 line. The public CI matrix covers PostgreSQL, mysql2, and SQLite across the supported Ruby versions. The earlier private change validated the new adapters against local PostgreSQL 17 and MySQL 8.4, but its Git commits must not be copied into this clean-history public repository. The public baseline test matrix is still running at the start of this plan.

Scope: make an isolated branch from the public root commit; apply only the source diff for `Gemfile`, `.github/actions/setup-redmine/action.yml`, and `.github/workflows/tests.yml`; add this English plan and a truthful follow-up in `DEPENDENCY_REFRESH_PLAN.md`. Preserve the CI pull-request trigger and read-only token introduced in the public root. Do not push, open a pull request, or merge until the baseline public CI result is known and the delivery owner reviews the branch.

Out of scope: copying the old private commit graph, publishing private plugin evidence or historical `docs/` and `CLAUDE.md`, changing schema or application SQL without a reproduced adapter defect, adding a tracked lockfile, changing Ruby versions, or claiming complete Python or plugin compatibility.

Risks and controls: importing the private branch, its parent graph, or its original document would expose or confuse historical material. A cherry-pick would not link old parents, but a selected source patch makes the content boundary explicit and avoids carrying old commit metadata. A generated `db/schema.rb` from one adapter can poison a fresh database setup for another; keep database configuration, schema dumps, logs, and local credentials untracked and isolated. Trilogy uses the same MySQL service as mysql2; the shared setup action must prepare it. Hosted PostgreSQL 14, Ruby 3.4/4.0, and Trilogy are acceptance gates beyond previous local PostgreSQL 17/MySQL 8.4 evidence.

Validation: compare the intended source changes with the old draft diff; run Ruby syntax, YAML parsing, Actionlint, `git diff --check`, a changed-file secret scan, and the Python suite. Resolve and run relevant Rails tests on a supported local Ruby/database combination if the isolated test environment is available. After a public pull request is opened by the delivery owner, require the full Ruby/database matrix and other baseline checks to pass before merge. Review the final diff for public-only history, event and token preservation, correctness, and documentation accuracy.

## Step 2 — Plan review

Iteration 2-1: found an inaccurate statement that a cherry-pick would connect the old private ancestry. Corrected it: the risk is importing the branch or its parent graph, while a source-only patch is chosen for an explicit content boundary and no old commit metadata. Rechecked the five-file scope, the public CI trigger and token permission, latest RubyGems versions, and the hosted acceptance gates. No findings remain; implementation is approved.

## Step 3 — Implementation

Applied only the three source-file hunks from the earlier adapter change to the clean public branch. `Gemfile` now admits `pg` 1.7.1 and `trilogy` 2.13.3; the Tests matrix adds Trilogy alongside PostgreSQL, mysql2, and SQLite; the setup action prepares the MySQL-backed Trilogy test database. The public workflow's `pull_request` and `main` push events and `contents: read` permission remain intact. Added a dated compatibility follow-up to the root dependency plan without copying historical private pull-request references. No old Git object, branch, or commit was imported.

## Step 4 — Verification

The public branch retained the `pull_request` and `main` push triggers, `contents: read`, and the original nine database/Ruby combinations while adding three Trilogy combinations. Ruby syntax, YAML parsing, structural event/permission/matrix assertions, and Actionlint 1.7.12 passed; Actionlint needed only its pre-existing exact `ubuntu-26.04` label diagnostic excluded. `git diff --check` passed, the Python suite passed 93 tests, and Gitleaks found zero matches in the five changed files.

Under patched Ruby 3.3.14, Bundler resolved `trilogy` 2.13.3 and `pg` 1.7.1 with Rails 8.1.4.1 from the existing local gem cache. A task-owned MySQL 8.4 container and PostgreSQL 17 cluster each accepted all migrations from a fresh test database. `test/unit/issue_test.rb` and `test/unit/project_test.rb` passed on each adapter: 409 runs, 1,233 assertions, zero failures, errors, or skips per adapter. The container and cluster were stopped after testing, and generated database configuration, schema, and lockfile were removed from this worktree.

The first migration command used the system Ruby 3.3.8 through a wrapper and was stopped by the existing patch-level guard before touching the database. Re-running the same task as `bundle exec ruby -S rake` under Ruby 3.3.14 passed. The earlier full local adapter suites were run on an older tree with the same adapter patch; they support adapter compatibility but do not replace the public Ruby 3.3/3.4/4.0 hosted matrix, which remains the merge gate for this branch.

## Step 5 — Code review

Iteration 5-1: found that the first dependency follow-up did not identify the earlier full Rails suites as results from an older tree. Clarified that provenance and separately recorded the current public branch's fresh migrations and 409 focused tests per adapter. Rechecked the three source-file hunks against the selected patch, the unchanged CI events and token permission, the three added matrix entries, and the five-file boundary. No findings remain.

## Step 6 — Rule update

Maintainer rule: port changes from a private predecessor into this clean public repository as a selected source diff and verify both the changed-file boundary and the new commit graph before pushing. State when compatibility evidence was gathered on an older tree; require the current public CI matrix before merging an adapter change. For local multi-adapter tests, remove the ignored schema and lockfile from the previous adapter before initializing the next fresh database. Invoke Rake through the patched Ruby interpreter when a system wrapper selects an older Ruby. Keep database configuration, schema dumps, credentials, private plugin evidence, `docs/`, and `CLAUDE.md` out of Git. This root plan records the rule for future work.

## Public delivery continuation

### Step 1 — Plan

Goal: place the validated adapter patch on the public `main` after the public-source guard merges, then open an English pull request and require the full hosted matrix before any merge. The initial public baseline completed with all ten Tests jobs successful. The guard pull request adds four files outside this patch.

Scope: fetch the new public `main`, rebase this one clean-history commit, verify the adapter diff and guard coexist, push only the rebased public branch, open an English pull request, and inspect every check result. The delivery owner coordinates the final merge. Do not copy the old private branch, change unrelated dependencies, or publish ignored files.

Risks and controls: rebase can silently lose a source hunk or a guard workflow if a conflict is resolved carelessly; compare the rebased change with the reviewed patch and verify the new commit's parent and tracked paths. A green baseline does not prove the new Trilogy jobs; require their hosted results and the existing nine database jobs. Preserve the branch ruleset's pull-request path and the read-only workflow token.

Validation: check clean ancestry from the public root, prohibited paths, source edit identity, Ruby/YAML syntax, Actionlint, Python tests, `git diff --check`, and changed-file Gitleaks. Require the hosted Ruby/database matrix, Lint, Python inventory, Windows SCM argv, system test, and public-source guard check on the resulting pull request. Stop and fix any true failure before requesting a merge.

### Step 2 — Plan review

Iteration 2-1: the public baseline Tests workflow completed with ten successful jobs. The pending guard change touches its own workflow, script, test, and root plan, with no file overlap with this adapter patch. Confirmed that the rebase must wait for the guard merge and that the three new Trilogy jobs are additional acceptance gates. No findings remain.

### Step 3 — Implementation

Pending the public-source guard merge.

### Step 4 — Verification

Pending.

### Step 5 — Code review

Pending.

### Step 6 — Rule update

Pending. Record any rebase or hosted matrix lesson here.
