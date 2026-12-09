# CSV export formula safety plan

## Step 1: Plan

### Goal and scope

Prevent spreadsheet formula interpretation of attacker-controlled text in Redmine CSV exports. The confirmed path is an editable issue subject included in the default issue query and written through `Redmine::Export::CSV::Base#<<`. The same writer serves project, time, user, membership, role, and report exports, so the invariant belongs at that shared boundary.

Only the CSV writer's explicit row append methods (`<<`, `add_row`, and `puts`), their closest tests, and this plan are in scope. Existing stored values, imports, HTML views, and spreadsheet client settings are outside this change. Current core callers do not use Ruby CSV's automatic headers or write converters. A plugin that enables automatic headers or a write converter can bypass `Base#<<` and needs a separate security review before use; this is a conditional residual risk. The CSV may be consumed by programs as well as people; the added tab in a dangerous cell is an intentional output compatibility change that must be documented and tested.

### Proposed change

For a textual cell beginning with a formula marker (`=`, `+`, `-`, `@`, or the full-width forms), including markers after leading whitespace or control/format characters, prepend a tab and quote that cell before CSV serialization. Also treat a leading tab, carriage return, or line feed as hazardous. Snapshot every textual value into an independent base `String` before detection and output so subclass overrides cannot mutate the checked value. Perform detection on a valid UTF-8 copy and use the existing output encoding conversion for String inputs. For non-String objects, decode their `to_s` according to its declared encoding before inspection; preserve valid bytes already in the requested output encoding. Interpret ASCII-8BIT object bytes under the requested output encoding when valid, matching Ruby CSV's previous behavior. Treat arbitrary stringifiable objects, including unknown `Numeric` subclasses and `Complex`, as text so nested numeric objects cannot bypass the guard through `to_s`. Preserve exact Integer, Float, Rational, and BigDecimal output, `nil`, and ordinary CSV wire representation.

Ruby CSV 3.3 accepts `force_quotes: [column_indexes]` only when its writer is initialized. To quote only the dangerous cells of each row, maintain the writer's per-column force-quote map immediately before writing the row. Retain any caller-requested quote indexes. Fail closed if a future CSV implementation no longer exposes the expected map. Test this constrained integration against the supported Ruby series.
Keep the public `force_quotes?` return value equal to the caller's original option even when the private writer needs an empty quote-index array internally.

### Risk and verification

The tab remains in programmatic CSV imports of dangerous cells. A negative `Complex` value starts with `-` and is therefore tab-prefixed; the resulting parsed CSV value changes even when its components are ordinary numbers. Spreadsheet behavior differs by client; this is a defense aligned with OWASP's Excel guidance rather than proof of universal client behavior. The Ruby CSV writer's private quote map is an explicit maintenance dependency, guarded by tests and a fail-closed check.

Before the edit, reproduce the formula cell through the writer and test one ordinary cell. After the edit, test ASCII, full-width, whitespace/control-prefixed, embedded delimiter/quote, alternate output encoding, ordinary string, nil, numeric, and stringifiable-object cases. Run the focused writer and issue export tests, the local full package suite, syntax and style checks, and supported-Ruby probes. Hosted CI is the release gate after opening a pull request. Review the final diff and direct callers for remaining bypasses and regressions.

## Step 2: Plan review

