# Kanban WIP enforcement for issue status transitions

## Step 1: Plan

### Goal and scope

Enforce an existing project/status Kanban WIP limit whenever a normal `Issue#save` creates an issue or moves an issue into that project's status column. This covers the issue edit/API status transition that moves a card between columns, without adding drag-and-drop or replacing Redmine's workflow, permission, journal, or plugin callbacks. Preserve edits that do not enter a new limited column, including edits to an already over-limit issue. Count all project issues, including issues hidden from the current viewer, to avoid hidden issues allowing an over-capacity write. Keep error text generic so the count of hidden issues is not disclosed.

Use the existing `Issue#create_or_update` wrapper as the guard point for issue creation and project/status changes. Acquire the destination `Project` row lock in a new savepoint before reading the limit, then use a locking read to obtain the current limit and a current locking read of up to the limit's capacity on matching issues before calling `super`, which runs the existing save callbacks. The project lock is shared with the limit editor, serializing ordinary moves into one capped column and limit updates across PostgreSQL/MySQL. Locking reads avoid a stale MySQL repeatable-read snapshot, including when the issue save is inside a transaction that began before the limit was created. On a full column, add a generic issue status error and return `false` for `save` or raise `RecordInvalid` for `save!`, before save callbacks run. After `super`, check capacity again under the same lock; a nested save from Redmine's `close_duplicates` callback can fill the last slot before the outer issue is written, in which case roll back the savepoint and all nested issue/journal writes. The savepoint is necessary even if a caller has already opened a transaction, because a regular `save` returning `false` cannot force an outer transaction to roll back. An absent or removed limit allows the original save path. When a limit is created concurrently, whichever operation acquires the project lock first determines whether the issue enters before or after the new limit is established.

Change `app/models/issue.rb`, the WIP limit model, the mail intake transaction around watcher registration and issue saving, a composite `(project_id, status_id, id)` issue lookup index migration, English/Japanese board and limit text, focused model/functional tests including mail handling, and this English root plan. Update root operator guidance with the normal-save boundary and its limits. The new index keeps a locking read from scanning and locking unrelated issues on MySQL. Never commit `docs/` or `CLAUDE.md`.

### Risks and verification

The limit is enforced for ordinary Active Record saves. Bulk SQL (`update_all`, direct database writes) and unchanged plugins that bypass callbacks are outside this slice; a database trigger or complete plugin certification would be needed for an absolute invariant. External effects or destination changes from plugin before-save hooks also cannot be rolled back or checked by this guard. PostgreSQL `REPEATABLE READ` and `SERIALIZABLE` transactions can hide a new limit even from a locking read; guarded writes must reject any PostgreSQL isolation other than `READ COMMITTED` before they save. PostgreSQL and MySQL row locks differ from SQLite's database-wide write locking, so test sequential behavior locally and concurrency under the hosted adapter matrix where possible. All issue creations and project/status changes acquire the project lock, even when no limit is configured; this can serialize high-volume issue writes within a project. The locking read may fetch up to 10,000 IDs for a capped column; unchanged issue edits avoid the scan. Lock ordering or plugin callbacks may expose deadlocks on some adapters and require the hosted matrix. A user may see fewer cards than the enforced count because private issues are hidden. The UI must say this without showing hidden counts.

Add tests for creation, allowed and blocked status transitions, unchanged status edits, hidden issue capacity, project isolation, limit removal, permission/workflow denial, `save!` error type, mail creation/reply rejection with no watcher write, duplicate-closing nested saves, two concurrent moves to the final available slot, and a newly created limit while a move waits for the project lock. Test that failed saves leave no core issue, watcher, or journal writes and that the project lock protects an existing limit across the check and write. Run targeted Rails suites and RuboCop under Ruby 3.3.14 and SQLite, inspect SQL on all adapters when available, then use the hosted Ruby/database CI matrix before merge. Perform independent review to zero findings.

## Step 2: Plan review

