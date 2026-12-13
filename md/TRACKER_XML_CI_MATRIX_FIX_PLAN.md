# Tracker XML owner CI matrix remediation plan

## Step 1: Plan

### Evidence and goal

PR #127 run `49111239702` failed the SQLite jobs for Ruby 3.3.14 (seed `16604`) and Ruby 3.4.13 (seed `35031`) with the same three `GET /trackers.xml` positive tests receiving ordinary Rails 200 instead of private 204. The run loaded Builder 3.3.0, Rack 3.2.9, Rails 8.1.4.1, and `json` 3.3.0. Other direct positive tests of `Redmine::TrackerXmlOwnerGuard.current?` in the same test file did not fail. A Ruby version or gem-source mismatch is therefore unproven. The goal is to determine the exact fail-closed preflight predicate, make the integration tests reliable in the full matrix, and preserve a strong positive approval and exact-byte parity gate for the certified Ruby 3.3.14 profile.

### Scope and method

Use a disposable SQLite test environment and the failing CI seeds to reproduce the three failures. First run `test/unit/lib/redmine/plugin_test.rb` and then XML positives in one process. Its setup changes `Redmine::PluginLoader.directory`, calls `PluginLoader.setup`, and its teardown currently clears only the plugin registry, leaving the fixture plugin directory list loaded. The XML preflight requires `PluginLoader.directories == []`; this is a concrete contamination lead. Check it separately from the existing `python_trackers_route_test.rb` nontransactional tracker mutations, which may still be valid because position zero and nullable default status are supported by the XML owner. Add only temporary, sanitized diagnostic output in the disposable environment to inspect the last controller after an ordinary 200: request profile, SQL-write flag, principal, project, settings, plugin directory/registry state, tracker IDs/positions/field-bit validity, and the source guard result. Never print token values, credentials, database contents, or full paths. Check whether the failure occurs in isolated target-file runs, in the full suite, or only on hosted CI. Distinguish environment mismatch from test-order contamination and a true owner bug before changing any assertion.

Repair only the demonstrated cause. If `PluginTest` leaves its fixture loader state behind, save and restore the exact prior `Plugin.directory`, `PluginLoader.directory`, `PluginLoader.directories`, and registered-plugin registry state in its setup/teardown without stubbing the methods whose source owners the XML guard pins. A positive XML test must fail if an eligible certified Ruby 3.3.14 owner always falls back; do not skip it solely by Ruby version or by calling the guard as its own eligibility oracle. For genuinely unsupported or intentionally modified states, assert the ordinary Rails response and absence of private approval. Preserve the XML bytes, native headers, two-approval behavior, existing tracker JSON owner, and plugin fallback. Do not broaden Python ownership or change production runtime code unless diagnosis proves a real bug; any such change requires a refreshed plan, pins, security review, and live probe.

### Files, tests, and risk

Expected tracked files are `test/unit/lib/redmine/plugin_test.rb` for a proven state leak, `test/integration/api_test/python_tracker_xml_route_test.rb` only if a direct order regression assertion is needed, this plan, and `md/TRACKER_XML_OWNER_PLAN.md` for the Step 3–6 and CI evidence record. The legacy tracker JSON test changes only if its state is independently proven to cause this failure. A maintainer rule under `md/MIGRATION.md` may be updated after review. The main risk is converting a legitimate fail-closed result into a skipped positive, or changing fixture-loader state expected by later cases. Validate the isolated target file, a sequenced PluginTest→tracker XML positive, and four adjacent API owner suites on Ruby 3.3.14 and 3.4.13 with the original seeds. Run focused RuboCop and changed-file secret scan locally; use hosted PR CI as the authoritative full Ruby SQLite matrix because its `ci:setup` provisions the complete SCM/toolchain fixtures. Run full Python discovery if shared Python files change. Require an independent Step 2 plan review with zero findings before tracked implementation; then follow Steps 3–6 and independent code review to zero. If tests only change, the existing exact-runtime Puma/TLS probe remains valid. Roll back by reverting the scoped test and documentation commit; no data migration is involved.

## Step 2: Plan review

Independent review of the scoped plan found zero findings before the tracked test repair began.

## Step 3: Implementation

