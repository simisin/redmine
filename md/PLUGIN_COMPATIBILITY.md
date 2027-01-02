# Ruby plugin attachment compatibility

Rails Active Storage is enabled for Ruby plugins. This compatibility slice
verifies a plugin attachment declared with `has_one_attached`; other attachment
patterns remain unverified. Redmine's existing `Attachment` model, `files/`
layout, and authenticated attachment routes continue to operate separately.
Run the core database migrations before migrating a plugin that uses Active
Storage:

```sh
RAILS_ENV=production bundle exec rails db:migrate
RAILS_ENV=production bundle exec rake redmine:plugins:migrate
```

The default Active Storage service stores files under
`files/active_storage/`. Keep this directory outside the web server's public
document root and include it, together with the `active_storage_*` tables, in
backup and restore procedures. If Redmine's attachment storage is redirected
to another path, back up both locations. The test environment uses
`tmp/storage/`.

On POSIX systems, the Active Storage directory must belong to the service
account and allow access only to that account. The application checks the
ownership and permissions of the parent path, follows any `files/` symlink
to its private target, and pins the verified canonical directory for the
local service. On Windows, restrict the corresponding NTFS ACL to the
service identity and administrators and verify it during deployment; POSIX
mode checks do not validate Windows ACLs.

Keep ERB-derived paths in `config/storage.yml` JSON-encoded so YAML parses
them as quoted strings. Test paths containing ` #`, newlines, and backslashes
with Rails' configuration parser. The parsed local DiskService root must
match the validated canonical directory exactly.

The default Rails blob and direct-upload routes are disabled. A signed blob
URL alone does not establish Redmine authorization. Plugins that expose
Active Storage files must provide routes that check the current user's
permissions for the owning record. Keep the route denial and Redmine's
attachment/document route tests in any future storage change.

The Active Storage table migration follows the Rails 8.1.4.1 generator.
Its upstream MIT notice is preserved in
`doc/licenses/active-storage.txt`; the Redmine project license remains
GPL-2.0-or-later in `LICENSE.txt`.

DMSF 5.2.0 passed a limited isolated migration, autoload, attachment
read/write, and unauthorized signed-URL probe. This does not certify all DMSF
features or other Ruby plugins. SQLite has been tested locally;
PostgreSQL, MySQL, and Windows hosted CI are required before publishing
this compatibility change.

The first-party `redmine_test_plugin_contract` fixture provides a separate
regression gate for the Rails plugin host: its route performs an authorized
issue update, denies a read-only member update without a database write, and its
listener changes the persisted result of a core issue creation request.
The Python front controller test checks that the same plugin path and write
request are forwarded unchanged to a private backend and are not counted as
a Python read promotion. Its backend is synthetic; these tests do not prove
an end-to-end Puma deployment, third-party plugin behavior, or compatibility
of the pinned 30-plugin set. Repeat the route, hook, write, denial, migration,
and combined-plugin checks against each unchanged pinned plugin on isolated
data before certifying compatibility.

## Real Puma and Python front contract probe

The SQLite/Ruby 3.3 CI job runs `tools/plugin_contract_bridge_probe.py` after
the Rails suite. Use a complete ignored `Gemfile.lock` for the SQLite
adapter. Resolve missing checksums with `bundle lock --add-checksums`
before running the probe. The production child uses frozen Bundler mode.

```sh
python3 -m pip install -r requirements-python-front-controller.txt
# Use an owner-only directory under non-group/world-writable ancestors.
# Keep the path short enough for the Unix socket.
bridge_tmp="$(mktemp -d "$HOME/bridge.XXXXXXXX")"
TMPDIR="$bridge_tmp" python3 tools/plugin_contract_bridge_probe.py
rmdir -- "$bridge_tmp"
```

