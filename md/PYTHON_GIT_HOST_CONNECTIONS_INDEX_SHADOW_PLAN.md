# Python Git host connection index shadow

## Step 1: Plan

Goal: reproduce a bounded, Rails-authorized `GET /projects/:project_id/git_host_connections` JSON index in Python. This is a read-only shadow comparison. Rails remains the only network responder and retains TLS, API-key, project-manager, plugin, and format decisions.

Scope: add a Python SQLite projector for at most 25 connection records, focused Python tests, and a Rails SQLite controller certification test. Read only the fields in `connection_payload`; never select `secret_ciphertext`. Accept a canonical project identifier, validate the Rails JSON envelope and IDs, read from the existing process-owned SQLite guard, render Rails-compatible bytes, and require exact equality. The helper has no front-controller registration or owner flag.

Risks: payloads include a public webhook delivery identifier, project-specific paths, nullable sync fields, and HTML-safe JSON escaping. Fail closed on unsupported rows, pagination beyond 25, stale data, changed files, or any byte mismatch. Keep plugin hooks and authorization in Rails.

Verification: run focused and full Python tests, Rails SQLite certification with a manager and unauthorized request, Python compilation, RuboCop, the public path guard, `git diff --check`, and scoped secret scans. Review the final diff for accidental access to encrypted secrets or response interception.

## Step 2: Plan review

Iteration 2-1: The index is useful for Git host synchronization management, yet its JSON shape is small and stable. Selecting only the rendered columns avoids materializing encrypted secrets. An exact Rails body gate prevents any shadow result from becoming an authorization source. No unresolved findings; proceed to implementation.

## Step 3: Implementation

Added a bounded SQLite projector for the Git host connection index and focused Python tests. Added a Rails controller certification test that passes the actual manager-authorized JSON bytes to the Python process. The new files do not change routes, controllers, the Python front controller, webhook ingestion, or plugin hooks.

## Step 4: Verification

Focused Python tests passed (4 tests), as did the full Python suite (683 tests). The Rails SQLite certification passed (2 tests, 10 assertions, no failures or skips), including API-key denial and exact authorized JSON parity. Python compilation, the public source path guard (6 tests), RuboCop for the new Ruby test, and `git diff --check` passed. Scoped Gitleaks scans of the four changed files found no leaks. The Rails test used Ruby 3.3.14 and an isolated, ignored SQLite test database.

## Step 5: Code review

Iteration 5-1: Reviewed the SQL selection, response shape, bounds, project binding, file identity, byte equality, and absence of response interception. Removed an unused import, corrected the test type in this record, and added rejection of an unexpected secret field in the Rails oracle. Reran the focused tests, Rails certification, lint, and diff checks after the change. No unresolved findings.

## Step 6: Maintainer rule

For Git host management APIs, never select encrypted secrets in Python projections. Keep TLS, API-key, project-manager, and plugin decisions in Rails. A future Python owner needs a separate double-preflight design with exact snapshot binding and real plugin differential evidence; this shadow alone does not authorize ownership.
