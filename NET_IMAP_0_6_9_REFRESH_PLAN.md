# net-imap 0.6.9 compatibility refresh

## Step 1: Plan

Raise the direct `net-imap` Gemfile minimum from `~> 0.6.1` to `~> 0.6.9`, the currently published patch release in the same 0.6 series. Keep Redmine's IMAP implementation unchanged and preserve Ruby 3.3, 3.4, and 4.0 support. The existing broad constraint already permits 0.6.9, but a fresh dependency resolution and installations with older local locks should select at least the reviewed patch level. Do not commit a local lockfile, plugin source, `docs/`, or `CLAUDE.md`.

Target files are `Gemfile` and this root plan. Review the upstream 0.6.9 release and `lib/redmine/imap.rb` call surface before implementation. Use an isolated Ruby 3.3.14 bundle to resolve and load 0.6.9, run mail intake tests and a bounded IMAP API smoke probe, then run syntax, lint, diff, public-path, and secret checks. The hosted Ruby/database matrix remains the PR merge gate. If the patch release breaks Redmine's used IMAP calls or supported Ruby versions, revert the Gemfile change and record the blocker.

The risks are library API changes in `Net::IMAP.new`, `starttls`, `uid_search`, `uid_fetch`, and message flag operations, and a false claim of broad mail compatibility from parser-only tests. A production IMAP server is outside this local patch verification; the runtime probe should exercise the methods Redmine calls without external credentials.

## Step 2: Plan review

Iteration 2-1: Checked the upstream 0.6.9 release notes and RubyGems metadata. The 0.6.9 release changes QUOTA behavior and adds quota accessors; `lib/redmine/imap.rb` does not call QUOTA APIs. Its required Ruby version is at least 3.2, within this repository's supported 3.3 through 4.0 range. Confirmed that parser-only mail tests are insufficient and retained the local IMAP runtime probe in Step 1. The plan changes only a patch-series floor, keeps the public-path boundary, and requires hosted matrix checks. No remaining plan findings; approved for implementation.

After the independent code review, revisited the full 0.6.1-to-0.6.9 upgrade interval rather than only the last patch. [net-imap 0.6.4](https://github.com/ruby/net-imap/releases/tag/v0.6.4) fixed STARTTLS stripping, argument injection, and denial-of-service issues and changed validation for `uid_search`, `uid_fetch`, and `uid_store`, all relevant to Redmine's receiver. This evidence expanded the Step 4 protocol probe to TLS and both message outcomes without changing the Gemfile scope.

## Step 3: Implementation

Raised the `net-imap` requirement to `~> 0.6.9`. Redmine's IMAP receiver and mail parser code are unchanged. The version change stays in the 0.6 series and keeps a single dependency policy across supported platforms.

## Step 4: Verification

An isolated Ruby 3.3.14 bundle resolved `net-imap` 0.6.9 and loaded its required Redmine API methods. A disposable SQLite test database migrated successfully. The existing mail handler unit, controller, and routing suites passed 126 tests and 619 assertions with zero failures, errors, or skips. Local loopback IMAP servers drove `Redmine::IMAP.check` through plain login, STARTTLS, and implicit TLS with a locally generated trusted certificate. The successful message path exercised UID search, fetch, copy, store, expunge, and logout; the failed-message path exercised UID copy and both flag stores. No external credentials or production server were used. The Gemfile syntax check passed, and RuboCop inspected it with zero offenses. Bundle Audit checked 1,443 advisories with zero vulnerabilities. The tracked public-path guard, staged diff whitespace check, and Gitleaks scan of both changed files passed with zero findings. Hosted Ruby/database checks remain required after PR creation.

## Step 5: Code review

Iteration 5-1 found that the plan's phrase “live IMAP server” conflicted with the local protocol probe and that the promised Gemfile syntax check was absent from the recorded evidence. Clarified that only a production server was excluded, ran `ruby -c Gemfile`, and recorded its passing result. The change is documentation-only; the 126 mail tests and loopback protocol probe remain valid. Re-reviewed the two-file diff, 0.6-series bound, runtime API, mail effects, public paths, and test limits. No remaining code review findings.

Iteration 5-2: Independent review found that the first local probe covered only plain login and successful UID store, while the upgrade interval includes security-relevant STARTTLS and argument-validation changes. Returned to Step 4 and exercised plain UID copy, STARTTLS, implicit TLS, and failed-message copy/store over local IMAP protocol servers. The first TLS attempt failed because the test trust environment was set after OpenSSL loaded; moving the local certificate trust setting before the library load fixed the probe. Both TLS modes and the plain path then passed. No application source change was needed. Re-reviewed the method use, provider-independent local test setup, and exact two-file commit scope; no remaining local findings. A fresh independent review of this final evidence is required before PR.

## Step 6: Rule update

For a future mail transport dependency update, review the complete old-minimum-to-new-minimum release interval against the `lib/redmine/imap.rb` call surface, then verify message intake and the real library over bounded local plain, STARTTLS, and implicit-TLS IMAP protocol servers. Exercise both successful and failed message handling and optional UID copy. Parser-only tests or method-presence checks do not establish transport compatibility. Keep the hosted Ruby/database matrix as the merge gate and exclude production credentials from test evidence. This rule lives in this root plan because public `docs/` and `CLAUDE.md` paths are prohibited.
