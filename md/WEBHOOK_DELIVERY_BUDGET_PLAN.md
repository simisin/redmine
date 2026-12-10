# Webhook delivery resource budget

## Step 1 — Plan

Goal: bound the worker time consumed by a webhook whose hostname resolves to many unreachable addresses, while retaining the existing host and IP safety validation and successful fallback to another address.

Scope: `app/models/webhook.rb` and `test/unit/webhook_test.rb`. The endpoint validator must continue checking every DNS answer before any connection is attempted; truncating the validator's input could allow a blocked address to hide behind early public answers. The delivery loop will try at most four distinct validated addresses, use a 30-second deadline for DNS validation and HTTP delivery together, and use shorter per-operation HTTP timeouts. A deadline exception must bypass the connection-failure retry handler and reach the existing sanitized webhook failure logger. No job queue, schema, or public API changes are planned.

Risk: a multi-address host might fail delivery when its first four addresses are unavailable. A timeout raised during socket cleanup could leave a connection to be closed by the HTTP library. The deadline must not permit a second POST after a response or transport failure from the first connected address.

Verification: run the webhook unit tests against a test database, exercise real local HTTP success and fallback, add tests for the address cap and an interruptible timed connection, run Ruby syntax and RuboCop on changed source, and inspect the patch for SSRF, secret logging, and cleanup regressions.

## Step 2 — Plan review

Iteration 2-1: zero findings. The plan preserves validation of all DNS answers before limiting connection attempts, applies the deadline to resolution and delivery, and preserves the existing rule against retrying after a connected request fails. It also keeps endpoint credentials out of error logs. Approved for implementation.

## Step 3 — Implementation

Implemented the deadline around the complete executor call, capped distinct validated connection targets, shortened HTTP connect and I/O timeouts, and made the deadline exception bypass the connection retry handler. Added unit coverage for the address cap and an actual local HTTP response that exceeds the deadline.

## Step 4 — Verification

Ruby syntax passed for both changed Ruby files. After the review fixes, the focused webhook and endpoint-validator suites passed: 48 tests, 334 assertions, zero failures/errors/skips. The tests include real local HTTP success, proxy bypass, fallback, and a deliberately delayed response. Focused RuboCop passed for both changed files. The plugin autoload test passed directly: 1 test, 1 assertion. `git diff --check` passed. A scoped Gitleaks scan of the three changed files found zero leaks.

The first local `test:autoload` wrapper run selected `/usr/bin/rails` and Ruby 3.3.8 in its child process, which the repository correctly rejected. Running the same autoload test file directly under patched Ruby 3.3.14 passed. This was a local runner selection problem; no source change was made to bypass the Ruby patch-level guard.

## Step 5 — Code review

Iteration 5-1 found two issues: `Executor#deliver` was public and therefore an accidental call could bypass the deadline; the connection-cap test name claimed full DNS validation even though the test stubs the validated result. Made `deliver` and its timeout helper private, corrected the test name, and added a test showing that the deadline also interrupts a slow address lookup. Return to Step 4 for verification before the next review iteration.

Iteration 5-2 found that interruption inside the class-level `Net::HTTP.start` call could occur before the new HTTP object was assigned, leaving the cleanup path without its handle. Construct the HTTP object first, pin its validated IP, then call `start` so the `ensure` path can close it. Return to Step 4 for verification.

Iteration 5-3: zero findings after inspecting the final code and rerunning the focused tests and RuboCop. The public `call` method is deadline-bound, `deliver` is private, all DNS answers are validated before the connection cap is applied, `ipaddr` remains pinned, proxy environment variables remain ignored, and the timeout exception does not enter the connect-failure retry path. Hosted Ruby/database CI is still required for the public PR.

Iteration 5-4: The combined-branch independent review identified a timing-sensitive regression test: a 100 ms deadline could expire before WEBrick scheduled the request on a loaded CI runner. Increased the test-only deadline to one second and its server response delay to two seconds, then returned to Step 4 for the focused combined test run. No production behavior changed.

## Step 6 — Rule update

This plan records the maintenance rule for outbound webhook delivery: validate every DNS answer before limiting connection attempts; pin each validated address for the HTTP connection and ignore environment proxies; retain the HTTP object before starting an interruptible connection; cap both attempts and total worker time; do not retry a POST after a connected request fails. These rules prevent a future fallback or timeout change from weakening SSRF controls, leaking sockets, or restoring unbounded job time. Ruby's thread-based timeout does not guarantee interruption of every possible native resolver stall, so hosted CI and deployment monitoring remain necessary.

## Follow-up cycle after combined review

### Step 1 — Plan

The combined review found two production gaps beyond the original two-file scope. `WebhookEndpointValidator.ips_for_uri` rescues the delivery deadline exception and changes it to an empty address list. The executor also reads the entire response body into memory even though its caller only needs the status. Add a narrow deadline exception re-raise in the validator, retaining its ordinary DNS and URI error handling. Stream and discard the HTTP response body before checking the status, retaining the response object and the rule against retrying after a connected POST. Change the validator, executor, targeted tests, and this plan. The altered response body is a compatibility risk for direct `Executor#call` callers; the core `Webhook#call` ignores it. Test real executor-to-validator propagation, a large local response, non-success status, and the original timeout and fallback cases. Repeat lint, source guard, secret scan, combined review, and hosted CI.

### Step 2 — Plan review

Iteration 2-1: The exception class should be defined in the validator and aliased by `Webhook` to avoid a circular constant reference in the rescue clause. Ruby Net::HTTP's block form allows `read_body` to stream and discard chunks while preserving transport cleanup. No remaining plan findings; approved for implementation.

### Step 3 — Implementation

Defined the specific deadline exception in the endpoint validator and preserved it through `ips_for_uri`, while ordinary DNS and URI errors retain the prior empty-list behavior. The executor now drains the response in bounded chunks without retaining its body, checks the status, and returns the response. Added an end-to-end deadline exception regression and a real local one-megabyte response test. Widened the connected-request deadline test margin identified in iteration 5-4.

### Step 4 — Verification

The first lint run found an empty-block offense in the streaming callback. Returned to Step 3, made the discard callback explicitly return `nil`, and reran the affected tests and lint. Focused webhook and validator tests passed: 50 runs, 339 assertions, zero failures/errors/skips. The final combined CSV, issue export, webhook, and validator suites passed: 558 runs, 3,465 assertions, zero failures/errors, and three existing optional skips. The plugin autoload test passed with its required plugin fixture directory: one run, one assertion. RuboCop inspected six changed Ruby files with zero offenses; syntax, public-path guard, diff whitespace, and a redacted changed-file Gitleaks scan passed.

### Step 5 — Code review

Iteration 5-5: Reviewed the validator's specific deadline re-raise, the response streaming path in Ruby Net::HTTP, the unchanged status and no-retry behavior, the returned response object, error logging, and the new tests. The one-megabyte response body is not retained by the response object. No remaining local review findings; request an independent final combined review before PR delivery.

### Step 6 — Rule update

Preserve the deadline exception across helper rescue clauses, and consume untrusted response bodies without buffering when only the HTTP status is needed. A test for the complete executor-to-validator path is required when changing the DNS resolution boundary. This augments the outbound delivery rules above.
