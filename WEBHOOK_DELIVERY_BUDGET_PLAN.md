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

## Step 6 — Rule update

This plan records the maintenance rule for outbound webhook delivery: validate every DNS answer before limiting connection attempts; pin each validated address for the HTTP connection and ignore environment proxies; retain the HTTP object before starting an interruptible connection; cap both attempts and total worker time; do not retry a POST after a connected request fails. These rules prevent a future fallback or timeout change from weakening SSRF controls, leaking sockets, or restoring unbounded job time. Ruby's thread-based timeout does not guarantee interruption of every possible native resolver stall, so hosted CI and deployment monitoring remain necessary.
