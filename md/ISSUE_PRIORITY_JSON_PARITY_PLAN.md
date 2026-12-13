# Issue priority JSON owner: native Rails parity plan

## Step 1: Plan

### Goal, merged base, and scope

This planning-only branch is rebased onto public main `a8dac6dde438bd61d4456b486cde07e6f381c484`. Tracker XML PR #127 merged as `37d08de06667b7acac5d5f35c1525c7da372c4e8`; tracker JSON parity PR #128 merged as `a8dac6dde438bd61d4456b486cde07e6f381c484`. The earlier `6a757cb` plan and its review are historical evidence only. All hashes below identify the merged **pre-implementation** source; source pins must be refreshed after editing. Do not implement or push this slice until renewed Step 2 review reaches zero findings and the merged main postmerge CI passes.

The existing opt-in Python owner for `GET /enumerations/issue_priorities.json` uses one Rails 204 approval before Rails selects the priority list. Python reads one SQLite transaction and sends a core JSON body through the generic owner header path, which currently selects `no-store` without an ETag. Rails remains the authority for authentication, authorization, plugin behavior, callbacks, and route selection. A disposable merged-main HTTPS Rails integration session measured the native target below. An independent Puma/TLS comparison on the final implementation head remains a Step 4 gate; do not infer that result solely from the integration session or adjacent routes.

Upgrade only the canonical, opt-in, anonymous, credential-free, query-free, empty-body JSON GET on local guarded SQLite with REST API enabled, optional login, no plugin, no issue-priority custom-field definition, no project, and bounded data. Keep the owner disabled by default. Credentialed/API-key requests, required-login policy, HTML/XML, writes, non-SQLite databases, plugins, custom fields, unsupported encodings or middleware, and any uncertain request or data stay on ordinary Rails. Preserve the Rails-first shadow candidate when owner mode is off. This slice does not migrate enumeration writes, the other enumeration classes, production activation, or the unchanged Ruby-plugin compatibility matrix.

### Rails approval and one Python snapshot

In `EnumerationsController#index`, retain the original callback and format path. For the eligible priority route, select `@enumerations = @klass.shared.sorted.to_a` before private approval; leave the ordinary render path unchanged when approval is refused. Review and pin the actual inherited before/after/around callback inventory, order, source, and method owners, including `record_project_usage` and `Redmine::SudoMode::Controller#sudo_mode`. A marked bodyless 204 is allowed only after Rails has authenticated and authorized the actual request, confirmed the persisted unlogged `AnonymousUser`, exact public host and forwarding identity, REST and login settings, `@project.nil?`, SQLite, a valid route-specific private token, an empty plugin registry and loader directories, no `IssuePriorityCustomField` definition, no `Redmine::SudoMode.was_used?`, and no SQL write. Verify a positive 204 after the complete around/after callback chain with no session update and no SQL write; a before-action-only assertion is insufficient because sudo mode can refresh a session timestamp after the action. Reject a changed callback or source contract rather than assuming approval is side-effect free.

Bind the selected list to a versioned, type-tagged, UTF-8 byte-length-framed SHA-256 digest. Include anonymous principal ID, relevant REST/login settings, count, and every ordered priority's `id`, raw `position`, `type`, nullable `project_id`, `name`, `is_default`, and `active`. Distinguish null, zero, false, and empty values. Permit only at most 256 strictly ordered shared rows and a 64 KiB body. A private 204 approval must have a genuinely empty body, absent or exactly one zero `Content-Length`, exactly one `Cache-Control: private, no-store`, and exactly four single-valued fields in the new issue-priority namespace: marker, anonymous principal ID, count, and typed digest. Reject a duplicate of any field, any legacy priority marker, any tracker JSON/XML or other route's private field, and any unknown `X-Redmine-Python-*` field. Reject `Transfer-Encoding`, `Content-Range`, `Content-Encoding`, `Set-Cookie`, `ETag`, `Last-Modified`, `Expires`, or any ambiguous framing. Apply the same parser to the first and second approvals; a malformed approval forces a fresh ordinary Rails GET with no private marker.

Python must read the principal/settings, absence of priority custom fields, and complete shared priority list from one query-only SQLite/WAL transaction and snapshot. Use the same rows for digest and JSON rendering. Select a bounded name plus its original UTF-8 byte length using the BLOB length, so SQLite `substr` or embedded NUL cannot hide an oversized or malformed value. Reject missing/duplicate/non-increasing positions, invalid booleans or IDs, malformed text, count/body limits, unsafe file or WAL identity, and deadline misses. Compare that digest with the first Rails approval before any Python response. Immediately obtain a second identical Rails approval; if it differs or fails, use a fresh ordinary Rails GET without a private marker. If Rails returns an unmarked ordinary response to the second request, preserve that response. Never reuse an earlier approval after a failure.

