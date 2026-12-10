# Public Git host mirror bootstrap plan

## Step 1: Plan

### Goal and scope

Allow the existing operator-owned public HTTPS fetch command to create the first and only branch of an empty bare mirror for GitHub, GitLab, Bitbucket Cloud, and Azure DevOps. The operator still supplies a candidate SHA from a verified pending push delivery. The fetch command does not authenticate that SHA or import Changesets; the separate application worker retains those checks.

Keep the existing fast-forward path and its security limits. This slice does not add automatic polling, private-repository credentials, multi-branch mirrors, force-push or deletion handling, missed-event reconciliation, or pull/merge request synchronization.

### Target files and implementation

- `tools/git_host_mirror_update.py`: add one lock-required initial-head helper. Require a bare mirror with zero refs, a symbolic `HEAD` matching the configured branch, a valid commit object, and the existing reachable-commit bound. Create the ref with a compare-and-swap against the zero object ID, without hooks or ref dereferencing. Verify the result is the exact sole local head. Preserve the existing fast-forward helper.
- `tools/git_host_mirror_fetch.py`: recognize only the verified empty-head state under the existing mirror lock. Use the same private config, canonical fixed-host URL, public DNS/IP pin, sanitized Git environment, fetch bounds, and single FETCH_HEAD parsing. For bootstrap, require the freshly fetched remote branch tip to equal the operator-supplied expected SHA before creating any ref. Retain the old descendant-based fast-forward path when a head already exists.
- `tests/test_git_host_mirror_fetch.py` and, if useful, `tests/test_git_host_sync_worker.py`: exercise a real empty bare mirror with an offline local fetch substitute, exact first-head success and idempotency, expected SHA mismatch, fetch failure, other refs, mismatched symbolic HEAD, lock contention, capacity limits, and a pre-existing head's fast-forward behavior. Verify failed cases create no ref. Verify that fetch attempts remove their temporary FETCH_HEAD; pre-fetch rejection must leave pre-existing files untouched.
- `README.md` and `MIGRATION.md`: document the reviewed `git init --bare --initial-branch=<branch>` setup and the exact-tip bootstrap rule, plus the separate signed-delivery verification and import boundary.

### Risks and verification

Loose objects left by a failed fetch do not grant import authority. A concurrent writer that ignores the shared lock can race, so the initial ref update must use a zero-SHA compare-and-swap and the worker must independently reject a mirror with unexpected refs or head. A stale signed pending SHA must never initialize a mirror if the remote branch has advanced. An empty mirror's symbolic HEAD must match the configured branch to avoid a dangling default branch after bootstrap.

Run focused fetch/worker tests, the full Python suite, Python compilation and available lint, source-path guard, whitespace and secret checks. Review all changed code for new network or credential paths, ref safety, failed-fetch behavior, and backward compatibility. No public push or PR occurs until the parent integrates earlier PRs.

## Step 2: Plan review

- 2-1: The first test plan required every failure, including a pre-fetch lock refusal, to remove FETCH_HEAD. That would mutate a mirror outside the acquired lock and contradict the existing fail-closed boundary. Changed the criterion to require cleanup only after a fetch attempt; pre-fetch refusals leave existing files untouched.
- 2-2: Rechecked provider coverage, owned config, fixed URL and DNS, first-head exact tip, zero-ref and symbolic HEAD gates, commit bound, compare-and-swap, independent worker authority, and the unchanged fast-forward path. Zero remaining plan findings; implementation may proceed.

## Step 3: Implementation

Added a lock-required empty-mirror gate and zero-SHA compare-and-swap first-head helper in the existing mirror updater. The public-host fetch command now detects that empty state before network access, requires the fetched remote tip to exactly match the operator's expected SHA, and then creates the sole configured branch. Existing-head fetching continues through the original fast-forward helper. Offline tests cover four providers and the failure gates. Root README and migration guidance state the new operator setup and retain the worker's independent signed-delivery authority.

## Step 4: Verification

- Focused offline fetch and worker tests: 34 tests passed. The new tests exercised four provider URLs, initial ref creation and worker verification, idempotency, stale or absent expected commits, failed fetch, existing tag or branch, mismatched symbolic HEAD, lock contention, a ref appearing during fetch, and reachable-commit capacity.
- Full Python suite: 103 tests passed. Python compilation, tracked public path guard, and whitespace checks passed.
- A redacted Gitleaks scan of the six changed source/document files found zero leaks. Ruff is unavailable in the local runtime; the repository has no configured Python lint tool. The hosted CI remains the release gate after the later PR is opened.
- After rebasing without conflict onto public main `ffd32e9274a8fee355eb9873fef172fb609f31f8`, the focused 34 tests and full 116-test Python suite passed. The tracked public path guard, whitespace check, and redacted scan of the six changed files passed again with zero leaks. The rebased commit had the same stable patch ID as the reviewed pre-rebase commit before this verification addendum was recorded.
- Final public-delivery rebase onto main `c8eb532af606bb4be11345d53a0b62a5ad6fbb07` had no conflict. The focused 34 tests and full 116-test Python suite passed. The tracked public path guard, changed-diff whitespace check, six-file redacted Gitleaks scan, and merge-base ancestry check passed; the scan found zero leaks. Hosted pull-request checks remain the release gate.

## Step 5: Code review

- 5-1: Reviewed the changed fetch and updater paths for exact remote tip checks, first-ref CAS, pre-network and post-fetch empty-ref checks, lock behavior, output cleanup, existing fast-forward semantics, and test coverage. Zero confirmed findings.
- 5-2: Independent read-only review reported zero findings. It confirmed the signed pending delivery remains an independent worker/Rails import authority. An out-of-protocol writer can still add a ref after the first-head CAS; the worker rechecks sole-head state and refuses import in that case. No code change was required.
- 5-3: Rebasing onto the public main containing the Python issue candidate produced no conflict or code changes. The stable patch ID matched the independently reviewed commit before adding this verification note. Rechecked the six-file diff, first-head and fast-forward paths, forbidden paths, and the new verification text. Zero remaining findings; the hosted PR checks will be the final integration gate.
- 5-4: Rebasing onto the public main containing the CSV formula guard produced no conflict or code change. The stable patch ID matched the independently reviewed pre-rebase commit before this delivery addendum was added. Rechecked the six-file diff, branch ancestry, first-head and fast-forward paths, and the final verification text. Zero remaining local findings; the public pull request will receive the full hosted CI and final review.

## Step 6: Rule update

The root README and migration guide now state that an empty public-host mirror must be initialized with a symbolic HEAD naming the configured branch and no refs, that bootstrap requires the fetched remote tip to exactly equal the operator-supplied pending SHA, and that a zero-SHA compare-and-swap creates only that first branch. They preserve the existing fast-forward-only rule for subsequent updates. They also explain that the fetch command does not authenticate the pending SHA; the separate worker must verify the signed delivery, exact local head, and durable checkpoint before a Rails Changeset import. These rules belong in the public root guidance because `docs/` and `CLAUDE.md` are excluded from the public repository.
