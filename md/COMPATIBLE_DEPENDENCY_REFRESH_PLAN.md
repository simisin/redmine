# Compatible dependency refresh plan

## Step 1: Scope and plan

Refresh two independently validated direct Ruby dependencies in one reviewable change: Commonmarker 2.8.3 to the latest compatible 2.x release, 2.10.1, and the `net-imap` minimum to 0.6.9. Preserve Redmine's rendering and mail behavior, Ruby 3.3/3.4/4.0 support, and Windows native loading. Keep the public source path guard in force. Do not claim that every transitive dependency or plugin is current.

Expected changed files are `Gemfile`, `README.md`, `.github/workflows/windows-scm-argv.yml`, `lib/redmine/wiki_formatting/common_mark/markdown_filter.rb`, `test/unit/lib/redmine/wiki_formatting/common_mark/markdown_filter_test.rb`, `tools/windows_commonmarker_check.rb`, and the two English dependency plans plus this integration plan. The principal risks are changed HTML escaping, Windows native extension loading, `net-imap` TLS behavior, and Bundler resolution across supported Rubies. Commonmarker 3.0.0 is outside scope because its Windows UCRT load and source build failed in the earlier isolated probe; Marcel 2.x is outside scope because Rails ActiveStorage currently requires Marcel 1.x.

## Step 2: Plan review

Check dependency solver constraints, the upstream release list, Windows UCRT compatibility, and the test matrix before applying the change. Review the two earlier isolated plans and their zero-finding independent reviews. Resolve any contradictions before implementation.

Iteration 2-1: Confirmed the Gemfile currently allows old Commonmarker 2.8.3 and `net-imap` 0.6.1; the two isolated candidates use compatible constraints without a tracked lockfile. The Commonmarker 3.0.0 Windows UCRT load/source-build failure and Rails ActiveStorage's Marcel 1.x constraint are already recorded. Compared the isolated plans' renderer, mail protocol, security, and hosted CI gates with this combined scope. No remaining plan findings; approved for implementation.

## Step 3: Implementation

Integrate the Commonmarker and `net-imap` changes without broadening the Gemfile constraints. Keep GitHub Flavored Markdown tag-filter behavior and image alternative text escaping. Add a Windows native-load probe. Leave unrelated adapters and the Rails-bound Marcel major version unchanged.

Cherry-picked the two reviewed Commonmarker commits and the reviewed `net-imap` commit onto `c507107` as `4aab9a8`, `ea3a703`, and `24f2688`. Git merged the distinct Gemfile lines without conflict. The integration plan is the only new file; no application behavior outside the two dependencies was changed.

## Step 4: Validation

Run focused CommonMark, mail, controller, and routing tests; reproduce representative old and new rendering; run Ruby syntax, RuboCop, dependency audit, and the public path and secret guards. Hosted CI must pass every required matrix check before merge.

The isolated Ruby 3.3.14 bundle resolved Commonmarker 2.10.1 and `net-imap` 0.6.9 together. A disposable SQLite test database migrated successfully. The combined CommonMark formatter, mail handler, mail controller, and API routing suites passed 154 runs and 1,069 assertions with zero failures, errors, or skips. The Commonmarker native load/render probe passed; Gemfile, filter, and probe syntax passed; RuboCop inspected four changed Ruby files with zero offenses. Bundle Audit reported no vulnerabilities for the combined local lock. The public tracked-path guard, base-to-head whitespace check, and redacted Gitleaks scan of nine changed files passed with zero findings.

The Commonmarker renderer and test files are byte-identical to the earlier independently reviewed 2.10.1 candidate, whose 207 old-versus-new HTML contexts and full 6,472-test SQLite suite passed. The `net-imap` floor is identical to the separately reviewed 0.6.9 candidate, whose local plain, STARTTLS, and implicit TLS IMAP protocol probes passed. Those prior results cover the same application source and versions; this combined worktree independently tested their intersection through the 154 focused Rails tests. Windows hosted native loading and the full Ruby/database CI matrix remain mandatory release gates.

## Step 5: Independent review

Have a separate reviewer inspect the combined diff, especially HTML escaping, Windows native loading, TLS mail behavior, and dependency resolution. Repeat fixes and review until no actionable findings remain.

Iteration 5-1: An independent read-only reviewer inspected all eight committed changed files and this integration plan. The Commonmarker filter, tests, native probe, and Windows workflow are byte-identical to the separately reviewed `eea98d4` candidate; the `net-imap` minimum matches `635fddc`. The reviewer confirmed the combined local lock resolves Commonmarker 2.10.1 and `net-imap` 0.6.9, the README retains Git-host status, and the hosted Windows and database matrix remain merge gates. No actionable findings remain. The reviewer did not rerun tests or execute plugins.

## Step 6: Rule update and delivery

Record exact resolved versions, compatibility limitations, verification results, and review outcome in English. Submit an English PR, squash merge after required checks pass, and verify the resulting public `main` commit.

Maintainer rule: when combining already reviewed dependency updates, resolve them together in an isolated lockfile, compare behavior-changing source files byte-for-byte with the reviewed candidates, and run joint focused tests before relying on prior broader suites. Keep the actual Windows native-load gate and full hosted matrix as release conditions. Do not publish a local lockfile or claim that untested third-party plugins or every transitive dependency are compatible. This rule is recorded in the English root plan because public `docs/` and `CLAUDE.md` are prohibited.

The branch remains local until the preceding WIP PR merges; rebase onto the resulting public main, resolve README status, re-run focused validation, then open and merge an English PR after all required checks pass.
