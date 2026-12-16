# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- **Core:** Rails serves every public route. Private Python owner promotion is available only in test fixtures until trusted admission is implemented. The front still supports Rails-first comparisons, and Ruby remains necessary for unchanged plugins. Full Python/data parity and compatibility with 30 unchanged plugins, including marker-aware behavior, are unverified.
- **Project work:** Scrum and Kanban, WIP limits on ordinary issue saves, Gantt improvements, and selected [RedMica](https://github.com/redmica/redmica) features are available. Direct SQL and unverified plugin writes remain outside the WIP guard. UI modernization remains incomplete.
- **Git hosts:** Authenticated webhooks cover GitHub, GitLab Cloud, Bitbucket Cloud, Azure DevOps, and bound GitLab Self-Managed instances. An opt-in manual fetch can advance a public GitLab Self-Managed single-branch mirror to a verified expected commit; private and automatic fetch remain cloud-only. Automated signed-push import requires a matching checkpoint, operator service, and scheduler. Bounded PR/MR audits remain nonauthoritative. Full missed-webhook synchronization remains unfinished.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
