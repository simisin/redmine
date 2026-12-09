# Plugin Security Selection Gate Plan

## Step 1: Plan

Goal: reject private plugin smoke evidence whose selection metadata conflicts with a confirmed security finding. Four confirmed findings in the historical 30-plugin record are excluded and remain unresolved in unchanged third-party code. This gate checks internal evidence consistency; it does not authenticate the results document, repair any plugin, or certify compatibility.

Scope: update the generic private-evidence verifier and its synthetic tests to require an explicit `exclude` selection for every `confirmed_*` security status. Keep ordinary `not_assessed` evidence and the existing 30-plugin status counts stable. Update public operator guidance after review. Candidate files: `tools/plugin_evidence_gate.py`, `tests/test_plugin_evidence_gate.py`, `README.md`, `MIGRATION.md`, and this plan. No plugin source, private manifest, log, `docs/`, `CLAUDE.md`, identity, fixture data, or exploit detail may be committed.

Risk: a stricter parser could reject older evidence that omits selection metadata. Apply the new requirement only to a confirmed finding; keep the rest of schema version 1 compatible. Reject inconsistent metadata with a fixed diagnostic that does not echo candidate names or paths. A modified results document could erase its own security status; this check is not a signature or independent security audit. Do not touch a shared database or the installed plugin worktrees.

Verification: test an excluded confirmed candidate, a confirmed candidate marked pending or lacking selection, and ordinary unassessed evidence. Verify the historical private manifest and all recorded log digests still match while the stale baseline returns status 2. Run the complete Python suite, compilation, diff checks, and a scoped secret scan. Review the effective diff to zero findings before updating the durable operator rule.

## Step 2: Plan Review

- Iteration 2-1 found that the first goal implied protection against forged results. The plan now limits the check to internal consistency and explicitly retains the need for independent evidence integrity and security review.
- Iteration 2-2 reviewed the schema compatibility, fixed diagnostics, private data boundary, and verification cases. No remaining findings; implementation is approved.

## Step 3: Implementation

The evidence verifier now rejects a confirmed security status unless that candidate's selection is explicitly `exclude`. A synthetic test covers missing, pending, and other selections and preserves the accepted excluded case. The error uses one fixed label and does not print a candidate identity or path.

## Step 4: Verification

The full Python suite passed 66 tests. Python compilation and `git diff --check` passed. The private historical run matched all 30 source pins and 196 log digests, retained four confirmed findings, and returned status 2 for its stale Redmine baseline as expected. The four nested plugin source repositories matched their pins and were clean. Scoped Gitleaks found zero leaks. No shared database, original plugin file, or hosted service was mutated; historical security probes were verified by digest rather than rerun against a shared database.

## Step 5: Code Review

- Iteration 5-1 found that the existing migration text could be read as a current total of all known plugin findings. It now dates and scopes the four findings to the historical smoke record and notes that later findings are separate.
- Iteration 5-2 reviewed the fixed diagnostic, optional selection compatibility for unassessed entries, private-data boundary, and final changed-file scope. No remaining findings.

## Step 6: Rule Update

`README.md` now explains that confirmed security findings require `exclude` in private evidence and that this consistency check does not authenticate the results or repair a plugin. `MIGRATION.md` dates the four historical findings, separates later findings from that count, and requires exclusion until a source fix or separately validated core guard is proven. These rules prevent limited smoke evidence from being mistaken for security approval.
