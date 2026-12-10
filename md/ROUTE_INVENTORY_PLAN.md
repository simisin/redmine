# Expanded Route Inventory Plan

## Goal and scope

Create a deterministic runtime export of the Rails route table as a migration baseline. The export must include the currently loaded plugin routes and enough data to identify each HTTP route without embedding credentials, database records, or environment settings. A Python checker will validate the export and count route ownership, initially treating every route as Ruby-owned. This work establishes a measurable gate for later Python route migration; it does not switch request handling or claim route parity.

## Changes

1. Add a Rails runner script that serializes each loaded route in declaration order with its HTTP verb, path, name, controller, action, declaration ordinal, and stable route identifier. Include the Redmine and Rails versions. Traverse mounted route sets when Rails exposes their routes; record an opaque mount explicitly otherwise. Avoid exporting arbitrary route defaults, constraints, or application object inspection because those fields can contain secrets or non-deterministic values.
2. Add a Python validation and coverage CLI that rejects malformed, duplicate, or missing route identities and reports counts by owner. The initial ownership policy is Ruby for every route; a future migration PR must explicitly provide a reviewed ownership mapping before moving a route.
3. Add tests for deterministic output and representative core routes using the current test environment; add a synthetic mounted route set to exercise nested route handling without requiring third-party plugins. Add Python unit tests for malformed export rejection. Document invocation, assumptions, and limitations in a root English Markdown file.

## Risks and verification

Runtime route loading can execute installed plugin initialization; run only in a disposable test environment. An opaque mounted engine is explicitly counted and prevents claiming complete route coverage. Route declaration order is significant, so do not sort the route array. The exporter must not print secrets or request state. Verify with Ruby/Python tests, lint, a review of the emitted schema, and a branch secret scan.

## Step 2 plan review

- 2-1: Identical path and verb declarations need a declaration ordinal to remain distinct; the export must also account for mounted route sets. Revised the schema and test plan.
- 2-2: Zero findings. The slice is limited to inventory and does not change request routing.

## Verification and review record

- Step 4: The focused Ruby tests passed (3 runs, 14 assertions), the full SQLite Rails suite passed (6,048 runs, 31,491 assertions, zero failures or errors, 31 environment-dependent skips), all 24 Python tests passed, and RuboCop reported zero offenses on the three changed Ruby files. The runtime export and Python checker agreed on 459 routes.
- Step 5-1: The review found that mounted routes could inherit controller defaults and that the Python checker accepted malformed ordinals or unrelated mount chains. The exporter now normalizes mounted entries and the checker enforces the route tree and sequential ordinals.
- Step 5-2: The review found that a boolean schema version and an empty controller default could be misclassified. Both inputs are now rejected or normalized.
- Step 5-3: Zero findings after the final behavior tests and lint.
- Step 6: `ROUTE_INVENTORY.md` records the disposable-environment rule, opaque route limitation, and required ownership review.
