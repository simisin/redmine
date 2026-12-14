# Redmine Python Migration and Git Host Synchronization

## Status and completion criteria

The official Redmine 7.0.4 source and GPL-2.0-or-later license are the reference. The current application still runs on Rails. A Python source percentage, a proxy, or read-only shadow comparisons do not prove a migration. Completion requires the same externally observable behavior, data, authorization, and supported plugin behavior for every supported route and background operation.

The final architecture has a Python ASGI application as the public core. A private Ruby/Rails compatibility process remains available for unchanged Ruby plugins, their routes, hooks, Active Record extensions, and views. Routes move to Python only after differential tests cover success, denial, side effects, and plugin extensions. The Ruby process cannot be removed while unchanged Ruby plugins are required. A Python route that cannot preserve plugin behavior remains on the Ruby path until its compatibility bridge passes the same tests.

| Gate | Required evidence |
| --- | --- |
| Reference | Pin the upstream archive, license, expanded routes, permission declarations, hooks, API representations, locales, and a versioned set of 30 independently selected Ruby plugins. |
| Data | On SQLite, PostgreSQL, and MySQL, compare every supported table, index, constraint, migration, attachment digest, authentication record, and plugin table using disposable copies and round trips. |
| Core | Compare HTTP status, response, permissions, writes, notifications, and jobs across projects, users, roles, issues, workflow, custom fields, queries, wiki, files, time, search, mail, SCM, and remaining upstream routes. No unclassified difference may remain. |
| Added features | Exercise the UI, Gantt, Scrum, Kanban, RedMica-derived behavior, and Git-host integrations through actual user flows and API requests. |
| Plugins | Install each pinned plugin unchanged; verify migrations, routes, views, hooks, writes, permission checks, and combined behavior. A smoke test alone is insufficient. |
| Release | Pass source and dependency scans, authorization tests, performance and rollback drills, differential tests, CI, PR review, and verification on `main`. |

Python dependency audit rule: keep `requirements-python-front-controller.txt` recursively including `requirements-git-host-ingress.txt`, and run a strict CI audit of the resolved direct and transitive dependencies. For an advisory, identify the affected package and fixed version, make a separately reviewed scoped pin update, and rerun the audit. Do not suppress a known advisory to make CI pass.

Gantt query control rule: keep each collapsible Filters and Options legend's native `type="button"` target, its `aria-controls` link to the direct panel, and `aria-expanded` synchronized with the visible panel and icon. When changing this UI or its shared toggle helper, check new and saved query states, Tab/Enter/Space, visible focus, and a narrow viewport in a real browser; preserve the behavior of other legacy fieldsets.

Gantt geometry shadow rule: keep `tools/python_gantt_geometry_shadow.py` a read-only internal projection for Rails-selected issues and caller-supplied user-local today, never a Gantt HTTP owner or an authorization decision. Admit only canonical dates from 1582-10-15 onward, a visible window of at most 744 days, zoom 1–16, and optional integer progress 0–100. Match the actual Ruby `Gantt#coordinates` branches and `Date + Float` nanosecond rounding before pixel flooring, including missing dates, zero progress, clipped and late bars. Compare the accepted profile against the Rails helper after any geometry change; Rails continues to generate Gantt HTML, PDF, and PNG and to run plugin hooks.

Gantt window shadow rule: compare explicit year, month, duration, and zoom values with the real Rails Gantt helper before using the Python month-window calculation in a route. Its reviewed profile is years 1585–9997, durations 1–24 months, and zoom 1–4; unsupported values stay on Rails. This read-only calculation does not transfer user preferences, query selection, authorization, plugins, or HTML/PDF/PNG rendering to Python.

Scrum sprint action rule: compose each repeated History, Edit, or lifecycle action's accessible name from its own visible label and the uniquely identified visible sprint name. Keep ARIA IDs numeric, sprint names escaped, and existing permission, route, PATCH, and CSRF behavior intact. Check computed names, Tab focus, and a narrow viewport in a real browser when changing these controls.

Query index owner rule: keep Python ownership opt-in for an anonymous, query-free, empty-body `GET /queries.json` on SQLite/UTC with at most 25 eligible public global IssueQuery rows and no loaded plugin. The Rails builtin guard must run before `user_setup`; any missing or changed builtin, SQL write, unsupported request, plugin, or snapshot digest mismatch must use the ordinary Rails path. Preserve exact response bytes and stable headers for 0 and 25 rows, denial/error parity, and exactly one plugin callback on fallback. Disable the owner flag and restart the front to roll back this route.

Query XML owner rule: keep `REDMINE_PYTHON_FRONT_QUERIES_XML_OWNER` off by default, with a unique private token and guarded absolute SQLite path. Only credential-free, query-free, empty-body anonymous `GET /queries.xml` on SQLite/UTC with at most 25 strictly ordered global public `IssueQuery` rows may be approved after normal Rails authentication, authorization, callbacks, and a read-only SQL check. Require two matching bodyless private 204 approvals around one bounded read-only snapshot, exact Builder XML and stable Rack headers, and ordinary Rails fallback on any source, method-owner, callback, plugin, request, data, or header drift. Pin the query subclass factory, inflector, anonymous group and ACL path, `api_offset_and_limit`, `api_meta`, Builder, and Rack before enabling the owner; retest empty, populated, 25/26-row, malformed approval, and non-SQLite fallback cases after changes. The first internal Rails request carries the private marker even when a plugin is loaded, so a marker-aware plugin can differ from a native request; this rule does not certify the selected 30 unchanged plugins. Disable the flag and restart the front to roll back.

Anonymous issue-status XML owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_STATUS_XML_OWNER=1` only with a distinct private token, an absolute SQLite database path, `TZ=UTC`, and matching Rails flag, token, and public host. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /issue_statuses.xml` with REST enabled, login optional, no loaded plugin, at most 256 ordered statuses, and no SQL write. Rails must complete its normal authentication, callbacks, and status selection before a bodyless private approval binds the entire rendered list to a typed digest. The front must reject client forwarding or identity headers, accept only the exact four synthesized HTTPS forwarding fields at Rails, obtain two identical approvals around one query-only live SQLite snapshot, strip all private headers, and build XML-specific Rails-equivalent Content-Type, private Cache-Control, weak ETag, and stable security headers. Pin the controller, callback chain, API view, model, Redmine XML builders, Builder 3.3.0 `xmlbase`, `xmlmarkup`, and `xchar` files and runtime method owners; run a declaration, attribute, nil, Unicode, and escaping byte canary on every approval. C1 U+0080–U+009F text stays on Rails because Builder can rewrite it through CP1252. Never copy a live WAL database in a parity test; use the same Rails-approved read-only file and preserve sidecars. A source or callback drift, plugin, credential, unsupported character, changed snapshot, malformed approval, or uncertain header policy uses ordinary Rails. Disable the XML owner flag and restart the front to roll back. The JSON owner has its own independently reviewed approval and header contract below.

Anonymous tracker XML owner rule: enable `REDMINE_PYTHON_FRONT_TRACKERS_XML_OWNER=1` only with a distinct private token, guarded absolute SQLite path, `TZ=UTC`, and matching Rails flag, token, and public host. Only canonical anonymous, credential-free, query-free, empty-body `GET /trackers.xml` with exactly one `Accept-Encoding: identity` value is eligible. Rails must finish authentication, authorization, callbacks, and complete tracker selection before a bodyless 204 approval binds the ordered tracker and linked-status fields to a typed digest. Require an unlogged anonymous principal and nil `@project` to exclude the inherited project-usage after-callback write. The front must obtain two identical approvals around one bounded query-only live SQLite/WAL snapshot, remove the private header prefix, and emit exact Builder XML bytes and native private cache, weak ETag, Content-Type, Content-Length, and stable security headers. Pin the controller, after-callback order, models, API template, Builder 3.3.0 and XChar sources and method owners, Rack 3.2.9 ETag, ContentLength, ConditionalGet, and Head source and `initialize`/`call` owners, and the full middleware class order and the selected Rack response-transformer arguments and blocks. Test attribute escaping separately from element text, nullable versus empty descriptions, empty and populated lists, and stale linked status. Any plugin, write, non-nil project, source or middleware drift, unsupported encoding, malformed approval, changed snapshot, or uncertain header policy stays on ordinary Rails. Re-run native Rails/Python byte and header parity over an isolated Puma/TLS front after any pinned-source change; use the exact locked gem bundle, including `json` 3.3.0, because an older isolated gem can make an adjacent owner fail closed and invalidate the comparison. The verified isolated profile passed empty and three-tracker ownership and representative fallback cases; production activation and unchanged plugin compatibility still need separate evidence. Disable the XML owner flag and restart the front to roll back without data changes.

Anonymous roles XML owner rule: enable `REDMINE_PYTHON_FRONT_ROLES_XML_OWNER=1` only with a distinct private token, a guarded absolute SQLite database path, `TZ=UTC`, and matching Rails flag, token, and public host. The only eligible route is canonical anonymous, credential-free, query-free, empty-body `GET /roles.xml` with exactly one `Accept-Encoding: identity` value, REST enabled, optional login, no loaded plugin, and at most 256 strictly positioned ordinary roles. Rails completes authentication, callbacks, and `Role.givable` selection before a bodyless private 204 binds the anonymous principal, settings, count, and each ordered id, position, builtin, and name to a typed digest. A request-scoped SQL observer permits only SELECT and the measured read-only `PRAGMA table_xinfo` for users, roles, or settings; all other SQL blocks approval. Python verifies one query-only live SQLite/WAL snapshot, and the front obtains an identical second Rails approval before emitting exact Builder XML bytes and native XML Content-Type, Content-Length, private cache, weak ETag, and stable security headers. Reject all client `X-Redmine-Python-*` fields and accept exactly the four route-specific approval fields. Any plugin, write, non-nil project, credential, invalid XML character, changed snapshot, source/callback/middleware drift, malformed or mixed approval, or non-SQLite adapter uses ordinary Rails. Keep `/roles.json` and `/roles/:id.json` behavior and tests intact. The isolated Rails baseline at Public main `2b02d55` passed 3 tests/32 assertions; the independent exact-head `ab195508` Puma/SQLite/TLS probe then verified four native XML byte/header parity profiles, two approvals per owned response, unchanged `data_version`, and ordinary Rails fallback with an actually loaded plugin. See [roles XML parity](ROLES_XML_PARITY_PLAN.md) for tests, denial cases, and limits. Disable the owner flag and restart the front to roll back without data changes.

Roles XML owner rebase rule: after any shared-front or pinned-source change, freeze a clean runtime commit and repeat exact-head Puma/TLS Rails-versus-Python body, stable-header, approval-count, data-version, and ordinary-fallback probes. Verify roles JSON pass-through and adjacent tracker XML and time-entry activity JSON ownership on that same runtime. The standard Rails activity fixture includes a `TimeEntryActivityCustomField`, which correctly excludes the activity owner; retain its Rails fallback check, then remove that definition only in a disposable probe database for the positive activity-owner check. Do not modify production data to force ownership. Keep loaded-plugin denial and a cold first request in the independent fallback set. Re-run the public path guard and changed-file secret scan before delivery.

Anonymous role-detail XML owner rule: enable `REDMINE_PYTHON_FRONT_ROLE_DETAIL_XML_OWNER=1` only with its distinct private token, guarded absolute SQLite database path, `TZ=UTC`, and matching Rails flag, token, and public host. Only canonical anonymous, credential-free, query-free, empty-body `GET /roles/:id.xml` for a persisted ordinary role is eligible. Rails must finish authentication, callbacks, authorization, and role selection before each of two bodyless 204 approvals. Bind the anonymous user, role ID, settings, raw and rendered role name, assignable flag, visibility fields, raw permission storage, and ordered permissions to the same typed digest across a bounded query-only SQLite snapshot. Accept exactly four route-specific private fields, one canonical Puma `Date`, and all six native security headers with their exact values on both approvals; strip private fields before emitting Builder-compatible XML, native cache headers, length, and weak ETag. The request-scoped SQL observer rejects writes, and pinned callback, method-owner, middleware, Builder, and response-source guards must reject any post-action write or Cookie path before approval. An unmarked ordinary Rails response passes through once; a malformed marked response may trigger one fresh ordinary request, while an unmarked 204 is a bounded protocol failure without replay. Keep plugin-loaded, builtin or missing roles, invalid XML/permission data, non-SQLite adapters, changed snapshots, and uncertain headers on Rails. After any rebase or pinned-source change, repeat exact-head Puma/TLS body and stable-header parity, two-approval, no-write, plugin, and between-approval callback/method/middleware-drift probes; do not infer production or third-party-plugin compatibility from synthetic fixtures. Disable the owner flag and restart the front to roll back without data changes.

Plugin fixture isolation rule: tests that replace `Redmine::Plugin.directory`, its registered-plugin hash, `Redmine::PluginLoader.directory`, or the loader's directory list must save and restore the exact previous objects in teardown. A fixture loader list left behind makes the tracker XML owner correctly fall back to Rails and can cause order-dependent positive-test failures even when its source guard is current. Do not stub the plugin accessor methods in a positive owner test; their method owners and source locations are pinned. When changing plugin test setup, run `PluginTest` followed by an XML approval test in one process. A disposable local full-suite container also needs the SCM and toolchain setup provided by hosted `ci:setup`; the hosted Ruby/SQLite matrix is the authoritative full-suite gate.

Synthetic plugin registration rule: `Redmine::Plugin.register` mutates the current registered-plugin hash in place. The three Admin/Settings tests corrected here save the original hash object, switch to a duplicate before registration, and restore the untouched original object in `ensure`; this preserves existing keys and values even when a synthetic ID already exists. Run `AdminControllerTest#test_plugins` and both `SettingsControllerTest` plugin POST cases immediately before a tracker XML positive in the same process when changing these tests. Label a focused test that stubs a synthetic registry as synthetic fallback evidence; the separately verified Puma/TLS case with an actually loaded plugin is the live compatibility fallback evidence.

Anonymous issue-status JSON owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_STATUS_OWNER=1` only with a guarded absolute SQLite database path, a distinct private token shared by Rails and the front, the exact Rails public host, and `TZ=UTC`. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /issue_statuses.json` with REST enabled, optional login, no plugin, at most 256 strictly ordered statuses, and no SQL write. Rails completes authentication, callbacks, and ordered selection before returning a bodyless `private, no-store` approval with principal, count, and typed digest. Python verifies one query-only snapshot and obtains a second identical approval before emitting the exact JSON body and native private cache policy and weak ETag. Pin the controller and callback inventory, issue-status API view, model, Redmine JSON builders, ActiveSupport JSON and Rack ETag source and method owners, and a runtime byte canary. Reject any source, serializer, authorization, plugin, data, or header drift and use ordinary Rails. While JSON owner mode is on, disable both the old single-approval owner dispatch and the status shadow re-promotion path; disabling the owner flag restores the Rails-first byte-equality shadow. Recheck the XML source pin whenever the shared controller changes, and run both JSON and XML parity tests. Disable the JSON owner flag and restart the front to roll back.