- 2-1: The initial plan did not require a locking read for the limit row itself, so a MySQL transaction could retain a stale limit after acquiring the project lock. It also overclaimed rollback of arbitrary plugin effects. Revised the plan to require current locking reads and limit the rollback claim to core issue/journal data. Added an explicit deadlock and plugin-effect risk.
- 2-2: Reviewed project/status transitions, unchanged issue edits, visible versus hidden counts, lock ordering, callback bypasses, and tests. No remaining plan findings. Approved for implementation.
- 2-3: Before implementation, the locking read was found to have no composite project/status index. Without it MySQL could scan and lock many unrelated issue rows. Returned to Step 1, added a bounded lookup index migration and its migration check, then reviewed the revised scope. No remaining plan findings; approved for implementation.
- 2-4: The first local test showed an `around_save` abort cannot safely suppress an earlier registered custom-field `after_save` callback; it attempted to save a custom value for an unsaved issue. Returned to Step 1, moved the guard to Redmine's existing `Issue#create_or_update` wrapper before `super`, and reviewed callback and transaction ordering. No remaining plan findings; approved for the corrected implementation.
- 2-5: During Step 4, a review found that the unlocked `exists?` precheck could read a stale MySQL repeatable-read snapshot and miss an established limit. Returned to Step 1, removed the precheck from the plan, and required taking the project lock before any limit read for every issue creation or destination change. Reviewed lock ordering, current-read behavior, and the extra serialization cost. No remaining plan findings; approved for the corrected implementation.
- 2-6: Independent Step 5 review found two P1 failures: capacity rejection from `save!` raised `RecordNotSaved` instead of `RecordInvalid`, escaping mail intake, and Redmine's nested `close_duplicates` saves could consume the slot before the outer issue writes. Returned to Step 1, added a strict-save error mapping and a post-save count under the existing project lock, with a transaction rollback on overflow. Added direct `save!`, mail intake, and nested duplicate regressions. Reviewed that the raised internal overflow exception unwinds the save transaction before returning `false` or `RecordInvalid`; no remaining plan findings for the corrected design.
- 2-7: Continued review found that an existing caller transaction can swallow a nested `ActiveRecord::Rollback` after a false return, allowing nested writes from `close_duplicates` to commit. Returned to Step 1, required `with_lock(requires_new: true)` so the overflow exception rolls back the whole issue save to a savepoint before it is mapped to `false`, and strengthened the nested-save test with an explicit outer transaction. Reviewed savepoint behavior and lock lifetime; no remaining plan findings for this correction.
- 2-8: Continued review found that mail replies insert CC watchers before `issue.save!`, leaving watchers behind when WIP rejects the issue. Returned to Step 1 and wrapped watcher registration plus issue saving in a `requires_new` transaction for both issue creation and replies, with a failed-reply watcher regression. Reviewed attachment ordering and commit behavior; no remaining plan findings for this correction.
- 2-9: Review found that a two-thread start barrier alone does not guarantee competing lock attempts, and that limit creation during an issue save was untested. Returned to Step 1 and added an adapter-specific integration test that holds the project row, establishes a plain-read snapshot inside the worker's outer transaction, observes the worker entering `Project#lock!` with a test-only `TracePoint`, creates the limit, then releases the row. The SQLite variant is skipped because SQLite has no row-level writer wait; PostgreSQL/MySQL adapter execution is required evidence. Reviewed the test probe's thread scope and cleanup; no remaining plan findings for this correction.
- 2-10: Review found that PostgreSQL `REPEATABLE READ` can retain an old snapshot even for `FOR UPDATE`, so the ordinary-save claim would overreach when a caller starts a stronger transaction. Returned to Step 1 and required a fail-closed isolation check before guarded writes, plus a PostgreSQL repeatable-read regression and explicit README boundary. Reviewed the default `READ COMMITTED` path and the conservative rejection of stronger isolation; no remaining plan findings for this correction.

## Step 3: Implementation

The final implementation guards issue creation and project/status changes in Redmine's existing `Issue#create_or_update` path. It takes a project lock in a new savepoint, reads the current limit and destination issues with locking queries, checks before and after save callbacks, and maps rejections to `false` for `save` or `RecordInvalid` for `save!`. Mail creation and replies save watchers and the issue in one new transaction. PostgreSQL guarded writes outside `READ COMMITTED` fail closed. The composite issue lookup index bounds the locking query, and the board UI distinguishes visible cards from the all-issue limit.

## Step 4: Verification

- Fresh SQLite, PostgreSQL 17, and MySQL 8.4 Trilogy migrations completed, including the new WIP lookup index.
- SQLite full Rails suite: 6,483 tests, 34,865 assertions, zero failures/errors, 104 environment-dependent skips. The separate plugin autoload fixture test passed: one test, one assertion.
- PostgreSQL 17 WIP, concurrency, and mail suite: 131 tests, 623 assertions, zero failures/errors/skips. This includes limit creation after a worker established an older read snapshot and a `REPEATABLE READ` fail-closed regression.
- MySQL 8.4 Trilogy WIP, concurrency, and mail suite: 131 tests, 619 assertions, zero failures/errors, one PostgreSQL-only skip. This includes two competing moves and limit creation after a worker established a repeatable-read snapshot.
- Full RuboCop: 1,136 files, zero offenses. Ruby syntax, `git diff --check`, the public-source path guard, and a redacted Gitleaks scan of all 13 changed files passed with zero findings.

