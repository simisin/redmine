# Runtime Route Inventory

The migration gate uses the routes actually loaded by Rails, including routes registered by installed plugins. Run the exporter only in a disposable test environment with the intended plugin set installed:

```sh
umask 077
RAILS_ENV=test bundle exec bin/rails runner tools/export_routes.rb > /tmp/redmine-routes.json
python3 tools/route_coverage.py /tmp/redmine-routes.json
```

The committed ownership ledger is a plugin-free reference. Run its check against an export from the plugin-free Redmine 7.0.4 test environment. The source-pin check is independent of the installed plugin set:

```sh
umask 077
RAILS_ENV=test bundle exec bin/rails runner tools/export_routes.rb > /tmp/redmine-plugin-free-routes.json
python3 tools/route_ownership_ledger.py /tmp/redmine-plugin-free-routes.json --check config/route_ownership_ledger.json
python3 tools/check_owner_source_pins.py
```

The exporter writes a deterministic JSON document with each route's declaration ordinal, verb, path, name, controller, action, and parent mount chain. It omits arbitrary defaults, constraints, runtime objects, database content, and environment settings. A mounted route set is expanded recursively; a Rack endpoint without an exposed route set is marked `opaque`.

On the Redmine 7.0.4 test environment without third-party plugins at tree `cade4de5e9f3ede10898e8dedc2b4c64fddb2863`, the export contains 464 route declarations: 462 controller routes and two opaque Rack endpoints (`/cable` and the Git-host delivery endpoint). The committed ledger records every declaration as Ruby-authoritative. It independently verifies each route ID against the exporter's seven-field identity calculation before accepting the export. This is a plugin-free reference, not proof of Python parity or of the 30-plugin compatibility target. Regenerate and review the ledger when Rails routes or pinned plugins change. `--require-fully-expanded` fails while opaque routes remain.

The source-pin checker reads tracked XML owner guards without loading Ruby code. It verifies literal Rails-root source hashes, direct pins on imported map-defining guards, and the transitive guard graph. Unknown syntax, stale hashes, missing files, cycles, symlinks, and untracked paths fail closed. Gem-file hashes, runtime method owners, callbacks, middleware and behavioral parity remain covered by their existing guards and tests. The checker never rewrites a pin or approves Python ownership.

When the unchanged Wiki Extensions plugin is installed, its named image route and project-scoped dynamic action route can both reach the public `emoticon` action. The inherited Redmine core filename guard covers the routed action regardless of whether its parameters came from a path, query, or form body. Re-export routes with the installed plugin set before asserting plugin-route coverage.

The opt-in Python scalar comparison for `GET /projects/<numeric-id>.json` keeps Rails as the authorization and response oracle and copies Rails-owned optional and plugin fields. It does not change the Ruby-owned route count. Mark a route Python-owned only after its complete request, authorization, data, response, and plugin behavior no longer depends on Rails and the differential gate passes.

The independent opt-in `GET /issues/<numeric-id>.json` scalar candidate applies the same Rails-first, byte-identical response gate to eight issue fields and six association IDs on a guarded live SQLite database. It leaves query/include variants and every other issue path on Rails. The eligible route also remains Ruby-owned; its promotion counter is diagnostic only.

The independent opt-in `GET /issue_statuses.json` list candidate reads up to 256 ordered rows with four fields each from a guarded live SQLite database. Rails still decides authentication, login policy, plugin behavior, and the complete response. It retains Rails-owned extension fields and requires byte equality before a candidate is sent. This route also remains Ruby-owned; its promotion counter is diagnostic only.

The independent opt-in `GET /trackers.json` list candidate compares up to 256 ordered trackers with their standard fields and optional default status from a guarded live SQLite database. Rails decides authentication and the full response; Python preserves extension fields and requires exact response-byte equality. This route remains Ruby-owned, and its promotion counter is diagnostic only.

For every later Python route migration, record an explicit reviewed ownership mapping against an export generated with the pinned plugin set. Keep a route on Ruby until authorization, responses, side effects, and plugin behavior pass differential tests. Regenerate the export when Rails, Redmine, routes, or installed plugins change; declaration ordinals and identifiers can change when route order changes. Never commit a generated export from a production instance.
