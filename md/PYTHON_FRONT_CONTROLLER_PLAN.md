# Opt-in Python Front Controller Plan

## Goal and status

Introduce a Python ASGI entry point in front of the private Rails process without moving any business route to Python yet. This is an infrastructure gate for the full migration, not evidence that Redmine features or unchanged Ruby plugins have been rewritten. The controller must preserve existing HTTP and WebSocket traffic while leaving authentication, authorization, CSRF, sessions, and plugin execution in Rails. The deployment remains opt-in until differential tests certify real Redmine flows.

## Scope and implementation

1. Run Uvicorn with direct TLS, disabled proxy-header trust and access logging, an exact configured public Host, and a private owner-only Puma Unix socket. Verify the socket and its parent directory before connecting. Never accept an upstream URL from a request, environment proxy, or forwarded header. Keep the Git-host connection and delivery paths on the existing signed ingress gateway; reject them if its private key is unavailable.
2. Forward HTTP methods, raw path and query, repeated end-to-end headers, cookies, API keys, multipart request bodies, statuses, repeated response headers, and streamed response bodies over the Unix socket. Reject duplicate Host, Content-Length, or other framing-sensitive headers, while preserving duplicates such as Cookie and Set-Cookie where HTTP permits them. Strip hop-by-hop headers and any untrusted Forwarded/X-Forwarded/X-Real-IP values, then generate transport metadata from the direct TLS peer. Enforce configurable bounded limits for header count and size, request and response bytes, concurrency, and time; reject malformed framing and host values before sending upstream. Read the first ASGI body event before opening the upstream request so an empty body remains empty rather than being changed into chunked transfer. Preserve the raw Content-Encoding/Content-Length relationship; abort a stream if a later chunk violates its declared length or configured limit.
3. Forward WebSocket handshakes and text/binary messages to the same Unix socket, including Origin, cookies, authorization, and negotiated subprotocol. Bound message size and active connections. Preserve close codes when possible. Keep WebSocket routes on Rails; no Python WebSocket business logic is added.
4. Pin the current stable HTTP and WebSocket client versions in a separate requirements file and reuse the existing pinned Uvicorn version. Add tests using real local Unix-socket HTTP and WebSocket backends for streaming, cookies, CSRF headers, encoded paths, duplicate headers, private-socket failures, hostile forwarded headers, oversized bodies, and close behavior. Check the existing Python suite and run a small Rails/Puma integration probe when feasible.

## Known limits and release gate

The proxy cannot make routes Python-owned; every route remains Ruby-owned. Per-deployment request and response limits must be at least as permissive as the existing Redmine attachment and export settings. A response that exceeds its limit after headers have been sent must close rather than replace the status; this behavior must be covered and prevents claiming transparent parity until limits are aligned. A plugin using a nonstandard HTTP upgrade other than WebSocket, undocumented TLS features, or a mounted protocol outside HTTP/WebSocket needs a separate compatibility gate. Production cutover requires differential tests of sessions, CSRF, uploads, downloads, ActionCable, plugin routes, and rollback against the same disposable data. A direct public Puma listener would bypass this boundary and must be removed before cutover.

## Review and verification

Review the trust boundary before implementation, then run focused tests, lint, secret scan, and code review to zero findings. Record any unresolved compatibility gap as incomplete instead of describing the proxy as transparent.

## Step 2 plan review

- 2-1: The HTTP framing rules and handling of size violations after response headers were underspecified. Clarified sensitive duplicate rejection, first-body-event handling, configurable bounds, and incomplete-response behavior.
- 2-2: Zero findings. The opt-in slice does not change Rails routes or authentication logic.

## Verification and code review

- Step 4: The final Python suite passed 38 tests after rebasing onto the current main, including 14 front-controller tests. Ruff lint and format checks, Python compilation, dependency consistency, and diff checks passed. A disposable Rails/Puma test returned the login page over the private socket and completed an ActionCable handshake and message exchange.
- Step 5-1: Header and response limits needed deployment configuration, and response framing needed additional validation. Added bounded settings and rejected duplicate or conflicting upstream framing headers.
- Step 5-2: Long-lived WebSockets could exhaust shared HTTP capacity. Split HTTP and WebSocket connection budgets and bounded both WebSocket queues.
- Step 5-3: Zero findings after rerunning Step 4.
- Step 5-4: An independent review found a mismatched nonstandard public port, silent HTTPX dot-segment normalization, fixed upstream idle timeouts shorter than configured limits, and dropped WebSocket close reasons. Matched the public Host example to port 8443, rejected paths HTTPX would normalize, tied idle timeouts to configured limits, and forwarded close reasons. Added HTTP, WebSocket, and delayed-backend tests.
- Step 5-5: A second review reproduced an abnormal WebSocket disconnect being converted to normal closure when code 1006 was passed to the upstream client. Abort the upstream transport for forbidden or invalid close codes and test both normal close reasons and abnormal closure on a real Unix-socket WebSocket backend.
- Step 5-6: A further review found that close codes 1004 and 1016-2999 still took the normal-close path. Restrict close frames to sendable standard codes and 3000-4999, aborting the upstream transport for all other codes. The raw WebSocket regression test covers reserved and out-of-range codes.
- Step 5-7: Zero findings on the final independent review after rerunning Step 4.
- Step 6: `PYTHON_FRONT_CONTROLLER.md` records the direct-TLS/private-socket rule, resource bounds, Git-host route isolation, path normalization rejection, allowed WebSocket close codes, and the differential tests required before route ownership changes.
