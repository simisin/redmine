# Commonmarker 3 Compatibility Plan

**Final status (2026-12-10): blocked and rolled back.** Commonmarker remains on 2.8.3. The 3.0.0 Windows binary failed to load and the attempted source build failed in CI. Sections before "Windows Failure" describe candidate work that was subsequently reverted.

## Step 1: Plan

Goal: determine whether Redmine 7.0.4's CommonMark rendering can safely use Commonmarker 3.0.0 while keeping Markdown, Textile, sanitization, and plugin behavior intact.

Reference: [Commonmarker 3.0.0 release](https://github.com/gjtorikian/commonmarker/releases/tag/v3.0.0), [upstream upgrade guide](https://github.com/gjtorikian/commonmarker/blob/v3.0.0/UPGRADING.md), [RubyGems package](https://rubygems.org/gems/commonmarker/versions/3.0.0), [Comrak's tagfilter removal](https://github.com/kivikakk/comrak/), and [the GFM disallowed raw HTML rule](https://github.github.com/gfm/#disallowed-raw-html-extension-). Version 3 changes defaults, moves `Commonmarker` from a module to a class, and changes some option types and edge-case HTML output. Redmine already supplies explicit extension and render options, but the configured behavior still requires direct comparison.

Scope: test a Gemfile bump to exactly 3.0.0 in an isolated worktree; adapt only the Redmine CommonMark pipeline and focused tests if required. Keep Textile behavior and sanitization unchanged. If a reproducible output, API, or unchanged Ruby-plugin compatibility gap remains, restore the original Gemfile and record the blocker with precise reproduction instead of merging an unproven major upgrade.

Candidate files: `Gemfile`, `lib/redmine/wiki_formatting/common_mark/formatter.rb`, focused formatter tests, this plan, and `README.md` if an upgrade is accepted. No private `docs/`, `CLAUDE.md`, plugin sources, or credentials will be committed.

Verification: record baseline CommonMark and Textile outputs; run focused formatter/helper/security tests and real rendering under 3.0.0 with Ruby 3.3.14, plus the relevant existing Rails test suites. Compare headings, links, code, task lists, alerts, footnotes, hard breaks, HTML sanitization, and Textile. Inspect the pinned local source of the selected 30 unchanged Ruby plugins for Commonmarker module or removed-internal API use. Run syntax, diff, and secret scans. A test pass alone is insufficient when output changed. The final code review must have zero findings.

## Step 2: Plan Review

- Iteration 2-1 found that a Redmine-only rendering test would miss the required unchanged Ruby-plugin compatibility. The plan now includes static API-use inspection of the pinned local plugin sources.
- Iteration 2-2 found no remaining scope or verification gap. Plan review: 0 findings.

## Step 3: Implementation or Blocker

Changing only the Gemfile made the existing formatter test for escaped `script` and `style` tags fail: Comrak removed `tagfilter` in 0.56. At the candidate stage, the Redmine Markdown filter emulated GFM's narrow nine-tag escape immediately before the existing sanitizer and stripped the unsupported option before calling Commonmarker 3. The sanitizer remained the security boundary. Explicit `escaped_char_spans: true` restored Commonmarker 2.x's visible escaped-character output. The candidate Gemfile selected Commonmarker 3.0.x. Focused tests covered all nine tags, dangerous raw HTML attributes and URLs, escaped-character spans, and the option-off path.

## Step 4: Verification

With Ruby 3.3.14 and Commonmarker 3.0.0, the full Rails SQLite suite passed: 6,424 tests, 34,613 assertions, zero failures/errors, and 102 environment-dependent skips. The focused CommonMark and Textile suite passed 133 tests and 426 assertions after review correction; the autoload test passed 1/1. Thirty-one synthetic inputs produced byte-identical final CommonMark and Textile HTML on the original 2.8.3 and the candidate 3.0.0 pipeline. Two raw-filter differences inside comments and attributes vanished after the existing sanitizer; no final HTML differed. A pinned, unchanged Wiki Extensions plugin returned HTTP 200, `image/png`, and the same body SHA-256 through its real Rails route under both versions. All 30 selected plugin source worktrees matched their pins and were clean; no Ruby, Gemfile, or gemspec contained a Commonmarker API reference. Ruby syntax, RuboCop on the four touched Ruby files, `git diff --check`, scoped Gitleaks, and current `bundle-audit` all passed. The CI matrix on Ruby 3.3/3.4/4.0 and PostgreSQL/MySQL remains a separate hosted gate.

The first full-suite attempt lacked the Git SCM fixture. Re-running after all SCM fixtures were prepared passed. The local `test:autoload` wrapper selected the older system Ruby; the equivalent fixture-directory test was run with the explicitly selected Ruby 3.3.14 and passed.

## Step 5: Code Review

- Iteration 5-1 found that the new sanitizer test name implied it inspected an intermediate stage, and the raw filter test did not lock in code-span or pre-escaped entity behavior. The name was corrected and those cases were added. Focused tests were repeated.
- Iteration 5-2 reviewed the fixed tag set, linear regex, sanitizer boundary, output diffs, plugin boundary, and changed-file style. No remaining findings.

## Step 6: Rule Update

The candidate README required future formatter upgrades to compare sanitized final HTML, unsafe HTML cases, and a pinned unchanged plugin route. That candidate text was later replaced by the rollback rule recorded below.

## Windows UCRT Follow-up: Step 1 Plan

Goal: restore the Windows `windows-scm-argv` gate for Commonmarker 3.0.0 while retaining the already verified Linux CommonMark, Textile, sanitization, and plugin behavior. PR #18 job 148526730812 installs `commonmarker-3.0.0-x64-mingw-ucrt` successfully but fails before Rails setup with `LoadError 127` from `commonmarker/3.3/commonmarker.so`. Upstream [issue #513](https://github.com/gjtorikian/commonmarker/issues/513) identifies a broken import of `WaitOnAddress` and related functions from `KERNEL32.dll`; its [temporary fix PR #514](https://github.com/gjtorikian/commonmarker/pull/514) was closed pending an upstream toolchain update, so no corrected 3.0.0 Windows binary exists yet. The [3.0.0 release](https://github.com/gjtorikian/commonmarker/releases/tag/v3.0.0) requires Rust 1.89 or newer for source builds. [Bundler's Gemfile manual](https://bundler.io/v2.4/man/gemfile.5.html) documents per-gem `force_ruby_platform`.

Scope: select the source gem only for the affected `x64-mingw-ucrt` platform, install a current Rust GNU toolchain before Bundler runs in Windows CI, and add an explicit native-extension load and platform assertion in a short Ruby check file to avoid PowerShell native-command quoting. Keep the Linux binary path and existing formatter changes intact. Candidate files: `Gemfile`, `.github/workflows/windows-scm-argv.yml`, `tools/windows_commonmarker_check.rb`, `README.md`, and this plan. No plugin sources, private `docs/`, `CLAUDE.md`, or secrets are in scope.

Risk: compiling the source gem can fail on Windows due to missing Rust targets or MSYS2 linker configuration; a current toolchain might still generate a broken DLL. Verify the exact selected gem platform, `require 'commonmarker'` on the Windows runner, existing Windows SCM tests, and the Linux focused formatter tests. A passing Linux build cannot establish Windows compatibility. If hosted Windows validation cannot be obtained or fails, revert the major-version Gemfile bump and document the blocker before merging. Parent agent controls the push and PR gate.

## Windows UCRT Follow-up: Step 2 Plan Review

Iteration 2-1 checked the platform condition, toolchain ordering, direct load/render probe, rollback rule, and public documentation scope. The source-build workaround is limited to the broken Windows UCRT gem, and the Windows runner will actually load the compiled extension. No findings remain; the plan is approved for implementation.

Iteration 2-2 found that passing a long quoted `ruby -e` body through the Windows `bundle.bat` wrapper risks changing the probe before Ruby receives it. The plan now uses a checked-in short Ruby script; no further findings remain.

## Windows UCRT Follow-up: Step 3 Implementation

At this candidate stage, `Gemfile` selected the Commonmarker source gem only when RubyGems reported `x64-mingw-ucrt`. The Windows workflow installed and selected the current GNU Rust toolchain before `ruby/setup-ruby` ran Bundler, then used a checked-in Ruby check to confirm that Commonmarker came from the `ruby` source gem and could render a simple document. The candidate README recorded the Windows source-build prerequisite and the upstream defect.

## Windows UCRT Follow-up: Step 4 Local Verification (Hosted Gate Later Failed)

Local Ruby 3.3.14 with the existing isolated bundle selected the Linux binary and rendered the checked-in probe successfully. A simulated `x64-mingw-ucrt` RubyGems platform caused Bundler to mark only Commonmarker for the source gem. Focused CommonMark, Markdown, Textile, and sanitizer tests passed 119 tests and 400 assertions. `Gemfile` and probe syntax, Windows workflow YAML parsing, `git diff --check`, and scoped Gitleaks passed. The Windows source compilation, extension load, render probe, and SCM tests were pending at this point; the hosted source build later failed as recorded below.

Operational gate: the source-gem workaround would require every Windows UCRT installation, not only CI, to maintain Rust 1.89+ with the GNU target and a matching MSYS2 UCRT compiler. Upstream [2.10.1](https://rubygems.org/gems/commonmarker/versions/2.10.1-x64-mingw-ucrt) has a Windows binary that the reporter of issue #513 says loads, but its heading markup changed after 2.8.3 and would require fresh output-compatibility validation. Splitting 2.x on Windows from 3.x elsewhere would make dependency locking and behavior platform-specific. If the new operational prerequisite is unacceptable, defer 3.x globally until upstream ships a working Windows binary; the release objective is the latest compatible version, not the highest number on Linux alone.

## Windows Failure: Step 1 Rollback Plan

PR #18 job 148539026083 confirmed that Bundler selected the Commonmarker 3.0.0 source gem on Windows, but its `rb-sys` build failed with `fatal error: 'strings.h' file not found` before the extension could load. The workaround therefore adds an unproven and burdensome Windows build prerequisite. Goal: restore the pre-upgrade Commonmarker 2.8.3 integration across all supported platforms and leave an explicit, reproducible 3.x blocker for a future upgrade.

Scope: revert the 3.x Gemfile requirement, Windows source-build workflow and probe, and formatter/test compatibility code introduced solely for 3.x. Preserve unrelated Redmine and Git-host changes. Keep this root plan as the evidence record and add a short dependency-upgrade gate to `README.md`. Do not commit the ignored local lockfile, private `docs/`, `CLAUDE.md`, plugin sources, or unrelated dependency versions. The local lockfile may be regenerated for testing. Run the focused CommonMark/Textile/sanitizer suites, verify the installed version, check workflow YAML and Ruby syntax, review the final diff, and scan changed files for secrets. The 2.10.1 branch remains a possible separate upgrade after output-compatibility testing.

Risk: reverting the special HTML handling must return the original sanitizer and Markdown output exactly; compare the final diff to the pre-upgrade commit `3037dd1` and rerun security-focused formatter tests. The parent agent reports that new GitHub Actions jobs cannot currently start because of account payment or usage limits. Hosted Windows validation is therefore unavailable; no Commonmarker 3 upgrade may merge until that gate can run and pass.

## Windows Failure: Step 2 Rollback Plan Review

Iteration 2-1 identified that the ignored local lockfile must be refreshed for a meaningful 2.8.3 test and that the hosted Windows rerun is currently blocked by the account. Both conditions are now explicit. Iteration 2-2 found no remaining scope or risk gap; the rollback plan is approved.

## Windows Failure: Step 3 Rollback Implementation

The Gemfile, formatter, focused tests, and Windows workflow were restored to the pre-upgrade commit `3037dd1`; the Windows-only native probe was removed. The README now records the 3.0.0 blocker and a Windows native-extension verification rule for future dependency upgrades. This plan remains as the evidence record. No unrelated Redmine or Git-host source was changed.

## Windows Failure: Step 4 Rollback Verification

The ignored local lockfile resolved Commonmarker 2.8.3 (`x86_64-linux`) and the gem loaded and rendered a probe under Ruby 3.3.14. Focused CommonMark, Markdown, Textile, and sanitizer tests passed: 114 tests, 362 assertions, zero failures/errors/skips. `Gemfile` syntax, workflow YAML parsing, `git diff --check`, and scoped Gitleaks passed. Comparing the working tree to `3037dd1` showed no source, Gemfile, test, or workflow difference; only this plan and the README blocker note remain. A new hosted Windows job is unavailable under the parent-reported GitHub Actions account payment or usage limit, so Windows proof remains an external gate before any future Commonmarker 3 upgrade.

## Windows Failure: Step 5 Rollback Code Review

Iteration 5-1 found that the candidate sections used present tense and the candidate Step 6 described a README rule that had since been rolled back. A final-status note and historical wording now make the outcome explicit. Iteration 5-2 reviewed the effective diff against `3037dd1`, the precise Windows failure evidence, README wording, and forbidden paths. No remaining findings.

## Windows Failure: Step 6 Rule Update

`README.md` now requires a real Windows native-extension load and render check, final HTML comparisons that include unsafe HTML, and a pinned unchanged plugin route before adopting a native-gem upgrade. The failed 3.0.0 binary demonstrates why Linux-only tests and successful native compilation are insufficient. The 3.x blocker and the failed source-build reproduction remain in this root plan for the next dependency update.

## Documentation-only delivery after rollback

### Step 1: Plan

Deliver only the compatibility record and README gate on the current `main`. Preserve the failed candidate history in this plan, but keep the Gemfile, renderer, tests, and Windows workflow byte-identical to `main`. The Commonmarker 3 upgrade remains blocked.

### Step 2: Plan Review

The original rollback text incorrectly applied the Windows upgrade gate to this documentation-only PR. Narrowed that gate to any future 3.x upgrade. No remaining plan findings.

### Step 3: Implementation

Reapplied the effective two-file documentation patch onto the latest `main` and clarified that this PR does not change the dependency or renderer. The earlier candidate work remains described in this plan and the PR timeline, while the final proposed diff contains only this plan and README.

### Step 4: Verification

Under Ruby 3.3.14, Commonmarker 2.8.3 loaded and rendered a heading. The final diff contains only two root Markdown files; `git diff --check` passed. A scan restricted to those two changed files found no secrets. The prior focused 114-test suite passed on the rolled-back 2.8.3 implementation. GitHub Actions cannot start new jobs under the account billing or spending limit, so this documentation change does not claim hosted validation.

### Step 5: Code Review

Reviewed the current effective diff, the Windows error chronology, the final blocked status, the future-upgrade gate, the GPL/source boundary, and forbidden paths. No source or workflow change remains and no review findings remain.

### Step 6: Rule Update

The README's native-gem gate applies to a future upgrade. A documentation-only blocker record may be delivered with scoped local checks while hosted Windows execution is unavailable; it must never be cited as proof that 3.x is compatible.
