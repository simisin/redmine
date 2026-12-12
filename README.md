# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- **Core:** Ruby on Rails remains the main application. A Python front controller forwards traffic to Rails. Selected JSON ownership pilots are off by default, SQLite-only, plugin-free, and require Rails authorization. The Ruby host remains necessary for unchanged plugin routes and hooks. Full Python feature and data parity and compatibility with the selected 30 unchanged Ruby plugins are not certified.
- **Project work:** Scrum and Kanban, WIP limits on ordinary issue saves, Gantt improvements, and selected [RedMica](https://github.com/redmica/redmica) features are available. Direct SQL and unverified plugin writes remain outside the WIP guard. UI modernization remains incomplete.
- **Git hosts:** Authenticated webhooks cover GitHub, GitLab Cloud, Bitbucket Cloud, and Azure DevOps. Opt-in signed-push fetch and Changeset import process one delivery at a time after a single-branch mirror and matching checkpoint are bootstrapped; they require a separately configured mirror-operator service and scheduler. PR/MR snapshots and Issue links are nonauthoritative and do not change Issue status. Missed-webhook reconciliation remains unfinished.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
