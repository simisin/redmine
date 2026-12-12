# Dependency refresh, 2026-12-10

## Database adapter follow-up, 2026-12-10

The initial `pg` and `trilogy` deferral below preceded live database validation. On an earlier local tree carrying the same adapter patch, the `pg` 1.7.1 line passed migrations and the complete Rails suite against PostgreSQL 17: 6,419 runs, 34,758 assertions, zero failures or errors, and 100 environment skips. The `trilogy` 2.13.3 line passed the same scope against MySQL 8.4: 6,419 runs, 34,753 assertions, zero failures or errors, and 100 environment skips. The current public branch passed fresh migrations and 409 focused tests on each adapter; its hosted full matrix remains the merge gate. The public source patch and its remaining acceptance gates are recorded in [DB_ADAPTER_REFRESH_PLAN.md](DB_ADAPTER_REFRESH_PLAN.md). The CommonMarker decision below is unchanged.

## Step 1: plan

Goal: bring the repository's directly selected dependencies to current compatible releases while keeping the Redmine runtime and public repository policy intact.

Inventory and decision:

- `Gemfile.lock` is absent and intentionally ignored by `.gitignore`. RubyGems' latest stable Rails is 8.1.4.1, matching `Gemfile`. The current RubyGems stable releases of the other direct gems are already admitted by their existing constraints, except `commonmarker` 3.0.0, `pg` 1.7.1, and `trilogy` 2.13.3. Those cross a declared compatibility boundary. Do not widen them without application and database-adapter compatibility evidence. Do not add a platform-specific lockfile to the Redmine source tree.
- PyPI's current stable releases of `uvicorn`, `cryptography`, `httpx`, and `websockets` match the exact pins in `requirements-git-host-ingress.txt` and `requirements-python-front-controller.txt`. Keep those files unchanged.
- GitHub's current major releases are `actions/checkout@v7`, `actions/setup-node@v7`, and `actions/setup-python@v7`. Update every use of these actions from v6 to v7 in the four workflow files. Keep `actions/upload-artifact@v7` and `ruby/setup-ruby@v1`, which already follow their current major release lines. Retain the repository's major-tag convention so future patches arrive through those tags.

Files: `.github/workflows/windows-scm-argv.yml`, `.github/workflows/linters.yml`, `.github/workflows/tests.yml`, `.github/workflows/python-inventory.yml`, and this root plan. No application, test, lockfile, `docs/`, or `CLAUDE.md` changes are planned.

Risks and compatibility: checkout v7 changes the behavior of fork checkouts in `pull_request_target` and `workflow_run`; these workflows use ordinary `push` and `pull_request` events and ordinary checkout. Setup-node v7 removes its dummy `NODE_AUTH_TOKEN`; this repository does not set `registry-url` or rely on that token. Setup-python v7 removes `pip-install`; this repository uses only `python-version`. All three v7 lines run on Node 24, already required by the existing v6 actions. CI uses GitHub-hosted Ubuntu 24.04/26.04 and Windows 2025 runners. Remote action execution can only be confirmed by CI after delivery.

Verification: confirm action tags and release notes against official GitHub pages, parse workflow YAML, run `actionlint` if installed, compare the action inventory with the intended major tags, run focused repository checks for unchanged Python dependency pins, inspect the diff and prohibited paths, and scan the commit with Gitleaks. Report unavailable checks explicitly.