The probe creates a private disposable worktree and two independent SQLite
copies after seeding the viewer's preference. It compares an authorized plugin
route write, a read-only member's
403 denial without a write, and a plugin hook's persisted change to a core
issue creation through direct Puma and the Python front. A persistent SQLite
`data_version` observer must remain unchanged across each denied request,
including writes to tables outside the issue snapshot. It then requires a
plugin-free Issue Status JSON request to receive Rails' private approval and
one Python response promotion through a test-only front subclass. The standard
production front is checked separately with the same eligible request on the
same Puma boot and database; it must make one unmarked Ruby request and return
native bytes with zero Python promotions. The plugin-free boot must have no
registered plugins and its fixture route must return 404. The same request with
the fixture plugin loaded must return native Rails bytes with zero promotions.
The final plugin-loaded Puma boot repeats core issue creation and verifies the
persisted hook result through the Python front.
The issue status controls bind ordinary upstream HTTP connections to the
single-process Puma child that the probe started. After the plugin-free
child exits, a front with its stale handle must return an empty 502 against
the replacement socket before the new child's plugin fallback is checked.
The probe also starts a separate production-mode Puma on the disposable
SQLite database with a fresh secret. It requires identical issue status JSON
from native Rails, a single unmarked supervised HTTP request and the direct
Python renderer. The fixture records a writable-tree digest before Rails setup and checks
the same Ruby, application and dependency trees before production launch
and after socket readiness. It also compares the live child executable with
the expected Ruby interpreter. Set an explicit absolute `BUNDLE_PATH` or
`GEM_PATH` for the installed gems. The disposable fixture establishes
neither release provenance nor deployment readiness.
A second production-mode boot exercises the route-specific supervisor. The
test first requires genuine rejection of the writable fixture. It simulates
administrator ownership only during startup, keeping the file digests,
live interpreter and socket checks in place. The first eligible request
and each repeat must match native response bytes and stable headers with
zero upstream sends and distinct request IDs. The probe checks status,
tracker, priority, document category and ordinary role lists and details
in both JSON and XML. It also verifies a new client profile, a committed
status name change and a login policy change without a timestamp update.

The bridge compares ordinary GET and HEAD requests with native Puma,
including omitted encoding, compression offers and matching and stale
ETags. It checks that a login policy change prevents an anonymous 304
and that unsupported data receives one unmarked request under the
additional client profiles. The probe compares public and private project
reads in JSON and XML. It requires a native usage update for a cold key,
checks direct reads and role-based field visibility, then checks that a nonmember and a
revoked key cannot reuse the private ETag. Project and membership probes
cover pagination, role-dependent associations, list metadata and private
membership details. Unsupported queries must retain the original request
target on the single unmarked send.

The issue probe checks global and project lists, details, journal privacy,
assignment changes and both ends of a relation. It compares the response
after withdrawing access with the previously issued ETag. A request for
attachment metadata that depends on native thumbnail support must reach
the original Rails peer.

The time tracking probe compares global and project lists, filters, metadata,
entry details and saved queries. It changes the worker under an own-hours
role, then transfers a private query to another user. Old ETags must stop
matching and denied requests must reach the unmarked Rails peer.

The project resource probe checks shared versions, category assignees and
Wiki pages against native responses. It tests removal of version sharing,
a changed assignee and loss of access to private details. It also verifies
that revoking Wiki history access invalidates a revision request while the
current page remains readable. Rails handles redirects and image previews.

A simulated unavailable Python read on the original profile must restore two marked approvals.
Activities with custom fields, built-in roles and missing records must each
receive a single native response with no Python counter increment.
Each XML request with a JSON Accept header and each cookie
request must reach Rails without any private marker. This fixture does
not validate the permissions of an installed release.
A wrong owner token must fail the test-only positive control; CI runs that real
negative case as a separate check. This probe does not certify production
Python owner promotion. All owned processes, sockets and databases are
verified absent before a passing run. The probe caps response bodies at
256 KiB and reserves 60 seconds of a five-minute budget for cleanup. It runs
Rails, Git and cleanup commands in owned process groups, and fully redacts and
scans private captured logs before deletion.

