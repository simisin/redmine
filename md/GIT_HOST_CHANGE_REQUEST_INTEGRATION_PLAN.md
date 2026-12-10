# Change request journal integration

## Step 1: Plan

Apply the two reviewed change-request journal commits from the `c8eb532` feature branch onto the public `feadca9` main that already contains the empty-mirror bootstrap. Preserve the bootstrap implementation and operator instructions, then add the journal's new selected-event scope and maintenance rule. Resolve only the overlapping `MIGRATION.md` paragraph; carry the feature source, migration, and tests unchanged. After security PR #6 merges, move this branch onto its new main without dropping either change. Verify source paths, Git diff, Python and focused Rails behavior, Gitleaks, and the required hosted matrix. Use English PR and squash merge messages.

The main risk is accidentally reverting the first-mirror bootstrap wording or code while replaying the older feature commit. A second risk is claiming full PR/MR synchronization when the journal only records selected signed events. No `docs/` or `CLAUDE.md` path may be tracked.

## Step 2: Plan review

Iteration 2-1: The code paths do not overlap the mirror bootstrap, but `MIGRATION.md` contains the same summary paragraph in both commits. Keep the newer bootstrap paragraph from main and add the journal's two subsequent paragraphs. The feature commit's README addition applies cleanly. No remaining plan findings; approved for the conflict resolution.

## Step 3: Implementation

Cherry-picked the journal and Python front-controller dispatch commits onto `feadca9`. Resolved the single `MIGRATION.md` conflict by retaining the first-mirror bootstrap instructions and adding the journal's selected-event and security rules. Narrowed the future-work summary to current-state PR synchronization. The README journal paragraph merged without conflict. All feature paths outside the two operator-guidance files are byte-identical to the reviewed source branch, and the bootstrap plan remains present. After security PR #6 merged, rebased these three journal commits onto `e2f1494` without conflict; the CSV and webhook fixes are in the base and no journal source was changed by the rebase.

## Step 4: Verification

SQLite migration passed in this isolated worktree. Focused Rails ingress and management tests passed: 41 runs, 221 assertions, zero failures/errors/skips. The full Python suite, including the mirror-bootstrap and front-controller tests, passed 118 tests. RuboCop inspected 1,137 Ruby files with zero offenses. The tracked public source path guard and diff whitespace check passed. After rebasing onto security-fix main `e2f1494`, the focused Rails 41/221 and full Python 118 tests passed again; the path guard and diff whitespace check also passed. The source branch's feature review and additional Rails tests remain recorded in the feature plan. Hosted matrix checks remain required before merge.

## Step 5: Code review

Iteration 5-1: Inspected the conflict resolution and compared all feature paths except README and MIGRATION byte-for-byte with the reviewed feature branch. The bootstrap code and plan remain intact; the journal guidance describes selected events rather than authoritative current state. Independent review found zero findings. After the clean security-main rebase, reviewed the new base-to-head path list and rerun results; no remaining integration findings.

## Step 6: Rule update

When replaying an older Git-host feature over a newer mirror baseline, preserve the newer bootstrap and fetch wording, add feature-specific guidance separately, and verify unchanged source paths by bytes. A clean cherry-pick result alone does not establish that operator instructions remain accurate.
