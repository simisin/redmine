# Wiki Extensions emoticon route guard

## Step 1: Plan

Goal: prevent an installed, unchanged Wiki Extensions plugin from serving files outside its emoticon image directory through any route to its `emoticon` action. Bounded anonymous local HTTP checks confirmed that the named image route and a separate project-scoped dynamic action route can reach the same file sender with non-basename input. The checks compared response digests only with harmless repository files; no secret file was requested or printed.

Scope:

- Add an inherited application-controller callback for any request routed to `WikiExtensionsController#emoticon`, including the named image route, the plugin's project-scoped dynamic route, and parameters supplied through query or form bodies. Validate the exact filename that the unchanged plugin would build from `icon_name` and `format` before any plugin callback executes. Accept one bounded ASCII PNG basename; reject separators, non-image extensions, and malformed parameter types.
- Keep the plugin source and all other routes unchanged. A normal plugin image request must still reach the plugin and return the original PNG bytes. The controller guard must be safe when the plugin is absent.
- Add focused controller-guard tests for legitimate image names and malformed parameters. In an isolated checkout with the pinned plugin loaded unchanged, exercise normal image and invalid inputs through both routes using real Rack HTTP requests without publishing a concrete exploit URL. Check a plugin-absent boot separately.

Out of scope: changing third-party plugin source, reading confidential files, changing unrelated `send_file` uses, or certifying the other 29 plugins.

Files: `app/controllers/application_controller.rb`, `test/unit/application_controller_wiki_extensions_emoticon_guard_test.rb`, `ROUTE_INVENTORY.md`, and this root plan. No tracked `docs/` or `CLAUDE.md` files.

Risks and controls: Rack and Rails can decode path input in different stages, and an alternate route can select the same action without the named image path. The callback therefore checks the routed controller/action and the resulting filename from all parameter sources after Rails parsing. The accepted-name pattern includes the plugin's eight pinned image names. The implementation must not log request paths, response bodies, or file contents.

Verification: focused controller-guard tests, local unchanged-plugin HTTP checks, Rails syntax and relevant existing tests, diff review, and changed-file secret scan. Review correctness, path variants, initialization order, and plugin compatibility until zero findings remain.

## Step 2: Plan Review

- Iteration 2-1 checked Rails route recognition for ordinary image names, encoded path separators, encoded fixed-prefix characters, and double-encoded path segments. The eight pinned image filenames satisfy the proposed basename pattern.
- Iteration 2-2 checked Rack middleware order, invalid path bytes, plugin-absent behavior, and relative URL roots for the initial named-path design. That design passed this limited review but was superseded by the alternate-route discovery below.

## Step 4-1: Scope correction

Reviewing the plugin routes during verification found an alternate dynamic route to the same action. A harmless local HTTP check confirmed that its query parameter can reach the file sender. The named-path-only plan was incomplete; implementation returned to Step 1 before further delivery.

## Step 1-2: Revised plan

The scope and file list above now include an inherited controller callback that validates every routed `emoticon` action, including the alternate project route. The plugin source stays unchanged.

## Step 2-3: Revised plan review

Checked callback order, path versus query/form parameter precedence, normal image URLs, alternate-route behavior, and absent-plugin operation. A direct local HTTP comparison with the Rack middleware disabled showed that the inherited callback alone blocked both invalid routes while preserving both valid image routes. The earlier middleware layer was removed to keep one authoritative filename rule. Remaining plan findings: 0.

## Step 3: Implementation

Added a prepended, private application-controller callback for the installed plugin's `emoticon` action. It validates the filename formed from `icon_name` and `format` as one bounded PNG basename. The callback returns the existing Redmine 404 response for other values. The final patch does not add middleware, alter plugin source, or change route declarations.

## Step 4: Verification

- Focused guard tests passed: 2 runs, 10 assertions, zero failures or errors. Ruby syntax, RuboCop on both changed Ruby files, and `git diff --check` passed. A staged-diff Gitleaks scan found zero leaks.
- With the pinned plugin loaded unchanged at commit `9505dfec11b9beed953c2767302f7c93be96dfc2`, isolated real Rack HTTP checks returned 200 and identical image bytes for all eight declared images on the named route and for a safe project-scoped action route. Invalid names through the named path, alternate query, and form body returned 404. No secret file was requested; pre-fix checks used only harmless files and compared digests without printing contents.
- With the plugin symlink absent in a separate boot, the normal plugin URL remained a 404. All eight declared image files exist and match the accepted basename pattern. A full hosted Ruby and database matrix remains a PR gate.
- The first focused test used a raw backslash that Rack's URI builder rejected before reaching the guard. It now uses an encoded backslash and passes. The first RuboCop run found a test assertion style issue, corrected before the final passing run.

## Step 5: Code Review

- Iteration 5-1 found that a named-route-only Rack check missed the plugin's dynamic project route, which also reaches the unauthenticated image action. Returned to Step 1 and added the routed-action callback, then re-ran local HTTP checks.
- Iteration 5-2 found that keeping both the Rack gate and the controller callback duplicated one security rule. Removed the Rack gate and its tests; confirmed the controller callback alone blocked both unsafe routes while preserving both safe routes.
- Iteration 5-3 reviewed callback order, parameter types, byte bounds, path separators, file extension, absent-plugin behavior, safe-route compatibility, and the final four-file diff. Remaining findings: 0. Independent review and hosted CI are required before merge.
- Iteration 5-4: independent review verified the routed callback and unchanged plugin behavior, then found two stale plan references to the removed middleware design. Both references now describe the final controller guard. The runtime code and tests did not change; documentation review has no remaining findings.

## Step 6: Rule Update

`ROUTE_INVENTORY.md` now records that both plugin routes can reach the same image action and that any future plugin-route review must check every route and parameter source that reaches an action, not only its named route. Keep the pinned plugin source unchanged and validate the final file basename before an optional plugin's file sender runs.