The first full-suite attempt was interrupted after a design flaw was found. A later cross-adapter run generated a PostgreSQL-specific ignored schema that could not load in SQLite; regenerating the ignored schema through a fresh SQLite migration restored the test database, and the complete SQLite suite then passed. The `rake test:autoload` wrapper selected the older system Ruby 3.3.8 and stopped at the repository's patch-level guard; running the same fixture-directory autoload test directly under Ruby 3.3.14 passed. The first PostgreSQL mixed run exposed a nontransactional test's leftover custom WIP limit, and the test now clears its limit before and after each run; the rerun passed. Hosted Ruby 3.3/3.4/4.0 and adapter matrix checks remain a merge gate.

## Step 5: Code review

- 5-1: Independent review found the `save!` exception mismatch, nested duplicate overfill, outer-transaction rollback gap, mail watcher persistence, and an insufficient concurrency test. Each finding was recorded in Step 2 and corrected with a new regression before verification resumed.
- 5-2: Independent review of the corrected source diff reported zero actionable findings after the PostgreSQL isolation guard was added. After Step 4 completed on all three local adapters, a final self-review checked callback ordering, savepoint rollback, private-issue counting, isolation behavior, mail side effects, migration scope, test cleanup, English source text, and the public-path boundary. No source change occurred after the independent zero-finding review; the final self-review found zero additional issues.

## Step 6: Rule update

The root README now records the WIP lock order, the savepoint and post-save check, and the minimum regression cases for future edits. This is the durable public maintenance rule because `CLAUDE.md` and the `docs/` tree are prohibited from the public repository. The rule prevents future changes from reintroducing stale snapshots, nested callback overfill, or mail watcher side effects.

## Follow-up: invalid project IDs and uncapped lock cost

### Step 1: Plan

Compare the original public parent commit with the committed WIP change using separate worktrees and the same disposable SQLite fixture database. Probe new issue creation and project reassignment to an invalid project ID through `Issue#save(validate: false)` inside transactions that are rolled back. Also probe a before-save callback that changes a valid destination to an invalid project ID. Record returned values or exception classes without persisting invalid rows. If the WIP guard introduces a distinct failure on a path that previously reached normal Rails persistence, preserve the parent behavior with the smallest model change and a focused regression.

Review the no-limit path for every issue creation or destination change. Keep the project row lock if skipping it would allow a newly created limit to be missed after a stale MySQL repeatable-read snapshot or would break lock order with the limit editor. Record the serialization cost and the unchanged-issue fast path. Verify any code change with focused model/controller tests, adapter-specific concurrency tests where needed, lint, public-path and secret checks, and a zero-finding review. Do not push or add `docs/` or `CLAUDE.md`.

### Step 2: Plan review

- 2-1: Reviewed fixture isolation, rollback of probe writes, the two direct model paths, the callback-mutated path, the supported permission/validation boundary, and the cap-creation race. No plan findings remain; approved for the bounded probe.

### Step 3: Implementation and comparison

No production model change was needed. On separate disposable copies of the same SQLite fixture database, both the parent commit `feadca9` and the WIP commit `d9d1dab` returned `false` for validated new and updated issues with an invalid project ID. With `save(validate: false)`, both raised `ActiveRecord::NotNullViolation` on `issues.project_id` for new issues, project reassignment, and a before-save callback that mutated a valid project to an invalid ID. The WIP object had a nil `project_id` when those attempts reached the database, so the new `Project.find` path was not reached. Every probe ran in a rolled-back transaction; both copies retained issue 1 in its original status and no orphan issues.

An uncapped-save probe counted project lock calls. The parent used zero project row locks for an unchanged-status subject edit, a status move, and issue creation. The WIP commit used zero, one, and one respectively; all three saves returned successfully inside rolled-back transactions. This confirms the added serialization is limited to issue creation or a destination change.

### Step 4: Verification

The five invalid-project cases produced identical outcomes on the parent and WIP commits, and the three uncapped-save cases succeeded on both. SQL checks on both disposable databases found no orphan project ID, no remaining WIP limit, and issue 1 in its original status after rollback. The earlier complete SQLite Rails suite and PostgreSQL/MySQL targeted adapter suites remain valid because no production code changed in this follow-up. The project lock must precede even an absent-limit read: an unlocked precheck could miss a limit created after a MySQL repeatable-read snapshot or allow the limit editor to commit before an entering issue. A narrower lock protocol would need separate cross-adapter concurrency design and verification.

