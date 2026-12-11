# Inspect one failed Git-host refresh

An application operator can read the current run ID for one terminal failed change-request refresh before using the [one-time retry procedure](MIGRATION.md). This local command does not fetch a provider, change the queue, or expose a management HTTP route. It applies to the same signed-event queue for GitHub, GitLab, Bitbucket Cloud, and Azure DevOps.

Run the command as the non-root application account on the single host that owns the private binding and worker lock. Supply the known connection and request IDs:

```sh
python3 tools/git_host_change_request_refresh_inspect.py --config /private/redmine-git-readback/binding.json --connection-id 41 --request-id 72 --inspect-failed
```

A successful receipt contains only `status`, `connection_id`, `request_id`, `run_id`, and `authoritative: false`. Protect stdout as private operational metadata. Give its `run_id` to the retry command as `--expected-run-id` and generate a fresh UUIDv4 for `--new-run-id`. The receipt can become stale immediately after the lock is released; the retry command rechecks its binding and state and refuses stale or second-reset attempts. A refused inspection emits a generic code and no run ID.

Inspection requires the existing owner-only binding, an active repository-bound connection, and a failed request that has exhausted its first four attempts without an operator reset. Pending, completed, malformed, or second-cycle failed requests are refused. The command does not read the provider token file. It assumes one deployment host and the existing trusted application UID; multi-host worker coordination is outside this procedure.

The receipt is historical queue metadata, not current provider state or evidence that no webhook was missed. If this local inspection must be rolled back, remove its CLI and bridge dispatch while retaining the existing retry path and queue history; operators can use verified private database records.

## Maintainer rule

Keep the one-request inspection bound to the owner-only config, the same worker and repository locks as retry, and an exact five-field private receipt. Recheck terminal-state and stale-retry races on SQLite, PostgreSQL, and MySQL whenever the binding, bridge command, lock order, or receipt changes. Do not add the run ID to an HTTP response or treat it as current provider state.
