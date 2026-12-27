# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- Rails serves default traffic. The [standalone Python core](md/MIGRATION.md#standalone-python-core) supports 39 public read paths, authenticated reads, a [personal dashboard](md/MIGRATION.md#personal-dashboard), selected writes, file transfers and [notifications](md/MIGRATION.md#news-and-document-notifications) on plugin-free SQLite. [Direct PostgreSQL and MySQL access](md/MIGRATION.md#direct-postgresql-and-mysql-reads) supports REST reads, opt-in project and issue saves, [issue copies and deletion](md/MIGRATION.md#direct-issue-copies-and-deletions), [user administration](md/MIGRATION.md#direct-user-administration), [groups and memberships](md/MIGRATION.md#direct-group-and-membership-writes), [time tracking and file transfers](md/MIGRATION.md#direct-time-entries-and-file-transfers). Full data compatibility and support for 30 unchanged Ruby plugins remain unverified.
- Scrum, Kanban, WIP limits on ordinary issue saves, Gantt improvements and selected [RedMica](https://github.com/redmica/redmica) features are available. UI modernization is in progress.
- Webhooks cover GitHub, GitLab, Bitbucket Cloud and Azure DevOps. [Scheduled Git sync](md/MIGRATION.md#schedule-approved-private-mirror-imports) needs a single-branch mirror, an existing checkpoint and a separate operator service. Missed pushes still require approval.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