### Step 5: Code review

- 5-1: Reviewed the exact parent-versus-WIP outcomes, the invalid-project callback path, transaction cleanup, lock-call scope, and the cap-creation ordering requirement. No supported `Issue#save` regression or new actionable source finding was found. Direct calls to the internal WIP guard with an invalid project object are outside the supported save path and were not used as evidence of a production regression.

### Step 6: Rule update

The root README maintenance rule now explicitly keeps the project lock when no WIP limit is configured. The comparison showed that this lock is the additional cost of serializing issue entry with limit creation; it must not be removed on the basis of an unlocked limit-existence precheck. The invalid-project probe required no change to the model rule because parent and WIP save outcomes were identical.

## Public delivery integration after the Git-host journal merge

### Step 1: Plan

Replay only the two reviewed WIP commits `d9d1dab` and `32ecde0` from `feadca9` onto public main `c507107`, preserving the intervening CSV, webhook budget, and Git-host journal changes. Keep this worktree isolated from the issue-status candidate. Resolve the README status paragraph so the WIP scope and the Git-host event journal are both described accurately. The issue controller tests touch separate sections and should retain both regressions. Do not publish `docs/` or `CLAUDE.md`; keep the branch local until the issue-status PR merges and a new main SHA is supplied.

The main risks are dropping an intervening test or Git-host feature, claiming an absolute database invariant, or altering migration order. After replay, inspect the exact base-to-head paths and compare the WIP source to the reviewed commits. Run the focused WIP, concurrency, mail, board, issue-controller, and migration checks on a disposable SQLite database under the supported Ruby version. Run Ruby syntax and focused lint, public-path and diff guards, and scoped secret scanning. Review the final integration diff to zero findings before committing an English integration record.

### Step 2: Plan review

- 2-1: Compared the base-to-main file list with the WIP commit scope. The only overlapping files are README and the issue controller tests; the latter add regressions at separate locations. The journal migration is timestamped before the WIP index migration. The plan retains all intervening Git-host and CSV changes and keeps SQLite concurrency limits separate from previously completed PostgreSQL/MySQL evidence. No plan findings remain; approved for replay.

### Step 3: Implementation

Rebased the two reviewed WIP commits onto `c507107` as `d73eb30` and `1cfb6fd`. Git merged both overlapping files without a conflict. The README retains the Git-host event-journal guidance from main while describing the bounded ordinary-save WIP enforcement. The issue controller keeps both the earlier CSV separator regression and the new WIP transition regression. No WIP production source was edited during this replay.

### Step 4: Verification

- A fresh, worktree-local disposable SQLite database migrated through `20261210050000`, and the `index_issues_on_project_status_id_for_wip` index was present.
- WIP enforcement, concurrency, and board tests passed: 30 runs, 114 assertions, zero failures or errors, and two SQLite row-lock skips. Mail handling and WIP-limit model/controller tests passed: 133 runs, 644 assertions, zero failures, errors, or skips. The new issue-controller WIP rejection test passed: one run, six assertions.
- The nine changed Ruby files passed Ruby 3.3.14 syntax and focused RuboCop with zero offenses. The first `bundle exec rubocop` invocation used a system-Ruby shebang and stopped at the patch-level security guard; rerunning RuboCop through the installed Ruby 3.3.14 executable passed.
- The rebased production code, migration, and focused WIP tests are byte-identical to the previously reviewed WIP head. The intervening CSV issue-controller test and Git-host event-journal README guidance remain present. The base-to-head diff has the expected 13 WIP paths; tracked public files contain no `docs/` or `CLAUDE.md`. Diff whitespace and individual changed-file redacted Gitleaks scans passed with zero findings. The disposable database config and schema were restored from verified copies after testing.

The prior PostgreSQL 17 and MySQL 8.4 targeted concurrency evidence applies to the unchanged WIP production code, but hosted adapter CI against this final public base remains a merge gate.

### Step 5: Code review

- 5-1: Reviewed the exact base-to-head diff, unchanged WIP production and focused test files, the README merge, both issue-controller regression locations, migration order, test result scope, and the local database restoration. The original WIP source already had an independent zero-finding review. This replay introduced no new source behavior, and the integration review found zero actionable findings.

