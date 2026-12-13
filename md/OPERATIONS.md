# Current operational requirements

The requirements below apply to this derivative. See the [migration guide](MIGRATION.md) and [Python front controller guide](PYTHON_FRONT_CONTROLLER.md) for the exact Git-host and front-controller rollout boundaries.

## Runtime and installation

- Supported Ruby patch releases are **3.3.14+, 3.4.13+, and 4.0.10+**. Earlier patches in those series have known runtime vulnerabilities; upstream Redmine 7.0 also supports Ruby 3.2, but this derivative does not.
- The `Gemfile` requires `commonmarker` `~> 3.0.0`; `Gemfile.lock` is not tracked. Linux uses a native package. Windows builds the source gem because the published UCRT binary failed to load on the hosted Ruby 3.3.14 runner. Windows installations need the matching `x86_64-pc-windows-gnu` Rust target and MSYS2/UCRT build toolchain. Verify that the extension loads and Markdown renders after installation.
- The Python front controller and Git-host gateway require direct TLS and a private Puma Unix socket. Follow their linked guides before enabling either component.

## Initial administrator bootstrap

New installations seed the local `admin` account with an unpredictable, unusable password. Before allowing untrusted network access, run `RAILS_ENV=production bundle exec rails redmine:admin:reset_bootstrap_password` from a local interactive terminal. Confirm the account reset and enter a strong new password twice at the hidden prompts. The password must not be placed in a command argument, environment variable, shell history, log, or tracked file. The command rejects noninteractive input and does not print the password. Sign in with the new password and complete the required password change before using API access.

In PowerShell, set `$env:RAILS_ENV = 'production'` in the local terminal and then run `bundle exec rails redmine:admin:reset_bootstrap_password`.

On upgrade, the migration rotates any local active `admin` account that still accepts the public default password, revokes its core and OAuth tokens, and requires a local reset before sign-in. Accounts with a changed password are preserved. Existing administrator sessions require a valid session token even if general session verification is disabled. Back up the database before upgrading; the credential rotation is intentionally irreversible. A site that has already exposed the public default password should also investigate prior administrator activity and credentials issued before this change.

Maintainer regression rule: test the HTTP login boundary after rotating the public default credential, then confirm that the interactive operator reset restores login while the required password-change flow remains active. Keep the historical security scan pinned to its original revision; use this current operations guidance when assessing new installations.

Maintainer authentication rule: reject a built-in administrator that must change its password based on the original authenticated principal, before applying `X-Redmine-Switch-User`. Keep the API key, OAuth administrator scope, and Atom paths under this rule, and test switch-user attempts with both API key and OAuth authentication.

## Service keys and logs

- When the repository-management or incoming-mail web service is enabled, configure a nonblank API key for that service and provide the exact nonblank key with each request. A missing or blank configured key or request key receives HTTP 403.
- Outbound webhook delivery logs omit endpoint URLs and exception messages because either may contain credentials. Use the webhook ID and exception class to investigate a failure without copying sensitive URL content into logs.
