# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- Rails serves default traffic. The [standalone Python core](md/MIGRATION.md#standalone-python-core) supports 39 public read paths, authenticated reads, a personal dashboard and selected writes on plugin-free SQLite.
- [PostgreSQL and MySQL](md/MIGRATION.md#direct-postgresql-and-mysql-reads) support direct REST reads and opt-in writes for [projects](md/MIGRATION.md#direct-project-settings), [versions and categories](md/MIGRATION.md#direct-roadmaps-and-release-management), [issues](md/MIGRATION.md#direct-issue-pages-and-forms), [bulk actions](md/MIGRATION.md#direct-issue-actions), [dependencies and schedules](md/MIGRATION.md#direct-issue-dependencies-and-schedules), [time entries](md/MIGRATION.md#direct-time-entry-forms), [CSV imports](md/MIGRATION.md#direct-csv-imports), [saved queries](md/MIGRATION.md#direct-lists-reports-and-saved-queries), files, [user administration](md/MIGRATION.md#direct-user-directory-and-forms), groups, memberships, [roles and workflows](md/MIGRATION.md#direct-role-and-workflow-administration) and [personal settings](md/MIGRATION.md#direct-personal-account-edits). Both servers support [local sign-in](md/MIGRATION.md#direct-browser-accounts), dashboards and [browser time tracking](md/MIGRATION.md#direct-browser-time-tracking). Full data compatibility and support for 30 unchanged Ruby plugins remain unverified.
- [Scrum and Kanban](md/MIGRATION.md#direct-kanban-and-scrum), WIP limits on ordinary issue saves, Gantt improvements and selected [RedMica](https://github.com/redmica/redmica) features are available. UI modernization is in progress.
- Webhooks cover GitHub, GitLab, Bitbucket Cloud and Azure DevOps. [Scheduled Git sync](md/MIGRATION.md#schedule-approved-private-mirror-imports) needs a single-branch mirror, an existing checkpoint and a separate operator service. Missed pushes still require approval.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