### Step 6: Rule update

Maintainer rule: after a prerequisite public PR merges, rebase only the reviewed feature commits, compare their production files with the reviewed source, and inspect overlapping files from both sides for retained tests and operator guidance. Repeat focused tests on a disposable database and restore ignored local configuration before delivery. Treat adapter-specific concurrency checks on the final main as a merge gate even when the replayed source is unchanged. This rule is kept in the English root plan because public `docs/` and `CLAUDE.md` paths are prohibited.

## Public delivery integration after the issue-status merge

### Step 1: Plan

Move only the three reviewed WIP commits from `c507107` onto the issue-status squash commit `ecc8d81`. Preserve the new issue-status candidate, Git-host journal, CSV regression, and WIP enforcement. Resolve a README overlap by including both the issue-status status and bounded ordinary-save WIP behavior. Check that migration `20261210050000` remains unique. Re-run focused WIP and issue-status tests, lint, path and secret guards, then review and deliver through a required-check PR.

### Step 2: Plan review

- 2-1: Compared the three WIP commits with the issue-status paths. README is the only expected textual overlap; the Python candidate does not change WIP production code or migration order. The README must retain the issue-status route and replace only the obsolete advisory-WIP claim. No remaining plan findings; approved for replay.

### Step 3: Implementation

Rebased the three WIP commits onto `ecc8d81` as `9be2b33`, `a27b465`, and `1bac749`. The first commit conflicted in the README status paragraph; the resolution retained the Python issue-status candidate and described ordinary-save WIP enforcement with direct-SQL and unverified-plugin limits. The remaining two commits applied without conflict.

### Step 4: Verification

- The first focused test invocation stopped because the disposable SQLite database had not yet applied the already-merged `20261210040000` Git-host journal migration. Applied that migration, then reran the focused suite successfully: 35 runs, 131 assertions, zero failures/errors, and two documented SQLite row-lock skips. Mail handler tests passed 117 runs and 580 assertions with zero failures/errors/skips.
- `schema_migrations` contains both `20261210040000` and the WIP `20261210050000` migration. The three-column `index_issues_on_project_status_id_for_wip` exists. A first index probe accidentally specified two columns and returned false; the corrected three-column probe returned true.
- The rebased WIP production code, migration, and focused test files are byte-identical to the previously reviewed `121f048` head. The README retains the issue-status candidate and correctly bounds ordinary-save WIP enforcement. The public tracked-path guard, base-to-head whitespace check, and redacted Gitleaks scan of 13 changed files passed with zero findings.

Hosted Ruby/database CI on the final PR remains the merge gate.

### Step 5: Code review

- 5-1: An independent read-only reviewer checked the final README resolution, WIP source/test byte identity against `121f048`, Git-host and WIP migration order, unchanged issue-status files, plan accuracy, and diff whitespace. No actionable findings remained. The reviewer did not rerun tests; Step 4 contains the executed evidence.

### Step 6: Rule update

Maintainer rule: when a new Python candidate changes the README status paragraph before a WIP feature lands, resolve the paragraph by retaining both factual changes and the limits of each. Apply any newly merged migrations to the disposable test database before integration tests, and verify the exact index column list rather than only its name. Compare rebased production files with the reviewed source, then repeat focused tests and the public source guards before delivery. This English root plan holds the rule because public `docs/` and `CLAUDE.md` are prohibited.

## PR 9 cross-adapter nested-set deadlock repair

### Step 1: Plan

The PostgreSQL Ruby 3.3/4.0 and MySQL Ruby 4.0 CI jobs expose two failures in Redmine's existing nested-set concurrency tests. PostgreSQL's deadlock log shows a parent-journal `Issue.visible.lock` query waiting on a joined `projects` row while another transaction waits on nested-set issue locks. The WIP guard now intentionally locks that project row before ordinary issue creation, which makes the pre-existing broad join lock part of a cycle. MySQL's equivalent failures confirm this is not PostgreSQL-specific.

Keep the project lock in the WIP guard, including the no-limit path, because it serializes a new limit with issue entry. Preserve the existing `Issue.visible` authorization predicate and parent-issue row lock, but make the outer locking SELECT target only `issues`: use the visible issue ID as a bounded subquery predicate and lock the outer issue row by ID. This is portable across the supported adapters and avoids `FOR UPDATE OF` syntax differences with MariaDB. PostgreSQL and MySQL document that an outer locking clause does not lock rows in a nested subquery without its own clause. Do not change nested-set tree locking, permission rules, plugin callbacks, or WIP capacity reads.

