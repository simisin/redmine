# Dependency audit, 2026-12-13

## Step 1: Plan

Goal: compare the current public `main` dependency declarations and the tracked JavaScript lockfile with the latest stable versions published by the official registries. Update only dependencies that can be changed without breaking the Rails controller and serializer source checks, Ruby plugin runtime, or supported CI matrix. Preserve the ignored Ruby lockfile and the public source path guard.

Scope: `Gemfile`, both Python requirements files, `package.json`, `yarn.lock`, and relevant CI runtime pins. Record the result in this English file. Do not change application code, the News or Gantt migration files, or the public README.

Risk: Ruby gem major upgrades can change Rails behavior or invalidate source checks; the JavaScript lockfile can contain older indirect major versions required by its parent packages. A registry's latest tag alone does not prove compatibility.

Verification: query RubyGems, PyPI, and npm directly; inspect the dependency constraints and the relevant official gem metadata; check the tracked path and whitespace guard. If no safe update is available, keep dependency declarations and lockfiles unchanged.

## Step 2: Plan review

Iteration 2-1: The plan keeps changes outside the ongoing News and Gantt work, checks official release metadata rather than search summaries, and explicitly treats latest-major indirect packages as compatibility questions. No unresolved findings; proceed to the inventory and record.

## Step 3: Inventory and decision

The audit started from public `main` commit `9039e328f04f70b95500524cd50aa9d632bb68e7`. The four directly pinned Python packages match the latest stable PyPI releases: `uvicorn 0.56.0`, `cryptography 51.0.1`, `httpx 0.29.0`, and `websockets 17.4`. The CI audit tool `pip-audit 2.10.1` is also current. [PyPI: uvicorn](https://pypi.org/project/uvicorn/), [cryptography](https://pypi.org/project/cryptography/), [httpx](https://pypi.org/project/httpx/), [websockets](https://pypi.org/project/websockets/), [pip-audit](https://pypi.org/project/pip-audit/).

The direct `Gemfile` declarations were compared with the RubyGems latest-version API. Rails `8.1.4.1`, RuboCop `1.93.0`, RuboCop Rails `2.38.0`, Nokogiri `1.19.7`, Rubyzip `3.7.1`, and Rack `3.2.9` match current stable releases; the other direct declarations allow their current stable release except Marcel. Marcel `2.1.0` is excluded by the explicit `< 2.0` bound and, independently, by Active Storage `8.1.4.1` requiring `marcel ~> 1.0`. Updating Marcel alone would make the bundle unsatisfiable. `Gemfile.lock` is intentionally ignored and untracked, so there is no repository Ruby lockfile to refresh. [RubyGems latest-version API](https://guides.rubygems.org/rubygems-org-api/), [Active Storage dependencies](https://rubygems.org/gems/activestorage/versions/8.1.4.1/dependencies).

The direct npm dependency `stylelint 18.2.0` and the `source-map-js 1.3.0` resolution match the registry's latest versions. All 30 tracked `yarn.lock` entries were compared with npm's `latest` dist-tag. Three entries have newer major releases but are constrained by their current parents: `env-paths 2.2.1` by cosmiconfig's `env-paths ^2.2.1` requirement, `mdn-data 2.27.1` exactly by css-tree, and `nanoid 3.3.20` by postcss's `nanoid ^3.3.20` requirement. The locked versions are the latest in those allowed ranges. [npm registry: stylelint](https://registry.npmjs.org/stylelint/latest), [source-map-js](https://registry.npmjs.org/source-map-js/latest), [cosmiconfig](https://registry.npmjs.org/cosmiconfig/latest), [css-tree](https://registry.npmjs.org/css-tree/latest), [postcss](https://registry.npmjs.org/postcss/latest).

The CI runtime versions already select the current supported series: Ruby `3.3.14` and `4.0.10` are the latest patches in those series, Python `3.15` selects the current major series, and Node `26` selects the current LTS series. [Ruby downloads](https://www.ruby-lang.org/en/downloads/), [Python versions](https://www.python.org/doc/versions/), [Node releases](https://nodejs.org/en/about/previous-releases).

Decision: no safe dependency declaration or lockfile update was identified. Keep application dependencies and source checks unchanged. A future Marcel 2.x move requires a compatible Rails Active Storage release and separate behavioral certification.

## Step 4: Verification

The official registry responses were checked against the repository declarations and all 30 lock entries. An isolated `pip-audit 2.10.1 -r requirements-python-front-controller.txt` run reported no known vulnerabilities. `yarn audit --level low` reported zero findings across 30 dependencies. Python source and test modules passed `compileall`; `git diff --check` passed. The tracked-path guard confirmed that `Gemfile.lock`, `docs/`, and `CLAUDE.md` are absent. Application tests were not rerun because no application source or dependency declaration changed.

## Step 5: Record review

Iteration 5-1: Reviewed the audit record against the live registry responses, the source requirements, the lockfile's parent constraints, and the public path rule. The record makes no claim of complete transitive Ruby or plugin compatibility and changes no executable source. No unresolved findings.

## Step 6: Maintainer rule

When refreshing dependencies, compare direct requirements with official release metadata and inspect the parent requirement of each older locked indirect package. Do not force a newer major version across an incompatible parent constraint. Keep Rails and Action Pack version changes behind the existing source-check and behavior certification gates, and keep `Gemfile.lock` out of the public tree. This rule records why a current dependency audit can correctly yield no package changes.
