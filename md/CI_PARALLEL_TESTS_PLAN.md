# Parallel test runs on CI

## Step 1 — Plan

Goal: shorten the time from push to merge without dropping a test, a matrix entry or a required check.

Measured before the change, on hosted runners: the slowest Tests job took about 23 minutes at the median, and `inventory` took 11. Jobs waited about 2 seconds for a runner, so the time was spent inside jobs that ran their tests in one process on four-core machines.

- `.github/workflows/tests.yml`: set `PARALLEL_WORKERS: 4` for `bin/rails test`. The later single-file steps stay below the Rails parallelization threshold and are unchanged.
- `tools/run_python_tests.py`: run the normal unittest discovery in several processes, each taking an interleaved slice. Fail when a worker fails, leaves no report, or when the executed tests do not add up to the discovered tests.
- `.github/workflows/python-inventory.yml`: use that tool.

Out of scope: job names, the test matrix, triggers and production code.

## Step 2 — Plan review

Some Python tests import each other as `test_*` and others as `python_tests.test_*`, so the tool keeps the discovery command's import paths instead of naming modules.

Addendum after the first hosted run: two assumptions of the serial suite did not hold in worker processes. `test/test_helper.rb` now handles both for each worker.

- Worker databases are loaded from `db/schema.rb`, which omits triggers. Nine tests of the Git-host evidence guards failed in every job. Each worker now installs the guards from the migrations.
- All workers shared `tmp/git_host_sync_locks`, and repository IDs repeat in each worker database. Up to three tests per job failed on a busy lock. Each worker now has its own lock directory.

When a migration adds a trigger, add it to `install_git_host_guards` as well.

## Step 4 — Verification

The second hosted run passed all 19 required checks, and so did the next one after merging `main`. In all 12 second-run Rails jobs the number of runs (7,915) and skips matched the last serial run on `main`. Assertion counts matched exactly on MySQL, Trilogy and PostgreSQL; on SQLite they differed by 1 to 5 of about 64,000, and serial runs differ from each other by 3.

| Job | Serial | Parallel |
| --- | --- | --- |
| Slowest Tests job in a run | 23 min (median) | 9.6 and 12 min |
| `inventory` | 11 min (median) | 4.1 and 4.2 min |

A repeat run of the same commit passed as well. Two of its jobs took 17 and 24 minutes because downloading Ubuntu packages during setup took up to 14 minutes; their tests took the usual 6 to 8 minutes. That delay is unrelated to this change and can recur.
