# Initial administrator login regression

## Step 1: Plan

Goal: verify the already deployed initial administrator protection at the HTTP login boundary. A fresh migration seeds `admin` with an unpredictable unusable password, and the later rotation migration replaces any remaining public default password. This change adds regression coverage for the latter path; it does not change account or plugin behavior.

Scope: add one integration test to `test/integration/admin_bootstrap_security_test.rb` that rotates the fixture administrator, rejects `admin/admin` through `POST /login`, then sets an operator password through the existing bootstrap helper and verifies the new login still reaches the required password-change flow. Keep all test credentials synthetic and confined to the test. Add a short maintenance rule to `md/OPERATIONS.md`.

Risk: test fixtures intentionally retain the public default credential, so an unguarded assertion could accidentally test fixture behavior instead of a migrated instance. Run the real migration in the test and check the account state before submitting the HTTP request. Preserve existing administrator sessions and data outside this fixture test.

Verification: run the focused Rails integration and bootstrap unit suites on isolated SQLite, Ruby syntax and targeted RuboCop, the public source guard, and `git diff --check`. Do not claim a live production or plugin-filled deployment was tested.

## Step 2: Plan review

Iteration 2-1: The proposed test exercises the real rotation and reset code through the HTTP boundary without adding a second credential policy or modifying production behavior. It names its historical and current scope. No unresolved findings; proceed to implementation.

## Step 3: Implementation

Added one integration test that invokes the existing password-rotation migration, rejects the public default through the login endpoint, applies the existing operator reset helper, and verifies the replacement password reaches the mandatory change flow. Production authentication and plugin code were not modified.

## Step 4: Verification

An isolated SQLite test database was migrated under Ruby 3.3.14. The focused integration suite passed 6 runs and 31 assertions; the existing bootstrap unit suite passed 6 runs and 28 assertions. Ruby syntax, targeted RuboCop, and `git diff --check` passed. The first integration attempt correctly reported pending migrations; rerunning after migrating the isolated database passed. A separate test-environment migration did not retain a seed user, so it was not used as fresh-install runtime evidence; the fresh seed was inspected in source. No deployed instance or third-party plugin was available.

## Step 5: Code review

Iteration 5-1: Checked the test against the production rotation and reset methods, login session behavior, fixture isolation, and the historical scan scope. The assertion depends on a real rotated credential and verifies both rejection and recovery, without changing runtime policy. No unresolved findings.

## Step 6: Maintenance rule

The current operations guide now requires an HTTP login regression after default-credential rotation and confirms that operator recovery still enters the password-change flow. The dated security scan remains an immutable historical observation. This rule prevents an old scan's open boundary from being mistaken for the current bootstrap state.