- 2-1: Found that matching the original string directly can raise on invalid UTF-8 even though the current converter replaces invalid bytes. Added valid UTF-8 normalization to the plan.
- 2-2: Rechecked the shared writer, every direct caller, output encoding, and spreadsheet/CSV compatibility. No further findings; original plan approved for implementation.
- 2-3: Code review found that forcing quotes on every field converts parsed `nil` into an empty string, and direct/plugin callers can pass a non-String object whose `to_s` is a formula. Returned to Step 1 and revised the plan to quote only hazardous cells and guard stringifiable nonnumeric objects.
- 2-4: Reviewed the revised per-row quote-map approach, existing caller options, nil/number/encoding behavior, and the fail-closed path. No further findings; revised plan approved.
- 2-5: A fresh review reproduced a bypass through inherited `CSV#add_row` and `CSV#puts`, which are aliases of the superclass implementation. Returned to Step 1 to include these explicit row append methods.
- 2-6: Reviewed the alias override and its tests; no further findings before implementation.
- 2-7: Independent review reproduced raw formula output from a custom `Numeric` subclass. Returned to Step 1 to exempt only exact built-in numeric classes from text inspection.
- 2-8: Reviewed built-in Integer, Float, Rational, Complex, and BigDecimal formatting and the unknown-Numeric fallback. No further findings before implementation.
- 2-9: Independent re-review reproduced a formula inside an exact `Complex` value whose real part is a custom `Numeric`. Returned to Step 1 and removed `Complex` from the exemption; negative ordinary `Complex` values intentionally receive the tab prefix.
- 2-10: Reviewed exact Integer, Float, Rational, and BigDecimal classes, including immutability and representation, and the `Complex` text path. No further findings before implementation.
- 2-11: Independent review found that injecting the internal empty quote-index array changed `force_quotes?` from false to a truthy array for default callers. Returned to Step 1 to preserve the caller-visible option.
- 2-12: Independent review reproduced corruption of a non-String object's declared Windows-31J text. Returned to Step 1 to decode by the object's declared encoding and preserve valid original bytes when already in the target encoding.
- 2-13: Reviewed default, false, nil, true, and array quote-option return values; declared Windows-31J and ASCII-8BIT object bytes; invalid-byte replacement; formula detection after decoding. No further findings before implementation.
- 2-14: Independent re-review reproduced a check/output mismatch when a non-String object returns a String subclass whose overridden `encode` mutates its own bytes. Returned to Step 1 to snapshot all textual inputs as base Strings before checking and emitting them.
- 2-15: Reviewed direct String subclasses, non-String `to_s` subclasses, declared encoding preservation, and the independent snapshot lifetime. No further findings before implementation.

## Step 3: Implementation

Updated the shared CSV writer to prefix and selectively quote hazardous textual cells. Textual input is snapshotted as a base String before checking and emitting it. Arbitrary objects, including unknown `Numeric` subclasses and `Complex`, are stringified once through the same guard; exact Integer, Float, Rational, and BigDecimal values retain their existing formatting. Non-String object text is decoded according to its declared encoding and valid target-encoding bytes are preserved. A row-specific quote index map preserves ordinary CSV bytes, nil fields, caller-requested forced quotes, and the public `force_quotes?` return value. Rebound the inherited `add_row` and `puts` aliases to the guarded writer method. Added writer and issue-export regression tests.

## Step 4: Verification

The pre-edit writer reproduced an unquoted `=1+1` cell while preserving an ordinary control cell. After the final edit:

- Ruby 3.3.14, sqlite3: the latest local full `bin/rails test` run exercised 6,239 tests and 32,818 assertions with zero failures, one unrelated ImageMagick Gantt PNG error, and 37 optional skips. That Gantt test passed in isolation (one test, two assertions). An earlier full run before the last compatibility refinements passed; hosted CI is the final full-suite release gate.
- The latest scoped writer and issue-controller run passed 504 tests and 3,106 assertions with zero failures or errors and three optional skips.
- Ruby 3.3.14: `bundle exec rubocop --parallel` passed 1,132 files; `bin/rails test:autoload` passed; `ruby -c` passed for changed Ruby files.
- Ruby 3.3.14, 3.4.13, and 4.0.10 with CSV 3.3.7: standalone writer probes confirmed the per-row private quote map is a `Hash`, hazardous and ordinary rows, nil preservation, explicit quote-index behavior, public writer aliases, unknown-Numeric formula guarding, caller-visible quote options, and non-String text encoding.
- The focused writer and issue export tests passed. `git diff --check` passed. Hosted CI remains the PR release gate.

## Step 5: Code review

- 5-1: Found redundant UTF-8 normalization on UTF-8 output. Reduced it to one normalization; reran affected tests and lint.
- 5-2: Found that quoting every field changes parsed nil to empty string and that a plugin can pass a stringifiable formula object. Returned to Steps 1 and 2, then implemented selective per-row quoting and object coverage. The full suite and lint were rerun.
- 5-3: Found that inherited `add_row` and `puts` aliases bypass the overridden `<<`; reproduced the raw formula output and returned to Steps 1 and 2.
- 5-4: Rechecked direct core callers, all explicit row append methods, multi-row quote resets, caller options, alternate encodings, malicious prefixes, normal data, and the fail-closed path. No remaining findings within the confirmed row-append boundary.
- 5-5: Independent review found that a custom `Numeric` subclass with formula-producing `to_s` bypassed the broad numeric exemption. Returned to Steps 1 and 2; restricted exemption to exact built-in classes and added a regression test.
- 5-6: Independent re-review found an exact `Complex` containing a custom numeric real part could still emit a formula. Returned to Steps 1 and 2; removed `Complex` from the exemption and added malicious and ordinary negative regression cases.
- 5-7: Independent re-review found a caller-visible `force_quotes?` regression from internal selective quoting. Returned to Steps 1 and 2; restored the original public option value.
- 5-8: Independent re-review found non-String `to_s` values with declared Windows-31J encoding were corrupted. Returned to Steps 1 and 2; decode them by declared encoding and preserve valid target bytes.
- 5-9: Independent re-review found a non-String object's `to_s` could return a mutating String subclass, causing the checked UTF-8 value to differ from the emitted value. Returned to Steps 1 and 2; snapshot every text value as a base String.
- 5-10: A fresh independent read-only review reran the prior mutable-String, Numeric/Complex, writer-alias, CP932, quote-option, nil, and ordinary-input cases. No confirmed findings remain within the explicit row-append boundary. Automatic headers, write converters, and spreadsheet-client differences remain documented residual limits.

