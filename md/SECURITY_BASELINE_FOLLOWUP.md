# Bounded Security Baseline Follow-up

## Scope

This assessment covers the `origin/main` snapshot at `f053ef9d4f74a57f74f4a431eaf44549483e17d3` and selected warnings from a historical, unmerged Brakeman 8.1.1 triage. It evaluates the 15 inherited Gitleaks `generic-api-key` detections without publishing detected values, bounded regular-expression timing for two core paths, and the initial administrator bootstrap control. It is not a full application or third-party plugin security certification.

The official Redmine 7.0.4 archive used for byte comparison has SHA-256 `0dbe5ecee80f68df2719e4c46f8cc956000c158ef609e56cde408eddeee533a5`.

## Secret-scan assessment

`gitleaks dir --redact` found 15 `generic-api-key` detections in the current tree. `gitleaks git --redact` found the same 15 path/rule/line positions over the 11 commits reachable from `origin/main`, with no history-only positions. The seven affected files are byte-identical to the verified official archive and unchanged since the initial Redmine import:

| Source role | File | Detections |
| --- | --- | ---: |
| Initial administrator seed hash | `db/migrate/001_setup.rb` | 1 |
| Localized credential-related message | `config/locales/ca.yml` | 1 |
| Synthetic user fixtures | `test/fixtures/users.yml` | 6 |
| Synthetic test literals | `test/unit/lib/parameter_filtering_test.rb`, `test/functional/account_controller_test.rb`, `test/unit/lib/redmine/field_format/attachment_format_test.rb`, `test/functional/users_controller_test.rb` | 7 |

These positions do not establish that a deployment secret was committed. The public initial administrator hash is not a unique operational secret, but the known bootstrap credential is a separate first-login takeover risk if an instance is exposed before its administrator changes it. The `ForcePasswordResetDuringSetup` migration marks an administrator who has never logged in for a mandatory password change. Browser sessions are redirected to the password page, and HTTP Basic API access is rejected while the change is required. An operator must still complete the first password change before exposing a new instance to untrusted clients. This assessment did not inspect any production database, environment variable, or deployment configuration.

## Bounded regex assessment

The core `Changeset#scan_comment_for_issue_ids` regex escapes configured keywords. `MailHandler#extract_keyword!` escapes keyword labels; its reviewed default format is an internal pattern. Pure-regex probes on Ruby 3.3.14 used synthetic near matches and nonmatches, `Regexp.timeout = 0.5` seconds, and a 30-second process ceiling. For changesets, 100,000 repeated references produced a 400,006-byte input and completed in 13.42 ms; 100,000 spaces after a keyword produced 100,006 bytes and completed in 6.32 ms. For mail extraction, 100,000 candidate lines produced 800,001 bytes and completed in 5.59 ms. Smaller measured inputs showed roughly proportional growth; no timeout occurred.

These measurements do not prove worst-case linear behavior for all inputs. The complete Changeset method can perform a database lookup for each recognized issue reference, and stored commit comments can be substantially larger than the tested strings. Mail size and plugin-supplied extraction formats were not bounded here. Keep the two Brakeman regular-expression warnings open for a method-level resource budget and plugin review; do not convert these samples into a general denial-of-service clearance.

## Other historical warning boundaries

The explicit `--no-check-certificate` option in `extra/mail_handler/rdm-mailhandler.rb` disables TLS peer verification and exposes the configured API credential to an active network attacker when an operator enables it. The default verifies certificates. Keep the option disabled in deployments; removal or redesign needs a compatibility decision because the user requires official Redmine behavior. The historical shell-command warnings also need Windows and plugin-adapter validation. A prior built-in SCM argv fix does not prove every thumbnail or plugin command path safe.

## Step 3 result

No repository source fix is justified by the tested Gitleaks positions or the bounded pure-regex results. The conditional TLS bypass and broader resource or platform questions remain documented; none is represented as a confirmed default-path exploit or as fully cleared. This report changes no production behavior.

## Step 4 verification

- Recomputed the official archive digest and compared all seven affected files byte-for-byte with the archive and the initial import; all matched.
- Reconciled all 15 redacted current-tree detections with all 15 redacted history detections by rule, path, and line. There were no history-only or current-only positions.
- Ran finite synthetic regex probes in a separate Ruby process with both regex and process timeouts; the stated input sizes and times are measured results, not extrapolations.
- Ran the existing Changeset and MailHandler unit suites on the disposable SQLite database to check legitimate keyword behavior: 162 runs, 820 assertions, zero failures, errors, or skips.
- Ran the existing forced-password integration tests on a disposable SQLite database: 2 runs, 21 assertions, zero failures, errors, or skips.
- Re-ran the current-tree Gitleaks scan with this report present; it still found exactly the inherited 15 positions. Checked the report's seven referenced source paths and English-only text.

## Step 5 review

- 5-1: The draft called the assessed revision the "current" main branch, which could become misleading after later merges. Replaced that wording with an immutable snapshot SHA.
- 5-2: Rechecked source roles, scan counts, archive equality, bounded timing claims, password-reset behavior, and explicit limitations. Zero remaining findings in this report review.

## Step 6 maintenance rule

Future security reviews must identify the scanned revision, scanner version, source role, and evidence for each reported position. Compare suspected secrets with a verified upstream archive without publishing values, and distinguish synthetic fixtures or public defaults from deployment credentials. Keep conditional TLS bypasses and untested resource or plugin paths explicitly open. Verify a fresh administrator password is set before making a newly installed instance reachable by untrusted clients. These rules prevent a raw finding count or a finite microbenchmark from being mistaken for complete security clearance.

For later repository scans, record the immutable source revision and keep sealed scanner artifacts outside the public tree. Report the inventoried file count separately from the paths actually reviewed, disclose unavailable tools and runtime or plugin gaps, and describe zero reportable findings only within the measured scope. Reconcile redacted detection roles and counts with the prior baseline without copying detected values into public text. This rule follows the bounded [2026-12-12 scan summary](SECURITY_SCAN_20261212.md) and prevents a partial source review from being represented as exhaustive clearance.
