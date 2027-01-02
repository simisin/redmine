# Ubuntu package cache on CI

## Step 1 — Plan

Goal: stop slow downloads from the Ubuntu mirror from deciding how long the Tests workflow takes.

Measured over 43 successful runs (559 jobs): preparing the test environment took 55 seconds at the median, but in 11 runs at least one job needed more than 3 minutes, and the worst needed 20. In the slow jobs both the package lists (37 MB) and the packages (74 MB) arrived at 70 to 580 kB/s. The same machines restored the gem cache from GitHub at about 80 MB/s.

Change `.github/actions/setup-redmine/action.yml`:

- Restore the package lists and package files with `actions/cache` before installing, and save them when a package version changes.
- Keep running `apt-get update` with errors treated as failures. Apt then downloads only the lists and packages that changed.
- If installation fails with a restored cache, discard it and retry once from the mirror.
- Skip package description translations (9 MB), which nothing uses.

Out of scope: the package set, test commands, job names, and `inventory`, whose package step never took more than 37 seconds in 45 runs.

## Step 2 — Plan review

The action deliberately uses one Ubuntu source and current lists. Caching must not weaken that, so the cache only seeds the download and `apt-get update` still has to succeed.

The cache is as trusted as the gem cache the same jobs already use: a pull request can read entries from `main` but cannot write them.

## Step 4 — Verification

Ran the action's script in clean Ubuntu 24.04 containers:

| Restored cache | Result |
| --- | --- |
| None | Downloads everything and installs |
| Intact | Downloads nothing when no list has changed |
| Damaged lists | Retries without the cache and installs |
| Truncated package | Downloads that package again |
| Package with wrong content | Retries without the cache and installs |
| Superseded package version | Removed before saving |

## Step 5 — Code review

The first version named an entry only after its package versions. After a retry it could save an incomplete entry; the next run would complete it but could not save it again under the old name, so the incomplete entry stayed the newest. The name now also contains the run.