## Step 6: Rule update

Maintainer rule: every explicit Redmine CSV row append method (`<<`, `add_row`, and `puts`) must route through `Redmine::Export::CSV::Base#<<`. A future CSV gem update must preserve or deliberately replace the tested per-row force-quote integration; never fall back to emitting an unquoted formula cell. Snapshot textual values as independent base Strings before both prefix inspection and output. Keep ordinary and nil CSV semantics, the public `force_quotes?` option, and valid non-String object encoding unchanged. Exempt only exact Integer, Float, Rational, and BigDecimal values from formula inspection; arbitrary `Numeric` subclasses can override `to_s`, and `Complex` can embed them. Retest formula-like strings and stringifiable objects on every supported Ruby series. This rule is recorded here because `CLAUDE.md` and `docs/` are excluded from the public repository.

The mitigation follows the [OWASP CSV Injection guidance](https://community.owasp.org/attacks/CSV_Injection/). It is stronger for Microsoft Excel than an apostrophe-only prefix, but no CSV escaping strategy is universal across spreadsheet clients and programmatic consumers.

## Public delivery workflow

### Step 1: Delivery plan

Rebase the reviewed CSV fix onto the verified clean-history public `main` after the preceding Python issue route pull request. Preserve the four-file scope, English source/plan/PR text, and the ban on `docs/` and `CLAUDE.md`. Verify parentage, forbidden paths, the shared CSV writer and issue export tests, Ruby style, patch integrity, and changed-content secret scanning before pushing. Open an English pull request; required hosted CI is the merge gate. Merge and post-merge verification are owned by the coordinating maintainer.

Risks are a conflict with intervening changes, stale strict checks, and accidentally importing private history. Resolve conflicts within the reviewed scope and repeat validation; stop before pushing if the branch ancestry or path guard is wrong.

### Step 2: Delivery plan review

- 2-1: Checked current public main, reviewed commit ancestry, branch protection, scope, and the forbidden-path policy. No findings; delivery plan approved.

### Step 3: Rebase and package

Fetched public `main` at `ffd32e9274a8fee355eb9873fef172fb609f31f8` and rebased the single reviewed CSV fix commit onto it without conflicts. The branch remains one commit ahead of public main; only the four planned files differ. Restored this delivery addendum after the rebase.

### Step 4: Rebased verification

On the rebased branch, the focused CSV writer and issues controller tests passed with 504 runs, 3,106 assertions, zero failures, zero errors, and three optional skips. Ruby syntax checks passed for all three changed Ruby files. RuboCop inspected 1,133 files with zero offenses. The tracked public path guard, four-file diff scope, one-commit ancestry check, `git diff --check`, and changed-content Gitleaks scan all passed. The previous local full-suite run and its isolated Gantt ImageMagick retry remain recorded above; required hosted CI will gate merging this rebased change.

### Step 5: Delivery diff review

Reviewed the rebased diff and delivery addendum against the reviewed local fix. The source and regression tests are unchanged by the conflict-free rebase; the independent source review above ended with zero confirmed findings. The rebased branch contains only the four planned files, no tracked `docs/` or `CLAUDE.md`, and no private-history commits. No delivery findings remain. Automatic headers, write converters, and spreadsheet-client differences retain the documented residual limits.

### Step 6: Delivery rule update

Before pushing any public CSV security fix, rebase onto current public `main`, verify a single intended source commit and the tracked-path guard, scan the complete branch diff for secrets, and repeat the focused writer and issue-export tests. Keep `docs/` and `CLAUDE.md` out of public branches. English pull requests must include the quoted-tab data compatibility cost and conditional plugin-specific header/converter limits. Merge only after the required hosted checks pass.