Anonymous tracker JSON owner rule: enable `REDMINE_PYTHON_FRONT_TRACKERS_OWNER=1` only with a guarded absolute SQLite path, a distinct private token shared by Rails and the front, the exact public host, and `TZ=UTC`. Ownership covers only canonical anonymous, credential-free, query-free, empty-body `GET /trackers.json` with one `Accept-Encoding: identity`, REST enabled, optional login, no installed or registered plugin, at most 256 strictly ordered trackers, valid linked statuses, and no SQL write. Rails completes authentication, callbacks, and tracker selection before a bodyless private 204 binds every rendered tracker/status/core-field value to a typed digest. Python verifies one query-only SQLite snapshot, including WAL mode, and obtains an identical second approval before emitting the exact JSON body, native private cache policy, weak ETag, and stable security headers. Treat the entire `X-Redmine-Python-*` namespace as reserved: an approval 204 must contain exactly the four tracker JSON private fields and no legacy tracker, XML, other-owner, or unknown private field. Reject client-supplied reserved fields and strip the namespace on both forwarding and public responses. A malformed or mixed approval must trigger a fresh ordinary Rails GET and must never enter the old single-approval dispatch or Rails-first tracker shadow promotion while owner mode is on. Pin the tracker/XML shared controller and callback inventory, models, API view, Redmine JSON builders, ActiveSupport JSON encoder, JSON generator, Rack ETag and response-transforming middleware sources and behavior. Repeat native Puma/TLS body and header parity for empty and populated lists and injected mixed-private 204 fallbacks after a pinned-source change. Disable owner mode and restart the front to restore the Rails-first byte-equality shadow; unchanged Ruby-plugin compatibility and production activation need separate evidence.

Anonymous issue-priority JSON owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_OWNER=1` only with a distinct private token, guarded absolute SQLite path, matching Rails public host, and `TZ=UTC`. Only canonical anonymous, credential-free, query-free, empty-body `GET /enumerations/issue_priorities.json` with one `Accept-Encoding: identity`, enabled REST API, optional login, `Redmine::PluginLoader.directories == []`, `Redmine::Plugin.registered_plugins.empty?`, no priority custom-field definitions, at most 256 strictly ordered shared priorities, and no SQL or session write may be owned. Rails completes authentication, callbacks, and priority selection before a bodyless 204 binds the anonymous principal, settings, count, and ordered row values to a typed digest. Python verifies them in one bounded query-only SQLite snapshot, including WAL mode, then obtains an identical second Rails approval before emitting exact native JSON bytes, private cache, weak ETag, and stable security headers. Reserve all client `X-Redmine-Python-*` fields; accept only four route-specific private approval fields under strict empty-body, zero-or-absent length, single `private, no-store` cache, and no `Transfer-Encoding`, `Content-Encoding`, `Content-Range`, `Set-Cookie`, `ETag`, `Last-Modified`, or `Expires` header. A malformed or changed marked approval triggers a fresh ordinary Rails GET; an unmarked Rails response passes through without another fetch. Suppress the old priority owner and shadow paths while this owner is enabled. Pin the shared controller, after/around callbacks, models, custom-field helper, Redmine JSON builders, ActiveSupport/JSON generator, Rack response transforms, and middleware behavior. Guard drift tests must change one pin at a time, delegate unrelated hash reads to the original method, and restore inherited method ownership and source location exactly. Test cold conservative fallback separately from warmed ownership, empty and populated live Puma/TLS byte/header parity, both mixed-private approval positions, and actual loaded-plugin fallback. Disable owner mode and restart the front to restore Rails-first shadow comparison; production data, external plugins, and non-SQLite backends need separate evidence.

Anonymous issue-priority XML owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_XML_OWNER=1` only with its distinct private token, guarded absolute SQLite path, matching Rails public host, and `TZ=UTC`. Only canonical anonymous, credential-free, query-free, empty-body `GET /enumerations/issue_priorities.xml` with exactly one `Accept-Encoding: identity` value is eligible. Rails must complete authorization, callbacks and priority selection; reject loaded plugins, priority custom fields, SQL or session writes, unsupported XML text, and more than 256 strictly positioned shared priorities. A bodyless 204 binds the anonymous identity, settings, count, inflected XML element names and ordered row values to a typed digest. The front requires two strict identical approvals around one bounded query-only SQLite snapshot, removes private headers, and emits the exact native Builder XML bytes, private cache, weak ETag and stable security headers. Any missing or changed approval, source/method/inflection drift, plugin, callback side effect, malformed header or snapshot mismatch must use an ordinary Rails response. Recheck the four enumeration guard pins and adjacent JSON routes after any shared controller change. Before enabling this owner in a deployment, repeat native Rails/Python body and stable-header parity and fallback tests through that deployment's Puma/TLS path. Disable the owner flag and restart the front to roll back without data changes.

Anonymous enumeration XML owner rule: keep `REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_XML_OWNER` and `REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_XML_OWNER` disabled by default. Enable either only with its own private token, guarded absolute SQLite path, matching Rails public host, and `TZ=UTC`. Only a canonical anonymous, credential-free, query-free, empty-body GET of the matching XML list with one `Accept-Encoding: identity` is eligible. Rails must complete authorization, callbacks, and shared enumeration selection without SQL or session writes. Reject loaded plugins, matching custom-field definitions, unsupported XML text, non-SQLite adapters, more than 256 rows, and ambiguous positions. Bind the anonymous principal, settings, inflected XML names, row count, stored flags, and ordered row values in a typed digest. The front needs two strict identical bodyless Rails approvals around one bounded query-only SQLite snapshot before rendering native Builder-compatible XML and stable headers; it must strip all private markers. A malformed or changed marked approval triggers one fresh ordinary Rails GET; an unmarked 204 is a bounded protocol error. Source or method drift, callback side effects, stale snapshots, and unsupported requests remain Rails-owned. Run full RuboCop before proposing a shared enumeration controller change; after any style correction, refresh the six dependent guard pins together and rerun adjacent JSON, priority XML, and live parity checks at the corrected runtime head. Before deployment activation, repeat exact-head Puma/TLS native body and stable-header parity, database-race, side-effect, and loaded-plugin fallback checks in that environment. Disable the corresponding owner flag and restart the front to roll back without data changes; a synthetic plugin does not establish popular-plugin compatibility.

Anonymous document-category JSON owner rule: keep `GET /enumerations/document_categories.json` ownership opt-in, anonymous, credential-free, query-free, empty-body, SQLite/UTC-only, and disabled when plugins or document-category custom fields are present. Rails must select `DocumentCategory.shared.sorted`, complete callbacks without a write, and issue two identical bodyless approvals binding the principal, settings, count, and typed digest of every ordered row; Python may render only from one matching query-only snapshot. Bind the stored `is_default` flag: `DocumentCategory.default` can fall back to the first row without changing the JSON flag, and inactive shared rows remain in the response. Reject every client `X-Redmine-Python-*` field, require exactly four route-specific private approval fields, and use fresh ordinary Rails fallback on a malformed or changed marked approval. Suppress the legacy single-approval owner and shadow promotion throughout owner mode. Pin the shared enumerations controller, callback inventory, priority guard dependency, category model, API view, serializer, and active response middleware; after any drift, review and refresh affected pins together and rerun both category and priority tests. Compare cold fallback, empty and populated native Rails bytes/cache/weak ETag/stable headers, mixed-private approvals at both positions, and an actually loaded plugin over disposable Puma/TLS before deployment. Disable the front owner flag and restart it to restore Rails-first shadow comparison. Production data, external plugins, and non-SQLite backends require separate evidence.

Anonymous time-entry activity JSON owner rule: keep `GET /enumerations/time_entry_activities.json` opt-in, canonical, credential-free, query-free, empty-body, SQLite/UTC-only, and disabled for loaded plugins or activity custom fields. Rails must complete authentication, callbacks, and `TimeEntryActivity.shared.sorted` selection without a write, then issue two identical bodyless approvals binding the anonymous principal, settings, count, and every ordered row's typed digest. Python may serve only from one matching query-only snapshot; preserve inactive shared rows and each row's stored `is_default` rather than inferring a project default. Require exactly four route-specific private fields, reject client `X-Redmine-Python-*` fields, and use a fresh ordinary Rails GET for malformed or changed marked approvals. Suppress the legacy activity owner and shadow promotion in owner mode. Pin the shared controller, callback inventory, priority/category guard dependencies, model, API view, JSON serializer, and response middleware; refresh dependent pins together after reviewed source changes and rerun all three enumeration owners. Verify real WAL and damaged/missing database fallbacks, read timeouts, both mixed-private approval positions, cold fallback, loaded-plugin denial, and empty/populated native Puma/TLS body, private cache, weak ETag, and stable-header parity. Disable owner mode and restart the front to restore Rails-first shadow comparison. Production data, external plugins, and non-SQLite backends need separate evidence.

Shared-front integration rule: after a merged PR is squashed, rebase only the unmerged migration slice onto the new main, then verify every reviewed source digest and the registration, token, header stripping, ordinary-response behavior, and counter of each adjacent owner. Run focused cross-owner tests and the full Python suite before proposing the next PR. A source pin must be refreshed only after reviewing the changed source and its dependent guards.

Enumeration-owner verification rule: keep a disposable WAL writer open while testing an approved query-only snapshot so both SQLite sidecars exist; replace or remove a sidecar to prove rejection, then restore it before closing the writer. Test a blocked Python read through the front's deadline and require a new unmarked ordinary Rails GET with owner and shadow counts zero; a startup missing-database check does not prove runtime fallback. Audit copied error text, source and callback pins, and lint before freezing the runtime SHA for live Puma/TLS parity. Repeat the live probe after any runtime change; test-only or documentation-only edits may reuse an exact-runtime probe after affected checks pass.

Global News index shadow rule: `tools/python_news_global_index_shadow.py` compares only a Rails-authorized canonical anonymous default `GET /news.json` body and never serves HTTP. Its caller must assert the actual SQLite adapter, canonical request, positive Rails `view_news` permission, and empty Rails plugin registry; these assertions are not authorization proof for direct Python serving. In one query-only SQLite/UTC snapshot, reselect the entire global News table and accept at most 25 rows from one active public root project with one news module, one ordinary author per row, stable unique descending creation times, unchanged anonymous role permissions, and no anonymous project membership, News attachment, or comment. An empty page requires an empty global News table. A 26th row, another project even if private, role or setting drift, malformed scalar, changed oracle, or unsupported request stays on Rails. Compare exact Rails JSON bytes and live stable headers for 0/1/25 and fallback cases before attempting a separate certification or owner slice. Never parallelize mutable Rails validation jobs against the same SQLite fixture; give each job its own database copy or run them sequentially. Tests that attest the caller's plugin and role state must isolate the plugin lookup per case and restore the anonymous role's persisted permission and settings bytes in `ensure`, because full-suite ordering can otherwise change even the empty-page result.

Global News index certification rule: keep the private opt-in `GET /news.json` marker inside Rails only, after ordinary anonymous authorization and the complete global selection. Approve at most 25 simple rows with the exact ordered IDs, raw anonymous role state, project/module binding, and a typed rendered-value digest; Python may only recheck this approval in one bounded read-only SQLite snapshot. Reject any extra global News row, project, comment, attachment, plugin, hook, credential, untrusted or additional forwarding header, SQL or session write, changed source/callback/serializer, late sudo use, malformed approval, or projected JSON above 256 KiB to the ordinary Rails response. Pin both the callback chain and runtime method owners before a bodyless 204; use `Cache-Control: private, no-store` and no ETag or Set-Cookie for approval metadata. Keep anonymous role test mutations byte-restored and plugin registries test-scoped; do not start fixture cleanup until every snapshot is complete. Test 0/1/25 approvals, 26 and large-page fallback, post-approval drift, non-SQLite fallback, and actual HTTP body/header parity. The public Python front did not own this route in the certification slice; the following owner rule defines the current serving boundary.

Global News index owner rule: enable `REDMINE_PYTHON_FRONT_NEWS_GLOBAL_INDEX_OWNER=1` only with a distinct private owner token, an absolute SQLite database path, `TZ=UTC`, and matching Rails certification flag and token. The owner covers only canonical anonymous, credential-free, query-free, empty-body `GET /news.json` with 0–25 simple rows; the project News route keeps its separate marker and owner. Reject any client-supplied header with the `x-redmine-python-news-global-index-` prefix as an owner candidate, and remove that entire prefix from ordinary upstream requests and all public responses. Rails may accept only the four exact `X-Forwarded-*` fields inserted by the private front after the token check, with HTTPS, one IP address, and matching Host/port; any other forwarding shape stays on Rails. The front must validate a bodyless `private, no-store` 204 with singleton IDs, count, project, principal, role, and digest fields, run the bounded read-only Python verifier, and obtain a second identical bodyless 204 before sending Python bytes. Build the Python response from the second approval's current safe headers, including CSP and HSTS, rather than stale first-preflight values. Forward a second ordinary Rails response once so plugin and session effects are not duplicated; a changed or malformed second 204 requires one ordinary marker-free retry. Preserve exact Rails JSON bytes, Content-Type, private Cache-Control, weak ETag, and Set-Cookie behavior; never expose the token or approval metadata. A 26th row, plugin, unsupported adapter or request, stale snapshot, or uncertain header policy stays on Rails. Test 0/1/25 ownership and 26 fallback over live Puma/TLS, plus malformed approvals, second-response drift, and PostgreSQL/MySQL/Trilogy fallback. Disable the owner flag and restart the front to roll back.

News detail XML owner rule: keep `REDMINE_PYTHON_FRONT_NEWS_DETAIL_XML_OWNER` off by default. Use a distinct private token, trusted public host, guarded absolute SQLite path, and `TZ=UTC` on both Rails and the front. Only a canonical anonymous, credential-free, query-free, empty-body `GET /news/:positive_id.xml` for one News item in an active public root project with the news module and native `view_news` permission may be approved. Rails must finish normal lookup, project binding, authorization, callbacks and the marked read-only SQL observer before a bodyless private 204. Pin controller, view, model, mixin, hook, callback, Builder, middleware and reachable gem source and runtime owners; reject plugins, comments, attachments and unexpected side effects. The front requires two identical typed approvals around one bounded query-only SQLite snapshot, verifies database and WAL content and safe SHM identity, and emits native Builder bytes and stable headers. Match LF and CR in project and author name attributes as `&#10;` and `&#13;`, and retain one ordinary Rails fallback with no private approval header on uncertainty. When the shared Python front or its test changes, refresh the Project detail XML guard's exact source hashes from reviewed bytes and rerun both routes through Puma/TLS. Verify marker-independent plugin callback/view counts and non-SQLite native fallback; marker-aware and thirty-plugin parity remain unverified. Disable the flag and restart the front/Rails pair to roll back.

Custom fields index owner rule: keep Python ownership opt-in for a canonical, query-free, empty-body administrator API-key `GET /custom_fields.json` on SQLite/UTC with at most 25 simple string `UserCustomField` rows and no loaded plugin. Rails must authenticate and authorize, materialize the complete ordered collection, check the builtin controller, field format, and view, observe SQL writes across the request, then approve the administrator ID, ordered field IDs, count, and typed digest only after proving that the remaining action will not write. A first-use API token write, changed field format or role assignment, unsupported request, plugin, SQL write, or stale snapshot must return to the ordinary Rails path; existing custom values do not by themselves block this index. Python must check text and scalar types and byte limits before materializing rows in one read-only snapshot. Preserve exact JSON bytes, private cache policy, and weak ETag for 0, 1, and 25 rows against live Puma/TLS. Keep ownership tests on SQLite and Rails fallback tests on the other supported adapters. Disable `REDMINE_PYTHON_FRONT_CUSTOM_FIELDS_INDEX_OWNER` and restart the front to roll back.

Users index owner rule: keep Python ownership opt-in for one administrator API key requesting canonical, query-free, empty-body `GET /users.json` on SQLite/UTC, with the default active-status `UserQuery`, login ascending order, offset zero, limit 25, and at most 25 active builtin users. Rails must complete authentication, authorization, query execution, count, and page materialization; guard the view and rendering helpers, require each actual visible-custom-values result to be empty, and approve the complete ordered IDs and typed rendered-value digest. Observe SQL writes from before `user_setup` through after-actions, and prove `record_project_usage` cannot save. Require one default email per user, no `UserCustomField` definitions, disabled Gravatar, and no loaded plugin. Reject `X-Redmine-Nometa`, other identity or conditional headers, first-use token writes, changed helpers, malformed approval, and stale data to the ordinary Rails path. Python must verify text and scalar shapes before materializing one bounded read-only SQLite snapshot. Compare exact JSON, pagination metadata, private cache, weak ETag, and database bytes against live Puma/TLS for 1 and 25 rows. Disable `REDMINE_PYTHON_FRONT_USERS_INDEX_OWNER` and restart the front to roll back.