Reserve the entire case-insensitive `X-Redmine-Python-*` request-header namespace: any client-supplied member makes the request ineligible for Python ownership. Strip all such client headers before forwarding to Rails and from every downstream response, including ordinary fallbacks. Require exact raw target and decoded path, method, one `Accept-Encoding: identity`, allowed host, and unambiguous forwarding identity. Reject conditional/range, query/body, cookies, API keys, Authorization, proxy identity, switch-user, `X-Redmine-Nometa`, and spoofed forwarding headers for Python ownership. In owner mode, remove the old single-approval entry from `_owned_json_routes` and suppress the independent priority shadow candidate on every request and fallback, including rejected private headers and malformed first or second approvals. With owner mode off, retain its Rails-first exact-byte comparison gate.

After the second approval, derive entity and cache headers from the measured native Rails contract, not from approval headers. If the measured Rack ETag uses the standard reviewed digest, compute `W/"<first 32 hexadecimal characters of SHA-256(body)>"` from the final bytes. Pin the actual Rack ETag, ContentLength, ConditionalGet, Head, middleware order, compression/response transformers, and method owners. Copy only reviewed stable security headers from the second approval. Any changed serializer, middleware, callback, approval framing, or header policy returns to Rails.

### Source closure and files

Review and pin the final `app/controllers/enumerations_controller.rb`, `app/controllers/application_controller.rb`, `app/models/enumeration.rb`, `app/models/issue_priority.rb`, `app/models/issue_priority_custom_field.rb`, `app/helpers/custom_fields_helper.rb`, `lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb`, `lib/redmine/sudo_mode.rb`, and `app/views/enumerations/index.api.rsb`, plus anonymous-user, settings, plugin registry/loader, and Redmine API JSON builder contracts. The API view calls `enumeration.visible_custom_field_values` and `render_api_custom_values` even when no custom-field definition exists. Pin the source and actual method owners for `CustomFieldsHelper#render_api_custom_values`, `Redmine::Acts::Customizable::InstanceMethods#available_custom_fields`, `#custom_field_values`, and `#visible_custom_field_values`, the `IssuePriorityCustomField` subclass and its `exists?` predicate/ActiveRecord owner, and the complete custom-field rendering path; also require an empty-value runtime canary with zero definitions on a selected priority when present, or an unsaved priority for an empty list, that emits no `custom_fields` key. A changed owner, helper, predicate, or nonempty custom-value list must force Rails. Pin the active ActiveSupport/JSON encoder and Rack versions, source hashes and relevant method owners; run empty/populated serializer canaries for property order, booleans, HTML-sensitive characters, non-NUL controls such as U+0001 and newline, supplementary Unicode such as emoji, separators, and escaping. The actual merged-main callback inventory includes `after:verify_same_origin_request`, `after:record_project_usage`, and `around:sudo_mode`; review and pin their source and method owners after implementation. Recheck every shared-controller full-file hash consumer and the time-entry-activity and document-category preflight paths after editing `EnumerationsController`.

- `app/controllers/enumerations_controller.rb`: move only priority approval after list selection and bind the selected data without changing ordinary Rails or sibling enumeration behavior.
- `lib/redmine/issue_priorities_json_owner_guard.rb` (new): fail-closed eligibility, callback, model, serializer, plugin, and middleware source closure.
- `tools/python_issue_priorities_route.py`: bounded snapshot, exact digest, and native core JSON from one fetched list; retain the owner-off oracle comparison.
- `tools/python_front_controller.py`: dedicated two-approval candidate, strict private-field framing and stripping, native headers, old-owner and shadow suppression in owner mode, Rails fallback.
- `test/integration/api_test/python_issue_priorities_route_test.rb`, `python_tests/test_python_issue_priorities_route.py`, `python_tests/test_python_front_controller.py`: positive and negative parity gates. Extend sibling enumeration tests only where shared-controller behavior needs a regression gate.
- `md/MIGRATION.md`, `md/PYTHON_FRONT_CONTROLLER.md`, and this plan: English evidence, rollback instructions, review iterations, and limits. Keep root `README.md` compact. Never publish `docs/` or `CLAUDE.md`.

### Merged-main Step 1 source and response baseline

The following SHA-256 values were measured on merged public main `a8dac6d`, before this slice changes any runtime file. The enumeration controller, models, helper, API view, and priority Python route did not change in PR #127 or #128; `tools/python_front_controller.py` changed in #128 and now provides a dedicated two-approval tracker JSON pattern. These are review baselines, not permission to skip final source and method-owner checks after implementation.

