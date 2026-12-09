# Bounded Security Follow-up for Redmine Core Regexes

## Step 1: Plan

Reassess two unresolved Brakeman warnings in the current Redmine core: commit-comment issue references and incoming-mail keyword extraction. The historical source triage is evidence for locating the paths, not a current vulnerability verdict. Use only synthetic, bounded strings in isolated local Ruby processes. Trace attacker-controlled inputs, configured keyword or format sources, the complete regular expressions, and any input-size limits. Benchmark several growing near-match and non-match shapes with a per-process timeout and compare legitimate fixture behavior. If a practical superlinear case is demonstrated, make the smallest compatible fix with a regression test. Otherwise publish a bounded result without claiming that all lengths, plugins, or deployments are safe. Do not exercise production mailboxes, repositories, or hosts. Keep `docs/` and `CLAUDE.md` out of the repository.

The potential source files are `app/models/changeset.rb` and `app/models/mail_handler.rb`; tests belong in their existing unit test files. A targeted fix may also require a root operational rule. Run focused and full Rails tests if behavior changes, Ruby lint, and a scoped secret scan. Review the implementation to zero findings before committing.

## Step 2: Plan review

- 2-1: A simple regex microbenchmark could misclassify CPU cost because full methods also scan captures and access the database. Separate pure regex timing from a bounded method-level test where a candidate exists.
- 2-2: A timeout does not establish a worst-case bound. Record tested shapes and sizes, a finite ceiling, and remaining uncertainty instead of declaring the warning closed solely from a fast sample.
- 2-3: Zero remaining plan findings. Continue with read-only validation before changing production code.
