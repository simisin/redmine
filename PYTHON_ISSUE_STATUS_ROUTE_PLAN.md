# Python issue status API shadow plan

## Step 1: Plan

### Goal and scope

Add an opt-in, read-only Python candidate for an exact empty-body `GET /issue_statuses.json` request. Rails must handle every request first, including sessions, API authentication, global login policy, plugin behavior, and error responses. Python may replace only the body of an authorized, successful, bounded JSON response when every byte matches the Rails body. All baseline routes remain Ruby-owned.

The candidate reads the live SQLite `issue_statuses` table only through the existing private-file and sidecar guard. It caps both row count and text length before loading the list. It compares the complete ordered list of `id`, `name`, `is_closed`, and `description` against the Rails JSON, retains any additional Rails or plugin fields, and falls back for every mismatch, timeout, unsupported database, or unsafe file. PostgreSQL and MySQL production candidates, independent Python authorization, plugin certification, and route ownership remain separate gates.

### Proposed files and behavior

- `tools/python_issue_status_route.py`: bounded SQLite list projection and Rails-oracle comparison with strict JSON parsing and field checks.
- `tools/python_front_controller.py`: an independent opt-in database setting and exact collection path selection using the existing response-size, content-type, deadline, and fallback controls. Bind each candidate's reader to its arguments before the asynchronous call so project and issue behavior stays unchanged.
- `tests/test_python_issue_status_route.py` and `tests/test_python_front_controller.py`: normal, ordering, plugin field, unsafe data, noncanonical JSON, denied and ineligible request, and fallback cases.
- `test/integration/api_test/python_issue_status_route_test.rb`: real Rails SQLite API responses with committed fixtures, including anonymous success, API-key success, login-required denial, and invalid-key behavior. A separate Python process compares bytes only after Rails succeeds. The test must not print API keys or private response data.
- `PYTHON_FRONT_CONTROLLER.md`, `ROUTE_INVENTORY.md`, `README.md`, and this root plan: accurately describe the candidate and remaining Ruby ownership. No files under `docs/` and no `CLAUDE.md` are published.

### Risks and verification

The list can be reordered or extended by a plugin, and Rails API authentication can vary with settings and headers. Python must never decide authorization or derive a missing field from a plugin response. A database mutation between Rails rendering and the Python read must cause fallback rather than stale output. A malformed or oversized SQLite value must fail closed. Verify local Python tests, real Rails SQLite integration tests, Ruby syntax and lint, public-path guard, diff checks, and changed-file secret scan. Hosted public CI and independent review are delivery gates after rebasing onto the merged public main.

## Step 2: Plan review

- Iteration 2-1: The initial list plan did not bound row count before materializing it. Added a fixed SQL row limit and per-text limits so a large or corrupt table falls back within the existing response deadline.
- Iteration 2-2: Reviewed the API controller's `require_admin_or_api_request`, global login and API authentication filters. An invalid key can still result in an anonymous response when login is optional, so tests must assert the actual Rails result rather than assume denial. Rails remains the only decision maker.
- Iteration 2-3: Reviewed candidate dispatch and preserved the existing project and issue call signatures by binding their arguments into a one-body callable. The collection candidate then needs no fake record ID. No plan findings remain.

## Step 3: Implementation

Added a guarded, row- and text-bounded SQLite issue status list projection, strict Rails JSON comparison, and an independent front-controller opt-in. The existing project and issue readers are bound to the same one-body candidate interface without changing their behavior. Added synthetic backend and real Rails SQLite differential tests and updated the root English documentation. An independent review found the missing optional-login invalid-key case; added the real Rails request and candidate comparison before repeating verification. No route ownership or Rails authorization decision moved to Python.

## Step 4: Verification

- The first focused Python run found one candidate selection failure: the new exact-path constant omitted the leading slash used by the front controller. Returned to Step 3, corrected the path, and reran the focused tests: 35/35 passed.
- The complete Python test discovery passed 120/120 tests. `py_compile` passed for changed Python modules and tests.
- Ruby 3.3.14 with the disposable SQLite test database passed the real Rails issue status API differential tests after the review correction: five runs, 17 assertions, no failures. The optional-login request with an invalid API key succeeded as an anonymous Rails API request and produced candidate bytes equal to Rails. The combined project, issue, issue status, and core issue status API tests then passed 11 runs and 40 assertions.
- Full RuboCop passed 1,134 files with no offenses. The plugin autoload test passed one run and one assertion. The local `test:autoload` Rake entry initially selected an unrelated system Ruby 3.3.8 wrapper from the shared gem bin directory; a private temporary `rails` shim that kept Ruby 3.3.14 first in the child path ran the actual task successfully.
- The tracked public-path guard passed; `git diff --check` passed; the nine changed source/documentation files had zero findings in the changed-file Gitleaks scan. Hosted CI remains required after the final rebase and PR.

