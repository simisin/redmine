# Python Gantt Window Shadow Plan

## Step 1: Plan

Goal: reproduce the bounded month window and previous/next navigation values from `Redmine::Helpers::Gantt` in a pure Python comparator. This prepares one internal calculation for a later Python Gantt route; Rails continues to own authentication, plugins, queries, HTML, PDF, PNG, and user preferences.

Scope: accept explicit integer `year`, `month`, `months`, and `zoom` values only. Admit years 1585 through 9997, months 1 through 12, durations 1 through 24 months, and zoom 1 through 4. This range keeps adjacent navigation after Ruby's Gregorian cutover and within Python's date range. Return `date_from`, inclusive `date_to`, and previous/next year, month, months, and zoom values. Do not accept defaults, project IDs, user objects, arbitrary Ruby coercions, settings, or response data. No route, database, or file access is added.

Files: add `tools/python_gantt_window_shadow.py`, `python_tests/test_python_gantt_window_shadow.py`, `test/unit/lib/redmine/helpers/python_gantt_window_shadow_test.rb`, this plan, and a concise rule in `md/MIGRATION.md`. Do not create `docs/` or `CLAUDE.md`.

Risks: `Date#>>` and `Date#<<` shift the first day of a month; `date_to` is the last day of the final month. Year rollover, leap years, and the year boundaries need explicit checks. Rails may allow settings beyond this profile, so unsupported inputs must fail closed and remain on Rails. A matching internal value does not imply an HTTP route, plugin, or authorization migration.

Validation: compare Python with the actual Rails Gantt helper for leap years, year rollover, 1 and 24 month windows, all 12 start months, and every zoom value in the admitted range. Exercise malformed values and boundary rejection in Python. Run focused Python and Rails tests, Python compilation, Ruby syntax and RuboCop, whitespace and scoped secret scans. Review the final diff for correctness, scope, and clarity.

## Step 2: Plan review

Iteration 2-1 found that a current year of 1583 with a 24-month previous step enters Ruby's pre-Gregorian calendar, and a current year of 9998 with a 24-month next step exceeds Python's date range. The admitted years are now 1585 through 9997. Review 2-2 found no remaining scope or test gaps; implementation may begin.

## Step 3: Implementation

Added a pure Python month-start shift and a bounded `gantt_window` projection. The function returns ISO month bounds and the month/year/zoom/duration values for adjacent navigation. Unsupported types, booleans, years, months, durations, and zooms raise `GanttWindowUnavailable`. Python tests cover leap February, a 24-month rollover, edge years, and fail-closed inputs. A Rails oracle test compares 243 explicit cases against `Redmine::Helpers::Gantt.new` and its real previous/next parameters. No HTTP route, renderer, query, database accessor, or plugin hook changed.

## Step 4: Validation

The focused Python suite passed 4 tests, and `py_compile` passed. The Rails oracle passed 1 test, 2 assertions, and all 243 embedded cases on Ruby 3.3.14 with an isolated SQLite copy. Ruby syntax passed. The first RuboCop run found four offenses in the new test's array construction; Step 3 resumed and extracted a frozen duration constant and used `push`. The repeated Rails oracle and RuboCop run passed with zero errors or offenses. A scoped Gitleaks scan of only the four new files found zero leaks. The ignored local SQLite, schema, and configuration files are not part of the change.

## Step 5: Code review

5-1: Reviewed the complete diff for month arithmetic, leap February, inclusive end date, all admitted zoom and duration values, type rejection including booleans, absence of I/O and route changes, and the Rails oracle's use of actual Gantt initialization and navigation methods. The 1585–9997 profile keeps every tested previous and next first-of-month date in the common Gregorian range. The comparison intentionally excludes the Rails project object and controller/action keys. No remaining correctness, scope, readability, or security findings.

## Step 6: Rule update

Added a Gantt window shadow rule to `md/MIGRATION.md`. It records the admitted input profile and keeps user preferences, Rails query/authorization and plugin behavior, and the HTML/PDF/PNG renderers on the existing path until separate differential evidence exists.
