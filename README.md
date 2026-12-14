# Redmine Python migration

This GPL-2.0-or-later derivative uses [official Redmine 7.0.4](https://www.redmine.org/projects/redmine/wiki/Download) as its reference. The upstream [README](README.rdoc) and [license](LICENSE.txt) remain available.

## Current status

- **Core:** Rails remains authoritative. Python serves selected JSON/XML routes only after Rails approval; these pilots are off by default and require SQLite without plugins. Guarded `/projects.xml` and `/projects/:id.xml` pilots cover at most 25 anonymous public projects and one anonymous public root project, respectively. Ruby remains necessary for unchanged plugins. Full Python/data parity and compatibility with 30 unchanged plugins, including marker-aware behavior, are unverified.
- **Project work:** Scrum and Kanban, WIP limits on ordinary issue saves, Gantt improvements, and selected [RedMica](https://github.com/redmica/redmica) features are available. Direct SQL and unverified plugin writes remain outside the WIP guard. UI modernization remains incomplete.
- **Git hosts:** Authenticated webhooks cover GitHub, GitLab Cloud, Bitbucket Cloud, and Azure DevOps. Opt-in signed-push import requires a bootstrapped single-branch mirror, matching checkpoint, operator service, and scheduler. Bounded PR/MR audits flag possible missed events; snapshots and Issue links remain nonauthoritative and do not change Issue status. Full missed-webhook synchronization remains unfinished.

## Development

Run Python tests with `python3 -m unittest discover -s python_tests -p 'test_*.py'`; Rails tests are in `test/`. Keep `README.md` at the root and other Markdown directly in `md/`. Public source excludes `docs/` and `CLAUDE.md`.

## Details

- [Migration and Git-host integration](md/MIGRATION.md)
- [Python front controller](md/PYTHON_FRONT_CONTROLLER.md)
- [Ruby plugin compatibility and evidence](md/PLUGIN_COMPATIBILITY.md)
- [Current operational requirements](md/OPERATIONS.md)
