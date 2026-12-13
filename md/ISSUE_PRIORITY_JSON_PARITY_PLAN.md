# Issue priority JSON owner: native Rails parity plan

## Step 1: Plan

### Goal, provisional base, and scope

This is a planning-only branch from public main `6a757cb69ed8c83d091d611ffba0c243d44b73e7`. Tracker XML PR #127 had candidate head `358683f8719e94391972d79fea74b4a2ed150606` when this plan was written, and the unpublished tracker JSON parity branch had head `938de4646452946eb1994762f03f59e8e36bb9e0`. **These are provisional inputs, not final source pins.** Do not implement or publish this slice until both preceding PRs merge. Rebase the plan onto their actual public main, review every shared controller/front change, refresh all source and callback pins, and repeat Step 2 review before Step 3.

The existing opt-in Python owner for `GET /enumerations/issue_priorities.json` uses one Rails 204 approval before Rails selects the priority list. Python reads one SQLite transaction and sends a core JSON body through the generic owner header path, which currently selects `no-store` without an ETag. Rails remains the authority for authentication, authorization, plugin behavior, callbacks, and route selection. First measure the exact native Rails response over the final locked bundle and disposable Puma/TLS front; the parity target is measured status, body bytes, content type and length, cache policy, weak ETag, and stable security headers. Do not infer the target solely from adjacent routes.

Upgrade only the canonical, opt-in, anonymous, credential-free, query-free, empty-body JSON GET on local guarded SQLite with REST API enabled, optional login, no plugin, no issue-priority custom-field definition, no project, and bounded data. Keep the owner disabled by default. Credentialed/API-key requests, required-login policy, HTML/XML, writes, non-SQLite databases, plugins, custom fields, unsupported encodings or middleware, and any uncertain request or data stay on ordinary Rails. Preserve the Rails-first shadow candidate when owner mode is off. This slice does not migrate enumeration writes, the other enumeration classes, production activation, or the unchanged Ruby-plugin compatibility matrix.

### Rails approval and one Python snapshot

In `EnumerationsController#index`, retain the original callback and format path. For the eligible priority route, select `@enumerations = @klass.shared.sorted.to_a` before private approval; leave the ordinary render path unchanged when approval is refused. Review and pin the inherited before/after callback order, including any action after-effects. A marked bodyless 204 is allowed only after Rails has authenticated and authorized the actual request, confirmed the persisted unlogged `AnonymousUser`, exact public host and forwarding identity, REST and login settings, `@project.nil?`, SQLite, a valid route-specific private token, an empty plugin registry and loader directories, no `IssuePriorityCustomField`, and no SQL write. Reject a changed callback or source contract rather than assuming approval is side-effect free.

Bind the selected list to a versioned, type-tagged, UTF-8 byte-length-framed SHA-256 digest. Include anonymous principal ID, relevant REST/login settings, count, and every ordered priority's `id`, raw `position`, `type`, nullable `project_id`, `name`, `is_default`, and `active`. Distinguish null, zero, false, and empty values. Permit only at most 256 strictly ordered shared rows and a 64 KiB body. A private response carries only a marker, principal ID, count, and digest; no body, encoding, cookie, validator, or unexpected private field. Keep approval cache policy private and noncacheable.

Python must read the principal/settings, absence of priority custom fields, and complete shared priority list from one query-only SQLite/WAL transaction and snapshot. Use the same rows for digest and JSON rendering. Select a bounded name plus its original UTF-8 byte length using the BLOB length, so SQLite `substr` or embedded NUL cannot hide an oversized or malformed value. Reject missing/duplicate/non-increasing positions, invalid booleans or IDs, malformed text, count/body limits, unsafe file or WAL identity, and deadline misses. Compare that digest with the first Rails approval before any Python response. Immediately obtain a second identical Rails approval; if it differs or fails, use a fresh ordinary Rails GET without a private marker. If Rails returns an unmarked ordinary response to the second request, preserve that response. Never reuse an earlier approval after a failure.

Keep client-supplied private marker and legacy approval headers out of upstream Rails requests and out of all downstream responses. Require exact raw target and decoded path, method, one `Accept-Encoding: identity`, allowed host, and unambiguous forwarding identity. Reject conditional/range, query/body, cookies, API keys, Authorization, proxy identity, switch-user, `X-Redmine-Nometa`, and spoofed forwarding headers for Python ownership. In owner mode, remove the old single-approval entry from `_owned_json_routes` and suppress the independent priority shadow candidate on every request and fallback. With owner mode off, retain its Rails-first exact-byte comparison gate.

