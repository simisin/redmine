# Issue Status XML Owner: Workflow Record

## Step 1 — Plan

Move only canonical anonymous `GET /issue_statuses.xml` to an opt-in Python owner on SQLite/UTC with the REST API enabled and login optional. Rails authenticates and runs its normal callbacks before issuing a bodyless private approval; every credential, query, request body, conditional request, loaded plugin, changed source, SQL write, or unsupported state uses ordinary Rails. The approved state binds a bounded, ordered list of issue statuses to a typed SHA-256 digest. Python reads one query-only SQLite snapshot and emits exactly the reviewed Builder XML bytes, while the front obtains a second identical Rails approval and preserves stable Rails response headers. Existing JSON ownership and all writes stay on their current paths.

The XML route needs its own front dispatch and response header builder because the existing `OwnedJSONRoute` and `_owned_json_headers` hardcode JSON. Match native Rails `Content-Type: application/xml; charset=utf-8`, weak body ETag, and `Cache-Control: max-age=0, private, must-revalidate`; preserve the second preflight's security headers. Reject any client-supplied `Forwarded`, `X-Forwarded-*`, remote-user, cookie, API-key, or authorization header as an XML owner candidate. After validating the owner marker and token, Rails must accept exactly the four front-synthesized `X-Forwarded-Proto/Host/Port/For` values, with HTTPS, configured host and port, and a valid IP, and reject extra forwarding identity. A forwarded identity ambiguity stays on Rails.

Affected files: `app/controllers/issue_statuses_controller.rb`, a new XML guard under `lib/redmine/`, a new `tools/python_issue_status_xml_route.py`, the shared front controller, focused Ruby and Python tests, and this workflow plus `md/MIGRATION.md`. The guard must pin the reviewed controller and callback inventory, `app/views/issue_statuses/index.api.rsb`, `app/models/issue_status.rb`, `lib/redmine/views/api_template_handler.rb`, `lib/redmine/views/builders.rb`, `lib/redmine/views/builders/xml.rb`, and the exact Builder gem version and XML serializer source/method owner. The pinned rendering contract includes the XML declaration, root `type="array"` attribute, element order, nil `<description/>`, empty `<description></description>`, and text escaping. The main risks are authorization drift, callback side effects, XML escaping or empty-element differences, stale data, accidental plugin bypass, private approval leakage, and regressions to the existing JSON owner.

Verification will cover exact Rails/Python bytes for empty lists, nil and empty descriptions, Unicode, `&`, `<`, `>`, quotes and apostrophes, malformed XML characters, stale digest and SQLite changes, ordinary first and second 204 responses, plugins, login and credentials, forwarding spoofing, source and callback drift, stable headers through Puma/TLS, the focused JSON owner suite, and the full Python suite. Since no deployment exists, the live parity gate uses a disposable local Ruby/Puma and TLS front harness with an isolated SQLite database, token, certificates, container, and cleanup. The harness compares response body and stable headers with and without XML ownership; production activation remains separate.

## Step 2 — Plan Review

Iteration 2-1 found that the existing `.json` owner shares the controller and front. The plan now requires separate XML flags and headers, a full source-pin impact check, and focused JSON regression tests. Iteration 2-2 found that the XML serializer closure and byte cases were not explicit. The plan now pins the controller, callbacks, view, model, Redmine XML builder path, and exact Builder gem version and source, and lists the declaration, order, empty element, and escaping cases. Iteration 2-3 found that the front's JSON-only response helper would assign the wrong media type. The plan now requires XML-specific dispatch and exact native content type, ETag, and cache policy, with JSON header regression tests. Iteration 2-4 found the front rewrites forwarding headers. The plan now rejects original forwarding and remote-user input and validates the exact four synthesized fields at Rails. Iteration 2-5 found that no deployment exists for parity testing. The plan now uses an isolated disposable Puma/TLS harness with cleanup. Iteration 2-6 found zero remaining plan issues before continuing implementation.

## Step 3 — Implementation

Added a separate XML preflight to the existing issue-status action after normal Rails authorization and status selection. It approves only the bounded anonymous SQLite/UTC profile, after checking request shape, the exact private token, the four synthesized forwarding fields, settings, plugin state, source and callback pins, absence of SQL writes, and a typed digest of every rendered status. The new Python renderer reads a query-only live SQLite snapshot and reproduces the reviewed Builder 3.3.0 XML bytes. The front performs two Rails preflights, checks identical approvals around the snapshot, constructs XML-specific Rails-equivalent headers, strips private metadata, and sends ordinary Rails responses for every refusal. The existing JSON dispatch and response construction remain separate.

The source guard pins the Redmine view/controller/model chain, Builder gem files and method owners, `Builder::XChar` encoding, and a runtime XML byte canary. The canary covers declaration, array attribute, nil, Unicode, and XML metacharacters. C1 control characters use ordinary Rails because Builder rewrites some of them through CP1252 mappings. The Python renderer also rejects that range before comparing the approved digest.

