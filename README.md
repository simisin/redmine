# Redmine Python rewrite

This repository uses the [official Redmine 7.0.4 release](https://www.redmine.org/projects/redmine/wiki/Download) as the reference for a Python implementation with complete feature, data, and Ruby plugin compatibility.

**Current status:** The executable application remains the upstream Ruby implementation with local security and dependency changes. Python provides a static source inventory and private, read-only project, issue, and issue status comparisons. The Ruby UI has a bounded Kanban board with a read-only sprint filter and project-wide WIP limits enforced for ordinary issue saves, a Scrum backlog and audited sprint lifecycle, and Gantt usability improvements. The Gantt column controls and Documents XML/JSON API adapt features of [RedMica](https://github.com/redmica/redmica). A direct-TLS gateway can authenticate Git-host webhooks and store bounded receipts for GitHub, GitLab, Bitbucket Cloud, and Azure DevOps. Opt-in push workers can import verified changesets from a one-branch operator mirror for these hosts under the constraints in [MIGRATION.md](MIGRATION.md). Full Python feature and data parity, unchanged Ruby plugin compatibility, a complete UI redesign, database-level WIP enforcement for direct SQL and unverified plugins, velocity metrics, missed-event reconciliation, and complete Git-host or issue synchronization remain open work.

The opt-in [Python front controller](PYTHON_FRONT_CONTROLLER.md) forwards HTTP and WebSocket traffic to a private Rails process. Guarded, read-only project, issue, and issue status JSON candidates can run after Rails authorization when independently enabled on SQLite, but Python sends their bytes only if they are byte-for-byte identical to Rails. It owns no Redmine business routes; every route remains Ruby-owned until differential compatibility gates pass.

Kanban WIP enforcement checks all issues in the destination project and status for ordinary issue saves, including private issues. Guarded writes in PostgreSQL transactions using an isolation level other than `READ COMMITTED` fail closed because an older snapshot could miss a newly created limit. Direct SQL and plugins that change destinations inside save callbacks still require separate enforcement and verification.

When changing WIP enforcement, acquire the project lock before current limit and issue reads, keep the savepoint around issue callbacks and the final capacity check, and verify nested duplicate saves, mail watchers, PostgreSQL isolation, and MySQL repeatable-read concurrency.

Project and issue shadow parity tests are configured for SQLite, PostgreSQL, and MySQL. SQLite uses a private serialized snapshot; the other adapters export only the authorized record's selected columns to a private, single-row snapshot before Python compares it with the Rails API response. The Python comparison process receives no Rails database environment variables. This is a narrow data and serialization comparison, not a native Python PostgreSQL/MySQL driver, a Python-owned route, or proof of Ruby plugin compatibility.

The secure `css_parser` release requires Ruby 3.3 or later. This derivative supports **Ruby 3.3.14+, 3.4.13+, or 4.0.10+**; earlier patches in those series have known Ruby runtime vulnerabilities. This differs from upstream Redmine 7.0, which also supports Ruby 3.2.

The minimum `sanitize` version is 7.0.4. Commonmarker remains on the 2.8.x line: the 3.0.0 Windows UCRT binary fails to load, and the attempted source build also failed in Windows CI ([compatibility record](COMMONMARKER_3_COMPAT_PLAN.md)). Native-gem upgrades must pass a Windows extension load and render check, final HTML comparisons including unsafe HTML, and a pinned unchanged plugin route before adoption. Rails Active Storage currently requires Marcel 1.x; that major upgrade remains pending compatibility validation.

The reference archive SHA-256 is `0dbe5ecee80f68df2719e4c46f8cc956000c158ef609e56cde408eddeee533a5`. The original [README.rdoc](README.rdoc), [LICENSE.txt](LICENSE.txt), and [GPL version 2 text](doc/COPYING) are preserved. Like upstream Redmine, derivative code is licensed under **GPL-2.0-or-later**.

Regenerate the inventory and run the Python tests:

```sh
python3 tools/redmine_inventory.py --output /tmp/redmine-source-inventory.json
python3 -m unittest discover -s tests -p 'test_*.py'
```

Private 30-plugin smoke evidence can be checked without publishing the ignored `docs/` files or third-party sources:

```sh
python3 tools/plugin_evidence_gate.py \
  --manifest /private/PLUGIN_CANDIDATES_30.json \
  --results /private/PLUGIN_SMOKE_RESULTS.json \
  --log-root /private/work
```

The command verifies pinned identities, stage outcomes, and every recorded log digest. A recorded confirmed security finding must be explicitly marked `exclude`; any other selection is rejected. This checks metadata consistency, not the authenticity of the results document or repair of third-party code. It exits with status 2 when the smoke baseline differs from the current checkout. Even a valid, current smoke run reports `full_compatibility_certified: false`; route, write, hook, database, combined-plugin, and Python-path behavior still require separate proof.

The Git-host gateway requires direct TLS, a private Puma Unix socket, and a shared private key. Run `python3 tools/git_host_ingress_gateway.py --help` for the pinned dependencies and required settings. Receipts alone do not change repository or issue data; only separately enabled push connections import changesets. First sync activation requires a fresh repository with no Changesets. A deleted connection can be replaced while the repository is still empty; after the first import, replacement requires its verified checkpoint and matching Changeset. The mirror updater and worker must share the mirror-directory lock and must reject replacement refs, grafts, and shallow history. Existing receipt-only connections cannot be promoted to sync, including through validation-skipping saves.

For an administrator-bound sync connection, selected verified GitHub, GitLab, Bitbucket Cloud, and Azure DevOps pull or merge request state events create a minimal change-request event journal. A project manager can read the newest 100 events with `GET /projects/<project_id>/git_host_connections/<numeric_connection_id>/change_requests`, using the same direct-TLS gateway and header API key as connection management. Each JSON event contains its number, title, state, action, canonical HTTPS URL, and event time; descriptions, author details, and webhook bodies are not stored. This is an event history ordered by receipt, not a current-state mirror: missed or out-of-order events are not reconciled, and no Redmine issue is changed.

GitLab sync binds a numeric project ID to a canonical HTTPS instance host and requires a signed `Push Hook` with matching project identity. Signing tokens and the required delivery headers are available in GitLab 19.0 or later; older webhook versions cannot authenticate to this gateway. The worker verifies its nonzero before SHA, exact sole local head, and durable repository checkpoint before an atomic import. Force pushes, deleted branches, multi-branch mirrors, and missed-event reconciliation cannot import through this slice. The worker never fetches a webhook URL or missing Git object.

Bitbucket Cloud and Azure DevOps push sync binds a canonical repository UUID or GUID and cloud organization URL to a verified webhook. Each pending delivery carries one safe branch update and a non-null before SHA. Explicit force pushes, deletions, tags, and multiple ref updates remain receipt-only. The worker verifies the sole local head, before-to-after ancestry, and the durable checkpoint under the shared mirror lock before atomic import. Periodic reconciliation for these providers is disabled.

Deleting a sync connection leaves the repository's protected import state in place. Legacy repository fetches remain disabled during and after connection replacement; verified worker imports resume only with a new valid binding.

For public repositories on the four supported cloud hosts, an operator can download Git objects into the trusted bare mirror using `python3 tools/git_host_mirror_fetch.py --config /private/mirror-fetch.json --expected-sha <verified-pending-after-sha>`. The private, owner-only JSON file has the shape `{"version":1,"mirror":"/srv/redmine-mirrors/project.git","provider":"github","remote_url":"https://github.com/example/project.git","ref":"refs/heads/main"}`. Create that file with mode 0600 inside an owner-only directory, and verify its provider, remote repository, and branch against the enabled connection. Run the command as the mirror owner on the same host as the worker; the command and worker share the mirror-directory lock. The expected SHA must come from a verified pending delivery returned by the private sync bridge. The fetch tool does not authenticate that SHA or import Changesets; run the Python worker afterwards to validate the signed delivery, exact head, and durable checkpoint before import. The tool requires Git 2.37 or later and accepts canonical public HTTPS URLs on `github.com`, `gitlab.com`, `bitbucket.org`, and `dev.azure.com`. It refuses private repositories, credentials, proxies, redirects, private DNS answers, absent remote branches when fetching, and non-fast-forward local updates. An already-matched local head is a no-op without a network check. Initialize an owner-owned bare mirror with `git init --bare --initial-branch=main` (or the configured branch name) and verify that it has no refs and that symbolic HEAD names the configured branch. For the first fetch, the remote branch tip must exactly match the operator-supplied expected SHA before the tool creates that sole branch with a zero-SHA compare-and-swap. Existing heads remain fast-forward-only. Use a filesystem quota for the operator mirror because each fetch is bounded in time, memory, and individual output-file size, not aggregate disk use.

When enabling the repository management or incoming-mail web service, configure a nonblank API key for that service and include it in each request. Requests with a missing or blank configured key or request key receive HTTP 403.

Outbound webhook delivery logs omit endpoint URLs and exception messages because either can contain credentials. Use the webhook ID and exception class in warning logs to investigate failures without copying sensitive URL content into logs.
