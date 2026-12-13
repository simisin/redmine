# Roles XML owner parity

## Step 1: Scope and measured contract

This slice moves only opt-in anonymous `GET /roles.xml` serving to Python. It starts from Public main `2b02d55dcf11732b91d636133b782652ae042d69`; an isolated native Rails baseline passed 3 roles tests/32 assertions and measured empty, populated, Unicode, and login-required XML responses. Existing roles JSON routes and Ruby plugin execution remain on Rails. The independently reviewed private Step 1 plan has SHA-256 `230ca1a17af2039df50ab8fbee2ad7f02de0f8c7191742b5ae38f6415e412702`.

The owner requires a canonical, credential-free, query-free, empty-body request with `Accept-Encoding: identity`, matching configured HTTPS host and forwarded identity, enabled REST API, optional login, a persisted anonymous principal, no project and no loaded plugin. Rails authenticates and selects `Role.givable` before two bodyless approvals bind settings, the principal, count and each ordered role to a typed digest. The owner admits at most 256 uniquely positioned ordinary roles with XML-safe names, a request with no SQL write, a guarded SQLite/UTC database and pinned source/callback/middleware behavior. Python reads one bounded query-only SQLite/WAL snapshot and emits Builder-compatible XML with native stable headers. Unsupported or changed conditions take the ordinary Rails path.

## Step 2: Plan review

The private plan was updated to the exact base `2b02d55` and its successful 13/13 postmerge CI run `49138310766`. Independent formal Step 2 review reported zero findings and approved implementation within the plan.

## Step 3: Implementation

`RolesController` selects the list and observes SQL across callbacks before approval. `RolesXmlOwnerGuard` pins the controller, callback inventory, model and API sources, `Role.givable` scope, and the tracker XML guard's Builder/Rack/middleware contract. `python_roles_xml_route.py` renders from one read-only snapshot; `python_front_controller.py` obtains two identical Rails approvals, strips private fields, and emits the native XML body and stable headers only after both approvals. Route-specific Ruby and Python tests cover positive, malformed, drift and fallback cases. The branch rebased without conflict onto Public main `6203fcc63c3db183b30099f9f25159d6196886a6`, preserving the independent time-entry activity JSON owner in the shared front. The clean post-rebase runtime is `ab195508de32d5f9389f23965b3fc9a1c608f6e8`.

## Step 4: Verification

Public main `6203fcc` postmerge Tests run `49143163568` completed successfully with all 13 jobs on that exact base. On the clean post-rebase runtime, full Python discovery passed 818 tests. Seven adjacent Rails API suites passed 88 runs/677 assertions with zero failures, zero errors and one existing SQLite-conditional skip: roles, roles JSON/XML, trackers, time-entry activities, document categories and issue priorities. RuboCop inspected three changed Ruby files with zero offenses. Ruby syntax, Python compile, diff whitespace and the Public source path guard passed. A redacted full-tree Gitleaks scan had 26 findings and zero in changed files; the one allowed source-pin literal in the new guard was independently verified against the public API view SHA-256.

An independent disposable Ruby 3.3.14/Puma, Rails 8.1.4.1/Rack 3.2.9, SQLite and localhost TLS probe passed on the exact clean runtime `ab195508`. The 198/66/234/263-byte positive roles XML cases each recorded one Python-owned response and exactly two marked Rails 204 approvals. Native Rails and Python matched status, byte body, Content-Type, Content-Length, private Cache-Control, weak ETag and selected stable security headers; no private field escaped, and SQLite `PRAGMA data_version` was unchanged. Roles JSON index/detail retained exact native Rails pass-through and tracker XML remained Python-owned with exact parity. The independently reviewed private probe record has SHA-256 `3226619f46c7cbbc9d015b75bfa377828c704e22231a115d65500ff2c5c3a667`.

The merged activity JSON owner first declined a synthetic fixture containing a `TimeEntryActivityCustomField`, as its documented eligibility rule requires. After removing that definition from the disposable DB, activity JSON recorded owner one, shadow zero and exact native Rails status/body/stable-header parity. This fixture adjustment was not a runtime fix.

Required-login 401; duplicate role position, NUL, C1, 4,097-byte name and 257 givable rows; ten unsupported request profiles; twelve first/second-position extra-private-header 204 injections; a delayed renderer, malformed SQLite schema, changed controller method owner, a genuinely loaded test plugin and a cold first request all stayed on the ordinary Rails path with owner zero and no private field leak. Mixed approvals, renderer delay and malformed DB each caused one fresh ordinary Rails GET. A client-supplied forwarded `http` scheme triggered the front's existing HTTPS transport refusal 503. The independent probe removed all disposable DB, token, TLS, socket, volume, process, plugin and checkout resources and verified the probe port closed. The result covers synthetic SQLite data, one loaded plugin and localhost TLS; a missing WAL sidecar and non-SQLite backend were not live-tested.

## Step 5: Review

Independent Step 5-1 review of exact clean head `584446e8ac4fd2ffded736a98fc22f5d3acdbadc` reported zero findings and met the review exit. The evidence commit changed only Markdown; the probed runtime remained `ab195508`.

## Step 6: Maintainer rule update

`md/MIGRATION.md` records the bounded owner contract, exact-head live parity, Rails fallback and flag-based rollback. After the zero-finding Step 5 exit, the rule also records exact-head re-probing after a shared-front change, adjacent-owner checks, loaded-plugin and cold fallbacks, and the synthetic activity custom-field fixture distinction. Preserve `README.md` at the root and keep `docs/` and `CLAUDE.md` out of Public source.