Issue detail owner rule: keep `GET /issues/:id.json` ownership opt-in for a canonical, anonymous, credential-free, query-free, empty-body request on SQLite/UTC. The eligible issue is a public root leaf in an active public project, with no optional associations except one project-local category, estimate, issue custom fields, loaded plugins, or `GroupAnonymous` project role override. Rails must complete normal authorization and reject SQL writes, then approve the exact issue, project, unique anonymous principal and role, and typed rendered-value digest. When a category exists, require its ID, project binding, and bounded name in the approval digest. Pin the API view, relevant helper and builder methods, and reviewed JSON encoder behavior; a changed serializer, permission, setting, or preflight file read must fall back to the ordinary Rails response. Python must recheck policy, role and project overrides, issue and category row shape, project binding, other association values, and the digest in one bounded read-only SQLite snapshot. Compare exact JSON bytes, private cache, weak ETag, and unchanged database files against live Puma/TLS; unsupported requests and stale approvals use one Rails fallback. Disable `REDMINE_PYTHON_FRONT_ISSUE_DETAIL_OWNER` and restart the front to roll back.

Issue detail JSON dependency rule: approve only a reviewed JSON gem version with its exact source hashes and default Coder State options. When dependency resolution selects a newer version, compare its actual Rails output and state against the Python renderer, add a version-specific fail-closed profile and mutation test, and rerun SQLite Rails tests plus live Puma/TLS body and header parity before enabling ownership. Unknown versions continue on Rails.

Issue detail regression rule: warm the anonymous principal and role before injecting a later approval-row drift. Otherwise first-use database writes can trigger the separate write guard and hide whether the intended drift guard worked.

Issue index owner rule: enable `REDMINE_PYTHON_FRONT_ISSUE_INDEX_OWNER=1` only with a distinct private `REDMINE_PYTHON_FRONT_ISSUE_INDEX_OWNER_TOKEN`, an absolute `REDMINE_PYTHON_FRONT_ISSUE_INDEX_SQLITE_DB`, `TZ=UTC`, and matching Rails `REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY=1` and `REDMINE_PYTHON_FRONT_ISSUE_INDEX_CERTIFY_TOKEN`. This covers only a canonical anonymous, credential-free, query-free, empty-body first-page `GET /issues.json` on SQLite/UTC. Rails completes normal authentication, authorization, default open-status query, count, and selection before a bodyless 204. Require at most 25 descending public root leaf issues in active root projects, no assignee, category, version, estimate, children, attachments, relations, time entries, issue custom values or definitions, no external plugin or hook listeners, and the reviewed JSON encoder and query/view methods. Rails may accept only the four `X-Forwarded-*` names inserted by the private front; the front rejects client-supplied forwarding and identity headers for ownership. Bind exact ordered IDs, count, anonymous principal and role, and typed rendered values in a digest. Observe SQL writes, including first-use lazy writes, and restore only the default query session key immediately before an approved 204 under CookieStore. Python must reject malformed, duplicate, or inconsistent approval headers, changed cache policy, validators and Set-Cookie, then recompute the complete eligible ID set and verify role, policy, row shapes, digest, and database stability inside one bounded read-only SQLite snapshot. On success, preserve exact Rails JSON bytes, private cache policy, and weak ETag. On a stale or invalid 204, retry once without the marker; ordinary Rails responses pass through once, preserving session and plugin behavior. Test 0, 1, 2, 25, and a newly inserted 26th issue, denial and drift, both reviewed JSON versions, and live Puma/TLS body and stable-header parity. The PostgreSQL, MySQL, and Trilogy CI jobs must run the token-marked non-SQLite response parity test without modifying fixtures. Unsupported adapters and requests remain Rails-owned. Disable the front owner flag and restart it to roll back.

Issue index test isolation rule: certification tests must establish the reviewed built-in hook listener set in setup. Other test classes register synthetic listeners while the suite loads, so their global registry state cannot determine whether the certification fixture receives a 204. Keep a separate extra-listener test that proves Rails fallback.

Time-entry index shadow rule: `tools/python_time_entry_index_shadow.py` compares only a Rails-authorized default first page and remains disconnected from serving. Its caller must supply the canonical, anonymous, query-free, empty-body `GET /time_entries.json` Rails body; the standalone function cannot verify the original HTTP request or principal. On SQLite/UTC it accepts at most 25 simple entries in active public root projects with time tracking enabled, active ordinary users, shared active activities, no linked issue, custom field definition or value, ambiguous sort key, or unsupported scalar. It reads one bounded query-only snapshot and requires exact Rails JSON bytes. The 0/1/25-row synthetic tests and empty/one-row live Rails comparisons are evidence for this narrow projection only. Before any ownership work, add Rails authorization and query approval for the complete selected set, role visibility and project membership proof, plugin/serializer guards, drift binding, denial and side-effect tests, and exact HTTP body/header parity; keep all other time-entry routes on Rails.

Time-entry index owner rule: enable `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_OWNER=1` only with a distinct private `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_OWNER_TOKEN`, an absolute `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_SQLITE_DB`, `TZ=UTC`, and matching Rails `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY=1` and `REDMINE_PYTHON_FRONT_TIME_ENTRY_INDEX_CERTIFY_TOKEN`. Only a canonical anonymous, credential-free, query-free, empty-body default first-page `GET /time_entries.json` may be Python-owned on SQLite/UTC. Rails must complete normal authorization, query/count, and complete selection before a bodyless 204, with at most 25 simple entries, the anonymous `view_time_entries` permission and `time_entries_visibility=all`, no anonymous or `GroupAnonymous` project memberships, reviewed JSON and source pins, no loaded plugin or extra listener, and no SQL write or session mutation. Rails may accept only the four `X-Forwarded-*` names inserted by the private front after marker verification; the front excludes client forwarding, identity, and credential headers. Bind the ordered IDs, count, raw role permissions/settings/visibility, and all rendered values in a typed digest. IDs are not required to be numerically descending because the query sorts by spent-on and creation timestamps. Python must parse one canonical bounded approval, reject changed cache policy, validators, Set-Cookie and framing, then reselect every potentially visible active or closed public-project row in one query-only SQLite snapshot. A changed or 26th row, duplicate time-tracking module, role drift, or malformed value falls back to one ordinary Rails response without the private marker. Ordinary Rails responses pass through once, preserving plugin and session effects. On success preserve exact JSON bytes, private cache policy, weak ETag, and no Set-Cookie. Test 0/1/25 live Puma/TLS parity, 26-row fallback, both reviewed JSON profiles, Ruby versions, and a fixture-preserving token-marked parity test on real PostgreSQL, MySQL, and Trilogy CI adapters. When both index owner flags are enabled for the same anonymous role, at most one route can receive a 204: the issue index requires no `view_time_entries` permission, while the time-entry index requires it. The other route keeps its ordinary Rails response. Disable the front owner flag and restart it to roll back.

Certification test isolation rule: when a test disables transactional fixtures, restore raw persisted role fields in `ensure`, including after an assertion failure, and remove any system role created by the test helper. Stub the reviewed built-in hook listener instances in setup without mutating the global hook registry; a separate test must still prove that an extra listener falls back to Rails. Mix hook and certification suites under Ruby 4.0 before treating approval counts as stable.
Files index shadow rule: the standalone mode of `tools/python_files_index_shadow.py` compares a Rails-authorized `GET /projects/:project_id/files.json` body and caller-supplied trusted origin; its certified verifier is connected to serving only through the owner rule below. On SQLite/UTC it accepts an active public root project with files enabled and at most 25 direct project ZIP attachments with unique bounded ASCII filenames, simple metadata, active ordinary authors, no version attachments, and no thumbnail output. It reconstructs the complete selected set, canonical download URLs, and Rails JSON bytes from one bounded query-only snapshot without reading attachment disk paths or contents. Synthetic 0/1/25-row tests and live Puma empty/one-file byte comparisons support only this projection. The standalone tool cannot prove the original request, user, session sort, plugin state, or origin authority. The certification and owner rules below add Rails authorization and selected-set approval, plugin and serializer guards, session and SQL side-effect checks, URL authority binding, and live status/body/header parity. Other Files routes remain on Rails.

Files index certification rule: `REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY=1`, a distinct secret `REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_TOKEN`, and an independently configured canonical `REDMINE_PYTHON_FRONT_FILES_INDEX_CERTIFY_ORIGIN` enable only a private anonymous numeric `GET /projects/:project_id/files.json` preflight on SQLite/UTC. Rails must complete its normal authorization, default filename sort, and complete Project/Version container selection exactly once before approving. Reject credentials, cookies, query/body/conditional requests, untrusted or additional forwarded headers, prior sort state, project versions, thumbnail output, 26 or more files, loaded plugins or extra listeners, uncertain encoder/source pins, SQL writes, and unrelated session changes. Require an active public root project, one files module, the builtin anonymous role's `view_files` permission and no anonymous memberships. Bind the raw role and setting rows, project and principal policy, exact ordered IDs/count, every rendered value, and the configured request/download URL authority in a typed digest. Check raw SQLite types and byte lengths before approval; Rails type coercion is not sufficient. The 204 response must be `private, no-store` with no ETag, Set-Cookie, body, or token. The standalone Python verifier must accept only the exact approval header set and trusted origin, reselect all policy and file rows in one query-only snapshot, and reject any drift or output above 64 KiB. The standalone verifier does not authorize serving by itself; the owner rule below requires the private same-request approval and a second preflight. Unsupported requests and plugins keep the ordinary Rails response with stable body and headers. Recheck live status/body/header parity and the reviewed JSON profiles whenever the owner boundary changes.

Files index owner rule: enable `REDMINE_PYTHON_FRONT_FILES_INDEX_OWNER=1` with an absolute `REDMINE_PYTHON_FRONT_FILES_INDEX_SQLITE_DB`, `TZ=UTC`, and a private `REDMINE_PYTHON_FRONT_FILES_INDEX_OWNER_TOKEN` shared with Rails' Files certification token but distinct from every other owner token. The front's validated HTTPS public host must equal Rails' configured Files certification origin. Only canonical anonymous, credential-free, cookie-free, query-free, empty-body numeric `GET /projects/:project_id/files.json` can be owned; client conditional and forwarded headers stay on Rails. Strip the entire `X-Redmine-Python-Files-Index-*` prefix from client requests and public responses. Rails may accept only the four exact forwarded headers inserted by the private front, including a canonical peer IP and matching host, port, and HTTPS scheme. Require a bodyless private 204 with exactly the approved Files fields, no validators or cookie, and matching project and origin. Verify the ordered IDs, policy, typed digest, and complete selection in one read-only SQLite snapshot, then request a second identical private Rails approval. Serve the Python body with the reviewed weak ETag and private cache policy only when both approvals match. Forward a Rails 200 from either preflight directly, without generic JSON candidate transformation or an extra request, preserving plugin callbacks and session effects. A malformed or changed second 204 retries one ordinary unmarked Rails GET. The race guarantee ends at the second Rails authorization decision, as for ordinary Rails rendering; a later concurrent update can affect a later request. At 26 files or on any unsupported state, keep the ordinary Rails response. Start Puma and warm SQLite WAL sidecars before enabling the front, keep its Unix socket owner-only, and disable the front flag and restart to roll back.

Files index after-action rule: approval happens before `ApplicationController#record_project_usage` and Rails' same-origin after action. Pin `record_project_usage`, `AnonymousUser#logged?`, the exact two-action callback chain, and the reviewed same-origin method source before returning 204. An added or overridden after action must use ordinary Rails rendering. A SQL observer can record a write after 204, but cannot revoke that approval, so its final in-action write check is insufficient without this callback guard. Review and update the ActionPack source pin whenever the dependency changes.

Files index around-action rule: pin the exact reviewed around callback chain and the owner/source of each filter, including `Redmine::SudoMode#sudo_mode` and its session-writing helpers. An added around callback can write after the action yields, when a 204 can no longer be revoked. Reject any changed chain and check `Redmine::SudoMode.was_used?` before restoring the sort session and immediately before approval; sudo use beginning during preflight must keep the ordinary Rails response and sort session.

Files index test isolation rule: nontransactional Rails shadow tests must use dedicated project and attachment rows and delete only those rows in `ensure`; never delete or update shared attachment fixtures. Capture the anonymous role's raw stored permissions before changing them, restore those exact bytes after the test, and remove a role only if the test created it. A failed permission read must leave an existing role untouched.

Files index certification test isolation rule: restore raw anonymous role permissions/settings and all changed setting rows, including `updated_on`, in `ensure`; remove only dedicated Project, EnabledModule, Version, and Attachment rows. Remove temporary controller callbacks even after an assertion failure, and stub hook listeners and the empty plugin registries without changing process-wide state. Override the stubs in the loaded-plugin fallback tests. Mix certification tests with existing files and issue/time-entry suites before trusting positive 204 counts.

Attachment metadata owner rule: enable both Rails certification and the Python front only for a canonical anonymous `GET /attachments/:id.json` on a public root Project ZIP attachment with the Files module, no project versions, SQLite/UTC, default name format, no credentials or conditional headers, and no loaded plugin. Rails must complete normal lookup, readable and visible callbacks before a bodyless private 204. Keep the controller source digest in `lib/redmine/attachment_metadata_owner_guard.rb` synchronized after any reviewed controller edit; a mismatch, callback change, SQL write, session change, or unsupported request stays on Rails. Python may serve only after one query-only policy and attachment snapshot matches the Rails digest and a second identical preflight succeeds. Strip the whole private header prefix on both sides and preserve security headers. For the accepted profile, match Rails' weak body ETag and `Cache-Control: max-age=0, private, must-revalidate`; keep the native Rails cache assertion and repeat the real Puma/TLS header comparison after a Rack or Action Pack change. Pass an ordinary 204 with no private approval headers through immediately on the first or second response, without another request; malformed private approvals use ordinary Rails fallback. Disable the front flag and restart it to roll back; download, thumbnail, and mutation routes remain Rails-owned.

User detail owner rule: enable `REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER=1` and configure a unique `REDMINE_PYTHON_FRONT_USERS_DETAIL_OWNER_TOKEN` plus `REDMINE_PYTHON_FRONT_USERS_DETAIL_SQLITE_DB` in the front and matching owner flag/token in Rails. Only anonymous, credential-free, query-free, empty-body numeric `GET /users/:id.json` may be Python-owned on SQLite/UTC after Rails visibility approval. Require a canonical anonymous role with `users_visibility=all` and no anonymous memberships, an active user with a persisted hidden-mail preference, one default email row, no UserCustomField definitions or target custom values, disabled Gravatar, an enabled REST API, and no loaded plugin or SQL write. The Python read-only SQLite snapshot must match the Rails digest before rendering. For this route only, reproduce the default Rack 3.2.9 weak body SHA-256 ETag and `Cache-Control: max-age=0, private, must-revalidate` after a Rails 204 preflight with `Cache-Control: no-cache` and no validators. Any changed cache policy or validator falls back to Rails. Conditional and Range requests stay on Rails. Recheck header parity when upgrading Rack or changing middleware. Cold SQLite schema introspection can conservatively fall back to Rails; warm the schema cache before checking the owner counter. All unsupported or changed cases use the ordinary Rails path. Disable the owner flag and restart the front to roll back; keep Rails as the authoritative fallback.