If any cleanup stage fails, including a log scan whose scratch files are later
removed, the probe fails with a fixed nonzero stage and writes a mode-0600
residual record under
`/dev/shm/redmine-plugin-bridge-residual-*.json`. It never publishes logs or
the residual record. The record states whether scratch and owned processes
remain. To recover locally, verify the record's UID and scratch
path prefix, verify and stop its listed owned process groups, retry removal of
the recorded Git worktree (or prune a stale registration), then remove only the
verified scratch root. Confirm no owned process, socket, database or worktree
registration remains before removing the record. Kernel-level I/O stalls can
prevent both a hard cutoff and immediate physical deletion; such a run is a
failure, not evidence of a clean probe. Remove the CI step to roll back this
additional gate.

This test uses the unchanged first-party fixture, SQLite and test-mode session
and CSRF settings. Other database adapters retain their Rails matrix tests.
It does not establish production readiness or compatibility of third-party
plugins. Keep the private 30-plugin evidence and any third-party sources out of
the Public repository.

Maintainer rule for pinned callback guards: verify the exact plugin source and
callback event conditions before installation and each guarded action. Keep the
host wrapper's model lock order aligned with core write paths, and test
concurrent core and plugin updates on SQLite, PostgreSQL, and MySQL/Trilogy.
Any plugin, host, or Rails callback change requires a new source pin and
authenticated route and persisted-state comparison. A passing guard alone
does not select a plugin for the safe roster.

## Private 30-plugin evidence check

From the repository root, verify the pinned private smoke record without
publishing its manifest, logs, or third-party plugin source:

```sh
python3 tools/plugin_evidence_gate.py \
  --manifest /private/PLUGIN_CANDIDATES_30.json \
  --results /private/PLUGIN_SMOKE_RESULTS.json \
  --log-root /private/work
```

The gate checks pinned plugin identities, recorded stage outcomes, every log
digest, and the exact Redmine baseline. It rejects a selection that does not
exclude a recorded confirmed security finding and exits with status 2 when
the smoke baseline differs from the current checkout. This verifies metadata
consistency, not the authenticity of the results document or a repair of
third-party code. Even a valid smoke run reports
`full_compatibility_certified: false`; routes, writes, hooks, databases,
combined plugins, and Python paths need separate verification.

## Redmine Logs host guard

The host guard for the unchanged, pinned Redmine Logs 0.4.0 plugin verifies its
source and requires the plugin's log-directory constant to resolve to the Rails
log directory. It accepts the configured path and its canonical path when the
log directory is symlinked, but rejects outside targets and descendant symlinks
in file targets or recursive listings. The file actions and listing enforce
administrator access even if a plugin callback is changed. The host refuses
GET and HEAD deletion with 405 and allows deletion only through an administrator
HTML POST with active Rails forgery protection and a valid CSRF token. The
ordinary index and show deletion forms remain POST forms. Listings stop at
16 levels, 4,096 entries, or 200 ms and fail closed on an unexpected entry or
filesystem error. An unrecognized plugin version or changed source cannot run
these routes without the guard. Before deployment, verify the service UID,
log-directory ownership and permissions, and every writer or log rotator. A
local writer able to swap a path after validation can still race the plugin's
path-based file operation. Only disposable local fixtures have been exercised;
the plugin is still excluded from the safe 30-plugin roster. The plugin's GET
route declaration remains, but the host action is inert for GET and HEAD. Do
not treat these guards as complete plugin security or compatibility approval.

Maintainer rule: a Redmine Logs version or source change requires a new verified
pin. Any plugin route, callback, or view change, or a Rails forgery-protection
change, requires protected real-route checks for administrator authorization,
GET and HEAD refusal, valid and invalid CSRF tokens, ordinary POST deletion,
file paths, listings, and a symlinked log root. Never bypass the guard for an
unrecognized plugin. Keep the plugin excluded until deployment writer/rotation
risks and the remaining compatibility gates are resolved.

## Redmine Auto Assign compatibility status

