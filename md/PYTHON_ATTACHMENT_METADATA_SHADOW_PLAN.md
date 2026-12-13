# Python attachment metadata shadow

## Step 1: Plan

Goal: add a bounded, read-only Python projection for one Rails-authorized `GET /attachments/:id.json` response. This is a shadow comparison only; Rails keeps authorization, file readability checks, response ownership, downloads, thumbnails, and all plugin hooks.

Scope: add `tools/python_attachment_metadata_shadow.py`, focused Python tests, and one SQLite Rails integration certification test. The candidate accepts a trusted origin, a positive attachment ID, and the exact Rails JSON body. It supports only ordinary `.zip` attachments with an active `User` author, the default first-name/last-name display format, UTC timestamps, and no thumbnail. It reads only bounded metadata through the existing process-owned SQLite path guard, renders Rails-compatible JSON bytes, and requires exact byte parity. Any unsupported value or stale data fails closed.

Risks: Rails rendering can differ with plugins, user name settings, host settings, timestamp formats, and HTML-safe JSON escaping. Test exact bytes against a live Rails fixture and reject unsupported variants. Do not add an owner flag or route interception in this slice.

Validation: run focused Python tests, the Rails SQLite integration certification, Python compilation, `git diff --check`, the public path guard, and a scoped secret scan. Review security boundaries and source diff after testing.

## Step 2: Plan review

Iteration 2-1: The design leaves Rails as the only network response and authorization source. Reusing the existing SQLite file and origin guards avoids weaker duplicate validation. A strict supported subset prevents claiming general attachment compatibility. No unresolved findings; proceed to implementation.

## Step 3: Implementation

Added a read-only Python metadata projection and focused tests. Added a Rails integration test that passes the actual authorized API response body to the Python process for exact byte comparison. No controller, route, proxy, file download, or plugin path changed.

## Step 4: Verification

The focused Python tests passed (4 tests). The full Python suite passed (678 tests). The Rails SQLite integration test passed (2 tests, 7 assertions, no failures or skips). Python compilation, the public source path guard (6 tests), RuboCop for the new Ruby test, `git diff --check`, and scoped Gitleaks scans for all four changed files passed. The initial Ruby test invocation used the host's rejected Ruby 3.3.8 and lacked local test configuration; after selecting Ruby 3.3.14 and an isolated SQLite test database, it passed.

## Step 5: Code review

Iteration 5-1: Reviewed the exact source diff for input bounds, database write prevention, stale metadata, unsupported thumbnail/name formats, and absence of route interception. Shortened a long Ruby test line and made invalid database path types fail closed; reran focused Python tests, Rails integration, and lint after the changes. No unresolved findings.

## Step 6: Maintainer rule

An attachment metadata candidate must remain behind Rails authorization and file readability checks. Before considering response ownership, certify exact JSON bytes and stable response headers with live Rails, test plugin hooks and non-SQLite adapters, and preserve Ruby plugin fallback. Reject unsupported thumbnail, user-name, timestamp, and filename variants rather than widening the accepted shape from a fixture alone.