| Source | SHA-256 |
| --- | --- |
| `app/controllers/enumerations_controller.rb` | `5eb5494e8b4eb5df0e8dbd31ffd97c63be7fc06b845e9af4a80fde9c379a54a2` |
| `app/controllers/application_controller.rb` | `fac0335e0a8c9f9d282d11d23f89c7335ba4e9a87348c012ed33a3276996bbd7` |
| `app/models/enumeration.rb` | `26138dc52c40e76fe1852e91c30a654790bd2b95238b01fe8e2cd3ce6390b6ce` |
| `app/models/issue_priority.rb` | `c10364369b9c33e76388e7c42854f70fa8077be695a9585a17d3d2b4864fdb43` |
| `app/models/issue_priority_custom_field.rb` | `50a57904f00ddc9ba0dadc3bfb0d2e80f98b212100ea1cd90662f4bb10f3396e` |
| `app/models/custom_field.rb` | `60aeb1375d67480aac3b94561aba2bb0148a89b9aacde4ac0305878909963052` |
| `app/helpers/custom_fields_helper.rb` | `30d135fe40ed69d9a04373c2f40942b2db9537cdbd96fef65adc4d82ebe88a02` |
| `lib/plugins/acts_as_customizable/lib/acts_as_customizable.rb` | `ccf990a00649e91a45943af9dd6a4676b10c50fcfe7bdeace9b61bbea42fed41` |
| `lib/redmine/sudo_mode.rb` | `67b387c23c01b5f9b38eb34a797c66334c4a068bd3c595a34bb4ad0da83a2b21` |
| `app/views/enumerations/index.api.rsb` | `d4070c8a3a4ea9702e73a12dc991a4c8a7aac96278b33265134031d1fbdc24ba` |
| `lib/redmine/views/builders/json.rb` | `119d4369ff99807077bc78684be8270d61d88e10ae302405a5697f8a7dee5fd9` |
| `lib/redmine/views/builders/structure.rb` | `33fd36e7993d53b0adff93b1c65790befeb625bfbe372a79adb75499bb88981b` |
| `tools/python_front_controller.py` | `ae298420b2e3297473de93e22ec1eb875d9a5680979e8c8b22e9ed4b44c8be89` |
| `tools/python_issue_priorities_route.py` | `428e67a653154ad3c00eff91e56568ac53c755aac8cce4bbbebb7869a3b425ba` |

The disposable Ruby 3.3.14 test bundle resolved Rails/ActiveSupport/ActiveRecord 8.1.4.1, JSON 3.3.0, Rack 3.2.9, and SQLite 2.10.2. The local Rack 3.2.9 source hashes were `etag.rb=10c8723fc6ba62aa36de744528b327603ef8f329ed5acf87cd96b5a62bb00937`, `content_length.rb=3c60e3d13da315acf2a2c575d4823c29278255fac9df97c738d7a8a741fff042`, `conditional_get.rb=c6f275795b780a8f18c753b91722f4ed2876a359598b0d14ddc640dd4a1bf1a4`, and `head.rb=de722968f132af7729e6ad5781cca21a54783d7b688cc874cce7549c6afc609f`. Pin the active method owners and middleware order as well; file hashes alone are insufficient.

With REST enabled, login optional, no plugin or priority custom-field definitions, and `Accept-Encoding: identity`, a disposable HTTPS Rails integration session returned the following native values. Both responses used `Content-Type: application/json; charset=utf-8`, `Cache-Control: max-age=0, private, must-revalidate`, `X-Content-Type-Options: nosniff`, `X-Frame-Options: SAMEORIGIN`, and `Referrer-Policy: strict-origin-when-cross-origin`.

| Fixture | Status | Body bytes / Content-Length | Body SHA-256 | Weak ETag |
| --- | ---: | ---: | --- | --- |
| Empty list | 200 | 23 | `e58c7c00a9d880c6738121ff58b494e968dca2dd969d8c102ac71e09ad494c37` | `W/"e58c7c00a9d880c6738121ff58b494e9"` |
| Two rows, including newline, U+0001, and emoji | 200 | 163 | `5790f118a237b86614c16d29acd2fa6818384c3a495eff05d57b4c9446d4e829` | `W/"5790f118a237b86614c16d29acd2fa68"` |

Rails encoded ampersand and angle brackets as JSON Unicode escapes, newline and U+0001 as control escapes, and the emoji as UTF-8. The current Python priority candidate produced the same 163-byte SHA-256 when an independent SQLite connection kept the disposable WAL sidecars open. It correctly failed closed after the only connection closed and the WAL sidecars disappeared. This integration-session evidence does not replace the final Puma/TLS front probe or the two-approval, callback, and plugin fallback tests.

### Validation, risks, and delivery

