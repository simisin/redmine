# Issue status shadow integration

## Step 1: Plan

Replay the reviewed, opt-in read-only Python `GET /issue_statuses.json` candidate from the `c8eb532` branch onto the integrated Git-host change-request journal branch. Preserve the new trusted Git-host gateway route in `PythonFrontController`, and keep the issue status candidate behind the existing Rails authorization and exact-byte response gate. Resolve only overlapping front-controller hunks. Compare the candidate implementation files with the reviewed source, run the full Python suite and the real Rails differential tests on isolated SQLite, and recheck public paths, Gitleaks, and diff whitespace. After the journal PR merges, move only the status candidate onto the new main, rerun checks, and create an English PR. No `docs/` or `CLAUDE.md` path may be tracked.

The risks are bypassing the Git-host direct-TLS gateway while resolving a Python front-controller conflict, changing Rails fallback behavior, or promoting status JSON without full authorization and data parity. This is a shadow comparison, not Python ownership of a business route.

## Step 2: Plan review

Iteration 2-1: Git-host dispatch and the issue-status candidate occupy different front-controller logic but share import and initialization regions. Preserve both and use the existing provider-specific tests plus the candidate's differential tests. No remaining plan findings; approved for integration.

## Step 3: Implementation

Cherry-picked the single reviewed issue-status candidate commit onto the integrated journal branch. Git automatically merged the README, front-controller source, and front-controller tests without a conflict. The direct Git-host gateway matcher and the exact issue-status candidate selector are both present. The candidate still runs only after Rails has produced a successful response and can promote only byte-identical JSON.

## Step 4: Verification

The isolated SQLite migration passed. The real Rails project, issue, issue-status candidate, and core issue-status API tests passed 11 runs and 40 assertions with zero failures, errors, or skips. The full Python suite passed 128 tests, including the journal gateway and mirror-bootstrap regressions. RuboCop inspected 1,138 Ruby files with zero offenses. Python compilation, tracked public-source path guard, and diff whitespace checks passed. The candidate's original nine-file source and focused validation remain recorded in `PYTHON_ISSUE_STATUS_ROUTE_PLAN.md`. Hosted CI is required after its prerequisite journal PR merges.

## Step 5: Code review

Iteration 5-1: Reviewed the auto-merged front controller, gateway dispatch order, exact issue-status selector, unchanged Rails-first response gate, README scope, and the base-to-head path list. No integration finding remains. This route remains Ruby-owned, with Python only comparing authorized SQLite responses.

## Step 6: Rule update

When adding a Python shadow candidate over a Git-host gateway change, keep signed management paths in the gateway dispatch block and verify them alongside the candidate's full Rails-oracle fallback. An auto-merged front controller still needs the complete Python suite and real Rails differential checks.

## Public delivery after journal merge

### Step 1: Plan

After PR #7 merged as `c507107`, replay only the issue-status candidate and its integration plan onto that public main. Preserve the merged signed four-host journal and trusted change-request gateway dispatch. Check the exact diff, isolated Rails and Python behavior, public paths, changed-file leaks, and hosted required checks before English PR and squash merge.

### Step 2: Plan review

Iteration 2-1: The prior candidate branch was based on the journal's unsquashed `c8443bc` head, so rebasing all branch history would duplicate PR #7. Use `git rebase --onto c507107 c8443bc` to replay only the two status commits. Review the resulting merge base and ten-file path list before testing. No remaining plan findings.

### Step 3: Implementation

Rebased the two candidate commits onto `c507107` without conflict. The resulting branch contains only the status candidate's nine implementation/documentation files and this integration plan. The merged journal source remains in the base, and no Git-host gateway code was altered by this rebase.

### Step 4: Verification

The real Rails project, issue, issue-status candidate, and core status API tests passed 11 runs and 40 assertions with no failures, errors, or skips. The full Python suite passed 128 tests. RuboCop inspected the changed Ruby test with zero offenses, changed Python files compiled, the public-path guard and diff whitespace check passed, and Gitleaks found zero leaks in the ten changed public files. The branch merge base equals `c507107`. The hosted matrix remains the merge gate.

### Step 5: Code review

Iteration 5-1: An independent reviewer examined the final ten-file diff, Rails-first authorization and byte-identical fallback, SQLite ownership and size guards, and the preserved signed Git-host dispatch ordering. No findings remain. The candidate still does not own a business route or certify plugins and non-SQLite databases.

### Step 6: Rule update

When a prerequisite feature merges by squash, rebase only the dependent commits from the old feature head, then verify the exact path list and test both the new gateway dispatch and the Rails-oracle candidate. Preserve the route as Ruby-owned until its authorization, side effects, databases, and unchanged plugins are independently equivalent. Record this rule here because `docs/` and `CLAUDE.md` are prohibited in the public repository.