## Step 5: Code review

- Iteration 5-1: Reviewed the source, request selection, Rails-first authorization, list bounds, SQLite ownership and sidecars, data mutation fallback, plugin-field preservation, byte equality, timeout behavior, real API test privacy, and the project/issue candidate refactor. No local findings remain. A separate independent review is required before delivery.
- Iteration 5-2: Independent review found that the plan identified optional-login invalid-key behavior but the real Rails tests covered only the login-required denial. Returned to Step 3 to add the missing anonymous-success request and byte comparison, then repeated affected Step 4 checks. A fresh independent review remains required.
- Iteration 5-3: The independent reviewer rechecked the added Rails request, anonymous result, byte comparison, and unchanged candidate code. No findings remain.

## Step 6: Rule update

Maintainer rule: a collection candidate must bind its own reader arguments without inventing a record ID, cap rows and text before materialization, preserve Rails and plugin fields, and require full response-byte equality after Rails has decided authorization. An invalid API key can still result in an anonymous success for a public API when global login is optional; never infer authorization from the presence of an authentication header. Test both optional-login success and required-login denial with real Rails requests. Keep every candidate route Ruby-owned until independent authentication, all supported database adapters, and pinned-plugin behavior pass the migration gate. This rule is recorded in this root plan and `PYTHON_FRONT_CONTROLLER.md` because public `docs/` and `CLAUDE.md` paths are prohibited.

## Public delivery after CSV — Step 1: Plan

Rebase only this issue status candidate commit from the merged issue-candidate main `ffd32e9274a8fee355eb9873fef172fb609f31f8` onto the CSV security-fix main `c8eb532af606bb4be11345d53a0b62a5ad6fbb07`. The CSV PR changes only the shared Ruby CSV writer, its tests, and its root plan, so no source conflict is expected. Keep this branch private until the mirror bootstrap PR has merged; its later main SHA will require a final rebase. Verify nine-file scope, public-path guard, full Python tests, real Rails SQLite differential tests, changed-file leak scan, and exact diff.

## Public delivery after CSV — Step 2: Plan review

- Iteration 2-1: Compared the new main file list with this branch's nine-file scope, checked the clean worktree and available commit object, and reviewed the two-stage rebase and no-push boundary. No plan findings remain.

## Public delivery after CSV — Step 3: Implementation

Rebased the single issue status candidate commit onto `c8eb532af606bb4be11345d53a0b62a5ad6fbb07` without conflict. The resulting diff contains exactly the original nine candidate files; the merged CSV security fix remains entirely in the base. No candidate source or behavior changed during the rebase.

## Public delivery after CSV — Step 4: Verification

- Full Python discovery: 120 tests passed. The four changed Python files passed `py_compile`.
- Fresh disposable SQLite migration and the real Rails project, issue, issue status, and core issue status API tests: 11 runs, 40 assertions, no failures or skips. The changed Ruby test passed focused RuboCop with no offenses.
- The public-path guard, base-to-head diff check, and changed-file Gitleaks scan passed. The merge base equals the new public main SHA, and the base-to-head path list contains only the nine expected files. Hosted CI is still required for the final PR after the mirror bootstrap merge.

## Public delivery after CSV — Step 5: Code review

- Iteration 5-1: Compared the rebased commit and file list with the previously reviewed candidate, confirmed that the CSV writer change is solely in the base, and rechecked authentication, fallback, plugin-field retention, and Ruby route ownership statements. No findings remain for this rebase. The final post-bootstrap base and hosted PR will receive their own checks.

## Public delivery after CSV — Step 6: Rule update

Maintainer rule: after a prerequisite security or infrastructure PR merges, rebase only the candidate commit onto that public main SHA, inspect the base-to-head path list, and repeat both Python and real Rails differential checks. A clean rebase alone does not certify route ownership or permit publication before the required final base and CI gates. This rule is recorded in this root plan because public `docs/` and `CLAUDE.md` paths are prohibited.