OAuth account owner rule: enable `REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER=1` with a unique `REDMINE_PYTHON_FRONT_MY_ACCOUNT_OWNER_TOKEN` and an owner-private absolute `REDMINE_PYTHON_FRONT_MY_ACCOUNT_SQLITE_DB` path in the front, and set the matching owner flag and token in Rails. Only a canonical, query-free, empty-body OAuth Bearer `GET /my/account.json` for an active non-admin ordinary user may be Python-owned on SQLite/UTC. Rails must authenticate the token and complete its normal callbacks before approving a bodyless private 204. Reject API keys, Basic auth, cookies, alternate identity and conditional headers, user custom fields or values, missing preferences or a unique default email, plugin registries, SQL writes, changed controller source or callback inventory, changed helper or JSON encoder sources, and stale data. The Python front forwards the Bearer token only to Rails; its renderer receives only the approved user ID and digest, verifies them in one bounded query-only snapshot, and emits no `api_key`. Require a second identical Rails approval and use its current security headers. Forward an ordinary first or second Rails 204 exactly once, and strip all private approval headers from public traffic. Match the native weak body ETag and `Cache-Control: max-age=0, private, must-revalidate`; recheck real HTTP header parity after middleware changes. Any unsupported request or uncertainty stays on Rails. Disable the front owner flag and restart it to roll back.

Projects index owner rule: enable the front and Rails owner flags with a unique token and an owned SQLite path only for anonymous, credential-free, query-free, empty-body `GET /projects.json` on SQLite/UTC. Rails must approve the materialized default query, at most 25 active public root projects, their exact ordered IDs and count, canonical anonymous permissions, and a digest of the rendered state. Reject raw `Forwarded` and other identity headers, loaded plugins, SQL writes, changed authorization, malformed approval fields, and any digest or snapshot mismatch to the ordinary Rails path. Within one SQLite read snapshot, check byte lengths before fetching role permissions or project scalars; keep the 16,384-byte role cap and Ruby/Python digest schema paired. Test oversized multibyte drift and malformed types whenever fields change. Preserve exact JSON, private cache policy, weak ETag, and Rails fallback parity; cold schema introspection may conservatively fall back. Restrict tests that assert Python ownership approval to SQLite; keep Rails fallback checks in the other database matrix jobs. Disable the owner flag and restart the front to roll back.

