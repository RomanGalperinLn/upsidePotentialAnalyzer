---
description: Review, test, commit on a branch, push, and open a PR
---
Ship the current change:

1. If on `main`, create a branch named after the change (`feat/...`, `fix/...`).
2. Use the **reviewer** subagent on the diff. Fix any real problems it finds.
3. Run /verify. Stop if anything fails.
4. Commit in logical units with clear messages (what + why).
5. `git push -u origin HEAD`, then `gh pr create` with a summary, the test results,
   and anything I should check manually.
Show me the PR URL. $ARGUMENTS