## Step 4 — Verification

Ruby 3.3.14 Docker focused XML and existing JSON suites: 23 tests, 104 assertions, zero failures. Same SQLite database, after the XML suite: Query, global News shadow, and issue-index shadow suites: 22 tests, 210 assertions, zero failures and one existing adapter skip. Full Python suite: 722 tests passed. RuboCop on the changed Ruby controller, guard, and integration test: three files, zero offenses. XML tests cover exact bytes for nil, empty text, Unicode and metacharacters; rejection for C1 text, plugin and credential requests, forwarding ambiguity, source and runtime Builder drift; and WAL read-only behavior.

A disposable Ruby 3.3.14/Puma and TLS front probe with isolated SQLite, socket, token, certificate, container, and worktree confirmed actual Python ownership for an empty status list and a three-row list with nil and empty descriptions and XML escaping. Each owned response matched native Rails status, exact XML bytes, Content-Type, Cache-Control, ETag, and stable security headers. C1 text, a synthetic loaded plugin, a query, Basic credentials, and a forged private marker stayed on Rails; private prefixes were removed. The existing JSON owner still produced matching JSON bytes in the same probe, but its previously existing `Cache-Control: no-store` and missing ETag differ from ordinary Rails. That JSON header limitation is separate from this XML slice and remains open. No production deployment was available; production activation requires its own gate.

## Step 5 — Code Review

Iteration 5-1 found that a test copied a live SQLite database and could remove WAL sidecars used by later shadow tests. The test now passes Rails' live database directly to the read-only Python renderer; the same-database XML then Query, News, and issue-shadow sequence passed. Iteration 5-2 found that Builder method monkeypatches and `Builder::XChar` source or runtime drift could change Rails bytes while the guard still approved. The guard now pins the reviewed serializer method closure and XChar file and method owners, runs a declaration/attribute/nil/Unicode/escape byte canary on every approval, and has negative drift tests. Iteration 5-3 found Builder's CP1252 rewriting of C1 characters; Rails and Python now reject that owner profile while ordinary Rails preserves its original output. Iteration 5-4 found that the Python C1 negative test could pass through a stale digest and that the XChar source had no direct drift test. Those tests now exercise text validation and the XChar file pin independently. Independent re-review found zero remaining findings.

## Step 6 — Rule Update

Added the anonymous issue-status XML owner rule to `md/MIGRATION.md`. Future XML owners must pin the full serializer call chain and runtime byte behavior, handle Builder's C1 mapping explicitly, keep a live SQLite snapshot instead of copying a WAL database during parity tests, and preserve XML-specific response headers separately from JSON. This rule records the source of the review findings and the rollback boundary for the next migration slice.

## Post-#124 Main Integration

### Step 1 — Plan

Rebase only the XML slice onto Public main after PR #124, retain the merged OAuth account owner and existing issue-status JSON owner, check source pins and shared front dispatch, then rerun focused cross-owner and full Python tests before opening an English PR.

### Step 2 — Plan Review

The PR #124 squash placed the same account implementation on main under different commit IDs. Replaying its original commits would conflict with merged account tests, so the reviewed approach replays only the XML commit with `git rebase --onto`. Review found zero further integration-plan issues.

### Step 3 — Implementation

Rebased the XML commit onto main `2393ca4697a68913aa6e4f746e0af0b1c8db2d21`. The relevant main changes since the XML branch base affected only the account integration test; the shared front, Rails controllers, and XML guard dependencies retained their reviewed bytes. Both account and XML owner registrations, tokens, counters, and private-header handling remain present in the integrated front. All XML source digests still match; no guard pin was weakened or refreshed unnecessarily.

### Step 4 — Verification

Ruby 3.3.14 Docker XML, JSON, and account focused suites: 28 tests, 137 assertions, zero failures. The subsequent same-database Query, global News shadow, and issue-index shadow suites: 22 tests, 210 assertions, zero failures and one existing adapter skip. Full Python suite: 722 tests passed. Changed Ruby files: RuboCop zero offenses. `git diff --check` passed. The disposable Puma/TLS probe from before the squash remains applicable because the source serving the XML and account owners did not change on main; it verified XML body and stable-header parity plus plugin and credential fallback. Production activation is still a separate gate.

### Step 5 — Code Review

Post-rebase review checked the final diff, all XML source digests, and the shared front's account/XML owner registrations, token uniqueness, private-header stripping, ordinary response handling, and counters. No integration findings remained.

### Step 6 — Rule Update

Added a shared-front integration rule to `md/MIGRATION.md`: after a squash or rebase, replay only the unmerged slice, verify every affected source pin, preserve other owners, and run focused cross-owner regression tests. This prevents duplicate merged commits and stale guard attestations in later migration slices.
