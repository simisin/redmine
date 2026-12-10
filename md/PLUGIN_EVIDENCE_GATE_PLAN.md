# Plugin Evidence Gate Plan

## Step 1: Plan

Goal: make the existing 30-plugin smoke evidence reproducible and impossible to mistake for a complete compatibility certification. The pinned plugin manifest and smoke results are private local inputs under ignored `docs/`; neither file nor the third-party plugin source is published by this change.

Scope:

- Add a read-only command that validates exactly 30 unique pinned plugin identities, Redmine 7.0.4 versions, matching source commits, and all recorded smoke log SHA-256 digests.
- Reject missing, escaped, oversized, duplicate, or inconsistent evidence. Require `smoke_pass` to have a successful feature stage and `feature_fail` to have a failed feature stage; report known security flags separately. Summarize the smoke outcomes and report whether the evidence baseline matches the current checkout.
- Keep the full-compatibility result false: smoke tests do not establish routes, writes, hooks, combinations, all database adapters, or Python-served behavior.
- Add focused tests for the integrity and negative cases, then document local use without copying ignored `docs/` into Git.

Files: `tools/plugin_evidence_gate.py`, `tests/test_plugin_evidence_gate.py`, `PLUGIN_EVIDENCE_GATE_PLAN.md`, and `README.md`.

Risks: evidence files can contain untrusted paths or large logs; the command will bound sizes, resolve paths under an explicit log root, and emit only fixed diagnostic labels. Historical evidence uses an older Redmine commit, so its verified smoke count must not imply current compatibility.

Verification: run the focused unit tests and the existing Python suite, run the command against the private manifest/results/logs, verify the historical baseline is flagged as stale, run syntax and secret scans, and review the diff. This command does not execute plugin code or change the application.

## Step 2: Plan Review

- Iteration 2-1 found that matching names and hashes alone could accept a false `smoke_pass` status. The plan now requires coherence between status and the feature-stage exit code and separates known security flags from smoke outcomes.
- Iteration 2-2 found no remaining scope, safety, or verification gaps. Plan review: 0 findings.

## Step 3: Implementation

Added the read-only evidence gate, five focused negative and integrity tests, and the private-input usage note. The gate returns status 2 for a stale baseline while still printing the verified summary.

## Step 4: Verification

The focused gate tests passed (5/5), and the existing Python suite passed (57/57). Python compilation and `git diff --check` passed. The historical private manifest and results matched all 30 pins and 196 log SHA-256 digests: 22 limited smoke passes, seven blocked, one feature failure, and four known security findings. The command correctly returned status 2 because its recorded baseline does not match this checkout. Scoped Gitleaks scans of the changed files found zero leaks. `ruff` was unavailable in the local Python installation; the repository's CI gate runs the Python unit suite.

## Step 5: Code Review

- Iteration 5-1 found that an unhashable JSON stage could raise an uncaught `TypeError`, a disappearing log could raise an uncaught `OSError`, and a non-required stage failure could still be labeled `smoke_pass`. The parser now rejects these cases with bounded diagnostics, and the tests cover the two status/parser cases. Verification was repeated after the correction.
- Iteration 5-2 found overlong condition and test assignment lines that made the gate harder to read. They were split without changing behavior, and syntax and focused tests were repeated.
- Iteration 5-3 found three remaining long condition lines during final diff inspection. They were split without changing behavior.
- Iteration 5-4 reviewed the parser limits, path containment, status coherence, unchanged plugin source boundary, and test coverage. No remaining findings.

## Step 6: Rule Update

`MIGRATION.md` now requires a matching pinned manifest, complete log digest verification, and the exact Redmine baseline before smoke evidence can be reused. The rule keeps historical or limited smoke explicitly uncertified and private plugin artifacts outside tracked `docs/`.

## Integration on the merged four-host baseline

- Step 1: Rebase the evidence gate onto `da0ce462df6760f1cbb996bc42c0708837dd52f5`, preserving the new GitLab, Bitbucket Cloud, and Azure DevOps text in `README.md` and `MIGRATION.md`.
- Step 2: The rebase plan review found 0 findings after checking the conflict, preservation requirements, and verification scope.
- Step 3: Resolved the README conflict by keeping both the private evidence instructions and the merged four-host operational text. MIGRATION merged without a conflict.
- Step 4: All 65 Python tests passed; the historical evidence still verified 30 pins and 196 log hashes and returned status 2 for its stale baseline. Python compilation, diff checks, and commit-scoped Gitleaks passed. The gate and tests were byte-identical to the pre-rebase commit. Removing only the new plugin paragraph from README, or only the plugin rule from MIGRATION, reproduces the merged main version byte-for-byte. No `docs/` or `CLAUDE.md` path is tracked.
- Step 5: Reviewed the resolved text and scoped diff; 0 remaining findings.
- Step 6: The preserved README usage and MIGRATION plugin rule are the durable guidance for carrying private plugin evidence across future host-integration rebases. Preserve existing provider descriptions when adding plugin evidence instructions.