Sources: [RubyGems Rails](https://rubygems.org/gems/rails/versions), [PyPI Uvicorn](https://pypi.org/project/uvicorn/), [PyPI cryptography](https://pypi.org/project/cryptography/), [PyPI HTTPX](https://pypi.org/project/httpx/), [PyPI websockets](https://pypi.org/project/websockets/), [checkout v7](https://github.com/actions/checkout/releases/tag/v7.0.0), [setup-node v7](https://github.com/actions/setup-node/releases/tag/v7.0.0), [setup-python v7](https://github.com/actions/setup-python/releases/tag/v7.0.0), [upload-artifact releases](https://github.com/actions/upload-artifact/releases), and [setup-ruby releases](https://github.com/ruby/setup-ruby/releases).

## Step 2: plan review

Iteration 2-1: the first plan incorrectly said every workflow runs only on `push`. `windows-scm-argv.yml` and `python-inventory.yml` also run on ordinary `pull_request`. Corrected the trigger and runner inventory. Checkout v7's fork restriction applies to `pull_request_target` and `workflow_run`, neither of which is used here. Rechecked the action inputs, excluded dependency majors, platform-lockfile policy, and validation scope. Remaining findings: 0.

## Step 3: implementation

Updated seven `actions/checkout` references and one reference each to `actions/setup-node` and `actions/setup-python` to their v7 major tags. No other workflow inputs, job triggers, runtime versions, dependency files, or application source changed.

## Step 4: verification

- Confirmed that the three v7 major tags resolve on GitHub. Ruby's Psych parsed all four workflow files, and a static inventory found exactly nine upgraded references and no v6 remnant for these actions.
- `actionlint` 1.7.12 initially rejected the inherited `ubuntu-26.04` runner label. GitHub's [runner image list](https://github.com/actions/runner-images) and [GA announcement](https://github.blog/changelog/2026-09-17-ubuntu-26-generally-available-and-latest-migration/) confirm that the label is supported. Re-ran `actionlint` with only its obsolete-label diagnostic ignored; all four workflows passed with no other findings. The runner label was left intact.
- Installed the exact Python requirement pins into an isolated temporary virtual environment and ran the existing Python suite: 38 tests, 0 failures. This uses local Python 3.14; GitHub's Python 3.12 job remains the remote compatibility check.
- A full-tree Gitleaks scan reported 15 findings; a clean archive of `origin/main` reported the same 15. Separate scans of the changed workflow directory and this root plan reported 0 findings. The inherited full-tree findings are outside this dependency-only diff; no finding details were printed or committed.
- `git diff --check` passed. Remote GitHub Actions execution remains unverified until this commit is delivered to CI.

## Step 5: code review

Iteration 5-1 reviewed all nine action references, workflow triggers, action inputs, the repository's existing major-tag convention, the Python requirements, Gemfile constraint boundaries, prohibited-path policy, and the final diff. The v7 input changes do not affect the inputs used here. The repository did not acquire a lockfile or a new dependency constraint, and no application source or test was changed. Remaining findings: 0.

Iteration 5-2 compared the full-tree Gitleaks result with a clean `origin/main` archive and confirmed the same 15 inherited findings. The changed files scanned cleanly. Rechecked the final scoped diff and English-only plan after adding the scan record. Remaining findings: 0.

## Step 6: reusable rules

- Check the official stable release and the existing version constraint before editing a dependency declaration. A newer release inside an existing constraint needs no source change; a newer release outside it requires compatibility evidence for every affected adapter or runtime.
- Keep `Gemfile.lock` local for this Redmine source tree. The Gemfile selects database adapters from deployment configuration, and the repository ignores the lockfile intentionally; a locally generated lock would not represent all supported platforms and adapters.
- For GitHub Actions, compare major-release input changes with the actual workflow events and inputs. Verify the major tag resolves, then run workflow lint and parser checks. `actionlint` can lag new hosted-runner labels; confirm a disputed label with GitHub's official runner-image list and suppress only that specific obsolete diagnostic.
- Keep workflow dependency edits separate from application changes so CI results can identify the cause of a regression. These rules are recorded in this document because `docs/` and `CLAUDE.md` are excluded from the public repository.
- When a full-tree secret scan reports findings, compare with a clean base-tree scan and scan the changed files separately. A stable inherited count does not clear the baseline, but it distinguishes this patch's exposure from pre-existing findings.
- For a compatible Yarn transitive update, regenerate its lock entry with Yarn Classic and compare the complete changed lock graph with the upstream dependency ranges and registry integrity. Keep the parent dependency declaration and unrelated resolved versions unchanged. On the CI Node version, perform a fresh frozen install and full lint; compare the base and candidate audits under the same conditions, stop on new or worsened advisories, and record unchanged baseline advisories separately without calling a failed audit a pass.
- When Rails constrains a direct gem below its latest major release, document the newest compatible floor and verify the affected behavior. A fresh resolution may already select that version; keep `Gemfile.lock` local and require the hosted compatibility matrix before merging.

## Node.js 26 stylelint runtime, 2026-12-11

Node.js 26 is in Active LTS; [26.15.0](https://nodejs.org/en/blog/release/v26.15.0/) is a security release. The stylelint job requests the latest 26.x patch through `setup-node@v7` and `check-latest`. This may require a download even when an older 26.x is cached. The Ubuntu 26.04 runner provides Yarn Classic separately; Node 26 does not bundle Corepack.

When changing this runtime, verify the actual Node and Yarn versions, frozen-lockfile install, dependency audit, and Stylelint result on the runner. Keep all 19 required check names and the branch ruleset unchanged. If compatibility or download availability blocks the job, revert the Node selector to 24 and remove `check-latest` without changing dependency files or weakening the audit.
