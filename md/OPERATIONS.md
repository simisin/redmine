# Current operational requirements

The requirements below apply to this derivative. See the [migration guide](MIGRATION.md) and [Python front controller guide](PYTHON_FRONT_CONTROLLER.md) for the exact Git-host and front-controller rollout boundaries.

## Runtime and installation

- Supported Ruby patch releases are **3.3.14+, 3.4.13+, and 4.0.10+**. Earlier patches in those series have known runtime vulnerabilities; upstream Redmine 7.0 also supports Ruby 3.2, but this derivative does not.
- The `Gemfile` requires `commonmarker` `~> 3.0.0`; `Gemfile.lock` is not tracked. Linux uses a native package. Windows builds the source gem because the published UCRT binary failed to load on the hosted Ruby 3.3.14 runner. Windows installations need the matching `x86_64-pc-windows-gnu` Rust target and MSYS2/UCRT build toolchain. Verify that the extension loads and Markdown renders after installation.
- The Python front controller and Git-host gateway require direct TLS and a private Puma Unix socket. Follow their linked guides before enabling either component.

## Service keys and logs

- When the repository-management or incoming-mail web service is enabled, configure a nonblank API key for that service and provide the exact nonblank key with each request. A missing or blank configured key or request key receives HTTP 403.
- Outbound webhook delivery logs omit endpoint URLs and exception messages because either may contain credentials. Use the webhook ID and exception class to investigate a failure without copying sensitive URL content into logs.
