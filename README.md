# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- The [standalone Python core](md/MIGRATION.md#standalone-python-core) supports 39 public read paths, authenticated reads and opt-in changes to [watchers](md/MIGRATION.md#issue-watcher-writes), [issue categories](md/MIGRATION.md#issue-category-writes) and [versions](md/MIGRATION.md#project-version-writes) on plugin-free SQLite. Rails serves default traffic. Full data compatibility and support for 30 unchanged Ruby plugins remain unverified.
- Scrum, Kanban, WIP limits on ordinary issue saves, Gantt improvements and selected [RedMica](https://github.com/redmica/redmica) features are available. UI modernization is in progress.
- Webhooks cover GitHub, GitLab, Bitbucket Cloud and Azure DevOps. [Git synchronization](md/MIGRATION.md) still has limits on private mirrors, automatic fetch and missed events.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
