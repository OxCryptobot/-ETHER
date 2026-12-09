# Batch 19: lazy baseline everywhere, change-gated prune, self-growing goal supply, shorter nap

Numbers come from origin's artifacts history of 2026-12-09 (tests/fixtures/batch19) and a full box scan of origin at
6918e9bbad. They are measured unless marked ESTIMATE. The honest gate is unchanged. The roadmap is docs/ROADMAP.md.

## Live state at the start of batch 19
- The host pulled batch 18 (9446b45a72) at 16:23 COT. The supervisor canary passed 122/122 and health is ok (cycle
  24, 0 failures).
- Queue: 71 open, **50 selectable** (was 4 before batch 18), 20 blocked by route shares, 1 exhausted.
- Gate block: 39 rows, 0 kept. The target stage rejected 9 and the full stage 1. Median timed attempt 46 s (model
  34 s, gate 42 s). Replies block: 2 rows, 1 truncated reply, 1 bigger-cap retry (not kept), no repairs yet.
- No keeps since batch 18 (real passes still 11 of 995).

## Where the time goes (scripts/batch19_replay.py, 10 published host passes)

| part of a host pass | share |
|---|---|
| graded attempts | 79% |
| scan shard | 14% |
| batch 18 prune | 6% overall, but **518 s of the 904 s pass it ran in** (70 nodes at 7.4 s each) |
| other | 2% |

Passes run back to back under the supervisor, with a 60 s idle poll after each one (about 6% of wall time). The "40%
overhead" from batch 18 was mostly eager baselines inside attempts, plus the scan. Batch 18 added a new chunk of its
own (the prune), and batch 19 fixes it.

## a. Lazy baseline for every goal (ETHER_LAZY_BASELINE_ALL, host on)
Batch 17 kept three goal kinds baseline-first: a goal with a baseline abort on record, a whole-suite guard, and lint
goals. Now the model goes first for all of them:
- fix_test: the target stage runs on the edit. The baseline runs only if the target passes, and it keeps its abort
  backoff (longer timeout, trimmed suite, parking after ETHER_ABORT_MAX). A lazy baseline abort reverts the edit and
  records the abort exactly as before.
- lint: the target stage is the lint check of the edited file (gate_stages.lint_target_stage). If the finding is
  still there, it is a reject, with no tests and no baseline.

Replay: the rows recorded with batch 17 telemetry show 3 eager baselines on these kinds. That is **724 s of 1,320 s
attempt time (55%)**, all on attempts that ended before a target could pass (2 lint "no function", 1 baseline
timeout). Across all 53 recorded rows of the day: 3,006 s of 3,739 s on 13 eager pre-target rows (pre-batch-17 rows
use secs − median model time as their baseline; ESTIMATE). The sample is small. The live "timed" block will confirm.

## b. Self-growing goal supply (ETHER_GOAL_SUPPLY, host on)
core/agent/goal_supply.py adds only goals with a concrete, machine-checked defect, judged by the unchanged gate:
- **variant**: a goal with its tries spent gets one goal per alternative place its failing test points at. That is a
  repo function on the traceback, another repo function the test imports and calls, or a function the parent's target
  calls directly (at most 3). Same failing node id, one generation only.
- **lint_ext**: extra ruff real-bug rules (F823, F632, F601, F602, F631, F702, F704, F706, B006, PLE errors) inside a
  function.

Never: mutated code, model-written tests or invented findings. Dedupe against open, done, dropped and generated
ids. At most ETHER_SUPPLY_MAX_NEW (6) new goals per run, one run per ETHER_SUPPLY_EVERY_S (30 min); the lint_ext rule list
is ETHER_SUPPLY_LINT_RULES.

Measured on a full box scan of origin (54 open goals: sbfl 33, test_import 16, lint 4, assign 1), saved in
tests/fixtures/batch19/supply_measure.json:
- lint_ext: **0** new goals. The repo's real-bug lint findings are already goals or sit at module level.
- variants: **28 new goals from 15 of the 50 fix_test goals** once those goals are exhausted (sbfl 8, test_import 7
  parents). That is 84 more tries in the queue (+56% over 50 goals × 3). ESTIMATE at the recorded ~1% keep rate:
  about +0.8 expected keeps when they run.

Type findings (mypy) and test-growth goals are the next supply sources (ROADMAP batches 22-23).

## c. Idle time
- **Change-gated prune** (ETHER_PRUNE_CHANGED_ONLY, ETHER_PRUNE_MAX_NODES): a goal is re-checked once per code tree
  (gate_stages.tree_key). Goals whose own file or test file changed go first, with at most 16 nodes per run. The
  host commits no code between batches, so most passes skip the prune ("unchanged").
  ESTIMATE: 24,864 s/day → about 1,554 s/day (3 code changes a day); at most 118 s per run instead of 518 s.
- **Shorter nap** (ETHER_WORK_NAP_S=10 on the host): after a pass that had work, the supervisor naps 10 s instead of
  the 60 s idle poll. ESTIMATE: about 50 s per ~900 s pass, roughly 5% more wall time for attempts.

## d. Known failures (tracked, not quarantined)
tests/known_failures.txt lists the 68 known full-suite failures, and scripts/known_failures.py compares a pytest -rf or
junit report against it (new / known / fixed; exit 1 on a new failure). They are not skipped: on the host they are the
failing tests the scanner turns into goals, so hiding them would shrink the goal supply.

## Off-switches
docs/FLAGS.md, "Batch 19": ETHER_LAZY_BASELINE_ALL=0, ETHER_PRUNE_CHANGED_ONLY=0, ETHER_GOAL_SUPPLY=0, and unset
ETHER_WORK_NAP_S restore batch 18 behaviour.
