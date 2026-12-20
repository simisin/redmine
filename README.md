# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- The [standalone Python core](md/MIGRATION.md#standalone-python-core) supports 39 public read paths, authenticated reads and opt-in writes for [projects](md/MIGRATION.md#project-writes), memberships, groups, watchers, issue relations, categories, versions, time entries, [news and documents](md/MIGRATION.md#news-and-document-writes), [project files](md/MIGRATION.md#project-file-creation), and [attachments](md/MIGRATION.md#binary-uploads-and-attachment-writes) on plugin-free SQLite. [Authenticated downloads](md/MIGRATION.md#authenticated-attachment-downloads) are optional. Rails serves default traffic. Full data compatibility and support for 30 unchanged Ruby plugins remain unverified.
- Scrum, Kanban, WIP limits on ordinary issue saves, Gantt improvements and selected [RedMica](https://github.com/redmica/redmica) features are available. UI modernization is in progress.
- Webhooks cover GitHub, GitLab, Bitbucket Cloud and Azure DevOps. [Git synchronization](md/MIGRATION.md) still has limits on private mirrors, automatic fetch and missed events.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