The unchanged Redmine Auto Assign 2026.10.0 plugin showed an issue-permission
boundary blocker in isolated tests. A pinned first-party host guard passed
bounded route and persisted-state checks on SQLite, PostgreSQL, and
MySQL/Trilogy; the plugin source remains unchanged. On the current clean main,
the 120-test TimelogController suite had the same two visibility failures with
the plugin enabled, and none without it, on all three databases under default
plugin settings. Both failures arise when the plugin callback saves an issue
after a time entry is created, incrementing its lock version. The core tests
then attempt `update_columns` on their stale issue instance;
optimistic locking rejects the update, but the tests do not check its return
value. The in-memory instance appears private while the persisted issue remains
public. A separate test on each database persisted the private state from a
fresh instance and confirmed that an unrelated viewer could not see the issue
subject, category, or custom field, or filter the time entry by issue
attributes. The previously reported issue-status sort mismatch did not occur
under default settings. It reproduced on all three databases when the plugin
was explicitly configured to move issues from status 1 to status 2, as in the
earlier private guard probe. These findings classify the two visibility
assertions as stale test setup, not evidence of a persisted private-issue
disclosure; the sort mismatch reflects configured plugin behavior. The plugin
remains excluded from the safe 30-plugin roster; this is not a full
compatibility or security assessment. Windows, combined plugins, background
jobs, Python-forwarded paths, and production deployment remain unverified.

Maintainer rule: verify an unchanged pinned plugin checkout before and after
testing, then compare authenticated routes and persisted state with and without
the plugin for both permitted and denied roles. Include callback effects,
workflow limits, concurrent core paths, and nearby core tests. For visibility
tests, assert that the private update persisted and reload the issue after the
callback before evaluating access. Reassess any plugin, host, or Rails change
and keep this candidate excluded until the core tests and remaining deployment
gates pass.

## Theme Changer compatibility status

The unchanged, pinned Theme Changer 0.7.1 plugin showed an account-state
consistency blocker in isolated HTML and API checks. A first-party guard for
the account-save route passed bounded checks on SQLite, PostgreSQL, and
MySQL/Trilogy without changing the plugin source. An explicitly loaded,
test-only SimpleCov 1.3.2 adapter allowed the plugin's three unchanged test
files to pass with 8 runs and 23 assertions on each database. Other plugin
features, combined plugins, Windows, and production directory-writer policy
remain unverified. Keep the candidate pending and excluded from the safe
30-plugin roster; these bounded tests do not certify full compatibility or
security.

Maintainer rule: any plugin version or source change, or a core account-action
change, requires a new verified source pin and real-route comparison on all
three databases. Recheck successful and rejected saves, CSRF, sudo, API
authentication, session-token renewal, and no-plugin behavior. Keep the host
guard active and the candidate excluded until the remaining selection gates
pass. Load the coverage adapter only in an explicit test process. After a
SimpleCov, plugin, or host test-helper change, recheck the pinned source, run
the unchanged plugin tests and host/no-plugin controls on all three databases,
and verify that generated coverage is removed from the plugin source tree
before each subsequent test boot.

## Redmine Start Page compatibility status

The unchanged, pinned Redmine Start Page 0.2.0 plugin showed a redirect-origin
boundary in isolated administrator-configured routes. A first-party host guard
passed bounded SQLite, PostgreSQL, and MySQL/Trilogy checks, including normal
internal redirects and welcome behavior without the plugin. This guard addresses
one observed boundary; it does not certify the plugin. The plugin has no own test
suite, and combined plugins, production proxy configuration, and Python-forwarded
welcome routes remain unverified. Keep the candidate pending and excluded from
the safe 30-plugin roster.

Maintainer rule: verify the unchanged plugin source and callback shape, then
check the final generated redirect Location against the configured site origin
and mount path. Repeat real-route comparisons and origin checks after any
plugin, host, Rails, or proxy change. Keep the guard active and the candidate
excluded until the remaining selection gates pass.

## HTML mail styles

The Rails mail layout applies Redmine's fixed styles with Nokogiri. It preserves
explicit inline styles and does not read stylesheets supplied by message content.
Use inline styles for plugin-specific formatting. The base bundle no longer
provides Roadie or css_parser. Check plugins that rely on those libraries or
replace the mail layout separately before enabling them.
