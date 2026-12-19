# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- The [standalone Python core](md/MIGRATION.md#standalone-python-core) serves 39 public JSON/XML read paths and [optional authenticated reads](md/MIGRATION.md#authenticated-account-reads) for accounts, projects, issues, time entries, queries, member directories, [catalogs and the administrator user list](md/MIGRATION.md#authenticated-catalogs-and-user-list), [project content](md/MIGRATION.md#authenticated-project-content) and [search](md/MIGRATION.md#authenticated-search) on plugin-free SQLite. Rails handles default traffic. Full data compatibility and support for 30 unchanged Ruby plugins remain unverified.
- **Project work:** Scrum and Kanban, WIP limits on ordinary issue saves, Gantt improvements, and selected [RedMica](https://github.com/redmica/redmica) features are available. Direct SQL and unverified plugin writes remain outside the WIP guard. UI modernization remains incomplete.
- **Git hosts:** Authenticated webhooks cover GitHub, GitLab Cloud, Bitbucket Cloud, Azure DevOps, and bound GitLab Self-Managed instances. An opt-in manual fetch can advance a public GitLab Self-Managed single-branch mirror to a verified expected commit; private and automatic fetch remain cloud-only. Automated signed-push import requires a matching checkpoint, operator service, and scheduler. Bounded PR/MR audits remain nonauthoritative. Full missed-webhook synchronization remains unfinished.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
