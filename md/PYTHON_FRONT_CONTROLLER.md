# Python front controller

The Python ASGI front controller forwards existing Redmine HTTP and WebSocket traffic to Rails over a private Unix socket. Authentication, sessions, CSRF, authorization, database writes, and unchanged Ruby plugins still execute in Rails. This is a migration entry point, not a completed Python rewrite.

**Ordinary proxy routing** keeps all public routes on Rails. The [supervised issue status service](#supervised-issue-status-json) can deliver status JSON, four additional JSON lists, five XML lists and role APIs in both formats. The standard front denies private Python owner promotion even when legacy owner flags and tokens are configured. It sends one ordinary unmarked Rails request for those routes. The ownership pilot sections below preserve historical protocol requirements for test-only fixtures and future admission review; their configuration steps do not activate production ownership. Rails-first scalar and shadow comparisons may still run, but they do not transfer route ownership. Trusted worker identity, immutable code and dependencies, a controlled launch environment, and plugin provenance are prerequisites for a future production admission change. In the two-approval XML protocol, a native non-204 Rails response is forwarded once. An unmarked 204 on either marked leg, or an invalid or changed approval after a marked private 204, fails closed with a bodyless 502; no ordinary unmarked retry follows approval.

## Supervised HTTP listener check

On Linux a supervisor running the front in the same process can pass its own
live single-process Puma `subprocess.Popen` handle as `http_puma_child` to
`PythonFrontController`. Each ordinary upstream HTTP request opens a new
Unix connection. Before sending headers or a body the front checks the
listener PID and effective UID through `SO_PEERCRED` and polls the child.
A mismatch or a stopped child produces an empty 502 without an unchecked
retry. Recreate the front with the new child on restart. Keep HTTPX and
HTTPCore pins in sync with the transport tests when upgrading.

The CLI does not accept PIDs or enable this option. Git ingress and WebSocket
connections use separate transports. Socket activation, shared listeners,
worker pools and descriptor passing are outside this check. It identifies
the listener only. It cannot attest to the code, launch environment,
dependencies, plugins or process that ultimately handles a request.
The ordinary CLI keeps production owner promotion disabled.

### Starting a dedicated production peer

A Linux supervisor can use `launch_puma` from `tools/python_puma_launcher.py`
to start a single plugin-free production child. Supply canonical absolute
paths for the trusted deployment root, Ruby interpreter, private SQLite
database and unused socket in an owner-only directory. Use plain filesystem
paths without URI options. Pass explicit gem directories or a Bundler path
with the frozen bundle installed, including Puma from the test group.
Use static SQLite database configuration, independently approved SHA-256
values for Gemfile and Gemfile.lock, a persistent 64-byte hex-encoded Rails
secret and a private output stream. Keep the deployment and gems read-only
to the worker. The launcher starts with an explicit environment, disables
Puma config discovery and refuses plugin directories and local overrides.

The caller owns readiness, lifetime and cleanup. Wait for the private UDS,
pass the returned child to `http_puma_child`, and stop and reap the process
group on failure or shutdown. Keep the normal plugin-enabled Rails service
for installations with plugins.

### Verifying the installed release

During trusted installation, call `python_puma_release.release_digest` at the
final absolute paths with the same `root`, `ruby`, `bundle_path` and ordered
`gem_paths` that the supervisor will use. Specify at least one gem or bundle
root. Store the expected digest separately from the worker. Pass
`release_pin=ReleasePin(expected_digest)` to `launch_puma` and repeat
`pin.verify_child(child, **paths)` after socket readiness before accepting
traffic. This checks the running executable through Linux `/proc`.
On a mismatch stop and reap the child. Never regenerate a trusted pin from
the live application to recover a failed check.

The digest covers Ruby, Gemfile, Gemfile.lock, config.ru and all entries
in app, config, lib, plugins, vendor and the explicit gem and bundle roots.
It includes path names, modes and file contents. The default check requires
root ownership without group or other write permission throughout these
trees and their ancestors. Use separate writable storage for runtime data.
Links, special files, more than 100,000 entries, depth above 64 or more than
2 GiB of measured file data cause rejection.

Omitting the pin retains the legacy manifest-only check. The test fixture
uses `protected=False` on a disposable writable tree for drift detection.
Neither mode grants Python route ownership. These point-in-time checks do
not cover system shared libraries, implicit gem paths, interpreter defaults,
runtime hook registration or changes after verification.

## Run in a disposable environment first

Install the pinned runtime packages:

```sh
python -m pip install -r requirements-python-front-controller.txt
```

Create an application-owned directory with mode `0700`, and bind Puma to a Unix socket inside it with mode `0600`. Run Puma and the front controller under the same unprivileged application UID. Do not expose a separate public Puma listener. Supply a direct TLS certificate and owner-only private key, then start the controller:

```sh
REDMINE_PYTHON_FRONT_PUMA_SOCKET=/run/redmine-private/puma.sock \
REDMINE_PYTHON_FRONT_PUBLIC_HOST=redmine.example.org:8443 \
REDMINE_PYTHON_FRONT_TLS_CERT_FILE=/secure/redmine.crt \
REDMINE_PYTHON_FRONT_TLS_KEY_FILE=/secure/redmine.key \
REDMINE_PYTHON_FRONT_LISTEN_HOST=0.0.0.0 \
REDMINE_PYTHON_FRONT_LISTEN_PORT=8443 \
REDMINE_GIT_HOST_INGRESS_KEY_FILE=/secure/git-host-ingress.key \
python tools/python_front_controller.py
```

The Git-host key is the same private file used by Rails and the existing Git-host gateway. If it is not configured, protected Git-host management and delivery routes return HTTP 503. The controller requires HTTPS at its own listener, checks the exact public Host, disables proxy-header trust and access logs, and derives forwarding metadata from the direct client peer. It strips client-supplied forwarding and hop-by-hop headers. A TLS-terminating reverse proxy does not satisfy this deployment contract.

## Opt-in Python project scalar response

Set `REDMINE_PYTHON_FRONT_PROJECT_SQLITE_DB` to the absolute path of the live SQLite database to enable the narrow project response candidate. The file must be a regular, nonsymlink file owned by the same unprivileged UID as the front controller. Its direct parent directory must be owned by that UID or root and must not be writable by group or others. Header reading uses a nonblocking, no-follow descriptor so a file replacement with a FIFO cannot block the front controller. A database in WAL mode needs existing, process-owned `-wal` and `-shm` sidecars; a rollback-journal database must have neither. Redmine stores SQLite timestamps in the Rails process's local time zone; run the front controller with the same process time zone to allow scalar promotion. A time-zone mismatch falls back to the Rails response. Leave the setting unset for PostgreSQL, MySQL, or any deployment that has not passed its own differential tests. Restart the front controller without the setting to stop the candidate immediately; no migration or data change is needed.

Only an empty-body `GET /projects/<numeric-id>.json` with no query is eligible. Rails handles the request first and remains the authorization, session, plugin, and response oracle. Python reads standard project scalar columns through SQLite read-only and query-only modes, retains optional or plugin JSON fields from Rails, and sends Python-generated bytes only when the entire response is byte-for-byte identical to Rails. The optional read has a 200 ms cap and subtracts a 100 ms send reserve from the configured response deadline. Any timeout, insufficient time, error, denied or missing project response, incompatible content, changed data, or response over 64 KiB stays on the original Rails response path. The process-local `project_promotions` counter increments after a Python candidate has been sent completely; it is a test diagnostic, not a public metric.

This is a hybrid scalar projection. The project route is still Ruby-owned, and unchanged Ruby plugins still run in Rails for every eligible request. Do not count it as full Python route, authorization, plugin, or database parity. The project API differential test deliberately runs outside Rails test transactions: a separate SQLite reader cannot see uncommitted test fixtures, and rolling back a live WAL database while another process reads it reproduced a native SQLite crash in the test harness. A production plugin that keeps a database transaction open while streaming its response needs a separate compatibility check. Keep the legacy Rails response path available for rollback and for every unmatched case.

## Opt-in Python ownership pilot for public project detail JSON

Set `REDMINE_PYTHON_FRONT_PROJECT_OWNER=1`, keep `REDMINE_PYTHON_FRONT_PROJECT_SQLITE_DB` pointed at the guarded live SQLite file, and provide the same randomly generated 32–128 character URL-safe `REDMINE_PYTHON_FRONT_PROJECT_OWNER_TOKEN` to Rails and the Python front controller. Keep the token only in private process configuration and distinct from every other owner token. Start both processes with `TZ=UTC`; owner mode refuses to start without it, and Rails preflight also requires UTC. Redmine stores SQLite timestamps in its process-local time zone. Start Rails and establish the SQLite connection before Python when WAL sidecars are required. Unset owner mode and restart Python to return the route to Rails immediately.

Only an empty-body, no-query `GET /projects/<canonical-positive-numeric-id>.json` without conditional, range, or `X-Redmine-Nometa` headers can be owned. Rails resolves the exact path and ID, authenticates and authorizes the project, and approves a private preflight only for an active public project with no parent, default version, default assignee, project custom-field definitions, or installed plugins. Python then reads the project and custom-field gate in one bounded, read-only SQLite transaction and independently renders the complete core JSON body with Rails-compatible escaping. It rejects a private or closed row, relationship, custom field, unsafe or changed database, unsupported timestamp, oversized response, or missed deadline. A failed approval or read retries the ordinary Rails request. Python discards preflight entity and cache validators, sets the exact JSON length and `no-store`, and increments `project_owned_responses` only after complete delivery.

This pilot does not own project lists, identifier paths, include variants, writes, XML/HTML, private or closed projects, non-SQLite adapters, or Ruby-plugin responses. Keep the route in Rails whenever PluginLoader sees a plugin directory, even before the plugin registers. The existing Rails-first scalar candidate remains separate; it can still run when owner mode is off or a request is ineligible. Recheck complete byte parity against real Rails responses when the project API template or timestamp handling changes. No schema or data rollback is needed when owner mode is disabled.

## Opt-in Python ownership pilot for one News detail JSON response

Set `REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER=1` and point `REDMINE_PYTHON_FRONT_NEWS_DETAIL_SQLITE_DB` at the guarded, process-owned live SQLite database. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_NEWS_DETAIL_OWNER_TOKEN`, distinct from every other owner token. Start both processes with `TZ=UTC`; owner mode refuses to start without it. Start Rails first when WAL sidecars must exist. Unset the owner flag and restart Python to return News detail to Rails immediately.

Only an empty-body, query-free `GET /news/<canonical-positive-numeric-id>.json` without conditional, range or `X-Redmine-Nometa` headers is eligible. Rails resolves the exact News ID and authorizes `show` before a private preflight can approve it. Approval requires an active public project with the News module enabled, an ordinary User author, the default `firstname_lastname` user format, an enabled REST API, and no registered plugin or plugin directory. Rails binds the approved project and author IDs in private preflight headers. Python requires one canonical positive ID for each and checks both against the News row in one bounded, read-only SQLite snapshot before rendering the core JSON in Rails order. A changed project or author ID retries ordinary Rails authorization. Private headers are removed from client requests and public responses. Python also rechecks the project, module, author and settings. It accepts a missing `user_format` row as the default, but requires exactly one stored `rest_api_enabled=1` row. Duplicate or other values fail closed to Rails. Python replaces preflight cache and entity headers, sends an exact JSON length with `no-store`, and increments `news_detail_owned_responses` only after complete delivery.

News lists, writes, `include=attachments` or `include=comments`, private or closed projects, other name formats or author subclasses, installed Ruby plugins, PostgreSQL/MySQL, and all unsupported requests remain Rails-owned. A failed approval, unsafe or changed database, unsupported value, missed deadline or oversized response retries the ordinary Rails GET without the private marker. Real Rails response bytes are compared with the independent Python renderer on committed SQLite fixtures. This pilot does not establish full Python feature, data or 30-plugin compatibility.

Maintainer rule for News ownership: bind every association that affects Rails authorization or response identity to the approved object before Python reads its own snapshot. Require a single canonical ID per private preflight header, compare it inside the snapshot, and retry the ordinary Rails route when an association changes. Keep those headers out of client requests and public responses. Test cross-project moves between two otherwise eligible projects with different `view_news` permissions.

## Opt-in Python ownership pilot for one project News index JSON response

Set `REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER=1` and point `REDMINE_PYTHON_FRONT_NEWS_INDEX_SQLITE_DB` at the guarded live SQLite database. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_NEWS_INDEX_OWNER_TOKEN`, distinct from every other owner token. Start both processes with `TZ=UTC`; owner mode refuses to start without it. Unset the owner flag and restart Python to return the route to Rails immediately.

Only an empty-body, query-free `GET /projects/<canonical-positive-numeric-id>/news.json` is eligible. Rails runs its normal API authentication and global authorization, then explicitly checks the target project's `view_news` permission. Ownership requires Rails to resolve the request to an `AnonymousUser`; a cookie alone does not determine that result. It also requires one existing anonymous group, no target-project membership for either anonymous principal, an active public News-enabled project, an enabled REST API, login not required, the default `firstname_lastname` user format, and no registered plugin or plugin directory. Rails binds the approved project, anonymous user, group and builtin role IDs plus a digest of the role's stored permissions in private 204 headers. Python requires single canonical values, rechecks the role digest, principal types, absence of memberships, project, module and settings in one guarded read-only SQLite snapshot, and renders the default 25-row page with `total_count`, `offset` and `limit`. It refuses ambiguous timestamp ordering, unsupported rows or an oversized response. Private headers are stripped from client requests and public responses; failed approval or reading retries ordinary Rails.

Global News lists, identifier paths, logged-in users, query/pagination variants, writes, other formats, non-SQLite databases and installed Ruby plugins remain Rails-owned. The collection template includes `summary` even when null or empty, unlike the News detail template. Real Rails responses are compared byte-for-byte with the independent renderer on committed SQLite fixtures. This pilot does not establish full Redmine feature, data or plugin compatibility.

Maintainer rule for anonymous collection ownership: check both the target project's builtin role permission and any project-specific membership for the anonymous user or `GroupAnonymous`. A member row can override the builtin role even when no `MemberRole` row exists. Bind the approved principal and role identities, recheck the absence of those memberships in the Python snapshot, and return to Rails if either side changes. Compare collection pagination and nullable fields against real Rails response bytes.

## Opt-in Python ownership pilot for issue relation index JSON

Set `REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER=1` and point `REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_SQLITE_DB` at the guarded live SQLite database. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_ISSUE_RELATIONS_OWNER_TOKEN`, distinct from all other owner tokens. Unset owner mode and restart Python to return the route to Rails immediately; no schema or data rollback is needed.

Only an empty-body, query-free `GET /issues/<canonical-positive-numeric-id>/relations.json` without conditional or range headers is eligible. Rails performs its normal JSON API authentication, target issue visibility check, and `manage_issue_relations` authorization first. A cookie or session alone does not authenticate JSON API requests. Approval requires an active ordinary administrator resolved by Rails, an active public project with issue tracking enabled, a nonprivate target issue, an enabled REST API, and no registered plugin or plugin directory. Rails binds the approved issue, project, and administrator IDs in private 204 headers. Python requires one canonical ID in each header and rechecks the administrator, project, module, setting, target issue, and all relation endpoints in one guarded read-only SQLite snapshot. It owns at most 256 relations when both endpoint issues are nonprivate and in the approved project, sorting by Redmine relation type order and then relation ID. Private headers are stripped from client requests and public responses. A changed authorization state, cross-project or private endpoint, unsafe or changed database, read error, timeout, or oversized response retries ordinary Rails.

Real Rails bytes are compared with the Python renderer for empty and mixed-type relation lists using committed SQLite fixtures. PostgreSQL, MySQL, nonadmin requests, other relation actions, plugins, and unsupported formats remain on Rails. This pilot does not establish full route, plugin, or three-database parity.

Maintainer rule for issue relation ownership: JSON API requests do not use the Rails session as authentication. Keep Rails API credential validation, target issue visibility, `manage_issue_relations` authorization, and both plugin checks ahead of the private preflight. Bind the approved issue, project, and administrator IDs; recheck their authorization state and every relation endpoint in one SQLite snapshot. Return cross-project, private, or orphaned endpoints to Rails, and match `Issue#relations` sorting by `IssueRelation::TYPES` order and then relation ID. Keep private headers out of client requests and public responses, and retry ordinary Rails when any binding or gate changes.

## Opt-in Python ownership pilot for one issue relation detail JSON response

Set `REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER=1` and point `REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_SQLITE_DB` at the guarded live SQLite database. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_ISSUE_RELATION_DETAIL_OWNER_TOKEN`, distinct from every other owner token. Unset the owner flag and restart Python to return the detail route to Rails; no schema or data rollback is needed.

Only an empty-body, query-free `GET /relations/<canonical-positive-numeric-id>.json` without conditional or range headers is eligible. Rails performs its normal JSON API authentication and `IssueRelation#visible?` check first. The detail action does not require `manage_issue_relations`; that permission remains specific to other relation actions. Approval requires an active ordinary administrator, active public issue-tracking project, present nonprivate endpoint issues in that same project, enabled REST API, SQLite, and no registered plugin or plugin directory. Rails binds the relation, both endpoints, project, and administrator IDs in private 204 headers. Python validates those single canonical IDs and rechecks the relation row and authorization state in one guarded read-only SQLite snapshot before rendering the five core fields. It strips private headers and retries ordinary Rails on changed data, unsafe database, malformed input, timeout, or unsupported response.

Other actions and formats, nonadmin requests, cross-project or private endpoints, installed plugins, and PostgreSQL/MySQL/Trilogy remain on Rails. This route still depends on Rails authentication and authorization and does not establish full Python route, data, or plugin parity.

Maintainer rule for relation detail ownership: keep Rails API authentication, `find_relation`, and `IssueRelation#visible?` ahead of the preflight; `show` does not require `manage_issue_relations`. Inspect an empty GET body from its beginning and restore the original cursor before falling back. Reject both plugin directories and registered plugins, bind all five approved IDs, and recheck them against one guarded SQLite snapshot. When the relation model, API template, plugin loading, or front controller changes, rerun forward and reverse relation byte comparisons and real Puma owned, plugin-present fallback, and owner-disabled rollback probes. Never expose the token or approval headers to clients.

## Opt-in Python issue scalar response

Set `REDMINE_PYTHON_FRONT_ISSUE_SQLITE_DB` to the absolute path of the same live SQLite database to enable an independent issue candidate. It uses the project candidate's canonical, process-owned file and sidecar checks, a bounded read-only/query-only SQLite connection, and the same 200 ms front-controller read cap. The path may be configured independently from the project candidate. Leave it unset for PostgreSQL, MySQL, or any deployment without completed issue differential tests. Unset it and restart the front controller to stop the candidate without changing data.

Only an empty-body `GET /issues/<positive-numeric-id>.json` with no query is eligible. Rails handles the request first and remains the authorization, session, plugin, and response oracle. On a successful, unencoded JSON response of at most 64 KiB, Python reads eight scalar fields and six association IDs from the issue row. It verifies exact types and values against the Rails JSON, retains every Rails-owned optional or plugin field, and sends Python-generated bytes only when the entire body is byte-for-byte identical to Rails. A denied or missing issue, data mismatch, invalid JSON, unsafe SQLite file, timeout, or oversized response stays on the original Rails path. The process-local `issue_promotions` counter increments only after complete candidate delivery and is a test diagnostic.

This is another hybrid scalar projection. Every baseline route remains Ruby-owned and unchanged Ruby plugins still execute in Rails. Query and `include` variants, writes, other databases, plugin certification, and independent Python authorization require their own gates before issue route ownership can change. Like the project candidate, a separate SQLite reader cannot see uncommitted Rails test fixtures; use a committed disposable database for any Rails differential test and keep the Rails fallback available.

Maintainer rule for later scalar candidates: keep Rails-first authorization, a guarded read-only source, preservation of all Rails-owned and plugin fields, a complete byte equality gate before sending, and fallback to the original Rails response. Keep the issue field list aligned with the independent shadow comparator. A diagnostic promotion does not change route ownership.

The issue candidate has a Rails API integration test using committed disposable SQLite fixtures. It checks byte equality for a public issue and an admin-authorized private issue, and checks that Rails denies anonymous access to the private issue. Future candidates need comparable real Rails success and denial evidence before publication; synthetic backend tests alone are insufficient. Installed-plugin and deployment-specific differential tests remain open gates.

## Opt-in Python issue status list response

Set `REDMINE_PYTHON_FRONT_ISSUE_STATUS_SQLITE_DB` to the absolute path of the live SQLite database to enable the independent issue status candidate. It uses the same private-file and sidecar guards as the project and issue candidates. Leave the setting unset for PostgreSQL, MySQL, or any deployment that has not passed its own differential tests. Unset it and restart the front controller to stop the candidate.

Only an empty-body `GET /issue_statuses.json` with no query is eligible. Rails handles authentication, global login policy, plugin behavior, and the response first. For a successful, unencoded JSON response of at most 64 KiB, Python reads at most 256 rows in Rails' position order and compares each `id`, `name`, `is_closed`, and `description` field with the Rails response. Optional Rails or plugin fields remain in place. Python sends candidate bytes only when the whole result is byte-for-byte identical to Rails. A denied request, malformed or changed data, unsupported file, deadline miss, or oversized response stays on Rails. The process-local `issue_status_promotions` counter is diagnostic only. The route remains Ruby-owned, and installed-plugin compatibility remains unverified.

The real Rails SQLite integration test compares anonymous and API-key success responses, checks that an invalid key follows anonymous access when login is optional, and checks anonymous and invalid-key denial when login is required. The Python process receives only the committed test database path and the successful Rails body. A candidate does not make an independent authorization decision.

### Supervised issue status JSON

The Linux supervisor supports embedding and a dedicated HTTPS command. Keep the
ordinary CLI for plugin installations. Set TZ to UTC before starting Python.
Use trusted, administrator-protected system Ruby libraries and an approved
plugin-free deployment as described under [release verification](#verifying-the-installed-release).
Supply the frozen gem paths, protected release pin, independent Gemfile and
lock digests, private SQLite database, unused private socket, production
secret and log stream. The supervisor must own the process for the lifetime
of the ASGI application. Run this outside the event loop.

```python
from python_issue_status_supervisor import supervised_issue_status_front
from python_puma_release import ReleasePin

with supervised_issue_status_front(
    **deployment, public_host=host, release_pin=ReleasePin(approved_digest)
) as app:
    serve_asgi_with_direct_tls(app)
```

The example uses the embedding application's deployment settings and TLS
server. Each boot generates its own private token. No legacy owner flag
enables the service. A missing or mutable release pin prevents startup.
The supervisor checks the live Ruby executable, socket and database identity.
It stops and reaps its child on exit. Restart the ordinary service to roll back.

#### Direct HTTPS command

Use a dedicated unprivileged Linux account. Install the pinned dependencies
from `requirements-python-front-controller.txt`. Keep the trusted Python code,
interpreter, system libraries and the launch configuration outside worker
control. Obtain all three digests from the approved installation at its final
paths. Never derive them from the running worker at startup.

```sh
TZ=UTC python3 tools/serve_python_issue_status.py \
  --root /opt/redmine --ruby /usr/bin/ruby3.3 --bundle-path /opt/redmine-bundle \
  --release-sha256 "$RELEASE_SHA256" --gemfile-sha256 "$GEMFILE_SHA256" \
  --lock-sha256 "$LOCK_SHA256" --database /var/lib/redmine/redmine.sqlite3 \
  --socket /run/redmine/rails.sock --secret-file /run/redmine/rails.secret \
  --cert-file /run/redmine/fullchain.pem --key-file /run/redmine/server.key \
  --public-host redmine.example.test:8443 --listen 127.0.0.1 --port 8443
```

For explicit gem search directories use repeated `--gem-path` arguments in
the order used to approve the release. The Rails secret file contains 128
hexadecimal characters with an optional trailing line feed. The TLS key,
secret and database must be private files owned by the service account.
Use private directories for the socket, database and secrets. Provision
worker-owned runtime directories for `tmp/`, `log/` and `files/`. If automatic
asset compilation runs on boot, provision `public/assets/` separately for the
worker or install up-to-date precompiled assets. Keep the installation root
and all measured release files administrator-owned. Keep stdout
and stderr private. The server defaults to loopback and ignores forwarded
proxy headers. Use the exact Host value, including any nonstandard port.
A read-only SQLite connection keeps WAL sidecars available across requests
without pinning a transaction. On SIGTERM or SIGINT the command drains
requests and reports the number of completed Python responses by route before
reaping Puma. Restart the ordinary front and Rails together to roll back.

#### Direct reference reads

The protected HTTPS command enables 56 JSON and XML representations by
default. They cover reference data, roles, projects, memberships, issues,
relations, time entries, saved queries, versions, issue categories and Wiki
pages. For embedded use, pass `direct=True` to `supervised_issue_status_front`.
The ordinary proxy and the embedding defaults are unchanged.

1. On the approved plugin-free Redmine installation, a canonical
   GET or HEAD can run entirely in Python from the first request. The service checks
   the public host, format, headers, empty body and live peer before admission.
   Cookies, OAuth and unsupported query profiles stay on Rails.
2. Python opens a fresh read-only SQLite WAL snapshot. It verifies that REST
   is enabled and no plugin migrations or settings are present. Anonymous
   reads require optional login and one unprivileged anonymous principal. The same
   transaction selects and renders the records. Custom enumeration fields,
   localized built-in roles, unsupported data and responses over 64 KiB
   remain subject to the existing Rails protocol.
3. An idle read-only connection checks `PRAGMA data_version` before and
   after the read. The service verifies the database, WAL, shared memory
   and peer identities. A concurrent commit discards the direct result.
   Qualifying responses require no Puma requests. The service retains no
   request or response cache. The shutdown count `Completed direct Python
   responses` is a subset of the route totals.
4. Other journal modes and unsuccessful direct reads use the per-request
   protocol for canonical requests. The default service rechecks the current login requirement
   before sending a successful anonymous fallback, even after a database edit that
   left the Rails settings timestamp unchanged. Restart after changes
   outside SQLite. Never install plugins or runtime overrides in this service.

Use `/projects.json` for the default active project list and
`/projects/{id-or-identifier}.json` for a visible project. Both also
accept `.xml`. The service checks project visibility, parent visibility
and custom field access for the current caller before comparing ETags.
Project lists support paging, sorting and filtering with the standalone
project query parser. For example, `/projects.json?status=1%7C5&limit=10&page=2`
requests the second page of active and closed projects. A saved `query_id`
requires access to that query. A blank `sort` preserves its order. On lists and
details, `include` accepts `trackers`, `issue_categories`, `time_entry_activities`,
`enabled_modules` and `issue_custom_fields`. The service applies the caller's
role and module permissions before returning associations.

Use `/projects/{id-or-identifier}/memberships.json` for a project's members
or `/memberships/{id}.xml` for a single membership. Both formats work on
both routes. Each request checks access to the owning project. Membership
lists accept `limit`, `offset` and `page`. Both project and membership lists
support `nometa=1` or the `X-Redmine-Nometa` header. Unsupported filters,
query-string credentials and ambiguous scalar parameters stay on Rails.

Use `/issues.json` or `/projects/{id-or-identifier}/issues.xml` for
issue lists and `/issues/{id}.json` for details. Both formats support the
standalone issue filters, pagination and sorting on lists. For example,
`/projects/1/issues.json?status_id=*&limit=10&include=relations` includes
closed issues and visible relations. Details can also include journals,
children, changesets, watchers and allowed statuses. Python checks each
role's tracker and privacy grants together and applies separate permissions
for time totals, journal details, custom fields and optional collections.

The `/issues/{id}/relations.json` list requires relation management on
an active project. The `/relations/{id}.xml` detail checks visibility
of the related issues. Both routes support both formats. Permission checks
run again before conditional responses. Attachment includes use the approved
HTTPS host for download links. When a thumbnail URL depends on the native
image or PDF tools, the original request goes to Rails.

Use `/time_entries.json`, `/projects/{id-or-identifier}/time_entries.json`
and `/time_entries/{id}.json` for time tracking. Each accepts XML as well.
For example, `/time_entries.xml?user_id=me&sort=hours:desc` orders the
caller's entries by duration. Time tracking permissions apply independently
of issue visibility. An own-hours role sees entries for the worker, even
when another user recorded the time. The same scope applies to row counts.

Use `/queries.json` for saved issue queries or `/queries.xml?type=TimeEntryQuery`
for time queries. Both endpoints accept either format. Python checks the
query class, project and sharing rules before pagination. To apply a saved
time query, pass its `query_id` to a time entry list. A blank `sort` preserves
the saved order. Access is checked
again when applying the query or revalidating an ETag.

Use `/projects/{project}/versions.json` or `/projects/{project}/issue_categories.json`
for lists and `/versions/{id}.json` or `/issue_categories/{id}.json` for details.
All four routes also accept XML. A shared version can appear on a project
without granting access to its owning project. Details require access to the
owner. Version hours require time tracking permission. List metadata follows
the `nometa` query parameter or the `X-Redmine-Nometa` header.

Wiki reads support JSON and XML on these paths:

- `/projects/{project}/wiki/index.json` lists pages.
- `/projects/{project}/wiki.json` reads the start page.
- `/projects/{project}/wiki/{title}.json` reads a named page.
- `/projects/{project}/wiki/{title}/{version}.json` reads a stored revision.
  Use `?version=2` on a start or named page for the same revision check.

Reading a revision requires permission to view Wiki edits. Use canonical
UTF-8 URL encoding for page titles. Redirects and attachment metadata
requiring native thumbnail checks go to Rails. For supported pages,
`?include=attachments` builds download links from the approved HTTPS origin.

All 56 representations support a single `X-Redmine-API-Key` header
with 40 lowercase hexadecimal characters. Python checks the active account
and key in the same transaction as the data. Only keys with a usage
timestamp less than 55 seconds old qualify. This leaves a margin before
the native one-minute update. Cold keys, denied access and unsupported
key states go to Rails without private approval headers. The supervisor
never updates tokens or retries an invalid key as an anonymous direct read.

The direct path accepts a missing `Accept-Encoding` or a plain list of
`identity`, `gzip`, `deflate`, `br` and `zstd`. Responses use identity.
Weighted encodings and wildcard encodings stay on Rails. The `Accept`
field must allow the selected JSON or XML format. Ordinary client and
browser headers such as `User-Agent`, `Accept-Language` and
`Connection: keep-alive` do not require Rails.

A single `If-None-Match` containing the emitted weak ETag can return 304.
The service always checks current access and generates the current
representation first. A match omits the body, content type and length.
A changed tag returns the current 200 response. HEAD omits the body.
The supported Rails stack reports `Content-Length: 0` on HEAD 200 while
keeping the GET representation's ETag. Python preserves that behavior.
Other validators, ranges, unsupported credentials and ambiguous headers stay on
Rails. When direct rendering is unavailable for these additional profiles,
the service forwards the original request without private approval headers.

For a rollback to per-request approvals, explicitly select one or more of
`--reference-json`, `--reference-xml` and `--roles`. Only the selected groups
and status JSON are then enabled. Use `--status-only` by itself for just the
original status JSON service. Restart the ordinary proxy and Rails together
for full Rails handling.

#### Reference JSON lists

Add `--reference-json` to the HTTPS command or pass `reference_json=True`
to `supervised_issue_status_front` to enable these four additional lists.

| GET path | Source |
| --- | --- |
| `/trackers.json` | Ordered trackers, linked default statuses and core fields |
| `/enumerations/issue_priorities.json` | Shared issue priorities |
| `/enumerations/document_categories.json` | Shared document categories |
| `/enumerations/time_entry_activities.json` | Shared activities |

The supervisor generates a distinct credential for each list at boot.
Each request uses the same narrow header and authentication rules as status
JSON. An enumeration with a custom field stays on Rails. The supervisor
reports separate completed response counts at shutdown. Use `--status-only` or select only the other groups to disable these lists.

#### Reference XML lists

Add `--reference-xml` to the HTTPS command or pass `reference_xml=True`
to `supervised_issue_status_front`. This enables `/issue_statuses.xml`,
`/trackers.xml`, `/enumerations/issue_priorities.xml`,
`/enumerations/document_categories.xml` and `/enumerations/time_entry_activities.xml`.
The two options work independently. Status JSON remains enabled in this
service. The ordinary CLI keeps all lists on Rails.

Each format and list has a separate credential and completion count.
A custom field on an enumeration keeps both formats of that list on Rails.
The supervisor verifies the Puma peer before sending a Python response.
To disable this group, select only the other groups or use `--status-only`. No data
migration is needed.

#### Supervised role reads

Add `--roles` to the direct HTTPS command or pass `roles=True` to
`supervised_issue_status_front`. The option works independently of both
reference list options. It enables anonymous GET requests to `/roles.json`,
`/roles.xml`, `/roles/<id>.json` and `/roles/<id>.xml` for ordinary roles on
the protected SQLite installation. Each path type and format gets a distinct
credential and counter. Legacy JSON pilot credentials do not enable these reads.

The list contains up to 256 ordinary roles in position order. Lists over
64 KiB after escaping stay on Rails. Detail responses
include the role name, assignable flag, issue, time entry and user visibility,
and ordered permission names. In per-request mode, Rails must allow anonymous API access and
confirm the selected rows twice. Each digest binds the format and identity.
For detail requests it also binds the role ID, raw permissions and rendered
permission names. Python requires matching values in its SQLite snapshot and
checks both private approvals for the native security headers and date.

Built-in roles, missing records and authorization denials retain the Rails
response. Cookies and authenticated requests do not use this protocol. To disable both role formats, select only the other groups or use `--status-only`.

#### Request eligibility

A cold first request can receive a normal Rails response while the application
initializes. HTTP 200 alone does not establish Python delivery. To compare
results on a disposable instance, first request the list with a test cookie
for a Rails baseline, then send a qualifying anonymous request. Compare the
body and check the Python completion count at shutdown. Keep the SQL and
authorization checks active during initialization.

Only a bodyless, query-free anonymous GET to an enabled JSON or XML path with the
exact public Host and `Accept-Encoding: identity` qualifies. A single
User-Agent and a single Accept header are optional. Accept must be `*/*`,
`application/json` for JSON or `application/xml` for XML. Other requests,
including cookies, API keys, conditional headers, mismatched formats and other
paths, receive ordinary Rails handling. The shared owner gate remains closed.

For the initial and renewed approvals Rails verifies the anonymous principal, authorization, settings, callbacks,
middleware, listener profile, plugin absence and absence of writes. Python
reads the approved rows in a bounded SQLite snapshot, serializes them and
requires a second matching approval before delivery. A native non-204 reply
passes through once. An ambiguous private 204, mismatched approvals or a
failed read results in an empty 502 without replay. The route counter changes
only on completed Python delivery. System libraries remain an operator trust
assumption. Do not run untrusted code under the supervisor account.

The supervised lists require plugin-free SQLite. Rails still handles authentication. HTML, writes and other API routes remain on Rails. Verify deployment-specific data before enabling any list.

Maintainer rule for collection candidates: cap rows and text before materialization, bind reader arguments without a placeholder record ID, preserve Rails and plugin fields, and require complete byte equality after Rails authorization. An invalid API key can still receive an anonymous success when global login is optional; test that behavior and required-login denial against real Rails. Do not count a promoted response as Python route ownership.

## Opt-in Python tracker list response

Set `REDMINE_PYTHON_FRONT_TRACKERS_SQLITE_DB` to the absolute path of the live SQLite database to enable the independent tracker candidate. It applies the same canonical, process-owned file and WAL-sidecar guards as the project and issue candidates. Leave the setting unset for PostgreSQL, MySQL, or deployments without their own differential evidence. Unset it and restart the front controller to stop the candidate.

Only an empty-body `GET /trackers.json` with no query is eligible. Rails handles authentication, global login policy, plugin behavior, and the response first. For a successful, unencoded JSON response of at most 64 KiB, Python reads at most 256 ordered trackers, caps each projected text field at 4 KiB, derives `enabled_standard_fields` from the stored bitmask, and compares all standard fields and the optional default status with Rails. It preserves Rails and plugin extensions, and sends candidate bytes only when the complete body matches Rails byte-for-byte. A denied request, changed data, unsupported file or bitmask, deadline miss, or oversized response stays on Rails. The process-local `trackers_promotions` counter is diagnostic only; the route remains Ruby-owned.

The Rails SQLite differential test uses committed disposable fixtures and verifies ordinary and modified tracker lists, anonymous and API-key success, optional-login invalid-key behavior, and required-login denial. The Python process receives only the test database path and the authorized Rails body. Installed-plugin and deployment-specific compatibility remain unverified.

Maintainer rule for tracker candidates: keep `CORE_FIELDS` aligned with `Tracker::CORE_FIELDS`, cap rows and text before materialization, bind collection readers without a placeholder record ID, preserve extension fields, and require complete byte equality after Rails authorization. Recheck real Rails responses whenever tracker serialization, default status behavior, or login policy changes.

### Opt-in Python tracker JSON owner

Use the [supervised reference JSON option](#reference-json-lists) to enable this route.

Only the exact, credential-free, anonymous, empty-body, query-free `GET /trackers.json` with one `Accept-Encoding: identity` and no conditional or range header can be owned. Rails completes authentication, authorization, callbacks, and ordered tracker selection before a private, bodyless 204 binds the complete tracker, linked status, description, raw bitmask, and ordered core-field data to a typed digest. The front verifies a single bounded, query-only SQLite/WAL snapshot, renders the complete JSON from those rows, and obtains an identical second Rails approval. It then emits the exact Rails body, native `Cache-Control: max-age=0, private, must-revalidate`, weak body ETag, content type and length, and stable security headers. The `trackers_owned_responses` counter increments only after delivery.

A missing linked status or changed runtime profile prevents approval. A malformed or mixed approval returns an empty 502 without a retry. Keep the shared owner gate closed.

### Opt-in Python tracker XML owner

Use the [supervised reference XML option](#reference-xml-lists). Only canonical anonymous, credential-free, query-free, empty-body `GET /trackers.xml` with exactly one `Accept-Encoding: identity` value is eligible. Rails completes its ordinary authentication, authorization, callbacks, and tracker selection before a private bodyless 204 binds the ordered trackers, linked status, description, and enabled core fields to a typed digest. The front verifies one query-only SQLite snapshot and obtains an identical second approval before emitting Builder-equivalent XML with the native private cache policy, weak ETag, length, content type, and stable security headers.

The standard production front uses one ordinary unmarked Rails request for installed or registered plugins and other ineligible requests. In the marked XML protocol, a native non-204 Rails response, including an authorization denial on the second leg, passes through once. An unmarked 204 on a marked leg, malformed private approval, failed or stale SQLite/WAL snapshot, or a missed deadline after a marked private 204 fails closed with a bodyless 502 and no unmarked replay. All client-supplied `X-Redmine-Python-Trackers-Xml-*` headers are stripped. The existing `/trackers.json` owner and shadow route remain independent. Remove the XML option and restart the front to roll back without changing data. Production activation and the unchanged Ruby-plugin compatibility matrix require separate evidence.

## Opt-in Python issue priority list response

Set `REDMINE_PYTHON_FRONT_ISSUE_PRIORITIES_SQLITE_DB` to the absolute path of the live SQLite database to enable the independent issue priority candidate. It uses the same canonical, process-owned file and WAL-sidecar checks as the other SQLite candidates. Leave the setting unset for PostgreSQL, MySQL, or a deployment without its own differential evidence. Unset it and restart the front controller to stop the candidate.

Only an empty-body `GET /enumerations/issue_priorities.json` without a query is eligible. Rails handles authentication, global login policy, plugin behavior, and rendering first. On a successful, unencoded JSON response of at most 64 KiB, Python reads at most 256 shared `IssuePriority` rows in Rails' position order, including inactive priorities. It compares `id`, `name`, `is_default`, and `active` with Rails and leaves custom values and plugin fields in the Rails response. Candidate bytes are sent only when the entire response matches Rails byte-for-byte. Denial, mismatched data or ordering, an unsupported file, a deadline miss, or an oversized response stays on Rails. The process-local `issue_priorities_promotions` counter is diagnostic only; the route remains Ruby-owned.

The Rails SQLite differential test uses committed fixtures and verifies anonymous and API-key success, invalid-key behavior with optional login, required-login denial, shared and inactive ordering, and preservation of a visible custom value. The Python process receives only the test database path and successful Rails body. Installed-plugin and deployment-specific compatibility remain unverified.

Maintainer rule for priority candidates: match the `IssuePriority.shared.sorted` scope exactly, including inactive rows, and preserve visible custom values from Rails. Keep the row and text limits, full-byte equality gate, and Rails-first authorization before considering any further response candidate.

### Opt-in Python ownership pilot for issue priority JSON

Use the [supervised reference JSON option](#reference-json-lists) to enable this route.

Only an anonymous, credential-free, empty-body, no-query `GET /enumerations/issue_priorities.json` with `Accept-Encoding: identity` and without conditional or range headers is eligible. Rails completes its original authentication, authorization, and API format negotiation first. A valid route-specific private marker, matched public host and forwarding identity, optional login, enabled REST API, no registered plugins or initialized plugin directories, and no issue-priority custom-field definitions let Rails return a marked 204 after selecting the actual priorities. The approval binds the anonymous principal, settings, count, and ordered row values in a typed digest. Python reads those values from one query-only guarded SQLite transaction, verifies the digest, and obtains a second identical Rails approval. It then renders the core `id`, `name`, `is_default`, and `active` fields in Rails property order with Rails-compatible escaping and sends the native JSON content type, exact length, cache policy, weak ETag, and stable security headers. The process-local `issue_priorities_owned_responses` counter increments only after delivery.

Rails handles denied requests, installed plugins, any issue-priority custom-field definition, and unsupported methods or formats. A mismatched approval or failed snapshot returns an empty 502 without a retry.

Maintainer rule for priority ownership: keep preflight after Rails authorization, format selection, and list selection; preserve exact path, host, forwarding identity, and request eligibility gates; retain the source, callback, serializer, plugin, and custom-field checks. Begin one query-only SQLite read transaction before checking settings, principal, `custom_fields`, and `enumerations`; separate SELECT statements without that transaction do not share a snapshot. Keep both strict bodyless approvals and their data digest, suppress priority shadow in owner mode, and never forward a client private marker or reuse another route's token. Recheck property order, controls, supplementary Unicode, native headers, and live Rails bytes whenever the API template or priority model changes.

## Opt-in Python time-entry activity list response

Set `REDMINE_PYTHON_FRONT_TIME_ENTRY_ACTIVITIES_SQLITE_DB` to the absolute path of the live, process-owned SQLite database to enable the Rails-first candidate for `GET /enumerations/time_entry_activities.json`. The candidate compares at most 256 shared `TimeEntryActivity` rows, including inactive rows, with Rails in position order. It preserves Rails custom values and plugin fields and sends Python bytes only when the complete JSON body matches Rails byte-for-byte. Leave the setting unset for PostgreSQL, MySQL, or an unverified deployment.

Use the [supervised reference JSON option](#reference-json-lists) to enable this route.

Only an anonymous, credential-free, empty-body, no-query `GET /enumerations/time_entry_activities.json` with `Accept-Encoding: identity` and without conditional or range headers is eligible. Rails completes authentication, authorization, and API format negotiation, selects the shared activity list, and checks the entire callback chain for SQL writes. A valid route-specific private marker, matching public host and forwarding identity, enabled REST API, optional login, no registered plugins or initialized plugin directories, and no `TimeEntryActivityCustomField` definitions let Rails return a bodyless private approval. The approval binds the anonymous principal, settings, count, and each ordered activity's ID, position, STI type, nullable project and parent IDs, UTF-8 name, stored default flag, and active flag in a typed digest. Python verifies those values in one bounded query-only SQLite snapshot and obtains a second identical Rails approval before delivery. It renders `id`, `name`, `is_default`, and `active` in Rails order with compatible escaping and sends the native JSON content type, exact length, private cache policy, weak ETag, and stable security headers. The owner counter increments only after delivery.

Denied requests, credentials, plugins, activity custom fields, unsupported methods or formats, and uncertain data remain on ordinary Rails. A mismatched approval or failed snapshot returns an empty 502 without a retry.

Maintainer rule for activity ownership: preserve Rails authorization, list selection, write observation, plugin and custom-field guards, source and callback pins, the two bound approvals, and the query-only snapshot. Recheck property order, stored default semantics, controls, supplementary Unicode, native headers, and live Rails bytes whenever the API template or activity model changes. Existing Redmine test fixtures contain a `TimeEntryActivityCustomField`; integration tests may isolate the preflight condition without deleting or retyping shared fixture rows. Use a disposable database without activity custom fields for positive owner verification.

## Opt-in Python document category list response

Set `REDMINE_PYTHON_FRONT_DOCUMENT_CATEGORIES_SQLITE_DB` to the absolute path of the live, process-owned SQLite database to enable a Rails-first candidate for `GET /enumerations/document_categories.json`. It compares at most 256 shared `DocumentCategory` rows in Rails position order, including inactive rows, and sends Python bytes only when the complete response matches Rails byte-for-byte. The JSON `is_default` field reflects each row's stored flag; `DocumentCategory.default` may separately fall back to the first category. Leave the setting unset for PostgreSQL, MySQL, or an unverified deployment.

Use the [supervised reference JSON option](#reference-json-lists) to enable this route.

Only an empty-body, no-query JSON GET without conditional or range headers is eligible. Rails completes authentication, authorization, and API format negotiation before approving a private preflight. Approval requires a valid marker, no registered plugins or initialized plugin directories, and no `DocumentCategoryCustomField` definitions. Python checks the same custom-field condition and reads shared categories within one bounded SQLite read transaction. It rejects ambiguous positions or unsupported values, renders `id`, `name`, `is_default`, and `active` in Rails property order with compatible escaping, obtains an identical second approval and sends the native cache policy, length and weak ETag. An invalid approval returns an empty 502 without replay.

Maintainer rule for document categories: keep the Rails authorization, plugin, custom-field, exact-path, and guarded SQLite checks together. Do not substitute the model's default fallback for the stored JSON flag. Differential tests that run Python as a second SQLite process need committed fixtures; use nontransactional Rails fixtures, avoid writes to shared settings or enumeration records, and destroy synthetic API tokens in `ensure`. The disposable Puma Unix-socket to ASGI probe matched the 315-byte Rails body and confirmed owned delivery and Rails fallback. This pilot does not establish plugin, project-specific category, other database, or full enumeration compatibility.
## Opt-in Python ownership pilot for project issue-category JSON

Set `REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER=1` and `REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_SQLITE_DB` to the canonical path of the live SQLite file. Give Rails and the Python front controller the same randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_ISSUE_CATEGORIES_OWNER_TOKEN`, distinct from every other owner token. Store it only in private process configuration. Start Rails and establish its connection before Python when the database uses WAL so the guarded sidecars exist. Unset owner mode and restart Python to return all requests to Rails.

Only an empty-body, no-query `GET /projects/<positive-numeric-id>/issue_categories.json` without conditional, range, or `X-Redmine-Nometa` headers is eligible. Rails resolves the project and applies its original API authentication and `view_issues` or `manage_categories` authorization. Its private preflight requires the authorized project ID to equal the canonical numeric path, a valid token, and no registered plugin or initialized plugin directory. Python then uses one bounded read-only SQLite snapshot to read that project and at most 256 categories in Rails' name order. It generates the complete core `issue_categories` array and `total_count`, including each category's project ID and name. A category with an `assigned_to_id` remains on Rails because principal display names depend on Redmine settings and subtype. The Python process discards stale 204 entity and cache headers, sets exact JSON length and `no-store`, and counts a completed delivery only after sending it. A denied preflight, unsupported path or header, unsafe database, missing or changed project, assigned category, malformed row, timeout, or missing approval retries or uses ordinary Rails.

This pilot is disabled by default and supports local SQLite only. It does not own project identifiers, assigned-category lists, HTML/XML, writes, PostgreSQL/MySQL, or plugin behavior. Its independent JSON bytes are compared with real Rails responses on committed SQLite fixtures. Installed-plugin and deployment-specific data compatibility remain unverified. Keep the Rails fallback available, and recheck the authorization-project binding, `total_count`, property order, and escaping whenever the API template or project/category models change.

## Opt-in Python issue category detail response

Set `REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_OWNER=1` and point `REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_SQLITE_DB` at the guarded live SQLite database. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_ISSUE_CATEGORY_DETAIL_OWNER_TOKEN`, distinct from every other enabled owner token. Unset the flag and restart Python to return the detail route to Rails; no schema or data rollback is needed.

Only an empty-body, query-free `GET /issue_categories/<canonical-positive-numeric-id>.json` without conditional, range, or `X-Redmine-Nometa` headers is eligible. Rails resolves the category and project, authenticates the JSON API caller, and authorizes `show` under its existing `view_issues` or `manage_categories` mapping. A private 204 approval additionally requires an active ordinary administrator, enabled REST API, an active public issue-tracking project, an unassigned category, SQLite, and no plugin directories or registered plugins. The approval binds category, project, and administrator IDs plus SHA-256 digests of both mutable display names. Python validates these private fields and rechecks authorization state, category binding, names, and digests in one bounded read-only SQLite snapshot before rendering the core no-assignee JSON object. Changed state, unsupported input, an unsafe database, or a missed deadline retries ordinary Rails without the marker. Private fields never reach the caller.

Maintainer rule: keep the Rails callbacks and API authorization before the preflight, preserve the GET body cursor on fallback, and keep the category index bytes unchanged. Recheck both names because the category has no update timestamp. Test committed Rails/Python detail bytes, index bytes, real Puma owned response and plugin-present fallback when this route or front controller changes. PostgreSQL, MySQL/Trilogy, assigned categories, other formats, writes, and Ruby plugins remain Rails-owned. This pilot does not establish full Python or data parity.

## Legacy role-list JSON pilot

For the supported anonymous option see [supervised role reads](#supervised-role-reads). These historical fixture settings do not activate the ordinary front.

Set `REDMINE_PYTHON_FRONT_ROLES_OWNER=1` and `REDMINE_PYTHON_FRONT_ROLES_SQLITE_DB` to the canonical path of the live SQLite database. Give Rails and the Python front controller the same randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_ROLES_OWNER_TOKEN`, distinct from all other owner tokens. Keep it only in private process configuration. Start Rails and establish its connection before Python for WAL databases so the guarded sidecars exist. Unset owner mode and restart Python to return all role requests to Rails.

Only an empty-body, no-query `GET /roles.json` without conditional or range headers is eligible. Rails runs its original global login policy, API authentication, `require_admin_or_api_request` callback, and format negotiation before returning a private marked 204. The preflight also requires no registered plugin or initialized plugin directory. Python then reads at most 256 `builtin = 0` roles from guarded SQLite in `position` order and independently renders the complete core `id` and `name` JSON. It declines missing or duplicate positions and unsupported data. The front controller discards stale 204 entity and cache headers, sets exact JSON length and `no-store`, and counts a completed owned response only after delivery. A denied request, plugin installation, invalid preflight, unsafe file, read failure, deadline miss, or unsupported request uses ordinary Rails.

The existing API may return roles to an anonymous caller when global login is optional; this pilot does not add an admin restriction or make an independent access decision. It is disabled by default and supports local SQLite only. HTML/XML, role detail, permissions, writes, PostgreSQL/MySQL, and installed-plugin behavior remain Rails-owned. Independent Python bytes are compared with real Rails responses on committed SQLite fixtures. Preserve that differential test and the Rails fallback whenever the API template or `Role.givable` scope changes.

## Legacy ordinary role detail JSON pilot

The [supervised role reads](#supervised-role-reads) option has separate anonymous credentials. The administrator protocol below applies only to historical fixtures.

Set `REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER=1` and `REDMINE_PYTHON_FRONT_ROLE_DETAIL_SQLITE_DB` to the canonical, process-owned live SQLite file. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_ROLE_DETAIL_OWNER_TOKEN`, distinct from every other owner token. Unset owner mode and restart Python to return detail reads to Rails immediately.

Only an empty-body, query-free `GET /roles/<canonical-positive-numeric-id>.json` is eligible. Rails completes its existing API authentication and role lookup before private approval. Approval additionally requires an active ordinary administrator using API credentials, enabled REST API, an ordinary role, SQLite, and no plugin directories or registered plugins. The private response binds role and administrator IDs plus a SHA-256 digest of typed, length-prefixed UTF-8 values in template order: name, assignable, three visibility settings, ordered permission count and permission symbols. Python rechecks these fields and authorization state in one guarded read-only snapshot. It mirrors the core ASCII permission scan without YAML object construction. Changed data, malformed metadata, an unsupported request, or a failed read returns to ordinary Rails. Private headers never reach clients.

Maintainer rule: keep Rails authentication before ownership, bind every mutable output value including permission order, and compare full Rails/Python detail bytes and unchanged role-index bytes. Plugin behavior, non-SQLite reads, builtin roles, other formats, and writes remain Rails-owned. This pilot does not establish full Python or data parity.

## Opt-in Python group index response

Set `REDMINE_PYTHON_FRONT_GROUPS_SQLITE_DB` to the absolute path of the live, process-owned SQLite database to enable a Rails-first candidate for the default `GET /groups.json`. The candidate checks at most 256 ordinary `Group` rows in the Rails `lastname` order, preserves Rails extension fields in its shadow comparison, and sends Python bytes only on complete byte equality. Leave it unset for PostgreSQL, MySQL, or an unverified deployment.

For independent ownership, also set `REDMINE_PYTHON_FRONT_GROUPS_OWNER=1` and give Python and the private Rails process the same randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_GROUPS_OWNER_TOKEN`. Keep this token in private process configuration and distinct from every other owner token. The owner checks the canonical SQLite file and required WAL sidecars at startup. If WAL is enabled, establish the Rails connection and sidecars before Python starts. Unset owner mode and restart Python to return to the Rails-first candidate; unset the database setting too for Rails-only handling.

Only an empty-body, no-query `GET /groups.json` without conditional or range headers is eligible. Rails completes API authentication and the existing administrator check before approving a private preflight. Approval requires a valid marker, no registered plugins or initialized plugin directories, and no `GroupCustomField` definitions. Python checks custom fields and ordinary group rows in one bounded read transaction, rejects ambiguous order or unsupported data, and renders only `id` and `name` with compatible JSON escaping. The front controller discards preflight entity and validator headers, sets exact JSON length and `no-store`, and counts ownership after delivery. Denials, `?builtin=1`, other queries and formats, installed plugins, custom fields, unsafe SQLite data, or failed preflight/rendering use the ordinary Rails response. The builtin variant remains in Rails because its STI group types and output need a separate compatibility gate.

Maintainer rule for group ownership: preserve Rails administrator/API authorization, both plugin checks, the custom-field gate and the exact request path together. Keep the group owner token separate, reject duplicate `lastname` order keys, and verify complete response bytes against a committed disposable SQLite database. This pilot does not certify installed plugins, non-SQLite adapters, builtin groups, or a full Python rewrite of group administration.

## Opt-in Python ownership pilot for ordinary group detail JSON

Set `REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER=1` and `REDMINE_PYTHON_FRONT_GROUP_DETAIL_SQLITE_DB` to the absolute, process-owned live SQLite file. Give Rails and the Python front controller the same randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_GROUP_DETAIL_OWNER_TOKEN`, distinct from every other owner token. Keep it only in private process configuration. Start Rails and establish its SQLite connection before Python if WAL is enabled. Unset owner mode and restart Python to return the route to Rails.

Only a query-free, empty-body `GET /groups/<canonical-positive-numeric-id>.json` without conditional, range, or `X-Redmine-Nometa` headers can be owned. Rails first resolves the group and runs its existing authentication and visibility path. Its private preflight requires an authenticated administrator, an enabled REST API, an ordinary `Group` object whose ID matches the exact canonical path, no registered plugin or initialized plugin directory, and no `GroupCustomField` definition. Python then reads the same ID, type, and bounded name with the custom-field gate in one guarded, read-only SQLite snapshot. It renders only `id` and `name` in Rails JSON order, discards preflight entity and cache headers, sets the exact JSON length and `no-store`, and counts a completed owned response. Missing approval, unsafe or changed data, unsupported values, timeout, or a response above either cap retries the ordinary Rails GET without the marker.

The pilot is disabled by default. Nonadministrators retain the original `Group.visible` Rails behavior; anonymous access remains subject to the original Redmine settings. Builtin groups, custom fields, `include` variants, other queries and formats, writes, PostgreSQL/MySQL, and installed plugins remain Rails-owned. Keep the Rails visibility, administrator, canonical-ID, plugin and custom-field checks together. Byte parity is checked against real Rails responses on committed disposable SQLite fixtures; this pilot does not certify plugin or database compatibility beyond that scope.

The default bounds are 128 request or response headers, 16 KiB per header value, 64 KiB for all headers, 16 KiB for raw path plus query, 2 GiB per request or response, 1 MiB per WebSocket message, 32 concurrent HTTP requests, 64 concurrent WebSockets, 300 seconds for a request body, and 600 seconds for an HTTP exchange. Each bound can be changed with `REDMINE_PYTHON_FRONT_<UPPERCASE_FIELD_NAME>`, such as `REDMINE_PYTHON_FRONT_REQUEST_BYTES` or `REDMINE_PYTHON_FRONT_WEBSOCKET_CONNECTIONS`; every value remains subject to a hard ceiling. The upstream write and read idle timeouts follow the request and response time bounds. Match these limits to the deployment's Rails attachment, export, and plugin behavior before routing users through the controller. When the public TLS port is not 443, include it in `REDMINE_PYTHON_FRONT_PUBLIC_HOST` to match browser Host headers.

## Opt-in Python ownership pilot for project documents JSON

Set `REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER=1` and `REDMINE_PYTHON_FRONT_DOCUMENTS_SQLITE_DB` to the canonical, process-owned live SQLite file. Give the private Rails process and Python front controller the same randomly generated, 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_DOCUMENTS_OWNER_TOKEN`, distinct from all other owner tokens. Keep it in private process configuration. Start Rails and establish its SQLite connection before Python when WAL is enabled, so the guarded sidecars exist. Unset owner mode and restart Python to restore Rails ownership immediately.

Only an empty-body, no-query `GET /projects/<canonical-positive-numeric-id>/documents.json` without conditional, range, or `X-Redmine-Nometa` headers is eligible. Rails resolves and authorizes the exact project and checks the private marker, plugin presence, and document custom-field definitions. Python then reads at most 256 project documents, the default 25-row page, its categories, and bounded attachment timestamps from one guarded read-only SQLite snapshot. It reproduces the Rails document order, `updated_on` attachment rule, default pagination metadata, and core JSON fields. A missing approval, failed read, unsupported data, custom fields, plugin, response above the configured front limit, or deadline returns the request to Rails without exposing a preflight response. This pilot does not support project identifier paths, nondefault pagination, HTML/XML, writes, non-SQLite adapters, or unchanged Ruby-plugin execution. Keep Rails available for all unsupported cases and recheck byte parity whenever the API template or attachment ordering changes.

Document-index differential test rule: pass the Rails test process's explicitly set `TZ` into the index comparison subprocess when using `unsetenv_others: true`; leave it unset when Rails has no `TZ`. The document-detail test has a separate UTC-only approval contract.

## Opt-in Python ownership pilot for document detail JSON

Set `REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER=1` and `REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_SQLITE_DB` to the canonical, process-owned live SQLite file. Give Rails and Python the same private, randomly generated 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_DOCUMENT_DETAIL_OWNER_TOKEN`, distinct from every other owner token. Start both processes with `TZ=UTC` and establish the Rails SQLite connection before Python if WAL sidecars are needed. Unset owner mode and restart Python to return detail reads to Rails immediately.

Only an empty-body, query-free `GET /documents/<canonical-positive-numeric-id>.json` is eligible. Rails completes API authentication and `view_documents` authorization before its private preflight. Approval additionally requires an active ordinary administrator using API authentication, enabled REST API, an active public project with the documents module, SQLite, no document custom fields, and no plugin directories or registered plugins. The private response binds document, project, category, and administrator IDs plus a SHA-256 digest of length-prefixed UTF-8 project/category names, document title/description, and normalized creation/update timestamps. Python verifies those fields and the authorization state in one guarded read-only snapshot and renders only the default detail object. Changed state, unsafe data, unsupported request headers, `include=attachments`, or failed rendering returns to ordinary Rails. Private headers are removed from client requests and public responses.

Maintainer rule: keep Rails callbacks and API authorization before preflight, restore the GET body cursor on fallback, and compare complete Rails/Python detail bytes and existing documents-index bytes when the template, attachment ordering, or timestamp handling changes. The pilot does not own other formats, writes, Ruby-plugin responses, or PostgreSQL/MySQL/Trilogy reads, and does not establish full Python or data parity.

For every Python ownership slice that changes a Rails controller, run the full `bundle exec rubocop --parallel` suite before publishing the PR.

## Opt-in Python ownership pilot for project versions JSON

Set `REDMINE_PYTHON_FRONT_VERSIONS_OWNER=1` and `REDMINE_PYTHON_FRONT_VERSIONS_SQLITE_DB` to the guarded live SQLite file. Give Rails and Python the same private, distinct 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_VERSIONS_OWNER_TOKEN`. Run both with `TZ=UTC`; start Rails before Python when WAL sidecars are needed. Unset owner mode and restart Python to restore Rails ownership.

Maintainer rule: keep Rails project resolution, `authorize`, and the authoritative `shared_versions` selection before the private preflight. Own only an empty-body, query-free JSON GET with a canonical project identifier, an active API-authenticated administrator, no plugins or version custom fields, and an ascending list of ordinary project versions without sharing. Bind the project, administrator, module, ordered version fields, and timestamps with the length-prefixed digest; verify them in one bounded, read-only SQLite snapshot and compare complete output bytes with Rails. If authorization, order, sharing, data, or the snapshot changes, return to ordinary Rails. Other formats, writes, plugins, custom fields, non-SQLite databases, and full Redmine data compatibility remain Rails-owned.

## Opt-in Python ownership pilot for version detail JSON

Set `REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER=1` and `REDMINE_PYTHON_FRONT_VERSION_DETAIL_SQLITE_DB` to the guarded live SQLite file. Give Rails and Python the same private 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_VERSION_DETAIL_OWNER_TOKEN`, distinct from every other owner token. Run both with `TZ=UTC`; start Rails before Python if WAL sidecars are needed. Unset owner mode and restart Python to return this route to Rails.

Maintainer rule: keep Rails version lookup, project resolution, and `authorize` before the private preflight. Own only an empty-body, query-free `GET /versions/<canonical-positive-id>.json` for an active API-authenticated administrator, an active public project with issue tracking and time tracking, and `view_time_entries` permission. Require an ordinary unshared version, no fixed issues, no version custom fields or values, and no plugin directories or registered plugins. Bind the version, project, administrator, module IDs, bounded fields, zero hour totals, and UTC timestamps in the approval digest; recheck them in one read-only SQLite snapshot before generating the exact Rails JSON bytes. A failed gate, data change, timeout, unsupported header, or unsafe file returns to Rails. Other version data, formats, writes, plugins, and non-SQLite databases remain Rails-owned. When the version API template or hour calculations change, rerun the Rails/Python byte comparison and the existing versions-index tests. Clean up records created by nontransactional Rails tests in `ensure` blocks so a failed assertion cannot contaminate later cases.

Maintainer rule for request-body preflights: the versions index, version detail, time-entry detail, role detail, issue category detail, issue relation detail, and document detail owners must treat `respond_to?(:pos)`, `respond_to?(:rewind)`, and `respond_to?(:seek)` as capability hints only. A seekable-like stream such as `IO.pipe` can still raise `SystemCallError` or `IOError` from cursor operations. Confine the rescue to those operations, attempt to restore a captured position in `ensure`, and return to ordinary Rails rendering when inspection fails. Keep unrelated authorization, model, and database errors visible. Preserve the nonseekable `rack.input` regressions and the seekable `StringIO` cursor assertions when changing an owner.

## Opt-in Python ownership pilot for time-entry detail JSON

Set `REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER=1` and `REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_SQLITE_DB` to the guarded live SQLite file. Give Rails and Python the same private 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_TIME_ENTRY_DETAIL_OWNER_TOKEN`, distinct from the other owner tokens. Run both with `TZ=UTC`; start Rails before Python if WAL sidecars are needed. Unset owner mode and restart Python to restore Rails ownership.

Maintainer rule: keep Rails authentication, time-entry lookup, visibility, and project permission checks before private preflight. Own only an empty-body, query-free `GET /time_entries/<canonical-positive-id>.json` for an active API-authenticated administrator, an active public project with time tracking, the default first-name-first user format, an active shared activity, and no plugins or time-entry custom fields or values. A linked issue must belong to the same project with issue tracking enabled. Bind the entry, project, administrator, modules, user, activity, exact-minute hours, comments, and UTC timestamps to the approval digest; recheck them in one bounded read-only SQLite snapshot. Require complete Rails/Python JSON byte parity and exact `application/json; charset=utf-8` Content-Type parity. Any failed gate, nonseekable body, data drift, timeout, or unsafe database returns to ordinary Rails. Other shapes, formats, writes, plugins, databases, and full Redmine data compatibility remain Rails-owned.

## Opt-in Python ownership pilot for membership detail JSON

Set `REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER=1` and `REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_SQLITE_DB` to the guarded live SQLite file. Give Rails and Python the same private, distinct 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_MEMBERSHIP_DETAIL_OWNER_TOKEN`. Run both with `TZ=UTC` and establish the Rails SQLite connection before Python when WAL sidecars are required. Unset the owner flag and restart Python to restore Rails ownership immediately; no schema or data rollback is needed.

Maintainer rule: keep Rails membership lookup, project resolution, API authentication and `view_members` authorization before the private preflight. Own only an empty-body, query-free `GET /memberships/<canonical-positive-id>.json` for an active API-authenticated administrator, an active public project, an active ordinary user principal with the default first-name-first format, exactly one direct ordinary role, and no plugin directories or registered plugins. Bind membership, project, user, direct role, administrator, relevant settings and displayed names in the approval digest; recheck them in one bounded read-only SQLite snapshot. Require complete Rails/Python JSON byte equality and exact `application/json; charset=utf-8` Content-Type equality. A nonseekable body, changed state, unsafe database, timeout, unsupported header, or failed gate returns to Rails. Keep the request body cursor intact on fallback, including `SystemCallError` or `IOError` from seekable-like streams. Groups, inherited or multiple roles, other shapes and formats, writes, plugins, non-SQLite databases and full Redmine data/plugin compatibility remain Rails-owned. Rerun the Rails/Python byte comparison and existing membership API tests whenever the template, name formatting, role inheritance or authorization rules change.

## Opt-in Python ownership pilot for membership collection JSON

Set `REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER=1` and `REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_SQLITE_DB` to the guarded live SQLite file. Give Rails and Python the same private, distinct 32 to 128 character URL-safe `REDMINE_PYTHON_FRONT_MEMBERSHIPS_INDEX_OWNER_TOKEN`. Run both with `TZ=UTC` and establish the Rails SQLite connection before Python when WAL sidecars are required. Unset the owner flag and restart Python to return the collection to Rails; no migration or data rollback is needed.

Maintainer rule: keep Rails API authentication, project lookup, `view_members` authorization, count and page materialization before the private preflight. Own only an empty-body, query-free `GET /projects/<canonical-positive-numeric-id>/memberships.json` for an active API-authenticated administrator, an active public project, REST API enabled, default `firstname_lastname` user format, no plugins, and at most 1,000 project memberships. The default page must be `offset=0`, `limit=25`, ordered by member ID; every returned row must be an active ordinary user with exactly one direct ordinary role. Bind the project, administrator, settings, full count, page metadata and every displayed user, role and name to the approval digest, then recheck them in one bounded read-only SQLite snapshot. The digest binds the approval; it is not a digital signature. Require byte-identical Rails/Python JSON and exact `application/json; charset=utf-8` Content-Type. Query pagination or `nometa`, header-only `X-Redmine-Nometa: 1`, conditional headers, a nonseekable body, changed state, unsafe database or timeout returns to Rails with no private header leak. Preserve the request body cursor even when a seekable-like stream raises `SystemCallError` or `IOError`. A group, locked user, inherited role, multiple roles or missing role on the returned page also returns to Rails; unsupported rows beyond the page do not change the displayed page but remain counted. Other pages, formats, writes, plugins, non-SQLite databases and full Redmine data/plugin compatibility remain Rails-owned. Rerun the 0/1/25/26-member byte comparisons and existing membership API tests whenever membership ordering, pagination, principal formatting, role inheritance or authorization changes.

## Compatibility gate

Local tests exercised a real private Unix-socket backend for encoded paths, streaming HTTP, cookies, CSRF headers, repeated Set-Cookie headers, hostile forwarded headers, Git-host route isolation, WebSocket subprotocols, messages, and close codes. A disposable Rails/Puma probe also returned the login page through the controller and completed an ActionCable `/cable` handshake and message exchange.

These checks are not full route or plugin parity. Production cutover still requires differential tests for sessions, CSRF submissions, uploads, downloads, redirects, streaming exports, ActionCable lifecycle, installed plugins, and rollback on the same disposable data. A response exceeding its limit after headers have been sent is terminated without a replacement HTTP status. Paths that the HTTP client would normalize, including dot segments, are rejected instead of being sent to a different Rails route. Sendable standard WebSocket close codes and application codes from 3000 to 4999 are forwarded with their reasons; forbidden or invalid codes abort the upstream connection so an abnormal disconnect cannot become a normal close. Non-WebSocket HTTP upgrades require separate support. A future Python-owned route must pass its own authorization, data, side-effect, and plugin-hook comparisons before its ownership changes.
