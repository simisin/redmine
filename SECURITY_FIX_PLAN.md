# Service API Key Fail-Closed Fix

## Requirement and scope

The repository management and incoming-mail service endpoints must reject requests when their feature is enabled but the corresponding configured API key is empty, missing, or whitespace. They must also reject missing, empty, whitespace, or non-string request keys. A nonempty exact key continues to authorize the existing endpoint behavior. The fix covers `SysController` and `MailHandlerController`; their existing project, repository, and mail semantics remain in scope for regression testing.

## Change plan

1. Make both controller guards require an enabled feature, a nonblank string configured key, a nonblank string request key, and constant-time comparison.
2. Update the existing system-controller functional tests to send a configured key for successful requests. Add rejection tests for blank configured/request keys and malformed request key types for both controllers.
3. Run focused functional tests, the Ruby suite, lint, and CI. Review the controller diff for bypasses and unintended API compatibility changes, then update root documentation with the operational rule that enabling either endpoint requires a nonblank key.

## Risks and verification

Installations that had an enabled service with an empty key will receive HTTP 403 until an administrator configures a key. This is the intended fail-closed behavior. Functional tests must prove that a valid key still permits repository listing, repository creation, changeset fetch, and mail receipt; invalid cases must show no protected action runs. The normal Git-host gateway and unrelated API authentication paths are outside this patch.

## Workflow record

- Step 2-1 plan review: zero findings.
- Step 4: 24 focused functional tests and 6,049 full-suite tests passed with zero failures or errors; RuboCop reported zero offenses across 1,108 files.
- Step 5-1 code review: zero findings. The guards reject missing, blank, whitespace, and non-string values before constant-time comparison; the existing valid-key behavior remains covered by functional tests.
- Step 6: the root README records the nonblank-key operational requirement so administrators do not enable a service without usable credentials.