Change only the two parent-journal lookups in `app/models/issue.rb`, add a focused regression for visibility and lock scope if a reliable cross-adapter assertion can be made, and record this repair here. Verify the two failing nested-set tests repeatedly on disposable PostgreSQL 17 and MySQL 8.4 databases, plus WIP concurrency, mail, and permission tests. Run syntax, lint, public-path, diff, and changed-file secret checks. Review to zero findings before a local commit. Root coordinates any push to the open PR.

### Step 2: Plan review

- 2-1: The visible-ID subquery retains the original `Issue.visible` predicate in the same SQL statement and bounds it to one parent ID. Only the outer issue table receives the locking clause; PostgreSQL and MySQL locking-read documentation supports this scope, and the changed query must be tested on both adapters because optimizer and transaction behavior matter. A concurrent project visibility change can alter the result at the statement's read point, but the lookup creates only an internal parent journal and does not grant issue access or bypass a user-facing permission check. The WIP project lock, savepoint, and capacity checks remain intact. No plan findings remain; approved for implementation.

### Step 3: Implementation

Both old-parent and new-parent journal paths now call one helper that applies the original `Issue.visible` predicate inside a bounded ID subquery and takes the outer `FOR UPDATE` lock on the parent issue row. The WIP project lock and all nested-set logic remain unchanged. The nested-set concurrency suite now includes a second-connection lock-scope test in explicit transactions and a non-admin private-parent visibility test. The lock probe accepts the PostgreSQL lock exception and the MySQL `NOWAIT` error codes through the `mysql2` or Trilogy cause accessor.

### Step 4: Verification

On a disposable PostgreSQL 17 database, the final nested-set plus WIP concurrency/permission suite passed: 19 runs, 230 assertions, 0 failures, 0 errors, 0 skips. On a disposable MySQL 8.4 database through Trilogy, it passed: 19 runs, 227 assertions, 0 failures, 0 errors, 1 PostgreSQL-only isolation skip. The three original nested-set tests also passed in a separate repeat on each database. MySQL was initialized from migrations after removing an ignored schema generated by PostgreSQL; 337 migrations and the unique `(project_id, issue_status_id)` WIP limit index were verified. The local runtime does not include `mysql2` or `mysql_config`, so its CI adapter matrix remains the final verification gate.

Generated SQL on both databases has the visible-ID subquery and an outer issue-only `FOR UPDATE`. A held transaction on each database allowed another connection to lock the joined project row with `NOWAIT`, while the parent issue row returned the expected lock conflict. This checks actual optimizer behavior, not SQL text alone. The non-admin test confirms a private parent remains excluded. On MySQL/Trilogy, 35 parent/journal issue tests passed with 153 assertions and 30 mailer issue/journal tests passed with 181 assertions. Ruby syntax checks, RuboCop on both changed Ruby files, `git diff --check`, changed-file Gitleaks scans, and the public-path guard passed. No tracked `docs/` or `CLAUDE.md` path was found.

After restoring the ignored local SQLite database configuration and schema, its focused nested-set/WIP run also passed; database-specific nested-set and isolation probes skipped as designed. The configuration and schema bytes were compared with their pre-test backups before the commit.

### Step 5: Code review

- 5-1: Independent review requested a non-admin private-parent regression and explicit transactions for the second-connection lock probes. Both were added. The final review also identified the distinct `mysql2` and Trilogy error-number accessors; the probe now accepts either adapter accessor and verifies only documented lock-conflict codes. The changed test was rerun on PostgreSQL and Trilogy after the last edit.
- 5-2: Final independent review reported zero findings. Local review confirmed the single bounded SQL query preserves the existing visibility scope and issue row lock, the only interpolated test SQL identifiers are fixed table names and integer IDs, and no WIP or nested-set lock semantics changed outside the parent journal lookup. The hosted MySQL2 and Ruby matrix remains the final delivery gate.

### Step 6: Rule update

Maintainer rule: when a capacity guard adds a project row lock, audit existing joined `FOR UPDATE` queries in callbacks for accidental locks on that project and lock-order cycles. Keep authorization predicates in the same SQL statement, but constrain locking reads to the row that must be serialized. Verify the generated SQL and actual row-lock scope on each supported database family, including optimizer effects, using a second connection inside an explicit transaction. Build disposable databases from migrations with adapter-matched schema dumps; an ignored schema generated on another adapter can corrupt a test setup. Keep the public plan in this root file because `docs/` and `CLAUDE.md` are prohibited in the public repository.
