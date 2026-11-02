---
description: Fix a GitHub issue end to end — read, reproduce, fix with a regression test, open a PR
argument-hint: <issue-number>
---
Fix GitHub issue #$ARGUMENTS:

1. `gh issue view $ARGUMENTS` — read it and its comments.
2. Reproduce it (failing test or CLI command). If you can't, stop and tell me what you tried.
3. Plan the fix; for anything touching more than one module, show me the plan first.
4. Implement with a regression test that fails before and passes after.
5. Run /ship, with "Fixes #$ARGUMENTS" in the PR body.