After the second approval, derive entity and cache headers from the measured native Rails contract, not from approval headers. If the measured Rack ETag uses the standard reviewed digest, compute `W/\"<first 32 hexadecimal characters of SHA-256(body)>\"` from the final bytes. Pin the actual Rack ETag, ContentLength, ConditionalGet, Head, middleware order, compression/response transformers, and method owners. Copy only reviewed stable security headers from the second approval. Any changed serializer, middleware, callback, approval framing, or header policy returns to Rails.

### Source closure and files

Review and pin the final `app/controllers/enumerations_controller.rb`, `app/controllers/application_controller.rb`, `app/models/enumeration.rb`, `app/models/issue_priority.rb`, `app/views/enumerations/index.api.rsb`, anonymous-user, settings, plugin registry/loader, and Redmine API JSON builder contracts. Pin the active ActiveSupport/JSON encoder and Rack versions, source hashes and relevant method owners; run empty/populated serializer canaries for property order, booleans, Unicode, HTML-sensitive characters, separators, and escaping. Recheck every shared-controller full-file hash consumer and the time-entry-activity and document-category preflight paths after editing `EnumerationsController`.

- `app/controllers/enumerations_controller.rb`: move only priority approval after list selection and bind the selected data without changing ordinary Rails or sibling enumeration behavior.
- `lib/redmine/issue_priorities_json_owner_guard.rb` (new): fail-closed eligibility, callback, model, serializer, plugin, and middleware source closure.
- `tools/python_issue_priorities_route.py`: bounded snapshot, exact digest, and native core JSON from one fetched list; retain the owner-off oracle comparison.
- `tools/python_front_controller.py`: dedicated two-approval candidate, strict private-field framing and stripping, native headers, old-owner and shadow suppression in owner mode, Rails fallback.
- `test/integration/api_test/python_issue_priorities_route_test.rb`, `python_tests/test_python_issue_priorities_route.py`, `python_tests/test_python_front_controller.py`: positive and negative parity gates. Extend sibling enumeration tests only where shared-controller behavior needs a regression gate.
- `md/MIGRATION.md`, `md/PYTHON_FRONT_CONTROLLER.md`, and this plan: English evidence, rollback instructions, review iterations, and limits. Keep root `README.md` compact. Never publish `docs/` or `CLAUDE.md`.

### Validation, risks, and delivery

Test empty and multiple priorities, inactive and default rows, strict ordering, exclusion of project-specific priorities, exact property order and JSON escaping, Unicode and HTML-sensitive names, NUL and malformed UTF-8, long names, duplicate positions, malformed shared-row type, custom-field changes, principal/settings changes, SQLite/WAL drift, and both approval mismatches. Assert exact Rails/Python status, bytes, content type/length, cache policy, weak ETag, and stable security headers for the supported profile. Assert ordinary Rails fallback for denied/credentialed/required-login, plugin registry or directory, custom fields, query/body, conditional/range/HEAD, spoofed forwarding/private fields, changed sources/callbacks/serializers/middleware, malformed 204 framing, timeout, and non-SQLite. Assert no old owner or shadow promotion after any owner-mode fallback. Preserve sibling time-entry activity and document-category JSON behavior.

Run focused Rails/Python tests, full Python discovery, Ruby syntax and RuboCop, the hosted Ruby/database/system CI matrix, public-path and changed-file secret checks, and independent code/security reviews to zero findings. Use a disposable Ruby/Puma/TLS and SQLite/WAL live probe on the **final rebased head** for empty/populated owner responses and representative real Rails fallbacks; clean up its resources. Do not treat synthetic plugin registry stubs as proof that unchanged plugins execute correctly. The two approval requests add callbacks and latency, so the eligibility and no-write/source guard must be proven against the final application. Roll back by disabling the priority owner flag and restarting the Python front; there is no data migration.

Complete Step 2 with zero findings on this plan, then Step 3 implementation, Step 4 verification, Step 5 review to zero findings, and Step 6 maintainer-rule update. The provisional base and all review evidence must be refreshed after PR #127 and the tracker JSON parity PR merge. Create a separate English PR only after those gates pass; merge only after exact-head security scanning and hosted CI pass. Production activation, full data/backend parity, and the 30 unchanged Ruby plugins remain unverified.

## Step 2: Plan review

Pending independent review. Step 3 has not started.

## Step 3: Implementation

Pending Step 2 zero-finding review and rebase onto the final public main.

## Step 4: Verification

Pending implementation.

## Step 5: Code review

Pending verification.

## Step 6: Maintainer rule update

Pending zero-finding review.