The cause is `Redmine::PluginTest#setup`: it replaces both the plugin registry and `PluginLoader` fixture directory list, while its original teardown cleared only the registry. In a disposable Ruby 3.3.14/SQLite process, `PluginTest#test_register` passed but left four fixture loader directories and zero registered plugins; `Redmine::TrackerXmlOwnerGuard.current?` remained true, and the following tracker XML positive test received ordinary Rails 200 instead of private 204. This isolates the failing predicate to `PluginLoader.directories == []`, not a Ruby or gem-version guard mismatch. The legacy tracker JSON test's position zero and nullable default status are valid XML-owner inputs and were not changed.

The repair saves the exact original `Plugin.directory`, registered-plugin hash, `PluginLoader.directory`, and `PluginLoader.directories` objects before the fixture switch, then restores them in `PluginTest#teardown`. The production owner guard, the XML positive tests, and their approval expectations remain unchanged. The same forced PluginTest-to-XML sequence now leaves zero loader directories and zero registered plugins and passes its XML approval on both Ruby 3.3.14 and 3.4.13 in separate disposable SQLite environments.

## Step 4: Verification

Isolated tracker XML tests passed 12 runs and 61 assertions on Ruby 3.3.14 and Ruby 3.4.13. The forced PluginTest-to-XML positive sequence passed on both versions after the repair, and a separate check confirmed exact object-identity restoration for all four saved globals. The plugin unit suite plus tracker XML, tracker JSON, issue-status XML, and issue-status JSON API owner suites passed 71 runs and 313 assertions on both Ruby versions with their original failing seeds. Focused RuboCop inspected the changed Ruby test file with zero offenses; Gitleaks found no leak in the changed Ruby test and this plan. The first local full-suite attempt as Docker root encountered unrelated repository-lock ownership errors. A non-root attempt then hit Git fixture errors because this disposable container had not run the hosted `ci:setup`; it was stopped after identifying that environment gap. The hosted PR CI matrix remains the authoritative full-suite gate and has not yet rerun on this repair.

## Step 5: Code review

Independent review of the scoped test-state restoration and evidence found zero findings. Production runtime and the previously probed owner bytes are unchanged. Step 5 exit criteria are met.

## Step 6: Maintainer rule update

Added the plugin fixture isolation rule to `md/MIGRATION.md`. It requires exact prior-object restoration for the plugin registry and loader state, keeps positive owner tests on the authentic pinned accessor methods, and directs maintainers to exercise PluginTest before XML approval in one process. The rule also records why a disposable local full suite needs hosted `ci:setup` fixtures and why the hosted Ruby/SQLite matrix remains the delivery gate. This prevents test-order state leaks from being mistaken for a Ruby-version incompatibility or from encouraging a weaker production guard.

## CI rerun follow-up, Step 1: Plan

The first repair did not close the hosted gate. PR #127 run `49113743692`, SQLite Ruby 3.4.13 seed `32876`, still has the same three tracker XML positive requests returning ordinary Rails 200. The previously proven `PluginTest` loader leak was real and its restoration remains useful, but there is at least one further full-suite condition. Do not infer a Ruby-version incompatibility or skip the positive assertions.

Diagnose the exact false preflight predicate before modifying the tracked XML tests. In disposable SQLite worktrees, run `RoutingPluginsTest` and `PluginContractTest`, then explicitly run `AdminControllerTest#test_plugins` and `SettingsControllerTest#test_post_plugin_settings` or `#test_post_empty_plugin_settings`, each immediately before one XML positive in a separate process. Record only loader and registered-plugin counts, whether the exact prior registry object and values survived, current source-guard status, SQL-write state, principal/project state, and tracker eligibility. If order pairs do not reproduce, run the hosted failing seed with sanitized diagnostic assertions that identify which preflight condition denies approval. Never print tokens, credentials, names, paths, or row data. Compare with a clean isolated XML positive and the existing plugin-denial test.

