# Git host change request readback plan

## Goal and scope

Add an operator initiated, read only current state check for one known pull or
merge request number on a sync enabled GitHub, GitLab, Bitbucket Cloud, or Azure
DevOps connection. The command compares a bounded provider API response with
the existing signed event journal observation and emits a sanitized, point in
time result. This is a first reconciliation step, not continuous synchronization.

The command never writes issues, repository state, webhook events, or a
materialized change request row. It does not enumerate unknown requests,
schedule polling, follow response links, or turn event URLs into fetch targets.
The management API remains unchanged and its journal observation remains
non authoritative.

## Required workflow and exit records

1. Step 1 plan: this document identifies the goal, scope, files, risks, and
   validation at implementation granularity. Exit when the plan is complete.
2. Step 2 plan review: record each review iteration and correction here. Exit
   only after an independent review reports zero findings.
3. Step 3 implementation: make only the approved changes below in small units.
   Exit when the bridge, command, tests, and migration guidance are complete.
4. Step 4 validation: run all listed checks, fix failures by returning to Step
   3, and record every result. Exit only when the required checks pass.
5. Step 5 code review: inspect correctness, security, simplicity, and scope;
   fix each finding, rerun affected Step 4 checks, and repeat independent
   review until zero findings remain.
6. Step 6 rule update: record durable operator and engineering rules in the
   root `MIGRATION.md` and the final review record. Exit when the rules and
   their reasons are documented. Do not create or publish `docs/` or
   `CLAUDE.md`.

## Files and behavior

- Add a private Rails readback bridge that takes a connection ID and positive
  request number. It returns only the active, unique, reference only repository
  binding and the existing bounded observation. It rejects receipt only,
  disabled, cross project, and duplicate bindings.
- Add `tools/git_host_change_request_readback.py`. An explicit `--fetch` flag,
  owner only configuration, and a separate owner only API credential file are
  required. Configuration fixes connection ID, Redmine project ID, provider,
  external repository identity, instance, and a canonical repository path.
  Azure also fixes its stable external project GUID. The bridge values must
  match the configuration before any DNS query or request.
- Construct exactly one documented provider API URL from that binding. Resolve
  every address, reject nonpublic answers, connect to a pinned public IP with
  hostname verified TLS, disable proxies and redirects, and bound time,
  headers, response bytes, JSON depth, and output. Only a successful JSON
  response can be normalized.
- Recheck the target repository identity, request number, state, title, and
  provider web URL where the API supplies one. Return the provider state as of
  `checked_at`, plus the journal observation and whether their selected fields
  differ. Never expose credentials or raw response bodies.
- Add four provider fixtures and negative tests for mismatched IDs, unsafe
  paths, credentials, redirects, oversized responses, and repeated reads.
- Update the root migration guide with the exact operator contract and limits.

## Provider request and response contract

The repository path is administrator supplied in the private configuration,
never derived from a webhook URL. Its ASCII segments contain only letters,
digits, `_`, `.`, and `-`; empty, `.` and `..` segments are forbidden.
GitHub and Bitbucket require exactly `owner/repo`; GitLab permits 2 to 8
segments; Azure requires `organization/project/repo`, with `organization`
equal to the immutable `provider_instance` suffix. Repository paths containing
spaces or escapes require a later, separately reviewed contract.

| Provider | Fixed HTTPS host and GET path | Required response identity and state |
| --- | --- | --- |
| GitHub | `api.github.com/repos/{owner}/{repo}/pulls/{number}` | `base.repo.id` equals the bound external repository ID, `base.repo.full_name` equals configured path, `number` equals requested number, `html_url` equals constructed `https://github.com/{path}/pull/{number}`, with bounded `title`, `state`, and `merged` |
| GitLab | `{provider_instance}/api/v4/projects/{numeric_id}/merge_requests/{number}` | `project_id` and `target_project_id` equal the bound external repository ID, `iid` equals number, `web_url` equals constructed `https://{instance}/{path}/-/merge_requests/{number}`, with bounded `title` and `state` |
| Bitbucket Cloud | `api.bitbucket.org/2.0/repositories/{workspace}/{repo}/pullrequests/{number}` | `destination.repository.uuid` and `full_name` equal the bound external repository ID and configured path, `id` equals number, `links.html.href` equals constructed `https://bitbucket.org/{path}/pull-requests/{number}`, with bounded `title` and `state` |
| Azure DevOps | `dev.azure.com/{org}/{project}/_apis/git/repositories/{guid}/pullrequests/{number}?api-version=7.1` | `repository.id` equals the bound external repository GUID, `repository.project.id` equals the configured external project GUID, `repository.project.name` equals the configured project path segment, `repository.remoteUrl` equals constructed `https://dev.azure.com/{org}/{project}/_git/{repo}`, and `pullRequestId` equals number, with bounded `title` and `status` |