Projects XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECTS_XML_OWNER` off by default. Enable it on both Rails and the front only with a unique private token, a trusted public host, an absolute guarded SQLite database path, and `TZ=UTC`. Only canonical anonymous, credential-free, query-free, empty-body `GET /projects.xml` with at most 25 active public root projects and the reviewed default columns is eligible. Rails completes its normal identity, visibility, query, count, callbacks, and project selection before a bodyless private 204 approval; an exact source, method-owner, callback, Builder, and middleware guard must pass. The marked SQL observer permits SELECT and only the exact reviewed read-only `PRAGMA table_xinfo` forms. The front requires two matching approvals around one bounded query-only SQLite snapshot, verifies the complete selected set and digest, and returns byte-identical Builder XML with native stable headers. Plugins, custom project data, nondefault columns, uncertain values, non-SQLite adapters, changed data, and malformed approvals keep the ordinary Rails response. Isolated PostgreSQL, MySQL2, and Trilogy tests verified native fallback; local Puma/TLS tests verified empty/one/25-row parity, races, and a marker-independent synthetic plugin callback/view once per external fallback. A plugin that inspects the first internal private marker may behave differently; this pilot does not certify 30 unchanged plugins. Disable the flag and restart the front/Rails pair to roll back.

Project detail XML owner rule: keep `REDMINE_PYTHON_FRONT_PROJECT_DETAIL_XML_OWNER` off by default. Enable it on Rails and the front only with a unique private token, the same trusted public host, an absolute guarded SQLite database path, and `TZ=UTC`. Only a canonical credential-free, query-free, empty-body `GET /projects/:positive_id.xml` for one anonymous active public root project is eligible. Rails completes its normal lookup, authorization, callbacks, and project selection before a bodyless private 204 approval. Pin the reachable source, runtime method owners, callback state, Builder behavior, and SQL observer; allow only reviewed `SELECT` and exact read-only schema introspection. Require two matching typed approvals around one bounded query-only SQLite snapshot and matching database/WAL identity before returning exact native XML bytes and stable headers. Parent/default associations, memberships, custom fields or values, loaded plugins, non-SQLite adapters, changed state, and malformed approvals remain on ordinary Rails. Check the existing project-list guard when editing `ProjectsController`, because both owners pin that controller and its callbacks. A marker-independent synthetic plugin passed one callback and view invocation per external fallback; marker-aware and thirty-plugin parity remain unverified. Disable the flag and restart the front/Rails pair to roll back.

Shared project XML guard maintenance rule: when changing `ProjectsController`, either project XML guard, the customizable mixin, or their integration tests, update every dependent source hash from reviewed committed bytes and test both list and detail ownership. The list guard must pin the customizable mixin source and lower method owners, compare each selected project's bound custom-field methods with the class methods, and require a plain empty array from the native visible-value method inside the marked SQL observer. Keep method drift and unexpected values on Rails. Recheck native/Python body and stable-header parity through Puma/TLS for both XML routes, non-SQLite fallback, and callback/view counts with a marker-independent plugin before enabling a revised pilot.

SQLite WAL maintenance rule: ordinary readers may change the `-shm` file's contents and timestamps. Keep its no-follow regular-file check, process ownership, private write permissions, bounded size, and stable device, inode, owner, group, mode, and size; do not require stable SHM contents or timestamps. Continue comparing the main database and `-wal` file's full contents and identity before and after the read, and retain both Rails approvals and the typed digest. When changing this boundary, test an ordinary WAL read without a keeper connection and verify fallback on WAL changes, SHM replacement, symlink, permission, size, and owner drift.

Project detail default-version owner rule: extend the opt-in Python-owned canonical `GET /projects/:id.json` only after normal Rails authorization for an active public root project on SQLite/UTC with no loaded plugin, project custom fields, parent, or default assignee. A default version must be a real version belonging to that same project, with a bounded UTF-8 name. Rails must pin the API view, the JSON builder and API helper source/owner, and the reviewed ActiveSupport/JSON encoder source, state, and canary for JSON 2.21.2 or 3.3.0, then approve the exact project/version IDs and version name through one length-delimited SHA-256 digest. The front must reject missing, malformed, or duplicate version approval headers. Python must recheck the project binding, row types, name byte limit, and digest in its bounded read-only SQLite snapshot before rendering `default_version` in the Rails field order. Unknown JSON versions, changed serializer settings, stale associations, and unsupported requests fall back to Rails. Keep the two JSON profiles and Ruby/Python digest schema paired; verify exact Rails bytes under both reviewed versions. Disable `REDMINE_PYTHON_FRONT_PROJECT_OWNER` and restart the front to roll back.

### Direct project JSON route gate (not implemented)

The current project detail owner still calls Rails for each request. Do not bypass that preflight on the strength of an empty `plugins/` directory or an operator flag: the authoritative plugin registry and prepared callbacks live in Rails processes, and the front currently inherits Rails response headers. A direct Python response needs all of the following gates before activation:

1. Restrict the first candidate to an anonymous, credential-free `GET /projects/:id.json` with a canonical positive numeric ID, exact raw and decoded paths, an empty query and body, and a reviewed host and request-header allowlist. Sessions, API keys, OAuth, forwarded identity, conditional requests, alternate formats, and unknown headers stay on Rails. Only SQLite/UTC and an immutable, pinned production source generation are eligible.
2. Establish an authoritative no-plugin lease for **every** Rails worker that can serve the private socket. A trusted supervisor must bind each worker's process identity, socket inode, source and middleware generation, loaded plugin registry, and prepared hook state to the lease. A separate trusted supervisor UID must own the lease file and directory; the web and plugin UID may open the regular file read-only and hold a shared lock, with no write access to the lease or directory. Reject symlinks and changed inodes, and hold that shared lock through each direct response. The trusted supervisor must take the exclusive lock and revoke the lease **before** allowing plugin registration or reload, worker replacement, source replacement, or shutdown; pin the loader and registration paths to require that acknowledgment. A missing worker attestation or uncertain transition sends the request to Rails. An unchanged Ruby plugin must keep its existing Rails route and hooks; any loaded plugin disables this direct path.
3. Reproduce positive anonymous authorization in one bounded, read-only SQLite snapshot: verify the persisted REST/login settings, the unique anonymous principal and builtin role with `view_project`, absence of a `GroupAnonymous` role override, and an active public root project with no unsupported associations or project custom fields. Pin the relevant Rails authorization and serializer implementations. Treat malformed values, races, database replacement, unsupported adapters, and all denied or missing projects as Rails fallbacks; Python must not invent a 403 or 404 for this first slice.
4. Certify the exact JSON body and stable headers against live Rails for the same pinned generation, including content type and length, private cache policy, weak ETag, security headers, and absence of session side effects. Define and test the policy for generated request ID, runtime, and Date headers. Finish all lease and snapshot checks before sending any response byte; an uncertain result uses one ordinary Rails request.
5. Pass differential tests for authorization grants and denials, plugin load/reload and callback changes, worker restart, source/JSON/middleware drift, concurrent setting and project edits, Unicode, hostile request headers, database corruption, and rollback. Verify no direct response occurs during a lease transition, and rehearse disabling the direct flag while retaining the Ruby plugin host.

No revocable multi-worker plugin lease, independently certified direct-route header profile, or complete Python authorization proof exists yet. This route remains Rails-preflight-owned until those gates pass; the design is not permission to enable direct serving in production.

Maintainer rule: a change to plugin loading or registration, worker lifecycle, authorization, source deployment, or response middleware invalidates any future direct-route certification. Keep direct routing disabled until the new generation, lease protocol, and full differential matrix are reviewed again.

Wiki index owner rule: keep `GET /projects/:identifier/wiki/index.json` Python ownership opt-in and limited to anonymous, credential-free, query-free, empty-body canonical paths on SQLite/UTC with at most 25 pages and no loaded plugin. Rails must run normal authorization and page loading, then approve an exact ordered ID list and digest; Python must recheck the complete page set, role, project, wiki, content, and bounded scalars in one read-only snapshot. Bind the actual `page.project` and `page.parent` values rendered by the RSB view, not only matching association IDs. Treat an empty SQLite datetime string as Rails' nil timestamp while rejecting other malformed dates. Reject raw `Forwarded` and unsupported requests, malformed approvals, changed cache policy, and stale snapshots into the ordinary Rails path. Recheck exact JSON and weak ETag/private cache parity after middleware changes. Run Python ownership parity tests only on SQLite, with the skip before data edits, while Rails fallback tests run on every supported adapter. Disable the owner flag and restart the front to roll back.

Wiki detail owner rule: keep the exact current-page JSON owner opt-in, anonymous, credential-free, query-free and SQLite/UTC-only. Rails must finish authorization, page lookup and `controller_wiki_show_before_render` before approval, then require an empty hook listener list and no loaded plugin so a stale Python snapshot can fall back without repeating a callback. Bind the actual project, parent and author values rendered by `show.api.rsb`, including the default author-name format and nil datetime semantics; a matching row ID alone does not prove association parity. Check byte lengths before reading role permissions, page text and other variable scalars in one read-only SQLite snapshot, and keep the full text cap and typed Ruby/Python digest schema paired. Reject raw `Forwarded`, changed authorization or cache policy, malformed approval, SQL writes and snapshot drift to one ordinary Rails response. Restrict ownership parity tests to SQLite before any data edits, but retain fallback tests on every supported adapter. Compare exact bytes, private cache policy and weak ETag against a live Puma/TLS route after middleware changes. Disable `REDMINE_PYTHON_FRONT_WIKI_DETAIL_OWNER` and restart the front to roll back.

Wiki prior-revision owner rule: limit opt-in Python ownership to a canonical anonymous `GET /projects/:identifier/wiki/:title/:version.json` for an uncompressed revision strictly older than the current content. Rails must authorize both wiki view and edit history, run the show hook, and approve the exact revision row, current content, rendered associations, and typed digest before Python reads a bounded SQLite/UTC snapshot. Treat only a single `PRAGMA table_xinfo(...)` schema inspection as read-only in the SQL observer; reject every other non-`SELECT` statement so real writes force Rails fallback. Keep compressed data, plugins, credentials, aliases, conditional requests, changed digest or cache policy on the ordinary Rails path. Verify exact JSON bytes, private cache and weak ETag against live Puma/TLS, and test the owner counter plus read-only database integrity. Disable `REDMINE_PYTHON_FRONT_WIKI_REVISION_OWNER` and restart the front to roll back.

Private wiki index owner rule: enable `REDMINE_PYTHON_FRONT_WIKI_PRIVATE_INDEX_OWNER` only for a single administrator API key reading a canonical private root project's `GET /projects/:identifier/wiki/index.json` on SQLite/UTC. Rails must authenticate, authorize, load the complete ordered page set, and approve a bounded digest before Python uses one read-only SQLite snapshot. A first-use API token update or any other SQL write must retain the ordinary Rails response. Before approval, prove that `record_project_usage` will not save: the administrator's persisted, unchanged preference must contain canonical bounded recent IDs with this project first, within the effective recent count (raw nil means the Rails default of three), and canonical bookmarks excluding this project. First visits, reordered recents, bookmarks, malformed preferences, plugins, unsupported credentials or requests, and stale snapshots fall back so Rails keeps its preference side effect. Preserve exact JSON, private cache, and weak ETag parity; verify first-visit fallback and the next owned response over live Puma/TLS. Disable the owner flag and restart the front to roll back.
Positive ownership and parity tests must skip before test-specific data edits on non-SQLite adapters, while Rails fallback tests still run there.

The private 2026-12-09 plugin smoke record does not satisfy the plugin gate: 22 of the original 30 passed limited smoke tests, seven were blocked, and one failed. Four of those 22 carried confirmed security findings in that historical record; later findings are tracked separately and are not included in its count. Replacement plugins must not be counted as the original popular 30.

Plugin evidence rule: verify the pinned manifest, all recorded stage log digests, and the exact Redmine baseline before reusing a smoke result. A confirmed security finding must remain excluded until its source or a separately validated core guard repairs the issue; a smoke pass and internally consistent metadata are not security approval. A historical or incomplete smoke run must remain explicitly uncertified. Keep the manifest, execution logs, and third-party plugin source in private local storage; do not commit them under `docs/` or count replacement plugins toward the original 30.

The pinned Redmine Logs host guard now blocks GET and HEAD deletion and requires an administrator HTML POST with Rails CSRF protection. The plugin remains excluded: deployment writer/rotation risk and complete feature, database, and combined-plugin compatibility are not cleared by these guards.

## Migration sequence

1. Freeze the reference release, select and pin the 30 plugins, export expanded Rails routes and permission behavior, and establish a Python-versus-Ruby differential harness on disposable databases. Record every route and job as Ruby-owned, Python-shadowed, or Python-owned; do not infer ownership from GitHub language percentages.
2. Put a Python ASGI front controller in front of the private Rails compatibility process. Preserve session, API key, CSRF, streaming, upload, and plugin route behavior. Move project and issue read APIs first, then their writes only after authorization, callback, and transaction parity. Keep the Ruby plugin host available at every stage.
3. Move users, roles, workflows, custom fields, queries, wiki, files, time, search, mail, repository and remaining upstream domains. For each domain, certify the supported database adapters, all relevant routes and jobs, negative permissions, and plugin hooks before routing production traffic to Python.
4. Move the UI and background features, including Gantt, Scrum, Kanban, and RedMica-derived behavior. Complete Git-host push, pull or merge request, issue-reference, missed-event reconciliation, and outbound mapping for all four named hosts.
5. Complete the data, plugin, security, performance, rollback, and release gates before retiring any Ruby core route. The Ruby compatibility process remains while unchanged Ruby plugins are supported.

Each domain is an independently reviewable PR with differential evidence. A passing shadow comparison is not a production route migration, and a receipt is not a completed Git sync.

## Git synchronization contract

GitHub, GitLab, Bitbucket Cloud, and Azure DevOps webhooks are hints that a repository changed. Their commit arrays can be truncated, so the source of truth for changesets is a locally provisioned Git mirror. A connection must bind a Redmine Git repository to a stable external repository identity, including its provider instance. A verified, matching push creates a durable, idempotent pending sync. An operator updates the trusted mirror under the shared lock; the worker waits for the exact head identified by the authenticated event and asks Redmine to import changesets through its normal callback path. Failed work stays pending and can be retried. Automated missed-event reconciliation remains disabled; the explicit manual recovery below has separate operator authorization and audit. Never execute a URL, branch, commit message, or command from a webhook.

Provider contracts: [GitHub events](https://docs.github.com/en/webhooks/webhook-events-and-payloads), [GitLab webhook authentication](https://docs.gitlab.com/user/project/integrations/webhooks/) and [push events](https://docs.gitlab.com/user/project/integrations/webhook_events/), [Bitbucket Cloud signature validation](https://support.atlassian.com/bitbucket-cloud/docs/manage-webhooks/) and [events](https://support.atlassian.com/bitbucket-cloud/docs/event-payloads/), and [Azure DevOps webhook authentication](https://learn.microsoft.com/en-us/azure/devops/service-hooks/services/webhooks?view=azure-devops) and [service hook events](https://learn.microsoft.com/en-us/azure/devops/service-hooks/events?view=azure-devops). GitLab signed webhook headers require GitLab 19.0 or later with signing tokens enabled; older versions cannot authenticate to this gateway. Azure DevOps service hook examples use GUID-shaped dummy ref object IDs, whereas its [Git Push REST API examples](https://learn.microsoft.com/en-us/rest/api/azure/devops/git/pushes/list?view=azure-devops-rest-6.0) show the 40-character Git object IDs required by this importer.

Pull or merge requests require their own normalized, versioned model and periodic reconciliation. Issue status changes and outbound host writes require explicit mapping, loop prevention, and permission tests. A webhook receipt alone is not synchronization.

## Immediate delivery slice

The current safe subset accepts a verified GitHub, GitLab, Bitbucket Cloud, or Azure DevOps push. First sync activation binds a fresh repository with no existing Changesets. A deleted connection can be replaced before its first import while the repository remains empty; after imported history exists, replacement requires a valid checkpoint and matching Changeset. Only one enabled connection may bind that repository, and receipt-only connections cannot be promoted through validation-skipping saves. The repository row stores a durable ref/SHA checkpoint that survives connection replacement; the private bridge advances it atomically with verified delivery completion. A previously imported delivery may be satisfied from an existing Changeset without advancing the checkpoint. Worker and Rails mirror validation reject grafts, shallow repositories, alternate object stores, and replacement refs; Git replacement objects and lazy object fetches are disabled for worker checks and the isolated Rails bridge process. Provision a complete local mirror, not a partial clone. The mirror must have one local head matching the verified ref/SHA. GitLab, Bitbucket Cloud, and Azure DevOps additionally require a before SHA: a nonzero value must be an ancestor of that exact head, and an all-zero value denotes branch creation. The operator updater and worker take the same mirror-directory lock. Force pushes, branch deletion, automatic missed-event reconciliation, automatic fetching, and multi-host workers remain outside this subset.

### Process one signed pending push

As the non-root application worker UID, inspect one retry-ready delivery with canonical database IDs:

```sh
python3 tools/git_host_sync_pending_inspect.py --connection-id 41 --repository-id 72 --delivery-id 91
```

The bounded result contains the provider, ref, before/after SHAs, repository checkpoint, binding identity digest, and `observed_at`; `authoritative` is always `false`. It is a point-in-time database observation, not a claim, lease, one-time grant, fetch permission, or proof of the current provider head. It never returns a remote URL, token, or mirror path. Match the provider and ref against the separate operator-owned fetch configuration yourself. A missing, delayed, completed, failed, mismatched, or unbound delivery is refused without changing the database or mirror.

As the separate non-root mirror operator UID, use the existing fixed-host manual fetch or trusted private fetch bootstrap with its owner-only configuration and an independently confirmed expected SHA. The application worker cannot read that operator credential or run the fetch on its behalf. After the fetch succeeds, run only the selected delivery as the application worker UID:

```sh
python3 tools/git_host_sync_worker.py --connection-id 41 --repository-id 72 --delivery-id 91
```

Targeted mode shares the normal single-worker and mirror locks, rechecks the exact ready binding, provider/ref/SHAs and checkpoint, and then uses the existing Git verification and Rails import transaction. It does not enumerate or retry another pending delivery. Its import and retry result is subject to the same 12-attempt limit as the ordinary worker. The no-argument worker still processes every ready delivery. An inspection can become stale before fetch or import; rerun it and investigate any refusal. Neither command adds automatic fetching or cross-UID coordination.

Maintainer rule: keep the target bridge read-only and data-free on refusal; validate exact IDs and the fixed response schema in the Python caller. Add paired Ruby producer and Python consumer schema tests, including malformed field types, whenever target payload or provider fields change. The inspector output must remain non-authoritative, and targeted mode must never call the list or reconcile commands. Preserve the existing worker, mirror, and repository lock order and test concurrent replacement, retries and unrelated pending deliveries.

The owner-operated `python3 tools/git_host_sync_reconcile_inspect.py CONNECTION_ID REPOSITORY_ID` command can inspect one existing sync binding against its trusted local mirror after a suspected missed webhook. It uses the same owner-only registry, worker and mirror locks, and bounded Rails repository lock. `possible_missed_event` means that one validated local head strictly descends from the checkpoint and no pending or failed delivery was observed in two matching database reads. `up_to_date_at_mirror`, `queued_work`, and `uninitialized` are also historical local observations. The command performs no provider request or import and cannot prove current host state; ingress immediately after the second read remains possible. Investigate the provider and signed delivery history before taking any action. Keep all schedulers for the same binding under one application root; multi-root and multi-host locking are unsupported.

Maintainer rule: keep missed-push inspection read-only. Accept only canonical positive decimal IDs, validate the exact active binding and checkpoint Changeset in both Rails samples, pass the observed sole-head SHA as `LocalGit.verify_push`'s expected value, and classify a candidate only after checkpoint ancestry and a different head SHA are proved. Preserve the worker-to-mirror-to-repository lock order, no-network Git environment, 300-second propagated deadline, sanitized bounded output, and four-provider/three-database race and identity tests. An unsigned mirror observation must never create a delivery, advance a checkpoint, or authorize changeset or issue writes.

Credentialed Git host readback now requires a local Rails broker before any provider request. The fetch UID owns the binding and token files in 0700 directories with 0600 files. A distinct Rails UID runs the broker and all Rails/plugin initialization; the Rails UID must be unable to traverse the credential directories. Install the application source as root-owned, without group or other write permission. Install `/etc/redmine/git-host-rails-broker/policy.json` as root-owned mode 0644 with exactly `version`, `fetch_uid`, `broker_uid`, and `ipc_gid` (positive integer IDs, version 1, distinct UIDs). The policy directory must be root-owned and not group or other writable. The fixed socket path is `/run/redmine-git-host-rails-broker/bridge.sock`; create its parent as root:`ipc_gid` mode 0750 and the socket as root:`ipc_gid` mode 0660. Only the fetch and Rails UIDs belong to this IPC group. A root-owned systemd socket unit should create the socket and pass it as fd 3 to a service running `/usr/bin/python3 -I -S /opt/redmine/tools/git_host_rails_broker.py` as the Rails UID. Set `LISTEN_PID`/`LISTEN_FDS` through systemd socket activation; do not manually start the service with an arbitrary socket. Give the service no DAC-bypass capability, hide the credential directories with `InaccessiblePaths`, and keep token values out of its environment. The broker checks client peer credentials; the client checks credentials on each reply. The Rails environment must obtain its database settings without exposing the provider token.

Stop the readback, discovery, snapshot, refresh and reconcile schedules before moving credentials to the fetch-only directories. Verify that the Rails UID cannot open a known token path, and that the fetch UID cannot run any direct `rails runner` bridge through the Git tools. Then start the socket and broker, run the synthetic broker privilege test and one bounded local readback with fake provider responses, and only then resume credentialed schedules. Missing policy, socket, correct UID, fixed source ownership or broker response refuses the command before a token or provider request. Signed-push and recovery Rails callers must run under a UID distinct from the fetch UID; their direct Rails subprocess guard also requires the root-pinned broker policy. If the host cannot enforce this separation, keep credentialed schedules stopped. On rollback, stop those schedules and broker, preserve the token-inaccessible directories, and assess whether token rotation is needed; do not restore same-UID Rails execution.

The separate provider-head readback command can check the configured sole branch after a possible missed push. Run it as the non-root fetch owner of both private 0600 operator configurations and the separate read-only API token. The binding configuration is the one described below for change-request readback; the mirror configuration is the existing manual fetch binding. The command requires the same fixed cloud provider in both configurations, a canonical remote derived from the bound repository path, and an active, unique, reference-only Rails sync binding with the expected stable repository identity. It accepts GitHub, GitLab Cloud, Bitbucket Cloud, and Azure DevOps. The branch comes from the mirror configuration, never from a response or command-line ref argument.

```sh
python3 tools/git_host_sync_provider_head.py --binding-config /private/redmine-git-readback/binding.json --mirror-config /private/redmine-git-fetch/binding.json --connection-id 41 --repository-id 72 --fetch
```

An explicit `--fetch` allows exactly three fixed-path provider GETs: repository metadata, one branch/ref, and repository metadata again. The command verifies the stable repository ID and canonical path before and after the branch read, requires an exact branch name and 40-character commit SHA, and rechecks the Rails binding and both private configurations. It follows no provider response URLs and returns only a point-in-time `provider_head_sha` with `authoritative: false` and `persisted: false`. Run `git_host_sync_reconcile_inspect.py` separately under its configured worker UID. Confirm that the worker registry selects the provider result's `ref` before comparing its local `mirror_head_sha` with `provider_head_sha`; the two commands have different file-ownership boundaries. A matching SHA does not authenticate an unsigned mirror observation or authorize an import. A mismatch requires investigation of signed deliveries and provider history before the existing manual fetch or any later recovery action. No Changeset, checkpoint, Issue, mirror, or delivery is written by provider-head readback. The three GETs are not an atomic provider snapshot, so a subsequent branch move or path reassignment remains possible. Live tenant token scopes and provider response variants require separate validation before deployment.

### Manual recovery after a missed push

The recovery commands authorize one fast-forward import from an existing checkpoint to one provider-observed branch tip. They never create a webhook delivery or run unattended. Recovery is disabled without the fixed `/etc/redmine/git-host-recovery/verification.json` public verifier, the separate confidential `rails-launch.json`, an operator signing key, and a plugin-free Rails process. An administrator must provision a unique deployment ID and Ed25519 key per environment. `/etc` and `/etc/redmine` must be root-owned and not group/other-writable; their recovery child directory and both fixed files must share one root or delegated administrator UID distinct from the importer. The launch file must be mode 0640, owned by that administrator and grouped to the importer EGID. The operator must not be in that group or have launch-file read access. The operator-owned 0600 manifest must bind the verifier digest, key fingerprint, deployment ID, importer UID/GID, lock directory, and administrator/launch file stat identity. The operator reads the public verifier and manifest, never Rails boot secrets.

All web Rails and importer processes must use the same effective UID and GID, with one administrator-pinned 0700 repository lock directory owned by that UID. The separate mirror-fetch UID and Rails importer must be able to open and exclusively flock the **same mirror directory inode** in both directions; an unreadable mirror or unsafe directory mode disables recovery. This is a single Linux host procedure for complete public SHA-1 Git mirrors on the four fixed cloud hosts. Stop if any role, lock, file ownership, plugin, provider token scope, or trusted one-way artifact transfer precondition cannot be verified. The operator token needs only provider read access. Keep signing keys, tokens, grants, Rails launch values, private registries, and probe output out of Git and logs.

1. Investigate the signed delivery journal and run the read-only mirror and provider-head checks above. Require one active sync binding, an existing checkpoint Changeset, and no pending or failed signed delivery. Obtain the exact target SHA from a fresh provider-head observation and use a new 32-hex challenge.
2. As the importer UID, capture a before-binding artifact with `python3 tools/git_host_recovery_binding_snapshot.py --connection-id 41 --repository-id 72 --challenge "$CHALLENGE" --output /private/importer/before.json`. Transfer only its canonical nonsecret bytes into a new operator-owned 0600 file under an owner-only directory; the deployment must provide and rehearse this one-way transfer.
3. As the separate operator UID, start the signer with `python3 tools/git_host_recovery_grant.py --binding-config /private/operator/binding.json --mirror-config /private/operator/mirror.json --key-file /private/operator/key.pem --manifest /private/operator/manifest.json --before-snapshot /private/operator/before.json --after-snapshot /private/operator/after.json --output /private/operator/grant.json --challenge "$CHALLENGE" --connection-id 41 --repository-id 72 --expected-head "$TARGET_SHA"`. It performs three bounded provider GETs and emits one `awaiting_after_snapshot` JSON line to stderr. Only after that line, use a second importer session to capture the after artifact with the same snapshot command and a new importer output path. Atomically transfer its nonsecret bytes to the new operator-owned after path within the signer's at-most-60-second monotonic wait. If the transfer, binding, provider readback, or deadline fails, discard the attempt and start again with a new challenge; do not reuse an expired grant.
4. Use the existing operator mirror-fetch command with the same fixed mirror configuration and `--expected-sha "$TARGET_SHA"` to fetch the signed target under the shared mirror flock. Transfer the signed grant envelope into a new importer-owned 0600 file under an owner-only directory; do not transfer the private key or provider token. As the importer UID, set the trusted `REDMINE_GIT_SYNC_REGISTRY` and `REDMINE_GIT_SYNC_MIRROR_ROOT` paths and run `python3 tools/git_host_recovery_apply.py 41 72 /private/importer/grant.json` before its 300-second expiry.
5. Confirm one `completed` audit with a read-only importer-side database query, the exact target checkpoint and complete Changeset range; a byte-identical replay before grant expiry may return `completed` without new writes only while the mirror still points at the signed target. If a later signed webhook advanced the checkpoint, a replay before grant expiry may return `superseded` only when the audit, delivery, Changeset and mirror agree. A refusal leaves the checkpoint, new Changesets, Issue links and audit unchanged. Investigate and issue a fresh grant instead of editing or deleting an audit. To disable recovery before an apply, remove the fixed verifier through administrator change control; after a completed apply, preserve the audit and imported history during code rollback.

Maintainers must retain raw-byte Ed25519 verification against the fixed administrator key, strict grant and deployment binding, bounded provider readback, mirror-directory flock before repository flock and database row locks, exact old-to-target revision-set import, and post-audit verifier/expiry/launch checks before commit. Ingress must revalidate the current secret, binding and normalized event under its connection row lock before recording a signed delivery; a concurrent secret rotation returns 401, and binding or lock drift returns 503 without a receipt. Preserve rollback and race tests on SQLite, PostgreSQL and MySQL with both supported MySQL adapters and four-provider identity tests. The operator snapshot and provider observation hashes are audit evidence, not import authority; Rails independently validates the grant, current database and mirror. No live deployment or plugin compatibility has been certified by the synthetic tests.

Operational rule: invoke sync imports only through the owner-operated Python worker and its isolated Rails CLI. In-process calls to `SyncBridge.import` bypass the worker's verification of the authenticated event and local head and sanitized Git environment. Every mirror writer must hold the shared directory lock and advance the sole local head only by fast-forward. Revalidate the authenticated event, object graph, transaction rollback, and repository bindings before changing this boundary.

Engineering rule for any future networked mirror writer: keep the provider and canonical public HTTPS remote in an owner-only local binding, pin the validated public IP for that host, reject inherited home-directory credentials and hooks, attest the freshly fetched branch tip, and preserve the shared mirror lock and the worker's independent signed-delivery and checkpoint checks before import.

Automatic signed-push rule: activate one-delivery passes only after a sole-head mirror and its matching Changeset checkpoint are established. Run `git_host_mirror_private_fetch.py --serve-config` through the root-owned source-only `/usr/bin/python3 -I -S` bootstrap as a separate mirror-operator UID. Keep the operator's fetch, credential and service JSON files in a 0700 private directory; place its 0660 Unix socket in a separate operator-owned 0710 or 0750 directory with a dedicated application-connect group. The application UID must have only its own 0600 coordinator config, registry and mirror read access. Schedule `git_host_sync_auto.py --config` with the fixed registry and mirror-root environment, and retain the single-worker lock for each pass. The read-only `next` bridge must select the oldest ready signed delivery only on the established repository `checkpoint_ref`, assembling its target under one repository lock and database transaction. An unset checkpoint or no matching delivery returns empty; pending deliveries on other refs remain untouched and must not starve the configured ref. Pin the canonical mirror path and device/inode, full provider/URL/ref fetch binding and connection digest; recheck the fetch binding under the mirror lock before network and before ref update. Require one EOF-terminated frame and peer credentials before fetch. An already imported pending delivery skips fetch and uses the exact-target worker's `satisfy` path; target drift or a pre-handoff fetch refusal leaves its retry count untouched. Rehearse first import, repeat-empty, later-head satisfaction, and in-flight shutdown with a disposable database and controlled transport. Stop the timer and operator service to roll back; preserve the mirror and signed delivery journal. This path does not bootstrap branches or recover missed webhooks.

README status rule: keep the root Git-host summary aligned with implemented opt-in behavior. Name cloud hosts precisely, state the prebootstrapped single-branch mirror and checkpoint plus separate operator-service and scheduler requirements, and leave missed-webhook reconciliation marked unfinished until it is implemented and verified.

The repository's persistent reference-only flag also reserves its import path after an enabled connection is deleted. Legacy UI and scheduled fetches must remain disabled during connection replacement, including when a caller holds a stale repository object. A registry import without a current enabled binding is rejected. On Windows, a repository that was previously activated for sync remains fail closed after connection deletion.

The optional operator fetch command adds a bounded, read-only network step for public repositories on the fixed GitHub, GitLab, Bitbucket Cloud, and Azure DevOps cloud hosts. An owner-only local file fixes the mirror, provider, canonical HTTPS URL, and sole branch. The operator supplies the after SHA of a verified pending delivery; this command cannot authenticate a delivery and must never be used as an import authority. It holds the existing mirror-directory lock from validation through fetch and either first-head creation or fast-forward ref update. A fixed-host public IPv4 answer is pinned for libcurl, with redirects, proxies, credentials, alternate protocols, local URL rewrites, Git includes, hooks, and external filters disabled or rejected. The fetch subprocess fixes `HOME`, `XDG_CONFIG_HOME`, and `CURL_HOME` to `/dev/null` so user-home credential files cannot supply authentication; its explicit Git configuration also disables credential helpers and reference-update hooks. The fetch downloads Git objects, reads the single fetched branch tip from a temporary `FETCH_HEAD`, and removes that file. To initialize a mirror, create an owner-owned bare repository with no refs and a symbolic HEAD matching the configured branch (for example, `git init --bare --initial-branch=main`). The fetch creates the first and only branch only when the freshly fetched tip exactly equals the operator-supplied expected SHA; a zero-SHA compare-and-swap prevents a concurrent ref from being overwritten. For an existing sole head, the expected commit must remain both a descendant of the current head and an ancestor of the fetched remote tip. A stale owner-controlled `FETCH_HEAD` from an interrupted attempt is removed before fetching; unsafe residue is rejected. A successful command leaves no remote-tracking ref or `FETCH_HEAD`. The Python worker still verifies the authenticated delivery and repository checkpoint under the same lock before the Rails import. A missing or rewritten remote branch, non-fast-forward change, or mismatch in the signed pending delivery requires operator investigation. Multi-branch mirrors, automated polling, self-managed hosts, multi-host locking, and missed-event reconciliation remain open. Bound fetch time, memory, and individual output-file size are not an aggregate disk quota; provision one on the mirror filesystem.

For one explicitly selected private repository on a fixed cloud host, install the fetch scripts and all imported `tools` sources in a root-owned, group/other-nonwritable source-only tree. Remove `__pycache__` and `.pyc` files before activation; an operator-writable development checkout cannot be the private fetch entry point. Run the trusted bootstrap as the non-root mirror operator with `/usr/bin/python3 -I -S`:

```sh
/usr/bin/python3 -I -S /opt/redmine/tools/git_host_mirror_private_fetch.py --config /private/redmine-git-fetch/binding.json --credential-config /private/redmine-git-fetch/credential.json --expected-sha "$TARGET_SHA"
```

The binding file is the existing owner-only mirror, provider, canonical HTTPS URL, and sole-branch configuration. Place the separate credential JSON outside every Git worktree, bare mirror, and source tree, under an operator-owned mode 0700 directory; the file must be operator-owned mode 0600 with exactly `version` (integer 1), `provider`, `remote_url`, `username`, and `token`. Its provider and URL must exactly match the binding. Never put the token in argv, environment variables, a Git configuration, logs, or the repository. The bootstrap verifies its fixed code origins and interpreter before importing the fetch module. The fetch resets inherited credential helpers and gives Git only the fixed helper for the exact HTTPS host and path, then rechecks the credential file after fetching and before the local ref compare-and-swap. The legacy public-fetch command rejects `--credential-config` without the trusted bootstrap. Revocation or rotation requires a new operator-only credential file and a fresh fetch attempt; a changed file during a fetch refuses the ref update. An operator with the token and mirror already controls fetch initiation, so protect that UID and its token store. Stop invoking the private bootstrap to disable this optional path; retain the mirror and signed sync records for investigation. A fetched object never creates a delivery or authorizes an import. Validate live token scope, TLS trust, installed ownership, and provider behavior before production activation.

This slice establishes real, opt-in **GitHub, GitLab, Bitbucket Cloud, and Azure DevOps push to changeset** paths using administrator-provisioned local mirrors. Existing receipt-only connections remain receipt-only. The manual public or private repository fetch command can initialize an empty sole-head mirror or advance an existing one; automatic polling, current-state pull request synchronization, and deleted or rewritten history follow in later slices. This slice does not claim complete Python migration or full Git-host synchronization.

The next change-request slice stores selected signed, repository-bound pull or merge request state events in an immutable child event table and exposes a bounded management JSON listing. GitHub opened, reopened, edited, synchronized, closed, and draft-transition actions; GitLab merge request hooks; Bitbucket Cloud created, updated, fulfilled, and rejected events; and Azure DevOps created and updated events are eligible. It never imports issue or review data, fetches a repository, or treats the latest arrival as authoritative state. Reconciliation, comments, reviews, branch associations, and issue linkage remain future work. Preserve the existing signed ingress, repository binding, replay, and API-key authorization rules when extending this journal.

Engineering rule for later PR/MR work: add a provider event only with a repository-bound fixture and a negative identity test, store no raw webhook body or provider credential, and keep the event journal append-only until a separate ordered reconciliation contract is reviewed. The management API must retain the direct-TLS signed envelope, header API key, project permission, and bounded result limit.

The observation endpoint is a read-only, timestamp-ordered view of this append-only journal. It never updates a materialized state row. Equal-time disagreements and comparison overflows return no selected state, and every response is marked non-authoritative. Provider API reads with separately managed credentials and freshness checks are required before claiming the actual current PR/MR state; no webhook-only ordering heuristic can establish that no event was missed.

An operator-only readback command can now compare one known pull or merge request with the provider's current API response. It requires a sync-enabled, active, unique, reference-only repository binding, a private operator binding file, a separate private read-only API token file, and an explicit `--fetch` flag. It makes exactly one GET to the configured provider API, verifies the returned stable repository identity and request number, and returns the point-in-time provider state and its difference from the signed event journal. It does not write Redmine state, discover requests absent from the journal, schedule polling, or repair missed deliveries. A `same` comparison only means the selected fields agree at that read; the journal observation remains non-authoritative. Azure DevOps omits PR URL comparison when the API does not supply `_links.web.href`.

Provision both files as regular 0600 files under an owner-only directory with no symlinked path components, and run the command as that non-root owner. Use a provider token limited to repository or pull-request read access; webhook signing secrets are not API credentials. Example for a GitHub connection (replace the example IDs and paths with the exact existing connection binding):

```json
{"version":1,"connection_id":41,"project_id":5,"provider":"github","provider_instance":"github.com","external_repository_id":"12345","repository_path":"example/sync","token_file":"/private/redmine-git-readback/token"}
```

For Azure DevOps, additionally set `external_project_id` to the lower-case project GUID; `repository_path` is `organization/project/repository`. GitLab `provider_instance` is a lower-case DNS hostname, with HTTPS on port 443 only. If a repository path changes, update the operator binding before readback. The command rejects private or mixed DNS answers, non-canonical host paths, redirects, proxy routing, non-JSON or oversized responses, and mismatched response identities. It does not follow provider-supplied links.

Maintainer rule for later provider API work: keep API tokens separate from webhook signing secrets, match operator configuration against the immutable Redmine binding before DNS, construct fixed provider endpoints rather than requesting webhook or response URLs, and verify stable repository and project identities again in every response. Pin a public DNS answer while preserving the original hostname for TLS verification. Load only compiled system CA locations so inherited `SSL_CERT_FILE`, `SSL_CERT_DIR`, and `SSLKEYLOGFILE` cannot change trust or create key logs. Treat each result as a point-in-time read; a persistent or scheduled synchronization design needs its own freshness, authorization, idempotence, and missed-request discovery review before it can claim ongoing current state.

```sh
python3 tools/git_host_change_request_readback.py --config /private/redmine-git-readback/binding.json --connection-id 41 --number 7 --fetch
```

The separate operator discovery command defaults to the first ten currently
open pull or merge requests for one bound connection. It uses the same private
binding and token files. It first checks the active Redmine binding, then makes
one fixed provider list GET and at most ten serial detail GETs. Every detail
must confirm the bound repository identity and open state. A final Redmine
read rechecks the binding and reports whether the signed event journal contains
any event for each number. Its `possible_missing_event_numbers` are audit
candidates only; `coverage: first_page_only` does not certify that later pages,
closed requests, or inaccessible requests have no missed events. Journal
presence does not establish current state. The command does not write an issue,
repository, receipt, or synchronized state and does not follow response URLs
or pagination links.

```sh
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --fetch
```

An explicit `--pages 2` invocation inspects at most two pages, 20 distinct
numbers, and 22 fixed-host provider GETs. It checks journal presence through
the existing ten-number Rails bridge once per page and rechecks the active
binding after all reads. `coverage: bounded_pages_only`, `pages_fetched`, and
`max_pages: 2` describe this bounded audit, never a complete or synchronized
inventory. Offset pages can drift while requests are opened or closed. For
Bitbucket Cloud, a `next` link is validated only as an exact HTTPS API origin,
bound raw path, fixed filters, and next numeric page; the command constructs
its own URL and refuses opaque or unexpected cursors. No response URL is used
as a fetch target. A failed page, detail, or binding check emits no partial
result.

```sh
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --pages 2 --fetch
```

To audit terminal requests, select one state explicitly. Each invocation reads
only the first provider-filtered page, with at most ten listed requests and ten
fixed-host detail GETs. GitHub's closed list also contains merged requests; the
detail read selects only the requested state. Terminal modes do not support
`--pages 2`.

```sh
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state closed --fetch
python3 tools/git_host_change_request_discover.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state merged --fetch
```

The `first_provider_filter_page_only` coverage label describes this limited
read. `requested_state` records the selected state; `listed_terminal` counts
entries on that provider page, while `verified_closed` or `verified_merged`
counts entries confirmed by detail reads. `possible_missing_event_numbers`
contains bounded journal-presence audit candidates. The result is read-only
and non-authoritative: it neither inventories later pages nor establishes
complete Git-host synchronization.

Maintainer rule for discovery: preserve the default first-page output and
coverage label. Keep all page and offset URL parameters fixed and the two-page
budget explicit. Treat list entries only as candidate numbers; reject
cross-page duplicates, verify stable repository and project identities with
individual detail reads, check journal presence per ten-number page, then
revalidate the Redmine binding before reporting. Never turn a pagination
link, PR web URL, or webhook field into a fetch target. Preserve the strict
Bitbucket origin, port, raw path, and query validation; unsupported cursors
must fail closed until separately designed and tested.

The manual known-request audit checks at most ten distinct PR/MR numbers that
already have signed journal events. Start with `--after-number 0`; when the
result has `has_more: true`, use its `next_after_number` for another explicit
invocation. The command reads each number from the configured provider's fixed
detail API and compares only the normalized state with the final journal
observation. `same` means those two states agreed at the read; `different`
is a possible missed state-transition candidate, and conflicting or
indeterminate journal observations remain indeterminate. The command does
not compare titles or URLs, discover unknown closed requests, persist current
state, write issues, or repair deliveries. Its `journal_known_page` coverage
is not a full repository or synchronized-state claim.

```sh
python3 tools/git_host_change_request_known_audit.py --config /private/redmine-git-readback/binding.json --connection-id 41 --after-number 0 --fetch
```

Maintainer rule for known-request audits: verify the exact journal number
page, its `has_more` flag, and the active binding again after all provider
reads; any change or failure must produce no partial stdout or cursor. Keep
batch bridge responses limited to number, state, observation status, and
event time. Require an explicit operator invocation, read-only API token,
fixed-host GET, and bounded serial calls. A later persistent sync design
requires an independent freshness, authorization, and idempotence contract.

An operator can persist one bounded page of journal-known provider states with
`git_host_change_request_snapshot.py`. It uses the same owner-only binding and
read-only token files, verifies the active repository binding, reads at most ten
fixed provider detail URLs, and rechecks the exact journal page before one
transaction writes a run header and zero to ten child snapshots. This is a
point-in-time observation, not an authoritative current state or a signed
delivery. It does not change issues, changesets, or journal events. It does not
find unknown requests, follow provider pagination links, run on a schedule, or
repair missing webhooks.

```sh
python3 tools/git_host_change_request_snapshot.py --config /private/redmine-git-readback/binding.json --connection-id 41 --after-number 0 --run-id 12345678-1234-4234-8234-123456789abc --fetch --persist
```

Use a new lower-case UUIDv4 run ID for every fresh poll, including a later
page. Start at cursor zero and use `next_after_number` only when `has_more` is
true. Reuse the same run ID and cursor only after an interrupted invocation:
if that run committed, the command returns its original stored receipt with
`replayed: true` without reading the token or contacting the provider. A replay
does not detect a later provider change. If the current locked database binding,
saved operator binding fingerprint, or cursor differs, the command refuses the
retry. An empty page commits a header
too, so its run ID cannot be silently reused for another cursor.

The header stores connection and repository IDs, the cursor, run ID, binding
fingerprint, page digest, count, and recording time. Child rows store only the
request number, normalized provider state, fetch time, journal observation
status/state/time, and state comparison. No API token, raw response, title, URL,
or webhook body is stored. A `different` result is a possible missed state
transition that still needs operator investigation; `indeterminate` does not
imply agreement. The command is local operator-only and takes one owner-only
per-connection lock. It has a 300-second pass deadline, at most ten serial
20-second GETs, and no automatic retry. Its lock is a single-host control;
multi-host operation requires a separate lease design. Each connection is
limited to 100,000 run headers and 100,000 child rows, then new writes refuse
until an independently approved retention policy exists.

The operator binding is loaded under the local connection lock and read again
immediately before persistence or replay output. A changed binding, including
its repository path, Azure project ID, or token-file path, refuses the pass.
Configuration updates must coordinate on the same lock or wait for the pass
to finish: an uncoordinated edit after the final check cannot be excluded by
this single-process control.

For a bounded refresh of two consecutive signed-journal-known pages, use the
operator-only sweep with two distinct lower-case UUIDv4 run IDs. It composes
the existing one-page snapshot command and returns one or two historical
receipts plus a numeric continuation. Each page writes independently; the
sweep does not create an atomic two-page transaction.

```sh
python3 tools/git_host_change_request_snapshot_sweep.py --config /private/redmine-git-readback/binding.json --connection-id 41 --after-number 0 --first-run-id 12345678-1234-4234-8234-123456789abc --second-run-id 87654321-1234-4234-8234-123456789abc --fetch --persist
```

If `has_more` is true, pass the returned `next_after_number` to a later fresh
invocation with two new run IDs. If the sweep is interrupted, repeat the
original starting cursor and both original IDs: committed pages replay their
saved receipts, while an uncommitted page can complete. A failed second page
does not erase the first page. A timeout can occur after a page committed; a
Rails bridge already started by the child may finish its bounded operation
after the wrapper returns. An immediate retry may briefly refuse while that
bridge finishes. Keep the same IDs and cursor for a later retry rather than
assuming that timeout rolled back a page. The wrapper makes at most 20
fixed-host detail GETs and has a 610-second outer caller deadline with a
300-second hard timeout for each Python child process group. Rate limits and
provider errors do not trigger automatic retries.

The sweep reads only requests already present in the signed event journal.
It does not discover missing requests, schedule polling, change an Issue or
Changeset, or write to a Git host. Every receipt and the combined result are
`authoritative:false`; a replay remains historical and cannot prove current
provider state. Stop invoking this wrapper to roll it back. Keep any saved
snapshot rows for historical continuity.

The optional `git_host_change_request_reconcile_once.py` coordinator can
schedule one persistent historical audit pass for one connection and one
`open`, `closed`, `merged`, or journal-known mode. It uses the first provider
page for each discovery state (at most 11 GETs) or two known pages (at most
20 GETs). A fixed administrator policy, owner-only state, immutable child run
IDs, and a per-connection lock enforce a conservative rolling 24-hour gate.
Unexpected child exit or malformed output keeps the pass `inflight` until
manual recovery checks nested processes and committed receipts. Its candidates
are nonauthoritative audit leads; it cannot establish complete Git-host sync
or repair a missed webhook. GitHub terminal results explicitly identify the
shared first-ten closed-list limit with `coverage_limit`. See
[the coordinator contract](GIT_HOST_CHANGE_REQUEST_RECONCILE_ONCE_PLAN.md)
for provisioning, invocation, coverage, and recovery.

Maintainer rule for bounded reconciliation: stop the timer, hold the old
per-connection lock, and verify direct and separately grouped descendants have
ended before changing policy, state, child code, or dependencies. Keep the
initial known cursor at zero, enforce exact integer cursors and phase-specific
budget/gate invariants, and retain run IDs after uncertain failures. When the
child process graph changes, repeat the disposable SQLite partial-commit and
same-ID replay test; HTTP failures must pass through the bounded four-host
transport fixture. Report only historical `authoritative:false` candidates,
never a complete inventory or permission to repair a delivery.

### Event-driven refresh of signed-journal-known requests

An accepted, repository-bound change-request event now creates one durable
refresh request in the same transaction as its delivery and journal row.
GitHub, GitLab, and Bitbucket use the existing signed webhook checks; Azure
DevOps uses its existing Basic credential over trusted direct TLS. Duplicate
deliveries and body replays do not enqueue another request. The webhook
handler does not contact the provider.

An operator can schedule a conservative, one-pass invocation per connection:

```sh
python3 tools/git_host_change_request_refresh_worker.py --config /private/redmine-git-readback/binding.json --connection-id 41 --once --fetch --persist
```

Keep the owner-only binding and provider token separate from the webhook
secret. The worker account must own the application's `tmp/` directory, which
must not be group or world writable. Its fixed owner-only refresh lock under
`tmp/` serializes passes for a connection even when config paths differ; do
not relocate that lock per config file. Run schedulers for a DB and connection
through one application root; multiple roots, including on the same host,
cannot share this lock and are unsupported. A pass consumes at most one due
event and calls the existing snapshot child for a page beginning at that
event's number. It makes at most ten fixed-host detail GETs; up to nine higher
numbered journal-known requests may
share the page. The worker has a 430-second outer deadline and a 300-second
Python child-group timeout. A separately started Rails bridge can still
commit after that child times out. The saved queue UUID is reused on retry,
so an already committed page replays. Failures wait 5, 15, then 60 minutes;
the fourth failed attempt marks the request failed for operator investigation.
Do not schedule invocations in a tight loop or infer provider rate-limit
headroom from a successful pass.

The event is a trigger, not an ordering or current-state authority. A later
signed event for the same number may be the journal state compared by the
snapshot. Every result remains historical and `authoritative:false`. This
worker does not discover missing requests, update Issue or Changeset rows,
write to a Git host, or perform multi-host distributed locking. Stop the
scheduled invocations to roll it back, and retain the queue and snapshot
history. A failed request is not automatically reset by this slice.

The existing management `change_requests` JSON listing now includes a
`refresh` object for each event with a queue row. It reports only the stored
`pending`, `completed`, or `failed` processing status, attempt count, retry
time, processing time, and sanitized error code. A delayed retry remains
`pending` with a future `next_retry_at`; `refresh: null` means the event has
no queue row, as with older history. `completed` means a saved historical
provider snapshot satisfied that queue item, not that the provider is still
in that state. Investigate terminal failures separately. The listing retains
its 100-event bound and existing direct-TLS, header-API-key, project
permission, JSON, and no-store gates. Keep queue metadata reads bounded to
the authorized connection and listed event IDs; never use this projection
as provider-state or issue-link authority.

An application operator may give one terminal `failed` refresh request one
additional four-attempt cycle. Use the owner-only binding from the same
single-host application root, the request ID and old run ID from private
operations records, and a newly generated lower-case UUIDv4. This is a local
command; it makes no provider request and does not add an HTTP retry route.

```sh
python3 tools/git_host_change_request_refresh_retry.py --config /private/redmine-git-readback/binding.json --connection-id 41 --request-id 72 --expected-run-id 12345678-1234-4234-8234-123456789abc --new-run-id 87654321-1234-4234-8234-123456789abc --retry-failed
```

The command keeps the signed event and database binding, records the previous
run and sanitized error, and queues a new snapshot identity. An exact command
retry returns a replay receipt even if the reset committed before its output
was lost. A different new ID, a second operator reset, a changed binding, or
a used snapshot ID is refused. The scheduled one-pass worker still performs
the bounded provider read. `completed` means a historical snapshot was saved;
neither the operator receipt nor the management listing establishes current
provider state. Stop invoking this command to disable new resets. On code
rollback, retain the additive audit columns and historical snapshot rows;
investigate a request already reset before changing its worker deployment.

Maintainers must preserve the original event and repository binding, the
one-reset database limit, and a fresh snapshot run ID when changing this
operator path. Recheck old-run completion and failure races on SQLite,
PostgreSQL, and MySQL before widening the retry workflow.

### Explicit issue links for observed change requests

The Ruby-owned `GET` and `POST`
`/projects/:project_identifier/issues/:issue_id/git_host_change_requests`
API passes only through the signed direct-TLS Git-host gateway. The project
segment is a lower-case, nonnumeric Redmine identifier and the Issue ID is a
canonical positive decimal. Both actions require an API key, a visible Issue
in the same active project, issue tracking and repository modules, and
`view_changesets`. POST also requires `manage_issue_relations`. It accepts at
most 1 KiB of exact JSON with `connection_id`, `number`, Boolean `active`,
`expected_version`, and a new lower-case UUIDv4 `command_id`. For example:

```json
{"connection_id":41,"number":7,"active":true,"expected_version":0,"command_id":"12345678-1234-4234-8234-123456789abc"}
```

An initial link or reactivation requires a signed journal event and a
persisted provider snapshot no older than ten minutes, with no later signed
event. The snapshot run must carry the current database binding digest.
Historical runs without that digest require a fresh operator poll. The digest
covers the connection, project, repository, provider, instance, and external
repository ID; it cannot prove that the owner-only repository path or Azure
project GUID is unchanged. Those settings require coordinated operator
configuration and a fresh poll after a move.

Each command records its versioned result. Reusing the same command ID with
the same actor and exact payload returns the original receipt without a new
provider request or link mutation; reusing it with different input is a
conflict. A later unlink does not make an old activation replay active again.
An ordinary Issue move atomically invalidates links in both the source and
destination projects, including links from a prior visit. Historical links
and command receipts remain stored. A link from another project is never
listed or counted toward the current project's 20-link limit. After a move,
replaying an old active receipt returns `refresh_required`; a same-project
unlink still permits immutable replay of its earlier active receipt without
reactivation. A new activation needs fresh signed-event and provider-snapshot
evidence. A relation manager can correct a current-project tombstone.

If a plugin or old writer bypassed Issue callbacks while changing `project_id`,
stop that writer and run the operator-only, idempotent maintenance task:

```sh
RAILS_ENV=production REDMINE_GIT_HOST_MOVE_REPAIR=1 bundle exec rails redmine:git_host:repair_moved_issue_links
```

It invalidates only rows whose stored project differs from the Issue's
current project, preserves their command ledger, and reports an aggregate
count. Run it during a maintenance window. A move away and back performed
entirely without callbacks cannot be proven from the current link rows;
inspect such Issue history and reconcile it before enabling links. Keep all
callback-bypassing writers stopped during and after repair.

Inactive or rebound links are visible only to relation managers for
correction, without a provider-state badge. Ordinary readers see only active
links on the current database binding. GET reports `last_provider_state`, its
fetch timestamp, comparison, and `observation_status`; these are historical,
always `authoritative:false`, and never update Issue status, journals,
notifications, changesets, or provider data. Missing webhooks and unknown
PR/MR numbers remain unlinked until independently reconciled.

The Issue-link history migration copies existing snapshot connection IDs
from their saved run headers and derives each signed event's
`latest_signal_at` from its event and delivery receipt timestamps. It does
not invent a DB binding digest for older runs. New indexed lookups use the
connection and request number. A snapshot row written by an older process
after migration can lack its connection ID; any such row temporarily blocks
provider-state projection and activation for that PR/MR number across all
connections. A missing event signal timestamp also blocks activation and
marks the observation as needing refresh. These gates avoid selecting an
older observation while a newer record is unidentified.

After stopping every older writer, the operator can repair these nullable
history fields with the idempotent maintenance task:

```sh
RAILS_ENV=production REDMINE_GIT_HOST_HISTORY_REPAIR=1 bundle exec rails redmine:git_host:backfill_issue_link_history
```

The task reports only aggregate row counts. Run it during a maintenance
window for a large history table; it does not call a provider or change an
Issue. Keep older writers stopped until the new version is active on every
application process. Existing Issue links remain historical projections,
including immediately after repair.

Engineering rule for subsequent reconciliation work: preserve `authoritative: false` until each provider has an authenticated readback and a defined stale-result policy. Test delayed signed deliveries, equal-time disagreements, and semantically identical snapshots with distinct signed bodies and delivery IDs; some providers deduplicate byte-identical bodies despite different event headers. Keep the observation endpoint read-only and within the existing direct-TLS gateway and project permission boundary.

### Historical Git-host reconciliation evidence

Set `REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE=1` in the private Rails process and restart it to enable the management route. A user with `manage_repository` in an active project can send an authenticated GET through the direct-TLS Git-host gateway to `/projects/<identifier>/git_host_connections/<connection_id>/change_requests/<number>/reconciliation_evidence`. Use a header API key and `Accept: application/json`; the route accepts no query string or body. It reads one journal-known number from the existing signed event journal and saved operator snapshot. It does not call a provider, persist a poll, discover missing requests, replay a webhook, or change an Issue, Changeset, or remote request.

The response has `authoritative:false`, `binding_scope:"historical_db_identity_only"`, and `operator_config_verified:false` for every status. `checked_at` is the saved snapshot run's recording time; `provider_fetched_at` is the provider observation time and can be earlier. `observed_match` and `possible_missed_transition` describe only the saved comparison when its stored journal tuple still matches the current signed journal tuple. `not_polled`, `needs_refresh`, `stale`, `indeterminate`, and `unavailable` do not expose a provider state. A changed observation or binding returns a data-free error. No result proves that the provider is unchanged, that no webhook was missed, or that the owner-only repository path or Azure project GUID still matches the saved run. After moving an owner-only binding, perform a fresh operator poll with a new run ID before using historical evidence; the HTTP route cannot verify that this happened. Keep the separately managed provider token and operator binding file private.

Unset `REDMINE_GIT_HOST_RECONCILIATION_EVIDENCE` and restart the private Rails process to disable the route. A code rollback removes the read-only route without migrating or deleting the existing journal and snapshot records.

### Historical discovery audit runs

An operator can explicitly save one first-page discovery audit for an active,
unique Git-host binding. The command requires an owner-only binding and a
separate read-only provider token, a lower-case UUIDv4 run ID, and both `--fetch`
and `--persist`. It makes one fixed-host list GET and at most ten fixed-host
detail GETs for GitHub, GitLab, Bitbucket Cloud, or Azure DevOps. The existing
discovery command remains read-only and keeps its original output.

```sh
python3 tools/git_host_change_request_discovery_snapshot.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state open --run-id 12345678-1234-4234-8234-123456789abc --fetch --persist
```

Use a new run ID for each fresh read; an exact retry returns the saved receipt
without reading a token or contacting the provider. The receipt records the
requested state, first-page coverage, original provider order, selected
request numbers, historical journal-presence flags, provider listed count,
and whether that provider page was full. GitHub's `closed` and `merged` modes
share a provider `closed` list before detail-state filtering: zero selected
rows may still mean that all ten listed rows had the other terminal state.
The persisted run includes a digest of the owner binding and a separate digest
of the database binding. It stores no token, title, URL, raw response, or
webhook body. The output is always `authoritative:false` and cannot prove
that no webhook was missed or that pages beyond the first are empty.

The DB bridge rechecks journal presence before writing the run. Signed-event
ingress does not share the bridge's repository and connection locks, so an
event arriving after that read can make the stored absence flag stale. Treat
every flag as a historical observation at the DB recheck, never as current
provider or journal state. The command has a 300-second pass deadline, bounded
file and database lock waits, and a per-connection cap of 100,000 run headers
and 100,000 child rows. It is local and single-host only; it does not replay a
webhook, change an Issue or Changeset, schedule polling, or write to a host.

Stop invoking this command to disable it. A code rollback can remove the
command and bridge while leaving saved audit rows and their tables intact for
forensic continuity. No issue-link or reconciliation route consumes these
records as authoritative state.

Maintainer rule for this command: pass the same remaining monotonic deadline
to every new provider GET or Rails bridge call, including calls added inside
discovery helpers. Keep the standalone discovery defaults intact. Retest
cumulative delays, timeout exceptions, and absence of partial audit rows.
Do not add an outer `SIGALRM`; the provider transport owns that timer.

For a fresh two-page `open` audit, explicitly select `--pages 2`. The command
reads at most two provider list pages and 20 detail responses, then rechecks
page one before saving one historical run. GitHub, GitLab, and Azure DevOps use
fixed page-two endpoints after a full first page. Bitbucket Cloud follows only
a validated same-origin, same-endpoint, same-filter `page` continuation through
the pinned API transport; unsupported cursor forms fail closed. No second page
means no two-page run is saved. Use the default first-page command when that
bounded coverage is sufficient.

```sh
python3 tools/git_host_change_request_discovery_snapshot.py --config /private/redmine-git-readback/binding.json --connection-id 41 --state open --pages 2 --run-id 12345678-1234-4234-8234-123456789abc --fetch --persist
```

The two-page receipt adds the second-page listed count and a digest of the
validated continuation path. Global child ordinals preserve both provider
pages, including a zero-item second page. A page-two number may be selected by
the separate one-request observation command while the source run remains
fresh. The receipt remains `authoritative:false`: an offset shift can omit a
request even when the first page recheck matches. It cannot establish a full
inventory or prove that no signed delivery was missed. One pass permits at
most 23 provider GETs, has a cumulative 300-second deadline, and does not
retry rate limits or provider failures. Stop invoking `--pages 2` to disable
new two-page runs; a reviewed code rollback should retain the nullable columns
and existing historical rows.

Maintainer rule for two-page discovery persistence: preserve the legacy
first-page receipt and digest bytes. Pass the remaining 300-second budget to
every added provider or Rails bridge I/O, validate Bitbucket continuation
before the pinned-host GET, and recheck ordered page-one numbers before the
transaction. Keep the two-page digest bound to both counts, global ordinals,
and continuation digest. Retest source-run membership and age, 20-child
atomicity on all three databases, duplicate/replay refusal, and the 23-GET
ceiling. Never present these rows as a complete provider inventory or a signed
event replacement.

### Provider state for one discovered request

The local operator can select one number from a persisted discovery run no
more than ten minutes old and save a fresh provider state observation. This
works even when the signed-event journal has no event for the number. It
requires the same owner-only binding and separate read-only provider token,
the saved discovery run ID, a distinct new UUIDv4 run ID, and both explicit
flags. The command makes exactly one fixed-host detail GET and rechecks the
active repository binding and discovery-run membership before persistence.

```sh
python3 tools/git_host_change_request_discovered_state.py --config /private/redmine-git-readback/binding.json --connection-id 41 --discovery-run-id 12345678-1234-4234-8234-123456789abc --number 7 --run-id 87654321-1234-4234-8234-123456789abc --fetch --persist
```

The separate observation records the normalized provider state, provider
fetch time, signed-journal status at the database recheck, and `same`,
`different`, `indeterminate`, or `missing_from_journal` comparison. It does
not copy a provider title, URL, token, raw response, or webhook body. An exact
retry of a committed run returns its original receipt without a token read
or provider GET; use a new run ID for a fresh read. The result is always
`authoritative:false` and covers only that one request. A signed event may
arrive after the journal recheck, leaving a historical `missing` result.

This local command has a cumulative 180-second deadline, a maximum of one
20-second provider GET, bounded Rails and database lock waits, no automatic
retry, and a per-connection cap of 100,000 observation rows. A provider rate
limit or failure refuses the pass; operators must respect provider quotas.
It does not synthesize or replay a signed webhook, link an Issue, change an
Issue or Changeset, fetch a mirror, write to a Git host, follow pagination,
or reconcile offset drift. No web route or materialized current-state view
consumes these rows. Stop invoking the command to disable it; a code rollback
leaves historical rows and their table intact for forensic continuity.

Maintainer rule for discovered-provider observations: keep these rows separate
from signed journal events and never use them as current authoritative state.
Pass the remaining monotonic deadline to every new provider or Rails bridge
I/O call, including failure paths. Retest timeout normalization and a signed
event arriving after the journal recheck; the saved comparison must remain
historical.

Engineering rule for concurrent schema work: reserve unique migration versions across queued branches before integration. Validate a renamed pre-merge migration with a clean test database and without an ignored generated `db/schema.rb`, which may preload an index and old version. Never renumber a published migration; use a new corrective migration for an installed release.

1. Add `repository_id`, `external_repository_id`, `provider_instance`, and `sync_enabled` to Git-host connections. Only a server administrator may enable sync. Require a Git repository in the same project. Accept `github.com` with a positive decimal GitHub `repository.id`, a canonical lower-case DNS GitLab instance with a positive decimal GitLab `project.id`, `bitbucket.org` with a canonical Bitbucket repository UUID, or `dev.azure.com/<organization>` with a canonical Azure repository GUID. Other provider instances remain receipt-only.
2. After existing signature verification, accept `X-GitHub-Event: push` with a matching `repository.id` and `github.com` origin. For a non-deleted `refs/heads/*` push, store the branch and expected commit SHA as `pending` on the same delivery row and in the same database transaction as the receipt. A retry with the same delivery ID and body must not add work; a changed body with the same ID must return a conflict. For GitLab, require an HMAC-verified `Push Hook` with matching top-level and nested project IDs, canonical HTTPS project URL, safe branch ref, before and after SHAs, and matching checkout SHA. Bitbucket Cloud requires HMAC-verified `repo:push`, a matching repository UUID and canonical HTTPS link, and exactly one branch change without a force or close flag. Azure DevOps requires Basic authentication over trusted direct TLS, `git.push`, a matching repository GUID and canonical organization URL, and exactly one branch ref update. GitLab deletions and tag events remain receipt-only; GitHub unsupported event types, deletions, and forced pushes remain receipt-only. Bitbucket force, deletion, tag, and multi-ref events and Azure deletion and multi-ref events remain receipt-only. The worker rejects non-fast-forward pushes before import. Existing Redmine changeset history is not deleted or rewritten by this slice.
3. This slice runs on a single Linux host. Run Puma and one Python worker under the same application UID. Hold an owner-only worker lock for the pass. A private Rails CLI with fixed subcommands lists pending numeric delivery IDs, returns the bound connection and repository IDs, provider, expected ref/SHA, before SHA where required, and repository checkpoint, imports that repository, and marks success or a sanitized failure code. It never accepts a path, URL, or command from the event. The worker and Rails CLI read the same 0600 application-owned operator mapping from repository ID to mirror path. Both reject symlinks, wrong ownership, and paths outside the configured root; Rails additionally checks that `Repository::Git.url` resolves to the same real path and device/inode before import. Python uses fixed-argument local Git commands to require exactly one local branch head whose ref and SHA match the authenticated delivery. It verifies that the repository-scoped checkpoint is an ancestor in the unmodified Git object graph. It does not fetch from the network. The operator owns the separately updated mirror under a different UID; the application UID has read access but no write access. The provided operator updater advances only an existing local branch head by fast-forward and holds the same mirror-directory `flock` as the worker. Any other writer must obey that lock protocol; multi-host operation is unsupported.
4. A Git-host-enabled repository is always reference-only for the core `Changeset` callback: it may link issues but may not change issue status or record time, even when existing settings are enabled or when an unrelated UI or scheduled path imports changesets. On Linux, every `Repository::Git#fetch_changesets` entry point, including repositories not yet bound to a Git host, takes a per-repository local file lock before reading branch heads and writing changesets. Explicit Git rescan entry points take that lock before their database transaction. Enabling sync takes the same file lock before starting a database transaction that locks the Repository row, sets the reference-only flag, and creates the connection; an import or rescan already in flight finishes first. A creation callback already inside a database write transaction never acquires the file lock: it takes a current locking read of the Repository row and then checks the flag. PostgreSQL/MySQL row locks and SQLite's single-writer ordering prevent post-activation core issue or time mutations without a DB-lock/file-lock inversion. Test activation racing direct creation, fetch, and rescan on SQLite, PostgreSQL, and MySQL. The app-owned 0700 lock directory and 0600 files are safely created under Redmine's writable `tmp` directory, without following symlinks and with inode checks. Lock setup failure fails closed with an actionable error; existing UI, direct rescan, and scheduled imports must be tested on Linux. On Windows, preserve the prior Git fetch/rescan behavior and reject creation of sync-enabled connections in both model validation and the creation callback, including `save(validate: false)`, until a Windows ACL and worker design is certified. If an imported database already has an enabled connection, both fetch and rescan refuse to run. This serializes import entry points. The verified sync import now holds a bounded database transaction through checkpoint completion, so SQLite writers can wait for that import; use the configured revision and process limits and monitor lock contention. The import command uses that method. Before importing, the worker enforces limits on total reachable mirror commits and local heads; larger mirrors require a later streaming importer. The Rails process runs with CPU, memory, output, and wall-time limits; timeout kills its process group. The Rails bridge wraps the entire changeset import, repository checkpoint, and delivery completion in one transaction; nested per-revision transactions join it, and any partial import rolls back before retry. A delivery is `completed` only when the bound repository contains a `Changeset` whose `scmid` equals its expected SHA after import; a normal return with no such row remains retryable. A failed attempt remains pending with bounded attempts, next retry time, and sanitized error code. The local locks support one deployment host; multi-host workers require a distributed lease before deployment. The bridge lists no repositories for unsigned full scans, and its direct reconcile command is a no-op. A missing webhook therefore requires operator investigation until a checkpoint-based reconciliation design is certified.
5. Test invalid signatures, wrong repository IDs, duplicate IDs and bodies, ignored deletion/force pushes, mirror path/ownership/head checks, lock contention, timeout, crash retry, import idempotency, and issue-reference-only behavior with settings enabled and concurrent UI import. Run Python tests, targeted Rails tests on supported databases, and existing CI. Extend the existing Windows SCM CI job with a SQLite-backed Rails integration run on a real Windows runner. Prepare its own `config/database.yml` in PowerShell, install the bundle using `ruby/setup-ruby`, and run `ci:setup` with `SCMS=git`; the Linux-only composite setup action cannot be reused. The Windows tests must fail on unavailable Git or a missing fixture instead of silently skipping. Run a real legacy Git fetch and issue-reference rescan without the Linux lock, assert that sync-enabled creation is rejected with and without validations, and assert that an imported database containing an enabled connection refuses both fetch and rescan. Do not persist webhook bodies or secrets.

The immediate changes touch `db/migrate`, `app/models/git_host_connection.rb`, `app/models/git_host_delivery.rb`, `app/models/changeset.rb`, `app/models/repository/git.rb`, `app/controllers/git_host_connections_controller.rb`, `lib/redmine/git_host/ingress.rb`, a new private Rails worker command, a new Python worker module/CLI, the Windows SCM CI workflow, `test/unit/lib/redmine/git_host/ingress_test.rb`, `test/unit/git_host_connection_test.rb`, `test/unit/changeset_test.rb`, `test/unit/repository_git_test.rb`, `test/functional/git_host_connections_controller_test.rb`, the existing repository controller and scheduled-import tests, a new Python worker test, and this file. The operator mapping is a local private file and is never committed.

The Python runtime will later take over certified core routes and background domains in bounded increments. Each increment must update the gate evidence above. The complete migration remains open until all gates pass.

Compatibility rule for Python JSON owners: approve ownership only while the reviewed Rails builder, view helper, ActiveSupport encoder, JSON coder state, and escaping settings remain unchanged. Pin the JSON gem's version-specific coder source and state options; 2.21.2 and 3.3.0 require separate parity checks, and any other version stays on Rails until recertified. Any difference must use the ordinary Rails response; a generic JSON canary alone cannot certify route-specific rendering.

The opt-in empty search owner uses `REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER=1`, a distinct shared `REDMINE_PYTHON_FRONT_EMPTY_SEARCH_OWNER_TOKEN`, and `REDMINE_PYTHON_FRONT_EMPTY_SEARCH_SQLITE_DB`. It covers only anonymous, credential-free `GET /search.json` with no query string or body, after Rails authorization and search processing. Rails approves only an empty result with null count and default pagination, no plugin, no SQL write, and the reviewed JSON implementation. All other searches remain Rails-owned. When updating search rendering or the JSON stack, recertify both the exact body and fallback behavior before updating the pinned guard.

Maintainer rule for this owner: test parity under both reviewed JSON gem versions (2.21.2 and 3.3.0). A missing or unreadable renderer file must fall back to Rails, and client-supplied preflight headers must be replaced by the front controller's private token. These conditions are part of the ownership boundary, even for a static empty result.

For real HTTP parity, compare the Python-owned response with the ordinary Rails response through the same Puma and TLS front controller. Keep the response body and stable headers, including `Cache-Control` and the weak ETag, equal; request time, date, and generated request ID naturally vary. Recheck these headers whenever an owner is promoted or its response helper changes.

Issue-status JSON cache rule: retain the native private cache policy and weak body ETag only while the reviewed ActiveSupport JSON encoder, JSON gem coder and generator, Rack ETag implementation, and active single `Rack::ETag` middleware with `['no-cache']` arguments remain certified. Pin their source and method owners, test empty and populated bodies with nil, empty, control, and supplementary Unicode text, and compare native Rails and Python over disposable Puma/TLS. A source, callback, middleware, serializer, or data mismatch must use ordinary Rails; do not allow the old single-approval owner or the issue-status shadow candidate to promote that fallback while JSON owner mode is enabled.

Keep static Python API renderers importable with `/usr/bin/python3 -I -S` in Ruby-only CI jobs. Rails parity tests should import the renderer module directly instead of loading the TLS front controller and its optional Python dependencies.

Project issue index owner rule: enable `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_OWNER=1` only with a unique private `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_OWNER_TOKEN`, an absolute `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_SQLITE_DB`, `TZ=UTC`, and matching Rails `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY=1` and `REDMINE_PYTHON_FRONT_PROJECT_ISSUE_INDEX_CERTIFY_TOKEN`. The only owned path is a canonical anonymous, credential-free, query-free, empty-body `GET /projects/:identifier/issues.json` for one active public root project with issue tracking, no child project, and at most 25 simple open issues. Rails must complete ordinary project authorization and the exact default query, reject loaded plugins and SQL or session side effects, and bind the project ID and identifier, ordered issue IDs, count, anonymous role, and rendered fields in a typed digest. The front must strip the private header prefix and require two matching bodyless Rails 204 approvals, with no cookie or validators, before serving the read-only Python SQLite snapshot with Rails-equivalent JSON bytes, private cache policy, and weak ETag. A changed approval, unsupported query or state, unavailable renderer, or non-SQLite adapter keeps the ordinary Rails response. Recheck exact bytes at 0, 2, and 25 issues, the 26-issue fallback, source guard hashes after controller or route edits, and live Puma/TLS stable-header parity before enabling this owner in a deployment. Disable the front flag and restart it to roll back.

Project issue index 204 callback rule: an initial ordinary Rails 204 without any private project issue approval header is final after one request. If the second preflight returns such a normal 204, forward that second response after exactly two requests. Do not make the generic unmarked retry in either case, because it repeats callbacks already run by Rails. A malformed private approval remains an untrusted certification response and uses the ordinary retry path.

Adjacent owner integration rule: when a new Python owner lands beside another owner in the shared front controller, retain both route registrations, token checks, approval parsers, header filters, counters, tests, and second-response controls. Compare the older owner's route, parser, and tests against the pre-merge revision, then run both owners' focused tests, including normal initial and second Rails 204 callback cases, before trusting the integrated branch.

Cross-owner source pin rule: changing `IssuesController` invalidates the full-file `NewsController::PYTHON_GLOBAL_NEWS_INDEX_FILES` pin. Before merging an issue owner, compare the new controller SHA-256 with every dependent source pin, update only a reviewed match, and rerun the affected certification suites on the final integrated tree. Keep a mismatched pin fail-closed; never bypass certification to satisfy CI.

Account controller source pin rule: a change to `MyController` affects both the Python account owner guard and the Theme Changer compatibility guard. Search every tracked consumer of the controller source, review the complete diff, update each exact SHA only when its protected behavior remains valid, and run a positive current-source guard test alongside the changed-source denial test. Boot the unchanged pinned Theme Changer checkout and verify its runtime guard and account API before merging. A stale or unreviewed pin must remain fail-closed.

Nontransactional parity-test isolation rule: record and remove only the OAuth applications, access tokens, and API tokens created by the test, including assertion and partial-creation failure paths. Delete access tokens before their applications and preserve unrelated or preexisting credentials. Do not run a separate Python `sqlite3.backup` source connection against the shared live Rails test database: closing its last WAL connection can remove sidecars while the database header remains in WAL mode, breaking later fail-closed snapshot checks. Use the direct read-only renderer after Rails approval or build an independent SQLite fixture before the test starts. Test the account suite, a user-deletion test, and neighboring Python shadow suites against one database before running the full CI matrix.
