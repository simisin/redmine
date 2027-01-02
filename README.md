# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- The [standalone Python core](md/MIGRATION.md#standalone-python-core) supports 39 public read paths, authenticated reads, a personal dashboard and selected writes on plugin-free SQLite.
- [PostgreSQL and MySQL](md/MIGRATION.md#direct-postgresql-and-mysql-reads) support REST reads and selected writes, including project administration and CSV imports. Optional [local sign-in](md/MIGRATION.md#direct-browser-accounts) enables dashboards, [projects](md/MIGRATION.md#direct-browser-projects), [issues](md/MIGRATION.md#direct-browser-issues), [time tracking](md/MIGRATION.md#direct-browser-time-tracking), [project files](md/MIGRATION.md#direct-project-and-release-files), [Wiki](md/MIGRATION.md#direct-wiki), [news, documents and forums](md/MIGRATION.md#direct-news-documents-and-forums), [search and Git history](md/MIGRATION.md#direct-search-and-git-history).
- The [protected HTTPS service](md/PYTHON_FRONT_CONTROLLER.md#direct-reference-reads) serves 40 JSON/XML representations directly from SQLite WAL, including projects, memberships, issues, relations, time entries and saved queries for anonymous visitors and eligible API keys. Standard installations and plugins still use Rails.
- Full data compatibility and support for 30 unchanged Ruby plugins remain unverified.
- [Scrum and Kanban](md/MIGRATION.md#direct-kanban-and-scrum), WIP limits on ordinary issue saves, Gantt improvements and selected [RedMica](https://github.com/redmica/redmica) features are available. UI modernization is in progress.
- Webhooks cover GitHub, GitLab, Bitbucket Cloud and Azure DevOps. Optional [missed push checks](md/MIGRATION.md#schedule-missed-push-checks) can request independent approval for [scheduled imports](md/MIGRATION.md#schedule-approved-private-mirror-imports) on a single branch with an existing checkpoint.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`, or split them over all cores with `python3 tools/run_python_tests.py`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