All request paths are assembled only from the validated operator binding and
positive numeric IDs. GitHub, GitLab, and Bitbucket response PR web URLs must
equal the constructed canonical URL. Azure may omit `_links.web.href`; if it is
present it must equal the constructed canonical PR URL, and if absent the
readback omits the PR URL and reports URL comparison unavailable. A PR URL is
never requested or followed. GitLab `provider_instance` must be only
a canonical lowercase DNS hostname already present in the immutable database
binding. The transport constructs `https://{host}:443` itself; it rejects
schemes, IP literals, credentials, explicit ports, query strings, fragments,
and paths in the host field. Azure and the other cloud API hosts are fixed
constants. No proxy is consulted.

## Risks and controls

- Hostname and DNS based SSRF: allow only the pinned cloud hosts or the
  connection's validated GitLab instance, reject all nonpublic DNS answers,
  pin the chosen public address, verify the original hostname in TLS, and never
  follow redirects.
- Credential exposure: read a separate 0600 regular file under a private
  unsymlinked parent, keep it out of argv, logs, JSON output, and exceptions.
  Operators must provision a token with the minimum provider read scope; the
  command cannot inspect token scope and rejects authentication errors.
- Repository or request confusion: require equality among the operator
  binding, database binding, and provider response identity. Unknown or renamed
  repository paths require an operator binding update before any readback.
- Resource exhaustion: one request per invocation with strict time, byte,
  header, and JSON depth limits. The Ruby bridge reads no provider body. A
  non-200 response, including redirects and rate limits, fails closed without
  retry or response-body disclosure.
- Stale results: report `checked_at` and make no claim that a prior check is
  still current. Signed event observations remain non authoritative.

## Validation

Run the new Python fixture suite, Ruby bridge tests, existing Git host tests,
Python syntax and test suites, migration and public tree guards, and a leak
scan. Fixture tests must cover all four positive response shapes and identity,
number, path, state, and URL mismatches. Transport tests must simulate mixed
public/private DNS answers, pinned-IP socket connection and original-host TLS
SNI verification, proxy environment variables that must have no effect,
certificate/hostname failure, redirect refusal, oversized headers/body, and
timeout. No live provider credential or production API call is used. Review
the exact diff for correctness, security, and scope until no findings remain.

## Plan review

- 2-1: The configuration did not explicitly bind the Redmine project and did
  not state the required credential scope. Added both requirements above.
- 2-2: Independent review found three omissions: the full workflow and exit
  records, concrete provider API/identity contracts and GitLab host limits,
  and transport-boundary negative tests. Added all three in this revision.
- 2-3: Independent review found that Azure PR web URLs are optional in the
  documented response. Added an external project GUID check and optional URL
  contract; an absent URL remains explicitly unverified.
- 2-4: Independent re-review checked all corrected scope, identity, transport,
  negative test, and workflow contracts; zero remaining findings. Step 3 may
  begin.

## Implementation record

Step 3 added the read-only Rails binding bridge, one-request Python API
readback command, four-provider synthetic fixtures and transport negative
tests, and an operator contract in `MIGRATION.md`. The command makes no
database or issue write. The first Step 4 pass exposed missing explicit
GitLab host-format coverage; Step 3 added that and repository-path negatives
before repeating Step 4.

## Verification record

Step 4 used worktree-local disposable SQLite test data, Ruby 3.3.14, and the
reviewed isolated bundle. The initial system Ruby 3.3.8 was rejected by the
repository's minimum-patch gate; using `bundle exec ruby` with the isolated
runtime fixed that environment failure. The final relevant Rails suites
passed: 44 runs, 309 assertions, zero failures/errors, one existing
Windows-only skip. Full Python discovery passed 154 tests after the TLS
environment fix. Ruby syntax for all
three changed Ruby files, Python compilation for both changed Python files,
and RuboCop for all three changed Ruby files passed. `git diff --check`, the
tracked `docs/` and `CLAUDE.md` guard, and changed-file Gitleaks with redaction
passed with zero findings. No live provider API or credential was used.

## Code review record

- 5-1: Independent review found that `ssl.create_default_context()` could
  inherit `SSL_CERT_FILE`, `SSL_CERT_DIR`, or `SSLKEYLOGFILE`. Replaced it with
  `PROTOCOL_TLS_CLIENT` and explicit OpenSSL compiled system CA locations;
  absent system CAs fail closed. Added a negative environment test and reran
  the affected Python discovery, compilation, diff, and changed-file secret
  checks successfully.
- 5-2: Independent re-review confirmed the corrected TLS trust boundary and
  the existing binding, response, transport, and no-write contracts; zero
  remaining findings.

## Maintainer rule update

Step 6 added a root `MIGRATION.md` rule for separate API credentials, fixed
provider endpoints, triple identity checks, public-IP pinning with original
hostname TLS verification, compiled system CA trust, and point-in-time result
semantics. The rule prevents a later persistent or scheduled sync from
mistaking this read-only command for continuing current-state authority.