Repair only confirmed leaks at their source. Preserve the exact original registered-plugin hash object and all existing entries; do not clear or replace unrelated registrations. If the XML test must establish a synthetic no-plugin fixture, save and restore exact prior plugin registry, plugin directory, loader directory, and loader-directory-list objects; use the real accessor methods because the owner guard pins their source locations. Do not hide a real loaded plugin, weaken the production guard, alter the XML serializer, or convert positives into skips. Keep the approved anonymous XML bytes and native headers as a required positive on Ruby 3.3.14. Expected files are the confirmed leaking functional test files and/or `test/integration/api_test/python_tracker_xml_route_test.rb`, this plan, and `md/MIGRATION.md` for the rule update. Test exact-state restoration, a same-process preceding-suite→XML positive, XML plugin fallback, both Ruby 3.3.14/3.4.13 focused cross-owner suites, RuboCop, changed-file Gitleaks, and the hosted full SQLite matrix. Production runtime is unchanged, so the prior Puma/TLS probe remains valid. Roll back the scoped test-state fix if it causes unrelated order effects.

## CI rerun follow-up, Step 2: Plan review

- Iteration 2-1: Independent review found that the plan omitted the specific `AdminControllerTest#test_plugins` and `SettingsControllerTest#test_post_plugin_settings`/`#test_post_empty_plugin_settings` registration leaks and exact hash-object preservation checks. The diagnostic cases and repair boundary now name them explicitly.
- Independent re-review of the corrected plan at `f9b5930` found zero findings before tracked implementation began.

## CI rerun follow-up, Step 3: Implementation

Ruby 3.4.13 same-process reproductions isolated three further leaks. `AdminControllerTest#test_plugins` left two registered plugins, and `SettingsControllerTest#test_post_plugin_settings` and `#test_post_empty_plugin_settings` each left one. In each case `PluginLoader.directories` remained empty and `Redmine::TrackerXmlOwnerGuard.current?` remained true, but the following tracker XML positive received ordinary Rails 200 because `Redmine::Plugin.registered_plugins.empty?` was false. `RoutingPluginsTest` and `PluginContractTest` left the registry empty and the XML positive passed, so they were not changed.

Each confirmed leaking functional test now saves the original registered-plugin hash, switches to its duplicate for the fixture registration, and restores the untouched original object in `ensure`. This preserves prior keys and values even when `:foo` already exists and avoids stubbing the source-pinned accessor. The production XML guard, renderer, approval profile, and positive expectations remain unchanged.

## CI rerun follow-up, Step 4: Verification

After the fix, each of the three forced functional-test-to-XML sequences returned to zero registered plugins and passed XML approval on Ruby 3.4.13. A separate sentinel-value run confirmed exact original registry object identity and the exact prior `:foo` value after each functional test. With the original failing seeds, Ruby 3.3.14 (`16604`) and Ruby 3.4.13 (`32876`) each passed 109 runs and 511 assertions across Admin, Settings, Plugin, tracker XML/JSON, and issue-status XML/JSON suites, including the synthetic plugin fallback case. The earlier isolated Puma/TLS probe separately verified fallback with an actually loaded plugin. Focused RuboCop inspected the two changed Ruby files with zero offenses; changed-file Gitleaks found no leaks. The hosted PR full-suite rerun is still required as the authoritative matrix gate. Because only tests changed, the previously verified Puma/TLS runtime remains current.

## CI rerun follow-up, Step 5: Code review

- Iteration 5-1: Independent review found that the focused suite was described as covering a real-plugin fallback. It uses a synthetic plugin registry stub; the actual loaded-plugin fallback was verified separately by the earlier Puma/TLS probe. The evidence wording now distinguishes them.
- Independent re-review of the corrected evidence at `8308ea9` found zero remaining findings. Step 5 exit criteria are met.

## CI rerun follow-up, Step 6: Maintainer rule update

Added the synthetic plugin registration rule to `md/MIGRATION.md`. It explains that `Plugin.register` mutates the registered hash in place, records the duplicate and exact original object/entry restoration used by the three corrected Admin/Settings tests, and names the Admin/Settings-to-XML same-process gate. It also distinguishes focused synthetic registry fallback from the earlier live probe with an actually loaded plugin. The rule prevents these corrected fixtures from silently defeating anonymous Python-owner positive tests while preserving legitimate plugin fallback. No production runtime code, public `docs/`, or `CLAUDE.md` was changed. The hosted full-suite CI rerun remains a delivery gate after this documentation step.

Step 6 review iteration 6-1 narrowed the maintainer rule to the three corrected tests because other synthetic registration tests still use different cleanup patterns. Iteration 6-2 narrowed the evidence claim to those same fixtures. No runtime or test code changed in either iteration.
