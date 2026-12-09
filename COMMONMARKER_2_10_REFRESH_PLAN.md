# Commonmarker 2.10.1 compatibility refresh

## Step 1: Plan

### Goal and scope

Update the direct Commonmarker requirement from the 2.8.3 series to 2.10.1 only if Redmine 7.0.4 preserves its final rendered HTML, unsafe HTML handling, and unchanged Ruby plugin behavior. [RubyGems 2.10.1](https://rubygems.org/gems/commonmarker/versions/2.10.1-x64-mingw-ucrt) is the newest published 2.x release as of 2026-12-10. The published 3.0.0 release remains blocked by the Windows UCRT native-extension failures documented in `COMMONMARKER_3_COMPAT_PLAN.md`.

The candidate changes `Gemfile`, focused renderer tests only if a genuine compatibility correction is necessary, `.github/workflows/windows-scm-argv.yml`, a short Windows extension-load/render probe under `tools/`, this root plan, and the root dependency rule if the candidate is accepted. Do not commit local lockfiles, plugin source, `docs/`, or `CLAUDE.md`. Most direct Gemfile requirements admit the current published versions checked through the RubyGems API, subject to transitive constraints. Rails Active Storage currently holds Marcel to 1.x, and Commonmarker 3.0.0 is a separate blocked major upgrade; this change is intentionally limited to Commonmarker 2.x.

### Risk and verification

[Commonmarker's changelog](https://github.com/gjtorikian/commonmarker/blob/main/CHANGELOG.md) records a 2.9 heading-anchor markup change in the underlying parser. Redmine sets `header_ids: nil` and adds its own wiki anchors, so compare final sanitized and post-processed HTML rather than assuming the parser output is identical. Preserve Wiki link anchors, headings, tables, task lists, footnotes, unsafe HTML sanitization, Markdown and Textile output, and the selected unchanged plugin's real route. Compare representative outputs under 2.8.3 and 2.10.1 before accepting the update. No platform-specific version split is allowed.

Use a private, disposable bundle and SQLite database in this worktree. Run focused formatter, helper and security tests; run the full Rails SQLite suite if the focused gate passes. Check Ruby syntax, diff, public-source paths, a changed-file secret scan and code review. The Windows workflow must explicitly load the selected native extension and render a probe before Rails setup; the hosted Windows gate and Ruby/DB CI matrix remain required before merge. If output parity or Windows loading cannot be established, roll back the Gemfile change and record the exact blocker.

## Step 2: Plan review

- Iteration 2-1 found that the existing Windows workflow only loads Commonmarker incidentally through Rails setup. Added an explicit native-extension load and render probe to the planned files and verification gate so the previous 3.0.0 failure is detected at the precise boundary.
- Iteration 2-2 checked the Gemfile change, final-HTML comparison, security and plugin boundary, Windows package and Ruby-version support, rollback condition, and CI gate. No remaining plan findings; approved for implementation.
- Iteration 2-3 found that the initial freshness statement ignored the transitive Rails Active Storage constraint on Marcel. Corrected the scope statement; Commonmarker 2.x remains the only change in this slice. Re-reviewed the bounded update and found no remaining plan findings.

## Step 3: Implementation

Raised the Gemfile's compatible 2.x floor to 2.10.1 and added an explicit Windows native-extension load/render check. Commonmarker 2.10.1 no longer performs the GFM `tagfilter` escaping that Redmine 7.0.4 expects. The Markdown filter now parses an AST only when the input contains a candidate disallowed tag, escapes the opening angle bracket in raw HTML nodes, and renders the document with the existing options and plugins. Ordinary inputs retain the direct renderer. Inline HTML nodes are changed only when the tag starts that node; comments and attribute values remain as in 2.8.3. Added focused tests for all nine GFM disallowed tags, blocks, mixed case, code, entities, comments, attributes, and lookalike names.

## Step 4: Verification

- The first focused run found an incorrect test expectation for block-level tags. Returned to Step 3, replaced it with the 2.8.3 reference behavior, and reran the focused gate.
- A 20-case raw HTML comparison found over-escaping inside inline comments and attributes. Returned to Step 3, limited inline-node rewriting to tags at the beginning of the node, added regressions, and reran the comparison. The code review later found a second attribute case and returned to Step 3 again. The final raw comparison is byte-identical in 24 of 24 cases; the final sanitized and post-processed HTML is byte-identical in 15 of 15 cases.
- The focused core formatter/helper/sanitization suites passed 203 tests and 761 assertions with zero failures, errors, or skips under 2.10.1 after the review correction. The new native load/render probe passed locally. The post-review core SQLite suite passed 6,470 tests and 34,828 assertions with zero failures/errors and 102 existing environment-dependent skips. The equivalent standalone autoload test passed one test and one assertion. The `test:autoload` task wrapper selected the older system Ruby 3.3.8; the direct test used the explicit Ruby 3.3.14 runtime instead.
- Ruby syntax for the changed Ruby files and Gemfile, Windows workflow YAML syntax, changed-file RuboCop (three Ruby files, zero offenses), `git diff --check`, and the public tracked-path guard passed. Gitleaks scanned the seven changed files with zero leaks. Bundle Audit checked the ignored local lockfile against 1,443 current advisories and found no vulnerabilities.
- A byte-identical copy of the pinned, unchanged Wiki Extensions plugin passed its real image route test: one test, three assertions, successful `image/png` response and expected file SHA-256. The first core-wide attempt lacked the plugin tables; after migration, the plugin changed an existing Textile test expectation independently of Commonmarker. The plugin route was tested separately, then the plugin was moved out of the active loader for the core suite. No selected plugin source among the locally pinned smoke worktrees referenced Commonmarker APIs. Hosted Windows and Ruby/DB CI are still required before merge.

## Step 5: Code review

- Iteration 5-1 found that a disallowed inline tag with a second disallowed name in an attribute value was over-escaped. Changed inline HTML rewriting to replace only the leading tag name, added a focused regression, and returned to Step 4. The 24-case raw comparison, focused suite, and full suite passed after the correction.
- Iteration 5-2 found that the Windows probe's exact version check would reject a future compatible 2.10.x patch even though the Gemfile allows it. Replaced the check with the same `~> 2.10.1` requirement, then reran the probe and RuboCop. This changes the probe only; the application source and full-suite result are unaffected.
- Iteration 5-3 reviewed the final Gemfile range, parser and AST behavior, GFM tag boundary, inline versus block semantics, final HTML and raw comparison, plugin route, Windows probe, test scope, and changed-file diff. No remaining findings. The hosted Windows and Ruby/DB gates remain pending release checks.

## Step 6: Rule update

Updated `README.md` with the proposed 2.10.x compatibility boundary and the location of the explicit GFM tag escaping. Kept the Windows native-extension, final HTML, and unchanged-plugin-route gates for future native-gem upgrades. The 3.0.0 Windows blocker and the Active Storage Marcel 1.x constraint remain explicit so a future dependency sweep does not silently override them. Hosted CI must pass before merging this candidate.
