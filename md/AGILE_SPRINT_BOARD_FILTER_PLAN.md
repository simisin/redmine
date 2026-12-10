# Kanban sprint filter plan

## Step 1 — Plan

Goal: let a user with `view_issues` inspect a project's read-only Kanban board for all visible issues, issues without a sprint, or issues assigned to one sprint in that project. This connects the existing Scrum assignment model to the existing board without changing either model's stored data or issue workflow.

Scope:

- Add a GET-only sprint selector to the existing project board route. An absent or empty `sprint` parameter means all issues; `unassigned` means no assignment to this project's sprints; a decimal ID selects an existing sprint in the route project, including closed sprints. Reject structured, malformed, and foreign-project values with 404.
- Keep the project and `Issue.visible(User.current)` scopes before applying the filter. The displayed card cap remains 100. Show when a status has more filtered issues than displayed cards.
- Keep advisory WIP limits tied to **all visible project issues**, regardless of the selected sprint. In a filtered view, label the displayed status count and project WIP count separately.
- Add English and Japanese interface labels and modest responsive styling. Update the root README with the precise capability and limit.

Out of scope: issue mutations, drag and drop, sprint lifecycle changes, new database tables, route or permission registrations, hard WIP enforcement, Python gateway changes, and a full UI redesign.

Files: `app/controllers/issue_boards_controller.rb`, `app/views/issue_boards/show.html.erb`, `app/assets/stylesheets/issue_board.css`, `config/locales/en.yml`, `config/locales/ja.yml`, `test/functional/issue_boards_controller_test.rb`, `test/system/issue_boards_test.rb`, `README.md`, and this plan.

Risks and controls: validate the selector before a database lookup; scope sprint IDs by project; derive card and count queries from the existing visible issue relation; preserve project-wide WIP semantics; escape sprint names through Rails helpers; bound rendered cards; and test malformed input, another project's sprint, private issues, and sample overflow.

Verification: focused Rails controller tests, locale YAML parse, Ruby syntax, CSS lint, relevant existing Scrum tests, and direct controller HTML assertions. Review the diff for security, correctness, query cost, accessibility, and plugin compatibility; repeat until no findings remain. Run a scoped secret scan before commit.

## Step 2 — Plan review

Iteration 2-1: reviewed permission inheritance, foreign-project IDs, structured parameters, private-issue counts, project-wide WIP semantics, bounded rendering, accessibility, and plugin/route impact. No findings remain. The plan is approved for implementation.

Iteration 2-2: added an actual browser interaction test to the file inventory when the verification plan required UI behavior beyond rendered controller HTML. The test introduces no production surface. Rechecked the same risk set; no findings remain.

## Step 3 — Implementation

Implemented the GET selector, project-scoped sprint lookup, visibility-preserving issue queries, distinct project WIP and filtered status counts, sample notices, responsive filter styling, locale labels, controller and browser regression tests, and the README capability statement. No new route, write endpoint, or database migration was added.

## Step 4 — Verification

Ruby 3.3.14 SQLite test database migrated successfully. Board controller tests passed (16 runs, 76 assertions); adjacent backlog, sprint lifecycle, and assignment controller tests passed (57 runs, 212 assertions). The Chrome system test selected a sprint and then unassigned work through the actual form (1 run, 11 assertions). After the review fix, the board controller and Chrome test passed again with the same counts. Ruby syntax, both locale YAML files, Stylelint on the changed CSS, RuboCop on the changed Ruby files, and `git diff --check` passed. PostgreSQL/MySQL and hosted CI remain for the PR.

## Step 5 — Code review

Iteration 5-1: found a redundant grouped count query on the unfiltered default board. Reused the project-wide visible count for that case. Re-ran the controller and Chrome tests successfully.

Iteration 5-2: reviewed project/issue visibility, malformed and foreign selectors, SQL subquery scope, advisory WIP semantics, bounded rendering, output escaping, keyboard/form labels, responsiveness, query cost, route and plugin compatibility, and the final diff. No findings remain.

## Step 6 — Rule update

Maintainer rule: board filters must start from `@project.issues.visible(User.current)`, and a selected sprint must come from the route project. Keep advisory WIP counts based on all visible project issues even when the displayed cards are filtered. Keep the 100-card cap and distinguish a truly empty status from cards outside the sample. This rule is recorded here because `CLAUDE.md` and `docs/` must not be published; the README states the user-visible limit.

## Base refresh after the Git-host synchronization merge

- Step 1: Rebase this board-only change onto the merged Git-host synchronization branch while retaining both the new sprint-filter status and the new four-host push-sync status in the root README. No board behavior or database schema change is planned.
- Step 2: Reviewed the current README conflict and the scoped diff. Only the current-status paragraph conflicts; both statements can be preserved. Remaining plan findings: 0.
- Step 3: Resolved the README conflict, retained the merged Git-host text, and rebased the existing board commit onto the new `main`.
- Step 4: Migrated the local SQLite test database for the newly merged Git-host migrations. The board controller passed 16 tests and 76 assertions; the Chrome system interaction passed one test and 11 assertions. Diff and conflict-marker checks passed.
- Step 5: Reviewed the rebased diff for lost board, host, or RedMica status text and for unintended file changes. Remaining code review findings: 0.
- Step 6: The README now records both the sprint filter and the verified multi-host push capability. Keep this combined status accurate when future feature branches touch the same paragraph.