Test empty and multiple priorities, inactive and default rows, strict ordering, exclusion of project-specific priorities, exact property order and JSON escaping, HTML-sensitive names, non-NUL controls (U+0001 and newline), supplementary Unicode (emoji), NUL and malformed UTF-8, long names, duplicate positions, malformed shared-row type, custom-field changes, principal/settings changes, SQLite/WAL drift, and both approval mismatches. The runtime serializer canaries and disposable live probe must compare exact Rails/Python JSON bytes for both non-NUL controls and emoji; any mismatch is a fail-closed Rails fallback, not a normalization step. Test the zero-definition custom-field helper path and ensure no extra `custom_fields` field appears. Assert exact Rails/Python status, bytes, content type/length, cache policy, weak ETag, and stable security headers for the supported profile. Assert ordinary Rails fallback for denied/credentialed/required-login, sudo-used state, plugin registry or directory, custom fields, query/body, conditional/range/HEAD, spoofed forwarding/private fields, changed sources/callbacks/serializers/middleware, timeout, and non-SQLite. For **both** approval positions, test a body or content encoding, nonzero, malformed, or duplicate `Content-Length` (and accept an absent length), transfer or range framing, duplicate/missing/extra private fields (including legacy priority, tracker JSON/XML, another route, and unknown fields), duplicate or wrong cache policy, cookie/validator headers, malformed count/digest/ID, and an unmarked Rails response. A malformed marked approval must use a fresh ordinary Rails GET without a marker; an unmarked ordinary Rails response passes through unchanged. Both paths must leak no private field and suppress old owner/shadow promotion. Preserve sibling time-entry activity and document-category JSON behavior.

Run focused Rails/Python tests, full Python discovery, Ruby syntax and RuboCop, the hosted Ruby/database/system CI matrix, public-path and changed-file secret checks, and independent code/security reviews to zero findings. Use a disposable Ruby/Puma/TLS and SQLite/WAL live probe on the **final rebased head** for empty/populated owner responses and representative real Rails fallbacks; clean up its resources. Do not treat synthetic plugin registry stubs as proof that unchanged plugins execute correctly. The two approval requests add callbacks and latency, so the eligibility and no-write/source guard must be proven against the final application. Roll back by disabling the priority owner flag and restarting the Python front; there is no data migration.

Complete renewed Step 2 with zero findings on this merged-main plan, then Step 3 implementation, Step 4 verification, Step 5 review to zero findings, and Step 6 maintainer-rule update. Create a separate English PR only after those gates pass and the merged main postmerge CI succeeds; merge only after exact-head security scanning and hosted CI pass. Production activation, full data/backend parity, and the 30 unchanged Ruby plugins remain unverified.

## Step 2: Plan review

- Iteration 2-1: Independent review found that the API template calls `enumeration.visible_custom_field_values` and `render_api_custom_values` even when the custom-field definition table is empty. The plan now pins the helper, customizable methods, subclass predicate, and actual method owners, and requires a zero-definition empty-value runtime canary. This closes a serializer extension path that the original source list omitted.
- Iteration 2-2: Review found that generic Unicode and NUL coverage did not explicitly cover non-NUL control escaping or supplementary code points. The plan now requires U+0001/newline and emoji byte canaries plus live Rails/Python parity and fail-closed tests.
- Iteration 2-3: Review found that the original before-action/no-write condition missed the sudo around callback's possible post-action session timestamp update. The plan now rejects `Redmine::SudoMode.was_used?`, pins the actual after/around callback chain including `record_project_usage` and sudo mode, and requires positive 204 verification after the entire chain with no session or SQL write.

Independent re-review of `e67d152133b3b875a9f98e92debeb4db0149e35c` found zero remaining findings on the provisional base. That evidence remains historical. The renewed Step 1 above records the actual merged main, source identities, callback inventory, locked local gem versions, and measured native Rails response. Step 3 has not started.

- Iteration 2-4: Renewed merged-main review found that the old plan's "unexpected private field" wording did not reserve the entire private request namespace or enumerate cross-route fields. The plan now denies any client `X-Redmine-Python-*` header, accepts exactly four new route-specific approval fields, rejects legacy and other-route fields, and requires ordinary fallback without shadow promotion.
- Iteration 2-5: Review found that the 204 parser's body and response-header framing were underspecified. The plan now requires empty body, absent/single-zero length, one exact private no-store cache field, no transfer/content/range encoding, cookie, or validator, and no duplicate approval field. Both first and second approval rejection paths have explicit negative tests.

Independent re-review of the renewed plan at `887963e5620d1dad1ff101a787d508b1e4531c71` found zero remaining findings. Step 2 exit criteria are met on public main `a8dac6d`. This review does not replace the separate postmerge main Tests gate: run `49121719434` must complete successfully with all 13 jobs before Step 3 begins. This evidence-only closure record does not change the reviewed technical scope.

## Step 3: Implementation

Pending successful merged-main Tests run `49121719434` with 13/13 jobs. The renewed Step 2 plan review is complete; no implementation has started.

## Step 4: Verification

Pending implementation.

## Step 5: Code review

Pending verification.

## Step 6: Maintainer rule update

Pending zero-finding review.
