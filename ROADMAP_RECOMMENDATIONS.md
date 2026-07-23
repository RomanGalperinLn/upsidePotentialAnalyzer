# ROADMAP & RECOMMENDATIONS — Fund Analyzer

Companion to `AUDIT_FINDINGS.md` (finding IDs referenced as F-n). Written after a
full audit of a program that is, on the evidence, **feature-complete and
mathematically sound but under-hardened at the edges and over-grown in scope.**
The strongest recommendation in this document is to stop adding and start
consolidating. Everything below is prioritized honestly; where hardening beats a
feature, it says so.

---

## 1. Fix-before-feature list (do these before ANY new capability)

Ordered by risk. The first three are release-integrity, not code — and they are
the ones that actually caused "fixed twice, still broken."

1. **Commit everything and prove it on a clean checkout. (Critical — this WAS
   the bug.)** F-0/F-6: the benchmark overhaul lived untracked for days;
   `builder.py` carried an un-reverted mutation from a crashed process. Right
   now, in a fresh clone, run the suite. Anything that only works in this
   working tree is invisible to users.
2. **CI on a clean checkout that runs the benchmark battery. (Critical.)**
   `tests/test_benchmark_battery.py` exists now; a GitHub Action (or equivalent)
   must run `pytest` on a bare clone so a fourth silent benchmark regression is
   impossible. Add a check that fails if `git status` is dirty after the suite.
3. **A "release manifest" assertion. (High.)** A tiny test that imports the
   frozen-path resolver and asserts every required data file
   (`benchmark_matrix.json`, `benchmark_registry.json`, `issuer_registry.json`)
   is present and non-empty — so a missing `datas` entry in the `.spec` fails
   the build, not the user's first ARTSX lookup (F-0's empty-matrix failure mode).
4. **Full-document compliance test for the fund AND portfolio reports. (Medium,
   F-10.)** Port the stock report's `compliance_scan` + pinned test to the other
   two artifacts. This is a one-hour change that closes the single place advice
   could leak unnoticed in a compliance-critical app.
5. **Widen the banned-phrase list. (Low, F-11.)** Add conviction, compelling,
   must own/must-own, no-brainer, back up the truck, table-pounder, screaming,
   slam dunk, can't lose, and the "-ing" forms. Cheap, and it's the exact
   vocabulary that creeps into retail-facing copy.
6. **Delete `htmlreport.py` and the 5 dead config keys. (Low, F-12/F-13.)**
   Dead code in a "transparent" tool is a small but real trust tax; a config
   knob that silently does nothing is worse.
7. **Isolated-worktree guard for any future mutation/agent work. (Process.)**
   The dead-agent mutation in `builder.py` proves the main tree must never be the
   sandbox.

Everything in §1 is small except the CI setup, and none of it is a feature.
That is the point.

---

## 2. Complete the spec (unbuilt / partial items worth finishing)

| Item | Effort | User value | Recommendation |
|---|---|---|---|
| App-wide glossary/education layer (F: glossary.py is stock-report-only) | M | H | **Do it.** The definitions already exist; surfacing them as tooltips in the fund/holding/portfolio views is the highest value-per-effort item and directly serves the individual-investor audience. |
| Full-document compliance across all reports | S | H | Do it — it's in §1 too (it's both a fix and a spec-completion). |
| Consolidate number formatting into `format.py` (F-14) | S | M | Do it — removes a whole class of drift bug. |
| FastAPI public web app (F-15, specified, never built) | L | L→M | **Drop it, explicitly.** It was superseded by the pywebview desktop app, which covers the same users. A public web app adds a cost-control, key-secrecy, rate-limit, and abuse surface this project is not staffed to harden. Recommending AGAINST — sprawl is the main risk (see §4). |
| Live network resilience for the battery/reports (F: Yahoo 429s) | M | M | Add polite backoff + a small on-disk fixture set for the registry funds so `benchmark-debug` and the test battery degrade to cached truth when Yahoo throttles. |
| Split core.py / engine.py (>1500 lines each) | M | L | Only if you touch them anyway. Not worth a dedicated refactor sprint; size is a maintenance smell, not a bug. |

---

## 3. New additions (beyond the existing spec) — judged against the audience

The audience is individual investors and the stance is transparent/descriptive.
Judged against that, most "obvious" additions are wrong for this app.

**Recommend building:**

- **Data-quality surfacing (High value, S–M effort).** The audit repeatedly hit
  silent data gaps: `category=None` (F-2), all-None caps, missing targets, Yahoo
  top-10-only holdings skewing the weighted median cap. The app already *knows*
  when it is flying blind — it should *show* the user a small "data confidence"
  line per report ("resolved from 10 of ~2,900 holdings; category unavailable;
  benchmark UNVALIDATED"). This is pure transparency, exactly on-stance, and
  turns the app's honest internal flags into user-facing trust. **Highest-value
  new idea in this report.**

- **Snapshot-diff notifications (Medium value, M effort).** The snapshot
  machinery (fund + portfolio + stock) already exists; a "what changed since last
  time" digest (benchmark auto-switched, target moved, a checklist item flipped)
  is a natural, descriptive extension that respects the no-advice line. Build it
  as an on-demand "compare to last snapshot" view first, not push notifications
  (push invites a "should I act?" reading the stance forbids).

**Recommend AGAINST (sprawl):**

- Real-time quotes, alerts, watchlists, brokerage integration, a mobile app,
  multi-user accounts, a hosted service. Each drags the project toward being a
  trading tool — the opposite of its descriptive stance — and multiplies the
  hardening surface an audit just showed is already thin at the edges.
- ML/"AI price prediction." Directly violates the no-prediction stance and would
  poison the app's one real asset: that its numbers are defensible.

**The gap no prompt covered:** release integrity. There is no CI, no clean-clone
gate, no build-artifact manifest check — and that gap, not any algorithm, is
what produced the reported symptom. It belongs on the roadmap above every
feature.

---

## 4. The one-line build order for the next three things

1. **CI on a clean clone running the battery + dirty-tree check** — because the
   actual bug was "the fix never shipped," and nothing else matters until that
   can't recur.
2. **App-wide glossary tooltips** — highest value-per-effort, definitions already
   written, squarely serves individual investors.
3. **Data-quality confidence line on every report** — turns the app's honest
   internal flags into visible user trust, on-stance, and closes the class of
   silent-gap defects (F-2 et al.) this audit kept tripping over.

Everything else waits. This project's failure mode is breadth, not depth: it has
nine feature eras and a benchmark bug that survived two fixes because the
plumbing, not the math, was broken. Harden the plumbing, surface the honesty it
already computes, and stop before the tenth era.
