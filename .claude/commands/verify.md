---
description: Run the same gates CI runs (offline suite, security suite, JS tests, clean tree, secret scan) and report verbatim
---
Run each of these and report pass/fail with the summary line of each, verbatim:

1. `.venv/bin/python -m pytest -q --ignore=tests/test_gui_smoke.py`
2. `.venv/bin/python -m pytest -m security -q`
3. `node --test "tests/js/*.test.mjs"`
4. `.venv/bin/python tools/check_no_secrets.py --staged`
5. `git status --porcelain` — confirm the test run didn't modify tracked files.

If anything fails, stop and show the failure; don't fix it unless I ask. $ARGUMENTS
