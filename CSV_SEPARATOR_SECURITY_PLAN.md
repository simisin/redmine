# CSV separator security fix

## Step 1: Plan

### Requirement, goal, and scope

Prevent an HTTP `field_separator` parameter from creating a spreadsheet formula at the start of a physical CSV row. The confirmed path is `QueriesHelper#query_to_csv` into `Redmine::Export::CSV::Base.generate`, which passes the parameter directly to Ruby CSV as `col_sep`. The existing cell formula guard cannot inspect bytes inserted by the CSV writer between cells.

Normalize separators at the shared CSV generator. Accept the single-character comma and semicolon offered by the export form and the period used by the Romanian locale. For a missing or invalid value, use the localized default if it is in that same set; otherwise use comma. Reject non-String values before comparison and return a static safe separator rather than the caller's mutable object. Keep the public CSV API and ordinary output unchanged for valid selections. Existing `Base.new` callers supplying raw `col_sep`, Ruby CSV automatic headers, write converters, and plugin-specific export implementations are outside this generator change; assess them during code review and record any residual risk.

Change `lib/redmine/export/csv.rb`, its unit tests, the real issue CSV export functional tests, and this English root plan. No `docs/` or `CLAUDE.md` path may be committed. Do not modify the immutable security scan checkout.

### Risk and verification

Invalid custom separators previously reached Ruby CSV and will now fall back to the locale's safe default. A plugin relying on arbitrary separators through `Redmine::Export::CSV.generate` will need to use a supported separator or adapt its export. A locale translation outside the allowed set will fall back to comma. Existing comma, semicolon, period, and encoding behavior must remain unchanged.

Before editing, reproduce a physical formula row from a malicious separator. Add focused unit regressions for newline/formula and non-String separators, supported delimiter choices, and an unsafe localized default. Add a functional issue export test that sends the malicious GET value, checks the response still succeeds, parses it as rows, and confirms no formula row is produced. Run focused Rails tests, Ruby syntax and RuboCop, the public source path guard, a changed-file secret scan, and a diff/code review. Hosted CI remains the final merge gate.

## Step 2: Plan review

- 2-1: Confirmed the newline/formula separator produces a separate formula-starting physical row in Ruby CSV. Reviewed all direct core generator callers and the export form's offered values. Confirmed that the localized period must remain supported and that a raw caller String must not be retained after validation. No remaining plan findings; approved for implementation.

## Step 3: Implementation

Added a three-value allowlist in the shared CSV generator and return only a fixed separator after validating the exact String input type. Invalid request values use a validated localized default, with comma as the final fallback. Added generator tests for every supported value, malicious/malformed values, and an unsafe localized default. Added a real issue CSV request regression that verifies the malicious delimiter cannot create a formula-starting physical row.

## Step 4: Verification

- The first focused run revealed three test harness mistakes: the French locale defaults to ISO-8859-1, this test suite uses Mocha `stubs` rather than `stub`, and its negative regex assertion is `assert_no_match`. Returned to Step 3, corrected the tests, and restarted verification.
- The CSV generator tests passed: 22 runs, 50 assertions, zero failures/errors/skips. The issue controller tests passed: 486 runs, 3,076 assertions, zero failures/errors, and three existing optional skips. The functional regression sends the malicious value through the real CSV endpoint.
- RuboCop inspected 1,133 files with zero offenses. All three changed Ruby files passed `ruby -c`, and `git diff --check` passed.
- The tracked public source path guard passed. Gitleaks scanned all four changed files with zero leaks. Hosted CI is still required before merge.

## Step 5: Code review

- 5-1: Reviewed the shared generator, each direct core caller, locale values, String type handling, fallback order, mutable input isolation, real endpoint response, and the staged four-file diff. A separate maintainer independently reviewed the same change and reported zero findings. Direct `Base.new` construction and plugin-specific CSV writers remain conditional residual paths requiring their own review if they accept untrusted separators. No confirmed findings remain within this change's scope.

## Step 6: Rule update

Maintainer rule: never pass request-controlled CSV delimiters directly as Ruby CSV `col_sep`. Keep the shared export generator's accepted separator set aligned with the export form and all locale defaults. Review any new separator for physical-row formula injection, including newline and control-character cases, and add a real HTTP export regression before accepting it. Review plugin-specific writers separately if they accept untrusted separator values. This rule is recorded here because the public repository excludes `CLAUDE.md` and `docs/`.
